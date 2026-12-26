"""Owner-authenticated Mini App chats, separate from the academic reader."""
import asyncio
import os
import re
from uuid import uuid4

from aiohttp import web

from .assistant_chat import identifier
from .chat_context import chat_answer
from .chat_store import ChatStore
from .file_upload import read_upload
from .local_qwen import MAX_PENDING, MODEL
from .model import SourceError
from .openai_chat import HOST, MODELS, OpenAIChat, estimate_usd

POLL_SECONDS = 20


def _message(data):
    question = data.get('question')
    if (not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000
            or re.search(r'[\x00\ud800-\udfff]', question)):
        raise web.HTTPBadRequest(reason='Напиши вопрос до 2000 символов.')
    if type(data.get('reasoning', False)) is not bool:
        raise web.HTTPBadRequest(reason='Проверь режим ответа.')
    if data.keys() - {'mode', 'conversation_id', 'request_id', 'question', 'reasoning', 'provider', 'api_model'}:
        raise web.HTTPBadRequest(reason='Для работы с учебными данными выбери «По учёбе».')
    body = dict(question=question.strip(), reasoning=data.get('reasoning', False),
                request_id=identifier(data['request_id']) if 'request_id' in data else str(uuid4()))
    if data.get('conversation_id') is not None:
        body['conversation_id'] = identifier(data['conversation_id'])
    # Keep local bodies identical to existing SQLite receipts for replay.
    if data.get('provider', 'local') == 'api':
        model = data.get('api_model', MODELS[0])
        if model not in MODELS:
            raise web.HTTPBadRequest(reason='Выбери доступную модель OpenAI.')
        body.update(provider='api', api_model=model)
    elif data.get('provider', 'local') != 'local' or 'api_model' in data:
        raise web.HTTPBadRequest(reason='Проверь выбор модели.')
    return body


def add_chat_routes(app, database, owner_id, ai, provider_access, json_object):
    store = ChatStore(database.connection, owner_id)
    api_key = os.getenv('OPENAI_API_KEY', '').strip()
    if not api_key.isascii() or not api_key.isprintable() or ' ' in api_key:
        api_key = ''
    api_access = asyncio.Lock()
    uploads = asyncio.Lock()
    running = {}
    failures = {}

    async def close(_):
        tasks = [task for _, task in running.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app.on_cleanup.append(close)

    def key(request):
        return identifier(request.match_info['id'])

    async def generate(body):
        provider = body.get('provider', 'local')
        access = api_access if provider == 'api' else provider_access
        async with access:
            if result := store.replay(body['request_id'], body):
                return result
            backend = ai
            if provider == 'api':
                if not api_key:
                    raise web.HTTPServiceUnavailable(reason='Укажи OPENAI_API_KEY в .env на сервере и перезапусти бота.')
                backend = OpenAIChat(api_key, body['api_model'], body['reasoning'])
            revision, history, files = store.context(body.get('conversation_id'))
            answer = await chat_answer(backend, body['question'], history, files, body['reasoning'], provider=provider)
            answer['provider'] = provider
            if provider == 'api' and backend.usage:
                answer['usage'] = backend.usage
                answer['estimated_cost_usd'] = estimate_usd(backend.model, backend.usage)
            return store.append(body, revision, files, answer)

    def finished(rid, task):
        running.pop(rid, None)
        if task.cancelled():
            return
        # A long poll may end just before inference fails. Keep only the public
        # error for the next poll, never a traceback with the chat's documents.
        if error := task.exception():
            if isinstance(error, web.HTTPException):
                failures[rid] = error.status, error.reason
            elif isinstance(error, SourceError):
                failures[rid] = 422, str(error)
            if len(failures) > 16:
                del failures[next(iter(failures))]

    async def poll(rid, task):
        done, _ = await asyncio.wait([task], timeout=POLL_SECONDS)
        if not done:
            return web.json_response(dict(status='pending', request_id=rid), status=202)
        return web.json_response(task.result())

    async def turn(data):
        allow_poll = data.pop('poll', False) is True
        body = _message(data)
        rid = body['request_id']
        if result := store.replay(rid, body):
            return web.json_response(result)
        if rid in running:
            previous, task = running[rid]
            if previous != body:
                raise web.HTTPConflict(reason='Этот запрос уже использован для другого сообщения.')
        else:
            if body.get('conversation_id') and any(
                    active.get('conversation_id') == body['conversation_id'] for active, _ in running.values()):
                raise web.HTTPConflict(reason='В этом чате уже готовится ответ. Дождись его перед отправкой.')
            if len(running) >= MAX_PENDING:
                raise web.HTTPTooManyRequests(reason='Модель занята. Повтори запрос позже.')
            failures.pop(rid, None)
            task = asyncio.create_task(generate(body))
            running[rid] = body, task
            task.add_done_callback(lambda completed: finished(rid, completed))
        if allow_poll:
            return await poll(rid, task)
        return web.json_response(await asyncio.shield(task))

    async def progress(request):
        rid = identifier(request.match_info['request_id'])
        if rid in running:
            return await poll(rid, running[rid][1])
        if result := store.replay(rid):
            return web.json_response(result)
        status, message = failures.get(rid, (409, 'Ответ не сохранился. Открой чат и повтори запрос.'))
        return web.json_response({'error': message}, status=status)

    async def chats(request):
        if request.method == 'POST':
            await json_object(request)
            return web.json_response(store.create())
        return web.json_response(dict(chats=store.summaries(), ai_enabled=ai is not None))

    async def providers(request):
        return web.json_response({
            'local': dict(enabled=ai is not None, model=MODEL),
            'api': dict(enabled=bool(api_key), host=HOST, model=MODELS[0], models=MODELS),
        })

    async def detail(request):
        return web.json_response(store.detail(key(request)))

    async def rename(request):
        title = (await json_object(request)).get('title')
        if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 80
                or re.search(r'[\x00-\x1f\ud800-\udfff]', title)):
            raise web.HTTPBadRequest(reason='Введи название чата до 80 символов.')
        store.rename(key(request), title.strip())
        return web.json_response({'title': title.strip()})

    async def delete(request):
        await json_object(request)
        store.delete(key(request))
        return web.json_response({'ok': True})

    async def upload(request):
        chat_id = key(request)
        async with uploads:
            revision = store.upload_revision(chat_id)
            filename, data, passages = await read_upload(request, chat=True)
            return web.json_response(store.attach(chat_id, revision, filename, len(data), passages))

    async def detach(request):
        await json_object(request)
        store.remove_file(key(request), identifier(request.match_info['file_id']))
        return web.json_response({'ok': True})

    app.router.add_get('/api/chats', chats, allow_head=False)
    app.router.add_post('/api/chats', chats)
    app.router.add_get('/api/chats/providers', providers, allow_head=False)
    app.router.add_get('/api/chats/requests/{request_id}', progress, allow_head=False)
    app.router.add_get('/api/chats/{id}', detail, allow_head=False)
    app.router.add_post('/api/chats/{id}/rename', rename)
    app.router.add_post('/api/chats/{id}/delete', delete)
    app.router.add_post('/api/chats/{id}/files', upload)
    app.router.add_post('/api/chats/{id}/files/{file_id}/delete', detach)
    return turn
