import base64
import os
import re
import secrets
import time
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlencode, urlsplit

import httpx
from aiohttp import web
from cryptography.fernet import Fernet, InvalidToken

from .model import SourceError, https_url
from .store import Database

SCOPE = 'https://www.googleapis.com/auth/spreadsheets.readonly'
IDENTITY_SCOPES = frozenset({'openid', 'email'})
PURPOSES = {'identity': IDENTITY_SCOPES, 'sheets': IDENTITY_SCOPES | {SCOPE}}
TOKEN_ENDPOINT = 'https://oauth2.googleapis.com/token'
USERINFO_ENDPOINT = 'https://openidconnect.googleapis.com/v1/userinfo'
CALLBACK_PATH = '/oauth/google/callback'
REQUEST_TTL = 600


def oauth_http_port() -> int:
    port = os.getenv('OAUTH_HTTP_PORT') or os.getenv('OAUTH_HOST_PORT') or '8080'
    if not re.fullmatch(r'[0-9]{1,5}', port) or not 1 <= int(port) <= 65535:
        raise SourceError('OAUTH_HTTP_PORT должен быть номером порта от 1 до 65535')
    return int(port)


@dataclass(frozen=True)
class GoogleSettings:
    client_id: str
    client_secret: str
    redirect_uri: str
    token_key: str

    @property
    def callback_path(self) -> str:
        return urlsplit(self.redirect_uri).path or '/'

    @property
    def local_redirect(self) -> bool:
        return urlsplit(self.redirect_uri).scheme == 'http'

    @classmethod
    def from_env(cls) -> 'GoogleSettings | None':
        client_id, client_secret, token_key, redirect_uri = (os.getenv(name, '').strip() for name in (
            'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET', 'GOOGLE_TOKEN_KEY', 'GOOGLE_REDIRECT_URI',
        ))
        if not any((client_id, client_secret, token_key, redirect_uri)):
            return None
        if not all((client_id, client_secret, token_key)):
            raise SourceError('Для входа Google нужны GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET и GOOGLE_TOKEN_KEY')
        port = oauth_http_port()
        redirect_uri = redirect_uri or f'http://127.0.0.1:{port}/'
        redirect = urlsplit(redirect_uri)
        localhost = redirect.scheme == 'http' and redirect.netloc == f'127.0.0.1:{port}' and redirect.path in ('', '/')
        https_callback = https_url(redirect_uri) and redirect.path == CALLBACK_PATH
        if not (localhost or https_callback) or redirect.fragment or redirect.query:
            raise SourceError(f'GOOGLE_REDIRECT_URI должен быть http://127.0.0.1:{port}/ или HTTPS-адресом с путём {CALLBACK_PATH}')
        return cls(client_id, client_secret, redirect_uri, token_key)


@dataclass(frozen=True)
class Authorization:
    user_id: int
    verifier: str
    expires: float
    scopes: frozenset[str]


@dataclass(frozen=True)
class Confirmation:
    code: str
    credential: bytes
    expires: float
    scopes: frozenset[str]
    subject: str | None
    email: str | None


def callback_text(text: str, status: int = 200) -> web.Response:
    return web.Response(text=text, status=status, headers={
        'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
        'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'", 'X-Content-Type-Options': 'nosniff',
    })


def granted_scopes(user) -> frozenset[str]:
    if user is None or not user['credential']:
        return frozenset()
    return frozenset((user['google_scopes'] or SCOPE).split())


