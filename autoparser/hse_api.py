"""Authenticated owner API. No endpoint forwards arbitrary requests to Moodle."""
import asyncio
import hmac
import re
from hashlib import sha256

import httpx
from aiohttp import web

from .assistant_chat import Conversations, StudyAssistant
from .catalog import AUDIENCES, CATALOG
from .documents import MAX_BYTES
from .drive_folders import folder_files
from .file_sources import download_target, extract_isolated, file_name, index_link
from .library_answers import file_terms
from .model import SourceError
from . import semantic
from .study_data import SMART, recent
from .wiki_reference import mentioned_courses, search_references, wiki_topics


def _course(value, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or value not in CATALOG:
        raise SourceError('Укажи код предмета ПАД')
    return value


def _group(database, uid, explicit=None):
    user = database.user(uid)
    group = explicit or (user['audience'] if user else None)
    if group and group not in AUDIENCES[1:]:
        raise SourceError('Неизвестная группа')
    return group


def _doc(row):
    return {k: row[k] for k in ('id', 'origin', 'title', 'course', 'url', 'parent',
                                'audiences', 'checked', 'error', 'pages')}


def _snapshot(library, source, uid=0):
    snapshot = library.snapshot(source, uid)
    if not snapshot or not snapshot['checked']:
        raise web.HTTPServiceUnavailable(reason='Источник ещё не синхронизирован')
    stale = bool(snapshot['error'] or not recent(snapshot['checked'], 24))
    return snapshot['body'], {'checked': snapshot['checked'], 'stale': stale, 'error': snapshot['error']}


def add_hse_routes(app, database, owner_id, json_object, *, ai=None):
    library = database.study
    file_lock = asyncio.Lock()
    waiting = asyncio.Queue()

    async def index_files():
        while True:
            identity = await waiting.get()
            try:
                await semantic.index_missing(library, owner_id, document=identity)
            finally:
                waiting.task_done()

    async def worker(_):
        task = asyncio.create_task(index_files())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    app.cleanup_ctx.append(worker)

    async def status(request):
        return web.json_response({**library.status(owner_id), 'group': _group(database, owner_id),
                                  'ai_enabled': ai is not None, 'ai_model': getattr(ai, 'extraction_model', None),
                                  'local_model': semantic.MODEL if semantic.configured() else None,
                                  'catalog': {k: v[0] for k, v in CATALOG.items()}})

    async def lms(request):
        body, meta = _snapshot(library, SMART, owner_id)
        if request.path.endswith('/events'):
            return web.json_response({**meta, 'events': body['events']})
        if key := request.match_info.get('course_id'):
            course = next((c for c in body['courses'] if str(c['id']) == key), None)
            if not course:
                raise web.HTTPNotFound()
            return web.json_response({**meta, 'course': course})
        courses = [{k: v for k, v in c.items() if k != 'activities'} | {'activity_count': len(c['activities'])}
                   for c in body['courses']]
        return web.json_response({**meta, 'courses': courses})

    async def schedule(request):
        group = _group(database, owner_id, request.query.get('group'))
        if not group:
            raise SourceError('Укажи группу через /group или параметр group')
        data, meta = _snapshot(library, 'schedule:' + group.split('-')[0])
        return web.json_response({**meta, **data, 'requested_group': group})

    async def documents(request):
        if request.method == 'GET':
            group = (_group(database, owner_id, request.query.get('group')) or '').split('-')[0]
            docs = library.documents(owner_id, course=_course(request.query.get('course')))
            return web.json_response({'documents': [_doc(d) for d in docs if d['audiences'] == '*'
                                                    or group in d['audiences'].split(',')]})
        body = await json_object(request)
        course, url = _course(body.get('course'), required=True), body.get('url')
        download_target(url)
        title = body.get('title') or file_name(url, {})
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 200:
            raise SourceError('Укажи название до 200 символов')
        async with file_lock:
            identity = library.register(owner_id, 'user', course, title.strip(), url)
            async with httpx.AsyncClient() as client:
                ok = await index_link(library, library.document(owner_id, identity), client)
            doc = _doc(library.document(owner_id, identity))
            if ok and semantic.configured():
                waiting.put_nowait(identity)
        return web.json_response(doc, status=200 if ok else 422)

    async def preview(request):
        body = await json_object(request)
        try:
            async with file_lock, asyncio.timeout(90), httpx.AsyncClient(timeout=15) as client:
                entries, skipped = await folder_files(client, [body.get('url')])
        except TimeoutError:
            raise SourceError('Папка не ответила вовремя. Укажи ссылку на вложенную папку или файл.') from None
        if not entries:
            raise SourceError('В папке нет открытых учебных файлов поддерживаемого формата.')
        return web.json_response({'files': entries, 'partial': bool(skipped)})

    async def upload(request):
        if request.content_type != 'application/octet-stream':
            raise web.HTTPUnsupportedMediaType()
        if request.content_length is not None and request.content_length > MAX_BYTES:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=request.content_length)
        title = request.query.get('filename', '').strip()
        course = _course(request.query.get('course'), required=True)
        if not 1 <= len(title) <= 200 or re.search(r'[\x00-\x1f/\\]', title):
            raise SourceError('Укажи имя файла с расширением')
        async with file_lock:
            data = bytearray()
            async for chunk in request.content.iter_chunked(65536):
                if len(data) + len(chunk) > MAX_BYTES:
                    raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=len(data) + len(chunk))
                data.extend(chunk)
            pages = await extract_isolated(data, title)
            identity = library.register(owner_id, 'user', course, title, '', digest=sha256(data).hexdigest())
            library.index(identity, pages)
            if semantic.configured():
                waiting.put_nowait(identity)
        return web.json_response(_doc(library.document(owner_id, identity)))

    async def members(request):
        group = _group(database, owner_id, request.query.get('group'))
        files = library.members(owner_id, request.match_info['id'], group)
        if not files:
            raise web.HTTPNotFound(reason='Файлы недоступны')
        return web.json_response({'files': files})

    async def page(request):
        doc = library.document(owner_id, request.match_info['id'])
        if not doc:
            raise web.HTTPNotFound()
        number = request.query.get('page', '1')
        if not re.fullmatch(r'[1-9][0-9]{0,2}', number):
            raise SourceError('Укажи номер страницы')
        group = _group(database, owner_id, request.query.get('group'))
        filename = request.query.get('filename')
        rows = library.search(owner_id, (), page=int(number), identities=[doc['id']], group=group,
                              filename=filename, limit=101)
        if not rows:
            raise web.HTTPNotFound(reason='Страницы с текстом нет в индексе')
        return web.json_response({'document': _doc(doc), 'page': int(number), 'partial': len(rows) > 100,
                                  'passages': [{'filename': r['filename'], 'text': r['text']} for r in rows[:100]]})

    async def forget(request):
        async with file_lock:
            if not library.forget(owner_id, request.match_info['id']):
                raise web.HTTPNotFound()
        return web.json_response({'deleted': True})

    async def search(request):
        q = request.query.get('q', '').strip()
        if not 1 <= len(q) <= 300:
            raise SourceError('Напиши поисковый запрос до 300 символов')
        course = _course(request.query.get('course'))
        courses = [course] if course else mentioned_courses(q)
        group = _group(database, owner_id, request.query.get('group'))
        docs = library.search(owner_id, file_terms(q, courses), courses=courses, group=group)
        results = [{k: r[k] for k in ('id', 'title', 'course', 'page', 'filename', 'text', 'url', 'checked', 'error')}
                   for r in docs]
        nearest = await semantic.search(library, owner_id, q, group=group, courses=courses, limit=5)
        semantic_hits = [{k: r[k] for k in ('id', 'title', 'course', 'page', 'filename', 'text', 'url',
                                             'checked', 'similarity')} for r in nearest]
        wiki = search_references(database, q, courses, wiki_topics(q))
        return web.json_response({'documents': results, 'semantic': semantic_hits, 'wiki': wiki})

    for path, view in (('status', status), ('courses', lms), ('courses/{course_id}', lms), ('events', lms),
                       ('timetable', schedule), ('documents', documents), ('documents/{id}', page),
                       ('documents/{id}/files', members), ('search', search)):
        app.router.add_get('/api/hse/' + path, view, allow_head=False)
    app.router.add_post('/api/hse/documents', documents)
    app.router.add_post('/api/hse/drive/preview', preview)
    app.router.add_post('/api/hse/documents/{id}/forget', forget)
    app.router.add_post('/api/hse/upload', upload)


