"""Run the fictional Mini App with the installed CPU model. No bot, database or credentials."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import secrets
import subprocess
import webbrowser

from aiohttp import web

from autoparser import semantic
from autoparser.graph_ai import Node, Vectors, suggestions

HERE = Path(__file__).resolve().parent
KINDS = {'note', 'topic', 'item', 'material', 'document'}
HEADERS = {
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'Content-Security-Policy': "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                               "connect-src 'self'; font-src data:; img-src data:; frame-ancestors 'none'; "
                               "base-uri 'none'; form-action 'none'",
}


def parse_example(data):
    def field(row, key, limit=180):
        value = row[key]
        if not isinstance(value, str) or len(value) > limit or '\x00' in value:
            raise ValueError
        value.encode('utf-8')
        return value

    raw, links = data['nodes'], data['edges']
    if not isinstance(raw, list) or not isinstance(links, list) or len(raw) > 1000 or len(links) > 8000:
        raise ValueError
    nodes = [Node(field(r, 'kind'), field(r, 'id'), field(r, 'title'), field(r, 'body', 700), field(r, 'course'))
             for r in raw]
    if any(n.kind not in KINDS or not n.id for n in nodes) or len({n.ref for n in nodes}) != len(nodes):
        raise ValueError
    manual = {frozenset(((field(r, 'from_kind'), field(r, 'from_id')), (field(r, 'kind'), field(r, 'target_id'))))
              for r in links}
    return nodes, manual


@asynccontextmanager
async def preview(page):
    """The random URL serves only this page and accepts a same-origin snapshot for E5."""
    path = '/' + secrets.token_urlsafe(24)
    app = web.Application(client_max_size=3 * 1024**2)
    vectors = Vectors()
    guard = asyncio.Lock()

    async def index(request):
        if request.headers.get('Host') != host:
            raise web.HTTPForbidden()
        return web.Response(body=page, content_type='text/html', charset='utf-8', headers=HEADERS)

    async def analyse(request):
        if (request.headers.get('Host') != host or request.headers.get('Origin') != 'http://' + host
                or request.content_type != 'application/json'):
            raise web.HTTPForbidden()
        try:
            nodes, manual = parse_example(json.loads(await request.read()))
        except (ValueError, KeyError, TypeError, RecursionError):
            raise web.HTTPBadRequest() from None
        async with guard:
            try:
                tags, edges = await asyncio.to_thread(suggestions, nodes, manual, vectors)
            except (RuntimeError, ImportError, OSError):
                return web.json_response(dict(available=False, reason='Проверь установку E5 и requirements-neural.txt.'),
                                         headers=HEADERS)
        return web.json_response(dict(available=True, tags=tags, edges=edges), headers=HEADERS)

    app.router.add_get(path, index)
    app.router.add_post(path, analyse)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        host = '127.0.0.1:' + str(runner.addresses[0][1])
        yield 'http://' + host + path
    finally:
        vectors.stop.set()
        await runner.cleanup()


async def main(open_page):
    if not semantic.configured():
        raise SystemExit('Модель E5 не найдена или отключена. Проверь HSE_MODEL_DIR и HSE_SEMANTIC. См. docs/workspace.md.')
    if semantic.local_encoder() is None:
        raise SystemExit('Проверь файлы модели и зависимости из requirements-neural.txt.')
    try:
        page = subprocess.check_output(['node', str(HERE / 'preview.cjs'), '--local-e5'])
    except FileNotFoundError:
        raise SystemExit('Для сборки макета нужен Node.js.') from None
    async with preview(page) as url:
        print(url, flush=True)
        print('AutoParser · локальная E5. Остановить макет можно клавишами Ctrl+C.', flush=True)
        if open_page:
            await asyncio.to_thread(webbrowser.open, url)
        await asyncio.Event().wait()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--open', action='store_true', help='Открыть макет в браузере')
    try:
        asyncio.run(main(parser.parse_args().open))
    except KeyboardInterrupt:
        pass
