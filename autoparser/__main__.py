import argparse
import asyncio
import json
import logging
import os
import re
from pathlib import Path

import httpx
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats
from cryptography.fernet import Fernet
from dotenv import load_dotenv

from .bot import COMMANDS, freshness, make_router
from .catalog import AUDIENCES, applies
from .config import GradeSheet, Sources, configured_path, database_path, load_sources
from .google import Google, GoogleSettings, oauth_http_port
from .miniapp import MENU_LABEL, make_miniapp, menu_button
from .model import SourceError
from .profiles import grade_profiles, grade_signature, manual_profiles
from .sheets import identity_key, normalize_key
from .store import Database
from .student_ai import StudentAI
from .student_notices import enqueue
from .sync import WIKI_COURSES, Sync, deliver
from .views import grade_section_hint, grade_setup_hint
from .wiki_reference import refresh_references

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


async def notification_loop(database: Database, bot: Bot, owner_id: int | None, open_cohort: bool) -> None:
    while True:
        if owner_id:
            enqueue(database, owner_id)
        await deliver(database, bot, owner_id, open_cohort)
        await asyncio.sleep(5)


async def wiki_reference_loop(sync: Sync) -> None:
    while True:
        await refresh_references(sync.database, sync.sources, sync.client)
        await asyncio.sleep(6 * 60 * 60)


async def serve(database: Database, sync: Sync, sources: Sources, google: Google | None, owner_id: int | None) -> int:
    token = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
    if not token:
        raise SourceError('Укажи TELEGRAM_BOT_TOKEN в .env')
    open_cohort = sync.open_cohort
    interval = read_positive('SYNC_INTERVAL_SECONDS', 900)
    miniapp_url = os.getenv('MINIAPP_URL', '').strip()
    sites = []
    ai = StudentAI.configured(sync.client, database.connection) if miniapp_url else None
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
    dispatcher.include_router(make_router(database, sources, google, owner_id, open_cohort, wake.set, sync, miniapp_url))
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
            if miniapp_url:
                tasks.append(asyncio.create_task(wiki_reference_loop(sync)))
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            for runner in reversed(runners):
                await runner.cleanup()
    return 0


async def run_service(args, database: Database, sources: Sources, owner_id: int | None) -> int:
    async with httpx.AsyncClient(timeout=15, headers={'User-Agent': 'AutoParser-DSBA/1.0'}) as client:
        settings = GoogleSettings.from_env()
        google = Google(settings, client, database) if settings else None
        sync = Sync(database, sources, client, google, owner_id, os.getenv('GOOGLE_SHEETS_API_KEY') or None,
                    open_cohort=os.getenv('TELEGRAM_OPEN_COHORT', '0') == '1')
        if args.action == 'serve':
            database.reconcile_sources(assignment_ids(sources), {sheet.id: grade_signature(sheet) for sheet in sources.grade_sheets})
            return await serve(database, sync, sources, google, owner_id)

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
    load_dotenv()
    cli = argparse.ArgumentParser(description='Telegram-бот ПАД 2026/27')
    commands = cli.add_subparsers(dest='action', required=True)
    commands.add_parser('serve', help='запустить бота и синхронизацию')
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
    if args.action == 'check' and any(group not in AUDIENCES[1:] for group in args.groups):
        cli.error('доступны группы 261–267 и подгруппы 1, 2')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    try:
        owner_id = read_positive('TELEGRAM_OWNER_ID')
        sources = load_sources(configured_path(), include_pad=True)
        db = Database(database_path())
        try:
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
