"""Download only recognized share links. A redirect never widens the trust boundary."""
import asyncio
import json
import os
import re
import sys
from email.message import Message
from pathlib import PurePosixPath
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from .documents import MAX_BYTES
from .model import SourceError, normalize
from .study_data import recent
from .wiki import groups_header, rows_for

YANDEX = ('disk.yandex.ru', 'disk.yandex.com', 'yadi.sk')
DROPBOX = ('www.dropbox.com', 'dropbox.com', 'dl.dropboxusercontent.com')
GOOGLE = ('docs.google.com', 'drive.google.com', 'drive.usercontent.google.com')
PUBLIC = ('www.hse.ru', 'cs.hse.ru', 'wiki.cs.hse.ru', 'wikics.site')
FILE_ID = r'[\w-]{6,200}'


def _validated(value):
    if (not isinstance(value, str) or len(value) > 4096 or re.search(r'[\x00-\x20\\\x7f]', value)):
        raise SourceError('Проверь ссылку на файл')
    try:
        url = httpx.URL(value)
        if (url.scheme == 'https' and url.host and url.port in (None, 443)
                and not url.userinfo and '@' not in urlsplit(value).netloc):
            return url
    except (ValueError, httpx.InvalidURL):
        pass
    raise SourceError('Нужна HTTPS-ссылка на файл без логина и пароля')


def download_target(value):
    url = _validated(value)
    host, path = url.host, url.path
    if host in DROPBOX and re.fullmatch(r'/(?:s|sh|scl/fi|scl/fo)/[^/]+(?:/.*)?', path):
        parts = urlsplit(value)
        params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ('dl', 'raw')]
        return 'dropbox', urlunsplit(parts._replace(query=urlencode([*params, ('dl', '1')]), fragment=''))
    if host in YANDEX and re.fullmatch(r'/(?:i/|d/)?[\w-]+/?', path):
        return 'yandex', 'https://cloud-api.yandex.net/v1/disk/public/resources/download?' + urlencode(
            {'public_key': str(url.copy_with(fragment=None))})
    if host in ('drive.google.com', 'drive.usercontent.google.com'):
        match = re.match(fr'^/file/d/({FILE_ID})(?:/|$)', path, re.ASCII)
        key = match[1] if match else url.params.get('id') if path in ('/uc', '/open', '/download') else None
        if key and re.fullmatch(FILE_ID, key, re.ASCII):
            params = {'id': key, 'export': 'download'}
            if resource := url.params.get('resourcekey'):
                params['resourcekey'] = resource
            return 'google', 'https://drive.usercontent.google.com/download?' + urlencode(params)
    if host == 'docs.google.com':
        match = re.match(fr'^/(document|presentation|spreadsheets)/d/({FILE_ID})(?:/|$)', path, re.ASCII)
        if match:
            kind, key = match.groups()
            fmt = 'xlsx' if kind == 'spreadsheets' else 'pdf'
            return 'google', f'https://docs.google.com/{kind}/d/{key}/export' + (
                '/pdf' if kind == 'presentation' else f'?format={fmt}')
    if host in PUBLIC and re.search(r'\.(?:pdf|docx|pptx|xlsx|txt|md|csv|zip)$', path, re.I):
        return 'hse', value
    raise SourceError('Укажи ссылку на файл Dropbox, Google Drive, Яндекс Диска, ВШЭ или папку Dropbox')


def _allowed(provider, host):
    if provider == 'dropbox':
        return host in DROPBOX or host.endswith(('.dropbox.com', '.dropboxusercontent.com'))
    if provider == 'google':
        return host in GOOGLE or host.endswith('.googleusercontent.com')
    if provider == 'yandex':
        return host in ('cloud-api.yandex.net', 'downloader.disk.yandex.ru', 'downloader.disk.yandex.com',
                        'downloader.disk.yandex.net') or host.endswith(('.storage.yandex.net', '.disk.yandex.net'))
    return provider == 'hse' and host in PUBLIC


def file_name(url, headers):
    msg = Message()
    msg['Content-Disposition'] = headers.get('content-disposition', '')
    raw = msg.get_filename() or unquote(urlsplit(url).path)
    name = PurePosixPath(str(raw).replace('\\', '/')).name or 'document'
    if name == 'export' and 'format=xlsx' in url:
        name = 'export.xlsx'
    return normalize(name)[-220:]


