import asyncio
import logging
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from aiogram import Bot

from .catalog import CATALOG, wiki_url
from .config import AssignmentSheet, Sheet, Sources
from .google import Google, GoogleReconnect, SCOPE, granted_scopes
from .model import PersonalTask, SourceError
from .profiles import grade_identity, grade_profiles, grade_signature, manual_profiles
from .ranking import overall_rank
from .sheets import StudentRowError, parse_assignments, parse_grades, read_sheet
from .store import Database
from .student_notices import delivery
from .wiki import parse_wiki

WIKI_COURSES = ('discrete', 'linear', 'cpp')
LOG = logging.getLogger(__name__)


class SheetsConsent(SourceError):
    pass


def error_label(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f'HTTP {exc.response.status_code}'
    if isinstance(exc, httpx.RequestError):
        return 'Не удалось связаться с источником'
    if isinstance(exc, SourceError):
        return str(exc)
    return 'Неожиданный формат ответа источника'


def revoked(exc: Exception) -> bool:
    return isinstance(exc, (GoogleReconnect, SheetsConsent)) or (
        isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403, 404)
    )


class Sync:
    def __init__(self, database: Database, sources: Sources, client: httpx.AsyncClient,
                 google: Google | None, owner_id: int | None, sheets_key: str | None = None,
                 *, open_cohort: bool = False):
        self.database = database
        self.sources = sources
        self.client = client
        self.google = google
        self.owner_id = owner_id
        self.sheets_key = sheets_key
        self.open_cohort = open_cohort

    def students(self):
        return [user for user in self.database.users() if self.open_cohort or user['id'] == self.owner_id]

    async def sheet_data(self, sheet: Sheet, user, reader=read_sheet, public_cache: dict | None = None,
                         *, with_access: bool = False):
        if sheet.spreadsheet.startswith('LOCAL_PAD_BOOK_'):
            raise SourceError('Укажи ID ведомости в pad-books.local.json')
        if not (self.sheets_key or self.google):
            raise SheetsConsent('Добавь GOOGLE_SHEETS_API_KEY в .env для открытых таблиц или настрой OAuth для закрытых')
        cache_key = (sheet.spreadsheet, sheet.range)
        if public_cache is not None and cache_key in public_cache and public_cache[cache_key] is not None:
            return (public_cache[cache_key], None) if with_access else public_cache[cache_key]
        if self.sheets_key and (public_cache is None or cache_key not in public_cache):
            try:
                result = await reader(self.client, sheet, api_key=self.sheets_key)
                if public_cache is not None:
                    public_cache[cache_key] = result
                return (result, None) if with_access else result
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (401, 403, 404):
                    raise
                if public_cache is not None:
                    public_cache[cache_key] = None
        if SCOPE not in granted_scopes(user) or not self.google:
            raise SheetsConsent('Для этой таблицы подключи чтение через /google sheets')
        token = await self.google.access_token(user['id'], user['credential'])
        result = await reader(self.client, sheet, token)
        return (result, user['id']) if with_access else result

    def _error(self, source: str, exc: Exception, user_id: int = 0) -> None:
        self.database.source_error(source, error_label(exc), user_id)
        if not user_id:
            LOG.warning('Источник %s временно недоступен (%s)', source, error_label(exc))
        else:
            LOG.warning('Ведомость %s временно недоступна для одного подключения', source)

    async def sync_wiki(self, course: str) -> None:
        source = f'wiki:{course}'
        error: Exception = SourceError('Адреса Wiki не настроены')
        for base in self.sources.wiki_bases:
            url = wiki_url(course, base)
            try:
                response = await self.client.get(url, follow_redirects=True)
                response.raise_for_status()
                tasks, revision = parse_wiki(course, response.text, url)
                self.database.save_assignments(source, tasks, revision)
                return
            except (httpx.HTTPError, ValueError) as exc:
                error = exc
        self._error(source, error)

    async def sync_assignment_sheets(self) -> None:
        for sheet in self.sources.assignment_sheets:
            owner = self.database.user(self.owner_id) if self.owner_id else None
            try:
                rows, access_owner = await self.sheet_data(sheet, owner, with_access=True)
                tasks = parse_assignments(rows, sheet)
                self.database.save_assignments(sheet.id, tasks, access_owner=access_owner, reader_id=self.owner_id,
                                               reader=owner)
            except (httpx.HTTPError, ValueError) as exc:
                self.database.shared_assignment_error(sheet.id, error_label(exc), revoked(exc),
                                                      reader_id=self.owner_id, reader=owner)

    async def sync_grades(self) -> None:
        public_cache = {}
        for user in self.students():
            profiles = grade_profiles(self.database, self.sources, user)
            finals = {}
            ambiguous = set()
            for sheet in profiles:
                signature = grade_signature(sheet)
                identity = grade_identity(self.database, self.sources, sheet, user,
                                          personal_owner_id=None if self.open_cohort else self.owner_id)
                if identity is None:
                    if self.database.source_status(sheet.id, user['id']):
                        self.database.grade_source_error(user, sheet.id, 'Нужна одноразовая привязка', True)
                    continue
                key, group, email = identity
                manually_bound = isinstance(key, str)
                try:
                    rows, access_owner = await self.sheet_data(sheet, user, public_cache=public_cache, with_access=True)
                    sheet_finals = []
                    grades = parse_grades(rows, sheet, key, group, email, finals=sheet_finals)
                    self.database.save_grades(sheet.id, user['id'], signature, key if manually_bound else '', user['credential'],
                                              sheet.course, grades, sheet.section, user=user, automatic=not manually_bound,
                                              access_owner=access_owner, google_identity=not (
                                                  user['id'] == self.owner_id and not self.open_cohort and
                                                  (manually_bound or user['fio'] and sheet.student_full_name)))
                    if sheet_finals:
                        if sheet.course in finals:
                            ambiguous.add(sheet.course)
                        finals[sheet.course] = sheet_finals[0]
                except (httpx.HTTPError, ValueError) as exc:
                    label = 'Нужна проверка строки и одноразовая привязка' if isinstance(exc, StudentRowError) else error_label(exc)
                    self.database.grade_source_error(user, sheet.id, label, revoked(exc) or isinstance(exc, StudentRowError))
            if profiles:
                result = overall_rank({course: final for course, final in finals.items() if course not in ambiguous},
                                      user['audience'].split('-')[0])
                self.database.save_overall_ranking(user, result, {sheet.id for sheet in profiles})

    async def sync_manual_assignments(self) -> None:
        public_cache = {}
        for user in self.students():
            if user['sheet_mode'] != 'manual':
                continue
            for sheet in manual_profiles(self.database, user['id']):
                if not isinstance(sheet, AssignmentSheet):
                    continue
                try:
                    rows, access_owner = await self.sheet_data(sheet, user, public_cache=public_cache, with_access=True)
                    tasks = [PersonalTask(task.key, task.title, task.deadline, task.url)
                             for task in parse_assignments(rows, sheet)]
                    self.database.save_personal_tasks(user, sheet.id, f'{CATALOG[sheet.course][0]} · Таблица', tasks,
                                                      access_owner=access_owner)
                except (httpx.HTTPError, ValueError) as exc:
                    self.database.personal_source_error(user, sheet.id, error_label(exc), revoked(exc))

    async def run(self) -> None:
        await asyncio.gather(*(self.sync_wiki(course) for course in WIKI_COURSES), self.sync_assignment_sheets(),
                             self.sync_grades(), self.sync_manual_assignments())


async def deliver(database: Database, bot: 'Bot', owner_id: int | None, open_cohort: bool) -> None:
    from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

    cursor = 0
    while entries := database.pending(after=cursor):
        cursor = entries[-1]['id']
        for entry in entries:
            if not open_cohort and entry['user_id'] != owner_id:
                database.discard(entry['id'])
                continue
            if not database.still_pending(entry['id']) or database.awaiting_verification(entry):
                continue
            if not database.delivery_allowed(entry):
                database.discard(entry['id'])
                continue
            body = entry['body']
            if entry['topic'].startswith('study:'):
                state, body = delivery(database, entry)
                if state == 'drop':
                    database.discard(entry['id'])
                if state != 'send':
                    continue
            try:
                await bot.send_message(entry['user_id'], body[:4000], protect_content=True)
            except (TelegramForbiddenError, TelegramBadRequest):
                database.discard(entry['id'])
            except TelegramRetryAfter as exc:
                # shortcut: a single sender waits for Telegram's rate limit during the pilot.
                await asyncio.sleep(exc.retry_after)
                return
            except TelegramAPIError:
                LOG.warning('Временно не удалось отправить уведомление Telegram')
                return
            else:
                database.delivered(entry)
