"""Stream Mini App uploads into the isolated, bounded document extractor."""
import re
from pathlib import PurePath

from aiohttp import web

from .documents import FORMATS, MAX_BYTES
from .file_sources import extract_isolated
from .model import SourceError


async def read_upload(request, *, chat=False):
    if request.content_type != 'application/octet-stream':
        raise web.HTTPUnsupportedMediaType()
    if request.content_length is not None and request.content_length > MAX_BYTES:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=request.content_length)
    title = request.query.get('filename', '').strip()
    if not 1 <= len(title) <= 200 or re.search(r'[\x00-\x1f/\\]', title):
        raise SourceError('Укажи имя файла с расширением')
    if chat and PurePath(title).suffix.casefold() not in FORMATS:
        raise SourceError('Неподдерживаемый тип файла. Прикрепи документ или текстовый файл.')
    data = bytearray()
    async for chunk in request.content.iter_chunked(65536):
        if len(data) + len(chunk) > MAX_BYTES:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=len(data) + len(chunk))
        data.extend(chunk)
    try:
        pages = await extract_isolated(data, title, chat=chat)
    except TimeoutError:
        raise SourceError('Не удалось разобрать файл вовремя. Попробуй файл поменьше.') from None
    return title, data, pages
