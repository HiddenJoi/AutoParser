"""AutoParser adapter for the independently deployable HSE SmartLMS API."""
import json
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from urllib.parse import urlsplit

import httpx

from .model import SourceError
from .study_data import recent

LMS = 'https://edu.hse.ru'


class LoginError(SourceError):
    pass


@dataclass(frozen=True)
class Credentials:
    """Either a local HSE account or the URL and token of a trusted personal instance."""
    login: str = field(repr=False)
    password: str = field(repr=False)
    remote: bool = False

    @classmethod
    def configured(cls):
        base = os.getenv('HSE_API_URL', '').strip().rstrip('/')
        if base:
            token = os.getenv('HSE_API_TOKEN', '').strip()
            url = urlsplit(base)
            if (not url.hostname or url.query or url.fragment or '@' in url.netloc or '\\' in base
                    or re.search(r'[\x00-\x20]', base)
                    or not (url.scheme == 'https' or url.scheme == 'http' and
                            url.hostname in ('127.0.0.1', 'localhost', '::1'))):
                raise SourceError('HSE_API_URL требует HTTPS или локальный адрес')
            if not re.fullmatch(r'[A-Za-z0-9._~+/=-]{32,256}', token):
                raise SourceError('Проверь HSE_API_TOKEN для отдельного сервиса')
            return cls(base, token, True)
        name, secret = os.getenv('HSE_LOGIN', '').strip(), os.getenv('HSE_PASSWORD', '')
        if not name and not secret:
            return None
        if not name or not secret:
            raise SourceError('Для SmartLMS нужны обе переменные HSE_LOGIN и HSE_PASSWORD')
        return cls(name, secret)

    @property
    def account(self):
        key = self.login + '\n' + self.password if self.remote else self.login.casefold()
        return sha256(key.encode()).hexdigest()


def validate_snapshot(data):
    def checked_link(value):
        return isinstance(value, str) and re.fullmatch(
            r'https://edu\.hse\.ru/(?:course/view\.php\?id=\d+|mod/[a-z0-9_]+/view\.php\?id=\d+'
            r'|calendar/view\.php\?view=day&time=\d+)', value)

    def entry(row):
        return (isinstance(row, dict) and isinstance(row.get('title'), str) and bool(row['title'].strip())
                and checked_link(row.get('url')))

    bad = 'Отдельный API вернул неполные или устаревшие данные SmartLMS'
    if (not isinstance(data, dict) or not isinstance(data.get('courses'), list)
            or not isinstance(data.get('events'), list) or not recent(data.get('checked'), 24)
            or not re.fullmatch(r'[0-9a-f]{64}', data.get('account_ref', ''))):
        raise SourceError(bad)
    for course in data['courses']:
        if (not entry(course) or type(course.get('id')) is not int or not isinstance(course.get('activities'), list)
                or any(not entry(a) or not all(isinstance(a.get(k), str) for k in ('kind', 'dates'))
                       for a in course['activities'])):
            raise SourceError(bad)
    for event in data['events']:
        if (not entry(event) or type(event.get('id')) is not int or type(event.get('course_id')) is not int
                or type(event.get('due')) is not bool or not isinstance(event.get('subject'), str)
                or datetime.fromisoformat(event['time']).tzinfo is None):
            raise SourceError(bad)
    return {key: data[key] for key in ('courses', 'events', 'checked', 'account_ref')}


class RemoteReader:
    def __init__(self, credentials, client):
        self.credentials = credentials
        self.client = client

    async def snapshot(self, now, previous=None):
        headers = {'Authorization': 'Bearer ' + self.credentials.password}
        async with self.client.stream('GET', self.credentials.login + '/v1/snapshot', headers=headers,
                                      follow_redirects=False, timeout=130) as response:
            if response.status_code in (401, 403):
                raise LoginError('Сервис SmartLMS отклонил HSE_API_TOKEN')
            data = bytearray()
            async for chunk in response.aiter_bytes(65536):
                data.extend(chunk)
                if len(data) > 8_000_000:
                    raise SourceError('Слишком большой ответ HSE API')
            if response.status_code == 503 and json.loads(data).get('error') == 'sign_in_required':
                raise LoginError('Проверь вход в ВШЭ на стороне HSE API')
            response.raise_for_status()
        return validate_snapshot(json.loads(data))


@asynccontextmanager
async def open_reader(credentials):
    if credentials.remote:
        async with httpx.AsyncClient(trust_env=False) as client:
            yield RemoteReader(credentials, client)
        return
    try:
        from hse_api import Credentials as Account, LoginError as Rejected
        from hse_api.session import Reader
    except ImportError as exc:
        raise SourceError('Установи пакет из hse-api или укажи HSE_API_URL') from exc

    class EmbeddedReader(Reader):
        async def snapshot(self, *args, **kwargs):
            try:
                return await super().snapshot(*args, **kwargs)
            except Rejected as exc:
                raise LoginError(str(exc)) from exc

    async with EmbeddedReader(Account(credentials.login, credentials.password)) as reader:
        yield reader