class Google:
    def __init__(self, settings: GoogleSettings, client: httpx.AsyncClient, database: Database):
        self.settings = settings
        self.client = client
        self.database = database
        self.encryptor = Fernet(settings.token_key.encode())
        self.requests: dict[str, Authorization] = {}
        self.active: dict[int, str] = {}
        self.confirmations: dict[int, Confirmation] = {}
        self.tokens: dict[int, tuple[bytes, str, float]] = {}

    def cancel(self, user_id: int) -> None:
        state = self.active.pop(user_id, None)
        if state is not None:
            self.requests.pop(state, None)
        self.confirmations.pop(user_id, None)

    def begin(self, user_id: int, purpose: str = 'identity') -> str:
        now = time.monotonic()
        for state, auth in list(self.requests.items()):
            if auth.expires <= now:
                self.cancel(auth.user_id)
        for pending_user, confirmation in list(self.confirmations.items()):
            if confirmation.expires <= now:
                self.cancel(pending_user)
        self.cancel(user_id)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip('=')
        scopes = PURPOSES[purpose]
        self.requests[state] = Authorization(user_id, verifier, now + REQUEST_TTL, scopes)
        self.active[user_id] = state
        query = urlencode({
            'client_id': self.settings.client_id, 'redirect_uri': self.settings.redirect_uri,
            'response_type': 'code', 'scope': ' '.join(sorted(scopes)), 'access_type': 'offline',
            'prompt': 'select_account consent', 'state': state, 'code_challenge': challenge,
            'code_challenge_method': 'S256',
        })
        return f'https://accounts.google.com/o/oauth2/v2/auth?{query}'

    async def _exchange(self, fields: dict[str, str], scopes: frozenset[str]) -> dict:
        response = await self.client.post(TOKEN_ENDPOINT, data={
            **fields, 'client_id': self.settings.client_id, 'client_secret': self.settings.client_secret,
        })
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(scope := data.get('scope', ' '.join(scopes)), str):
            raise SourceError('Google вернул неожиданный ответ OAuth')
        actual = {value.removeprefix('https://www.googleapis.com/auth/userinfo.') for value in scope.split()}
        if actual != scopes:
            raise SourceError('Google вернул неожиданные разрешения')
        return data

    async def callback(self, request: web.Request) -> web.Response:
        state = request.query.get('state', '')
        authorization = self.requests.pop(state, None)
        if authorization is None:
            return callback_text('Ссылка недействительна. Открой /google в Telegram ещё раз.', 400)
        code = request.query.get('code', '')
        if authorization.expires <= time.monotonic() or not code or request.query.get('error'):
            self.cancel(authorization.user_id)
            return callback_text('Вход отменён или время вышло. Начни заново через /google.', 400)
        try:
            data = await self._exchange({
                'grant_type': 'authorization_code', 'code': code, 'code_verifier': authorization.verifier,
                'redirect_uri': self.settings.redirect_uri,
            }, authorization.scopes)
            subject, email = None, None
            if 'openid' in authorization.scopes:
                access = data.get('access_token')
                if not isinstance(access, str) or not access:
                    raise SourceError('Нет токена для проверки аккаунта')
                profile = await self.client.get(USERINFO_ENDPOINT, headers={'Authorization': f'Bearer {access}'})
                profile.raise_for_status()
                identity = profile.json()
                subject = identity.get('sub') if isinstance(identity, dict) else None
                if not isinstance(subject, str) or not subject:
                    raise SourceError('Google не вернул идентификатор аккаунта')
                address = identity.get('email')
                if identity.get('email_verified') is True and isinstance(address, str) and '@' in address:
                    domain = address.rsplit('@', 1)[1].lower()
                    if domain == 'gmail.com' or identity.get('hd') == domain:
                        email = address.casefold()
        except (httpx.HTTPError, ValueError):
            if self.active.get(authorization.user_id) == state:
                self.cancel(authorization.user_id)
            return callback_text('Google не подтвердил вход. Начни заново через /google.', 502)
        if self.active.get(authorization.user_id) != state:
            return callback_text('Этот вход был заменён или отменён. Открой актуальную ссылку из бота.', 409)
        refresh = data.get('refresh_token')
        if not isinstance(refresh, str) or not refresh:
            self.cancel(authorization.user_id)
            return callback_text('Google не выдал доступ для фонового чтения. Открой /google и подтверди согласие.', 400)
        confirmation_code = secrets.token_urlsafe(12)
        self.confirmations[authorization.user_id] = Confirmation(
            confirmation_code, self.encryptor.encrypt(refresh.encode()), time.monotonic() + REQUEST_TTL,
            authorization.scopes, subject, email,
        )
        return callback_text(f'Вернись в тот же личный чат Telegram и отправь:\n\n/google_confirm {confirmation_code}')

    def confirm(self, user_id: int, code: str) -> bool:
        pending = self.confirmations.get(user_id)
        if (pending is None or pending.expires <= time.monotonic()
                or not re.fullmatch(r'[A-Za-z0-9_-]{16}', code) or not secrets.compare_digest(code, pending.code)):
            return False
        self.database.set_credential(user_id, pending.credential, pending.subject, pending.email,
                                     ' '.join(sorted(pending.scopes)))
        self.cancel(user_id)
        self.tokens.pop(user_id, None)
        return True

    def disconnect(self, user_id: int) -> None:
        self.cancel(user_id)
        self.tokens.pop(user_id, None)
        self.database.set_credential(user_id, None)

    async def access_token(self, user_id: int, credential: bytes) -> str:
        current = self.database.user(user_id)
        if current is None or current['credential'] != credential:
            raise SourceError('Подключение Google изменилось')
        saved = self.tokens.get(user_id)
        if saved and saved[0] == credential and saved[2] > time.monotonic():
            return saved[1]
        try:
            refresh = self.encryptor.decrypt(credential).decode()
        except InvalidToken as exc:
            raise SourceError('Подключи Google заново через /google') from exc
        try:
            data = await self._exchange({'grant_type': 'refresh_token', 'refresh_token': refresh}, granted_scopes(current))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (400, 401):
                raise GoogleReconnect('Войди в Google заново через /google') from exc
            raise
        token = data.get('access_token')
        if not isinstance(token, str) or not token:
            raise SourceError('Google не выдал токен чтения')
        current = self.database.user(user_id)
        if current is None or current['credential'] != credential:
            raise SourceError('Подключение Google изменилось')
        self.tokens[user_id] = (credential, token, time.monotonic() + max(0, int(data.get('expires_in', 0)) - 60))
        return token

    def web_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get(self.settings.callback_path, self.callback, allow_head=False)
        return app


class GoogleReconnect(SourceError):
    pass