def make_study_api(database, sources, owner_id, key, ai=None):
    """Local API for a separate LLM wrapper. Never accept its key on the Mini App listener."""
    from .miniapp import json_object

    if not owner_id or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9._~+/=-]{32,256}', key):
        raise SourceError('Для локального API задай TELEGRAM_OWNER_ID и отдельный STUDY_API_TOKEN от 32 символов')

    @web.middleware
    async def protect(request, handler):
        auth = request.headers.getall('Authorization', [])
        try:
            if ('Origin' in request.headers or len(auth) != 1
                    or not hmac.compare_digest(auth[0].encode(), ('Bearer ' + key).encode())):
                raise web.HTTPUnauthorized()
            response = await handler(request)
        except web.HTTPException as exc:
            response = web.json_response({'error': exc.reason}, status=exc.status)
            if exc.status == 401:
                response.headers['WWW-Authenticate'] = 'Bearer'
        except SourceError as exc:
            response = web.json_response({'error': str(exc)}, status=422)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    app = web.Application(middlewares=[protect])
    conversations = Conversations(database.connection)
    assistant = StudyAssistant(database, sources, owner_id, owner_id, ai, asyncio.Lock())

    async def ask(request):
        return web.json_response(await conversations.turn(owner_id, await json_object(request), assistant.answer))

    app.router.add_post('/api/assistant', ask)
    add_hse_routes(app, database, owner_id, json_object, ai=ai)
    return app
