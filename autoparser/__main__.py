import argparse
import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from aiohttp import web
from cryptography.fernet import Fernet
from dotenv import load_dotenv

from .catalog import AUDIENCES, GROUPS, applies
from .assistant_chat import Conversations, StudyAssistant
from .config import GradeSheet, Sources, configured_path, database_path, load_sources
from .google import Google, GoogleSettings, oauth_http_port
from .hse_api import make_study_api
from .model import SourceError
from .profiles import grade_profiles, grade_signature, manual_profiles
from .sheets import identity_key, normalize_key
from .store import Database
from .student_ai import StudentAI
from .student_notices import enqueue
from .study_sync import StudySync, enabled
from .sync import WIKI_COURSES, Sync, deliver
from .views import grade_section_hint, grade_setup_hint

if TYPE_CHECKING:
    from aiogram import Bot

LOG = logging.getLogger(__name__)


def read_positive(name: str, default: int | None = None) -> int | None:
    value = os.getenv(name, '').strip()
    if not value:
        return default
    if not value.isascii() or not value.isdecimal() or int(value) <= 0:
        raise SourceError(f'{name} должен быть положительным целым числом')
    return int(value)


def assignment_ids(sources: Sources) -> set[str]:
    return {*(f'wiki:{course}' for course in WIKI_COURSES), *(sheet.id for sheet in sources.assignment_sheets)}


async def refresh_loop(sync: Sync, wake: asyncio.Event, interval: int) -> None:
    while True:
        wake.clear()
        await sync.run()
        try:
            await asyncio.wait_for(wake.wait(), interval)
        except TimeoutError:
            pass
        else:
            await asyncio.sleep(min(10, interval))


async def notification_loop(database: Database, bot: 'Bot', owner_id: int | None, open_cohort: bool) -> None:
    while True:
        if owner_id:
            enqueue(database, owner_id)
        await deliver(database, bot, owner_id, open_cohort)
        await asyncio.sleep(5)


async def study_command(args, database, sources, owner_id, client=None):
    if not owner_id:
        raise SourceError('Укажи TELEGRAM_OWNER_ID для личной базы')
    if args.action == 'study-sync':
        sync = Sync(database, sources, client, None, owner_id)
        study = StudySync.configured(sync)
        if args.my_group:
            database.set_group(owner_id, args.my_group)
        await asyncio.gather(*(sync.sync_wiki(k) for k in WIKI_COURSES))
        await study.once(args.groups or GROUPS, files=not args.no_files and enabled('HSE_INDEX_FILES'))
        status = database.study.status(owner_id)
        status['assignments'] = {course: (database.source_status('wiki:' + course)['error'] or 'ok')
                                 for course in WIKI_COURSES}
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return int(any(row['error'] for row in status['sources']) or
                   any(error != 'ok' for error in status['assignments'].values()))
    ai = None if args.local else StudentAI.configured(client, database.connection)
    try:
        return await answer_or_serve(args, database, sources, owner_id, ai)
    finally:
        if ai:
            await ai.aclose()


