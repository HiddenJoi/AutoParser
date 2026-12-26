"""Read the visible file listing of a public Google Drive folder. Never use OAuth cookies."""
import asyncio
import re
from collections import deque
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from .documents import FORMATS
from .model import SourceError, normalize

MAX_FOLDERS = 32
MAX_FILES = 80
DRIVE = 'https://drive.google.com'
FOLDER = re.compile(r'/drive/(?:u/\d+/)?folders/([\w-]{6,160})/?', re.ASCII)


def is_folder(url):
    if not isinstance(url, str) or len(url) > 1024 or re.search(r'[\x00-\x20\\]', url):
        return False
    try:
        parts = urlsplit(url)
        return bool(parts.scheme == 'https' and parts.netloc == 'drive.google.com' and FOLDER.fullmatch(parts.path))
    except ValueError:
        return False


def listing(html):
    rows = BeautifulSoup(html, 'html.parser').select('[role=row][data-id]')
    if not rows:
        raise SourceError('Папка пуста или её список недоступен без входа')
    entries = []
    for row in rows:
        key = row['data-id']
        node = row.select_one('[data-id][data-tooltip]')
        if not node or node['data-id'] != key or not re.fullmatch(r'[\w-]{6,160}', key, re.ASCII):
            continue
        name = normalize(node.get_text(' ', strip=True))
        if not name or len(name) > 200 or re.search(r'[/\\\x00-\x1f]', name):
            continue
        hint = node['data-tooltip'].removeprefix(name).casefold()
        if 'folder' in hint or 'папк' in hint:
            entries.append(dict(folder=True, title=name, url=f'{DRIVE}/drive/folders/{key}'))
        elif PurePosixPath(name).suffix.casefold() in FORMATS - {'.xlsx', '.csv', '.tsv'}:
            entries.append(dict(folder=False, title=name, url=f'{DRIVE}/file/d/{key}/view'))
    return entries


def file_audience(title):
    """Only explicit labels can restrict an audience. 'Pilot' by itself does not identify a group."""
    m = re.search(r'\b(?:groups?|групп[аы]?)\s*(26[1-7])(?:\s*[-–]\s*(26[1-7]))?(?![-\d,])', title, re.I)
    if not m:
        return '*'
    first, last = int(m[1]), int(m[2] or m[1])
    return ','.join(str(i) for i in range(first, last + 1)) if first <= last else '*'


async def folder_files(client, roots, *, depth=2, limit=MAX_FILES):
    from .wiki_reference import fetch_reference
    if not roots or any(not is_folder(url) for url in roots):
        raise SourceError('Укажи открытую папку Google Drive')
    queue = deque((url, ()) for url in roots)
    seen, files = set(), {}
    skipped = 0
    while queue and len(seen) < MAX_FOLDERS and len(files) < limit:
        url, path = queue.popleft()
        key = FOLDER.fullmatch(urlsplit(url).path)[1]
        if key in seen:
            continue
        if seen:
            await asyncio.sleep(.40)
        seen.add(key)
        try:
            _, html = await fetch_reference(client, url, {'drive.google.com'})
            entries = await asyncio.to_thread(listing, html)
        except (ValueError, httpx.HTTPError, httpx.InvalidURL, LookupError):
            skipped += 1
            continue
        for item in entries:
            if item['folder']:
                if len(path) < depth:
                    queue.append((item['url'], (*path, item['title'])))
                else:
                    skipped += 1
                continue
            if len(files) >= limit:
                skipped += 1
                break
            # Keep directory names when many seminar files share one filename.
            title = ' / '.join((*path, item['title']))[-200:]
            files[item['url']] = dict(title=title, url=item['url'], parent=url)
    return list(files.values()), skipped + len(queue)


async def refresh_folders(library, client):
    for wiki in library.database.wiki_references():
        course = wiki['course']
        snapshot = library.snapshot('directory:' + course)
        if not snapshot or snapshot['error'] or wiki['stale']:
            continue
        roots = snapshot['body'].get('folders', [])
        old = library.documents(0, origin='wiki-drive', course=course)
        links, skipped = await folder_files(client, roots) if roots else ([], 0)
        keep = [library.register(0, 'wiki-drive', course, entry['title'], entry['url'], entry['parent'],
                                 file_audience(entry['title']))
                for entry in links]
        # Revoked/unlisted public files must not survive the next discovery or enter the downloader queue.
        library.reconcile(0, 'wiki-drive', course, keep)
        if skipped:
            library.fail('drive:' + course, 'Не удалось полностью проверить папки Google Drive')
        elif roots or old or library.snapshot('drive:' + course):
            library.save('drive:' + course, {'files': len(keep)})