async def fetch_file(client, link):
    provider, url = download_target(link)
    pending_yandex = provider == 'yandex'
    for _ in range(7):
        target = _validated(url)
        if not _allowed(provider, target.host):
            raise SourceError('Файловый сервис перенаправил на неподдерживаемый адрес')
        async with client.stream('GET', target, follow_redirects=False, headers={'Accept-Encoding': 'identity'},
                                 timeout=30) as response:
            if response.is_redirect and 'location' in response.headers:
                url = urljoin(str(target), response.headers['location'])
                continue
            response.raise_for_status()
            limit = 65536 if pending_yandex else MAX_BYTES
            length = response.headers.get('content-length', '')
            if length.isdecimal() and int(length) > limit:
                raise SourceError('Файл больше 16 МБ')
            data = bytearray()
            async for block in response.aiter_bytes(65536):
                if len(data) + len(block) > limit:
                    raise SourceError('Файл больше 16 МБ')
                data.extend(block)
            if pending_yandex:
                pending_yandex = False
                result = json.loads(data)
                if not isinstance(result, dict) or not result.get('href'):
                    raise SourceError('Яндекс Диск не вернул файл')
                url = result['href']
                continue
            if 'text/html' in response.headers.get('content-type', '').lower():
                raise SourceError('Сервис вернул страницу вместо файла. Проверь доступ по ссылке.')
            return bytes(data), file_name(link, response.headers)
    raise SourceError('Слишком много переходов к файлу')


async def extract_isolated(data, filename, *, chat=False):
    """A corrupt PDF must not block Telegram or inherit API credentials."""
    if len(data) > MAX_BYTES:
        raise SourceError('Файл больше 16 МБ')
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        'PATH', 'PYTHONPATH', 'PYTHONHOME', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'LANG', 'VIRTUAL_ENV'}}
    args = [sys.executable, '-B', '-m', 'autoparser.documents']
    if chat:
        args.append('--chat')
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env)
    try:
        name = json.dumps(filename[:240], ensure_ascii=False).encode()
        raw, _ = await asyncio.wait_for(proc.communicate(name + b'\n' + data), 50)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode or not raw:
        raise SourceError('Не удалось обработать файл')
    result = json.loads(raw)
    if 'error' in result:
        raise SourceError(result['error'])
    return result['passages']


async def index_link(library, doc, client):
    try:
        async with asyncio.timeout(105):
            data, name = await fetch_file(client, doc['url'])
            passages = await extract_isolated(data, name)
            library.index(doc['id'], passages)
            return True
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        library.file_error(doc['id'], f'Файл недоступен (HTTP {status})', revoked=status in (401, 403, 404, 410))
    except SourceError as exc:
        library.file_error(doc['id'], str(exc))
    except (ValueError, httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError):
        library.file_error(doc['id'], 'Не удалось скачать или разобрать файл')
    return False


def wiki_files(course, html, page_url):
    soup = BeautifulSoup(html, 'html.parser')
    content = soup.select_one('#mw-content-text .mw-parser-output, #mw-content-text')
    if not content:
        raise SourceError('Статья Wiki недоступна')
    audience = {}
    if course == 'linear' and content.select_one('table'):
        rows = rows_for(content, 'Homework')
        header, columns = groups_header(rows)
        for row in rows[header + 1:]:
            for group, column in columns.items():
                if cell := row.get(column):
                    for a in cell.select('a[href]'):
                        audience.setdefault(id(a), set()).add(group)
    links = {}
    for anchor in content.select('a[href]'):
        try:
            link = urljoin(page_url, anchor['href'])
            provider, _ = download_target(link)
            if provider == 'google' and urlsplit(link).path.startswith('/spreadsheets/'):
                continue  # Grade sheets belong to the separate identity-checked import.
        except (ValueError, httpx.InvalidURL):
            continue
        heading = anchor.find_previous(['h2', 'h3', 'h4', 'h5'])
        section = normalize(heading.get_text(' ', strip=True)) if heading else ''
        label = normalize(anchor.get_text(' ', strip=True))
        if not label or label.casefold().strip('!.') in ('link', 'here', 'this', 'ссылка'):
            label = section or file_name(link, {})
        if link not in links:
            links[link] = dict(url=link, title=label[:200], groups=set())
        links[link]['groups'].update(audience.get(id(anchor), {'*'}))
    return [dict(url=link, title=entry['title'], audiences='*' if '*' in entry['groups']
                 else ','.join(sorted(entry['groups']))) for link, entry in links.items()]


def register_wiki_files(library, course, page_url, files):
    keep = [library.register(0, 'wiki', course, f['title'], f['url'], page_url, f['audiences']) for f in files]
    library.reconcile(0, 'wiki', course, keep)


async def refresh_files(library, client, *, group=None, count=200, force=False):
    docs = [d for d in library.documents(0) if d['origin'] in ('wiki', 'wiki-drive')]
    base = (group or '').split('-')[0]
    jobs = [d for d in docs if (force or not recent(d['checked'], 7 * 24))
            and (not base or d['audiences'] == '*' or base in d['audiences'].split(','))]
    jobs.sort(key=lambda d: (bool(d['error']), bool(d['checked']), d['audiences'] == '*'))
    semaphore = asyncio.Semaphore(2)

    async def run(doc):
        async with semaphore:
            success = await index_link(library, doc, client)
            await asyncio.sleep(.45)
            return success

    results = await asyncio.gather(*(run(doc) for doc in jobs[:count]))
    return {'indexed': sum(results), 'failed': len(results) - sum(results), 'pending': max(0, len(jobs) - count)}
