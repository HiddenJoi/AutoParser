import hmac
import json
import time
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

from aiohttp import web

from .agenda import add_agenda_routes, dashboard
from .catalog import CATALOG
from .config import Sources
from .focus import Focus
from .flashcards import add_flashcard_routes
from .graph_ai import add_graph_routes
from .hse_api import add_hse_routes
from .learning import add_learning_routes
from .model import SourceError, https_url
from .performance import add_performance_routes
from .schedule_routes import add_schedule_routes
from .store import Database
from .student_routes import add_student_routes
from .workspace import add_workspace_routes
from .views import (
    grade_section_data, grade_section_token, grade_setup_hint, grade_subjects, homework_items, section_labels,
    overall_ranking,
)

MENU_LABEL = 'Открыть Mini App'
if TYPE_CHECKING:
    from aiogram.types import MenuButtonWebApp

STATIC_PATHS = (
    '/', '/index.html', '/app.js', '/style.css', '/config.js', '/SourceSans3.woff2', '/SourceSans3-LICENSE.txt',
    '/studio.js', '/studio.css', '/desk.js', '/desk.css', '/focus.js', '/markup.js',
    '/grades.js', '/week-plan.js', '/chat-history.js', '/learning-mastery.js', '/learning-exams.js', '/agenda.js', '/agenda.css',
    '/route.js', '/obsidian.js', '/flashcards.js', '/layers.js',
    '/schedule.js', '/schedule.css', '/learning.js', '/learning.css', '/graph.js', '/performance.js', '/performance.css',
    '/changes.js', '/changes.css', '/offline', '/offline.html', '/offline.js', '/offline-sw.js', '/offline.css',
    '/marked.min.js', '/marked-LICENSE.txt', '/katex.min.js', '/katex-LICENSE.txt',
)


def miniapp_origin(url: str) -> str:
    if not https_url(url) or any(char.isspace() for char in url):
        raise SourceError('MINIAPP_URL должен быть HTTPS-адресом интерфейса')
    parsed = urlsplit(url)
    if parsed.port in (None, 443):
        return f'https://{parsed.netloc.lower().removesuffix(":443")}'
    return f'https://{parsed.netloc.lower()}'


def menu_button(url: str) -> 'MenuButtonWebApp':
    from aiogram.types import MenuButtonWebApp, WebAppInfo

    return MenuButtonWebApp(text=MENU_LABEL, web_app=WebAppInfo(url=url))


def authenticated_user(raw: str, secret: bytes, now: float) -> int:
    try:
        pairs = parse_qsl(raw, strict_parsing=True, errors='strict', max_num_fields=32)
        fields = dict(pairs)
        if len(fields) != len(pairs) or any('\n' in value or '\r' in value for pair in pairs for value in pair):
            raise ValueError
        signature = bytes.fromhex(fields.pop('hash'))
        check = '\n'.join(f'{key}={value}' for key, value in sorted(fields.items()))
        expected = hmac.digest(secret, check.encode(), 'sha256')
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        age = now - int(fields['auth_date'])
        user = json.loads(fields['user'])
        if not -60 <= age <= 3600 or not isinstance(user, dict) or type(user.get('id')) is not int:
            raise ValueError
        return user['id']
    except (ValueError, KeyError, OverflowError) as exc:
        raise web.HTTPUnauthorized() from exc