async def answer_or_serve(args, database, sources, owner_id, ai):
    if args.action == 'ask':
        reader = StudyAssistant(database, sources, owner_id, owner_id, ai, asyncio.Lock())
        result = await Conversations(database.connection).turn(owner_id, {'question': args.question}, reader.answer)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result['answer'])
            for entry in result['sources']:
                print('·', entry['title'], entry.get('url') or '')
            print('Модель:', result.get('model') or 'локальные данные')
        return 0
    api = make_study_api(database, sources, owner_id, os.getenv('STUDY_API_TOKEN', ''), ai)
    port = read_positive('STUDY_API_PORT', 8082)
    runner = web.AppRunner(api, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', port).start()
        LOG.info('Локальный API доступен на http://127.0.0.1:%d', port)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
    return 0


async def serve(database: Database, sync: Sync, sources: Sources, google: Google | None, owner_id: int | None) -> int:
    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
    from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats
    from .bot import COMMANDS, make_router
    from .miniapp import MENU_LABEL, make_miniapp, menu_button

    token = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
    if not token:
        raise SourceError('Укажи TELEGRAM_BOT_TOKEN в .env')
    open_cohort = sync.open_cohort
    study = StudySync.configured(sync)
    interval = read_positive('SYNC_INTERVAL_SECONDS', 900)
    miniapp_url = os.getenv('MINIAPP_URL', '').strip()
    sites = []
    ai = StudentAI.configured() if owner_id else None
    if google is not None:
        sites.append((google.web_app(), os.getenv('OAUTH_HTTP_HOST', '127.0.0.1'), oauth_http_port()))
    if miniapp_url:
        if not owner_id:
            raise SourceError('Для MINIAPP_URL укажи TELEGRAM_OWNER_ID')
        api_port = read_positive('MINIAPP_API_PORT', 8081)
        static = Path(__file__).resolve().parent.parent / 'miniapp' / 'public' if os.getenv('MINIAPP_SERVE_STATIC') == '1' else None
        api = make_miniapp(database, sources, token, owner_id, miniapp_url, None if open_cohort else owner_id, ai, static=static)
        sites.append((api, os.getenv('MINIAPP_API_HOST', '127.0.0.1'), api_port))
    dispatcher = Dispatcher()
    wake = asyncio.Event()
    dispatcher.include_router(make_router(database, sources, google, owner_id, open_cohort, wake.set, sync, miniapp_url, ai=ai))
    commands = dict(COMMANDS, app=MENU_LABEL) if miniapp_url else COMMANDS
    runners = []
    async with Bot(token, default=DefaultBotProperties(link_preview_is_disabled=True)) as bot:
        await bot.set_my_commands([BotCommand(command=command, description=description)
                                   for command, description in commands.items()],
                                  scope=BotCommandScopeAllPrivateChats())
        if miniapp_url:
            try:
                await bot.set_chat_menu_button(chat_id=owner_id, menu_button=menu_button(miniapp_url))
            except (TelegramBadRequest, TelegramForbiddenError):
                LOG.warning('Не удалось добавить кнопку Mini App в меню владельца. Доступна команда /app.')
        try:
            for app, host, port in sites:
                runner = web.AppRunner(app, access_log=None)
                runners.append(runner)
                await runner.setup()
                await web.TCPSite(runner, host, port).start()
            tasks = [
                asyncio.create_task(dispatcher.start_polling(bot, close_bot_session=False)),
                asyncio.create_task(refresh_loop(sync, wake, interval)),
                asyncio.create_task(notification_loop(database, bot, owner_id, open_cohort)),
            ]
            if owner_id:
                tasks.append(asyncio.create_task(study.run()))
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            try:
                for runner in reversed(runners):
                    await runner.cleanup()
            finally:
                if ai:
                    await ai.aclose()
    return 0


async def run_service(args, database: Database, sources: Sources, owner_id: int | None) -> int:
    if args.action in ('ask', 'study-api'):
        return await study_command(args, database, sources, owner_id)
    async with httpx.AsyncClient(timeout=15, headers={'User-Agent': 'AutoParser-DSBA/1.0'}) as client:
        if args.action == 'study-sync':
            return await study_command(args, database, sources, owner_id, client)
        settings = GoogleSettings.from_env()
        google = Google(settings, client, database) if settings else None
        sync = Sync(database, sources, client, google, owner_id, os.getenv('GOOGLE_SHEETS_API_KEY') or None,
                    open_cohort=os.getenv('TELEGRAM_OPEN_COHORT', '0') == '1')
        if args.action == 'serve':
            database.reconcile_sources(assignment_ids(sources), {sheet.id: grade_signature(sheet) for sheet in sources.grade_sheets})
            return await serve(database, sync, sources, google, owner_id)

        from .bot import freshness

        await sync.run()
        ok = True
        for source in sorted(assignment_ids(sources)):
            status = database.source_status(source)
            ok &= bool(status and status['last_success'] and not status['error'])
            print(f'{source} · {freshness(status)}')
        for user in sync.students():
            profiles = (manual_profiles(database, user['id']) if user['sheet_mode'] == 'manual'
                        else grade_profiles(database, sources, user))
            for sheet in profiles:
                status = database.source_status(sheet.id, user['id'])
                ok &= bool(status and status['last_success'] and not status['error'])
                message = freshness(status)
                if status is None and isinstance(sheet, GradeSheet):
                    personal_owner = None if sync.open_cohort else owner_id
                    message = (grade_setup_hint(user, personal_owner)
                               or grade_section_hint(database, sources, sheet, user, personal_owner) or message)
                print(f'{sheet.id} · {message}')
        for group in args.groups:
            print(f'{group} · ближайших заданий: {len(database.homework(group))}')
        return 0 if ok else 1


def issue_invite(args, database: Database, sources: Sources) -> int:
    if args.telegram_id <= 0 or not re.fullmatch(r'[a-zA-Z0-9_]{5,32}', args.bot_username):
        raise SourceError('Укажи Telegram ID и имя бота без @')
    records = json.loads(args.matches.read_text(encoding='utf-8-sig'))
    if not isinstance(records, dict) or not records:
        raise SourceError('Файл привязки должен содержать пары ID источника и идентификатора строки')
    sheets = [sheet for sheet in sources.grade_sheets if applies(sheet.audience, args.group)]
    sheets += [sheet for sheet in manual_profiles(database, args.telegram_id) if isinstance(sheet, GradeSheet)]
    valid = {name for sheet in sheets for name in (sheet.id, sheet.profile) if name}
    for source_id, key in records.items():
        if source_id not in valid or not isinstance(key, str) or not normalize_key(key):
            raise SourceError(f'Проверь группу, источник и ключ строки для {source_id}')
    matches = []
    for sheet in sheets:
        if key := records.get(sheet.id, records.get(sheet.profile)):
            matches.append((sheet.id, grade_signature(sheet), identity_key(key)))
    token = database.issue_invite(args.telegram_id, args.group, matches)
    print(f'https://t.me/{args.bot_username}?start=link_{token}')
    return 0


def main() -> int:
    load_dotenv(os.getenv('AUTOPARSER_ENV_FILE') or Path('.env'), interpolate=False)
    cli = argparse.ArgumentParser(description='Telegram-бот ПАД 2026/27')
    commands = cli.add_subparsers(dest='action', required=True)
    commands.add_parser('serve', help='запустить бота и синхронизацию')
    study = commands.add_parser('study-sync', help='обновить SmartLMS, Wiki, файлы и сайт ПАД без Telegram')
    study.add_argument('groups', nargs='*', metavar='GROUP')
    study.add_argument('--my-group', choices=AUDIENCES[1:], help='сохранить личную группу для вопросов без Telegram')
    study.add_argument('--no-files', action='store_true', help='обновить каталог без загрузки файлов')
    ask = commands.add_parser('ask', help='спросить по локальной базе')
    ask.add_argument('question')
    ask.add_argument('--json', action='store_true')
    ask.add_argument('--local', '--no-llm', action='store_true', help='только данные и локальный поиск, без генерации Qwen')
    commands.add_parser('study-model', help='установить локальную модель E5 и проиндексировать файлы')
    api = commands.add_parser('study-api', help='локальный HTTP API по последним снимкам')
    api.add_argument('--local', '--no-llm', action='store_true', help='только данные и локальный поиск, без генерации Qwen')
    check = commands.add_parser('check', help='синхронизировать источники и вывести статус')
    check.add_argument('groups', nargs='*', metavar='GROUP')
    commands.add_parser('key', help='сгенерировать ключ шифрования токенов Google')
    invite = commands.add_parser('invite', help='выдать одноразовую привязку для ведомостей')
    invite.add_argument('telegram_id', type=int)
    invite.add_argument('group', choices=AUDIENCES[1:])
    invite.add_argument('bot_username')
    invite.add_argument('--matches', type=Path, required=True)
    args = cli.parse_args()
    if args.action == 'key':
        print(Fernet.generate_key().decode())
        return 0
    if args.action in ('check', 'study-sync') and any(group not in AUDIENCES[1:] for group in args.groups):
        cli.error('доступны группы 261–267 и подгруппы 1, 2')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    try:
        owner_id = read_positive('TELEGRAM_OWNER_ID')
        sources = load_sources(configured_path(), include_pad=True)
        db = Database(database_path())
        try:
            if args.action == 'study-model':
                from .semantic import install, index_missing
                install()
                added = asyncio.run(index_missing(db.study, owner_id, required=True))
                print(f'Модель проверена. Добавлено фрагментов в индекс: {added}')
                return 0
            if args.action == 'invite':
                return issue_invite(args, db, sources)
            return asyncio.run(run_service(args, db, sources, owner_id))
        finally:
            db.close()
    except (SourceError, OSError, KeyError, TypeError, ValueError, re.error) as exc:
        LOG.error('%s', exc)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