def make_miniapp(database: Database, sources: Sources, token: str, owner_id: int, url: str,
                 personal_owner_id: int | None, ai=None, *, static=None) -> web.Application:
    origin = miniapp_origin(url)
    secret = hmac.digest(b'WebAppData', token.encode(), 'sha256')

    @web.middleware
    async def protect(request: web.Request, handler) -> web.StreamResponse:
        if static and request.method == 'GET' and request.path in STATIC_PATHS:
            response = await handler(request)
            response.headers['Content-Security-Policy'] = ("default-src 'none'; script-src 'self' https://telegram.org; "
                                                          "style-src 'self'; font-src 'self'; connect-src 'self'; "
                                                          "worker-src 'self'; base-uri 'none'; form-action 'none'")
            response.headers['X-Content-Type-Options'] = 'nosniff'
            response.headers['Referrer-Policy'] = 'no-referrer'
            response.headers['Cache-Control'] = 'no-store'
            return response
        request_origin = request.headers.get('Origin')
        try:
            if request_origin and request_origin != origin:
                raise web.HTTPForbidden()
            if request.method == 'OPTIONS' and request_origin == origin and request.path.startswith('/api/'):
                response = web.Response(status=204, headers={
                    'Access-Control-Allow-Methods': 'GET, POST',
                    'Access-Control-Allow-Headers': ('Authorization, Content-Type'
                                                     if request.headers.get('Access-Control-Request-Method') == 'POST'
                                                     else 'Authorization'),
                })
            else:
                scheme, _, raw = request.headers.get('Authorization', '').partition(' ')
                if scheme.lower() != 'tma':
                    raise web.HTTPUnauthorized()
                if authenticated_user(raw, secret, time.time()) != owner_id:
                    raise web.HTTPForbidden()
                response = await handler(request)
        except web.HTTPException as exc:
            response = web.json_response({'error': exc.reason}, status=exc.status)
        except SourceError as exc:
            response = web.json_response({'error': str(exc)}, status=422)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Origin'
        if request_origin == origin:
            response.headers['Access-Control-Allow-Origin'] = origin
        return response

    async def homework(request: web.Request) -> web.Response:
        user = database.user(owner_id)
        audience = user['audience'] if user else None
        return web.json_response({'group': audience, 'items': homework_items(database, owner_id, audience)})

    async def agenda(request: web.Request) -> web.Response:
        user = database.user(owner_id)
        items = database.academic.items(owner_id)
        return web.json_response({'group': user['audience'] if user else None,
                                  'items': items,
                                  'dashboard': dashboard(database, sources, owner_id, personal_owner_id, items),
                                  'active': Focus(database, owner_id).visible_session({x['id']: x for x in items}),
                                  'changes': database.academic.changes(owner_id, limit=5)})

    async def changes(request: web.Request) -> web.Response:
        after = request.query.get('after', '0')
        if not after.isascii() or not after.isdecimal() or len(after) > 18:
            raise web.HTTPBadRequest(reason='Некорректный номер изменения')
        return web.json_response({'changes': database.academic.changes(owner_id, after=int(after))})

    async def item_detail(request: web.Request) -> web.Response:
        identity = request.match_info['id']
        item = next((item for item in database.academic.items(owner_id) if item['id'] == identity), None)
        if not item:
            raise web.HTTPNotFound()
        return web.json_response({'item': item, 'changes': database.academic.changes(owner_id, identity=identity)})

    async def item_history(request: web.Request) -> web.Response:
        identity = request.match_info['id']
        if not any(item['id'] == identity for item in database.academic.items(owner_id, separate=True)):
            raise web.HTTPNotFound()
        return web.json_response({'changes': database.academic.changes(owner_id, identity=identity)})

    async def item_status(request: web.Request) -> web.Response:
        body = await json_object(request)
        if type(body.get('done')) is not bool:
            raise web.HTTPBadRequest(reason='Укажи статус задания')
        item = database.academic.set_done(owner_id, request.match_info['id'], body['done'])
        if not item:
            raise web.HTTPNotFound()
        return web.json_response(item)

    async def grades(request: web.Request) -> web.Response:
        user = database.user(owner_id)
        hint = grade_setup_hint(user, personal_owner_id)
        subjects = []
        if not hint:
            for course, sheets in grade_subjects(database, sources, user).items():
                sections = [{'id': grade_section_token(sheet), 'title': title}
                            for sheet, title in zip(sheets, section_labels(sheets))]
                subjects.append({'course': course, 'title': CATALOG[course][0], 'sections': sections})
        return web.json_response({'subjects': subjects, 'hint': hint,
                                  'overall_ranking': overall_ranking(database, sources, user, personal_owner_id)})

    async def grade_section(request: web.Request) -> web.Response:
        user = database.user(owner_id)
        token = request.match_info['section']
        if grade_setup_hint(user, personal_owner_id):
            raise web.HTTPNotFound()
        matches = [sheet for sheets in grade_subjects(database, sources, user).values()
                   for sheet in sheets if grade_section_token(sheet) == token]
        if len(matches) != 1:
            raise web.HTTPNotFound()
        sheet = matches[0]
        hint, status, grades = grade_section_data(database, sources, sheet, user, personal_owner_id)
        final_metrics = {metric.id for metric in sheet.metrics if metric.course_final}
        return web.json_response({
            'hint': hint,
            'last_success': status['last_success'] if status else None,
            'update_failed': bool(status and status['error']),
            'grades': [dict(title=grade.title, value=grade.value, maximum=grade.maximum, status=grade.status,
                            **({'ranking': grade.ranking} if grade.ranking else {}),
                            **({'course_final': True} if grade.key in final_metrics else {}))
                       for grade in grades],
        })

    app = web.Application(middlewares=[protect], client_max_size=1024 * 1024)
    app.router.add_get('/api/homework', homework, allow_head=False)
    app.router.add_get('/api/grades', grades, allow_head=False)
    app.router.add_get('/api/grades/{section}', grade_section, allow_head=False)
    app.router.add_get('/api/agenda', agenda, allow_head=False)
    app.router.add_get('/api/changes', changes, allow_head=False)
    app.router.add_get('/api/items/{id}', item_detail, allow_head=False)
    app.router.add_get('/api/items/{id}/history', item_history, allow_head=False)
    app.router.add_post('/api/items/{id}/status', item_status)
    add_agenda_routes(app, database, sources, owner_id, personal_owner_id, json_object)
    add_student_routes(app, database, sources, owner_id, personal_owner_id, ai, json_object)
    add_hse_routes(app, database, owner_id, json_object, ai=ai)
    add_graph_routes(app, database, owner_id, json_object)
    add_flashcard_routes(app, database, owner_id, json_object, ai=ai)
    add_workspace_routes(app, database, sources, owner_id, personal_owner_id, ai, json_object)
    for add_routes in (add_schedule_routes, add_performance_routes, add_learning_routes):
        add_routes(app, database, sources, owner_id, personal_owner_id, json_object)
    if static:
        async def assets(request):
            if request.path == '/config.js':
                return web.Response(text='export const apiBaseUrl = window.location.origin;\n',
                                    content_type='text/javascript')
            name = 'offline.html' if request.path == '/offline' else request.path.lstrip('/') or 'index.html'
            return web.FileResponse(static / name)

        for path in STATIC_PATHS:
            app.router.add_get(path, assets, allow_head=False)
    return app


async def json_object(request, *, maximum=24 * 1024):
    if request.content_type != 'application/json':
        raise web.HTTPUnsupportedMediaType()
    try:
        raw = await request.read()
        if len(raw) > maximum:
            raise web.HTTPRequestEntityTooLarge(max_size=maximum, actual_size=len(raw))
        body = json.loads(raw)
    except ValueError as exc:
        raise web.HTTPBadRequest(reason='Некорректный JSON') from exc
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(reason='Ожидается JSON-объект')
    return body
