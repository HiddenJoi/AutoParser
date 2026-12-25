import json
import re
import secrets
from dataclasses import replace
from urllib.parse import urlsplit

import httpx
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .catalog import CATALOG
from .config import Sheet
from .model import SourceError, normalize
from .sheets import column_number, normalize_key, read_tabs
from .sync import Sync, error_label


class SheetSetup(StatesGroup):
    link = State()
    tab = State()
    span = State()
    kind = State()
    columns = State()


def workbook_id(value: str) -> str:
    try:
        url = urlsplit(value.strip())
    except ValueError as exc:
        raise SourceError('Вставь HTTPS-ссылку на Google Sheets') from exc
    match = re.match(r'^/spreadsheets/d/([A-Za-z0-9_-]+)(?:/|$)', url.path)
    if url.scheme != 'https' or url.netloc != 'docs.google.com' or not match:
        raise SourceError('Вставь HTTPS-ссылку на Google Sheets')
    return match[1]


def sheet_ranges(tab: str, value: str) -> tuple[str, str, int]:
    match = re.fullmatch(r'([A-Za-z]{1,3})([1-9][0-9]{0,6}):([A-Za-z]{1,3})([1-9][0-9]{0,6})(?:\s+([1-9][0-9]{0,6}))?', value)
    if not match:
        raise SourceError('Укажи диапазон и номер строки заголовков, например A1:K100 2')
    first, start, last, end, header = match.groups()
    first, last = first.upper(), last.upper()
    start, end = int(start), int(end)
    header = int(header) if header else start
    if not (start <= header < end and end - start < 2000 and 0 <= column_number(last) - column_number(first) < 100):
        raise SourceError('Укажи до 100 колонок и 2000 строк. Заголовок должен быть выше последней строки.')
    prefix = "'" + tab.replace("'", "''") + "'!"
    return f'{prefix}{first}{start}:{last}{end}', f'{prefix}{first}{header}:{last}{header}', header - start + 1


def manual_profile(draft: dict, text: str) -> dict:
    headers = [normalize_key(value) for value in draft['headers']]

    def column(value: str, *, optional: bool = False, indices: bool = False) -> str | None:
        value = normalize(value)
        if optional and value in ('', '-'):
            return None
        if indices and (match := re.fullmatch(r'@([A-Z]{1,3})', value)):
            span = draft['range'].rsplit('!', 1)[1]
            low, high = re.findall(r'[A-Z]+', span)
            if column_number(low) <= column_number(match[1]) <= column_number(high):
                return value
        if not value or headers.count(normalize_key(value)) != 1:
            raise SourceError('Указанная колонка должна встречаться в заголовке ровно один раз')
        return value

    profile = {key: draft[key] for key in ('spreadsheet', 'range', 'course', 'header_row')}
    if draft['kind'] == 'assignments':
        names = text.split('|')
        if len(names) not in (3, 4):
            raise SourceError('Пришли колонки ID | Название | Дедлайн | Ссылка')
        columns = {key: column(name, optional=key == 'url')
                   for key, name in zip(('key', 'title', 'deadline', 'url'), names)}
        profile.update(audience='*', columns={key: name for key, name in columns.items() if name})
        return profile

    lines = text.splitlines()
    identity = lines[0].split('|') if lines else []
    if len(identity) != 3 or not 2 <= len(lines) <= 41:
        raise SourceError('Пришли строку ФИО | Группа | Email и от 1 до 40 строк с показателями')
    student, group, email = (column(value, optional=i > 0, indices=True) for i, value in enumerate(identity))
    if len({normalize_key(value) for value in (student, group, email) if value}) != sum(
            value is not None for value in (student, group, email)):
        raise SourceError('Для ФИО, группы и email укажи разные колонки')
    metrics = []
    for number, line in enumerate(lines[1:], 1):
        parts = line.split('|')
        if len(parts) != 4 or not (title := normalize(parts[0])):
            raise SourceError('Формат показателя — Подпись | Балл | Максимум | Статус')
        score, maximum, status = (column(part, optional=True, indices=True) for part in parts[1:])
        if not score and not status:
            raise SourceError('Для каждого показателя укажи колонку балла или статуса')
        metrics.append({'id': f'metric-{number}', 'title': title[:120], 'column': score,
                        'max_column': maximum, 'status_column': status})
    profile.update(student_column=student, group_column=group, email_column=email, student_full_name=True,
                   section=draft['tab'], metrics=metrics)
    return profile


def setup_router(sync: Sync | None, database, refresh, personal_owner_id: int | None = None) -> Router:
    router = Router()

    async def select_mode(message: Message, state: FSMContext, user_id: int, mode: str) -> None:
        await state.clear()
        database.set_sheet_preferences(user_id, mode=mode)
        user = database.user(user_id)
        if mode == 'auto':
            steps = [part for done, part in (
                (user['audience'], 'Укажи группу через /group 262-1.'),
                (user_id == personal_owner_id or user['google_sub'], 'Подключи Google через /google identity.'),
                (user['fio'], 'Введи ФИО через /name Фамилия Имя Отчество.'),
            ) if not done]
            await message.answer('Автоматический подбор ведомостей включён.\n' + '\n'.join(steps or ['/status — список источников.']))
        else:
            await message.answer('Ручной режим включён. /add_sheet добавляет блок, /sheets показывает добавленные блоки.')
        refresh()

    @router.message(Command('setup'))
    async def setup(message: Message, command: CommandObject, state: FSMContext) -> None:
        mode = (command.args or '').strip().casefold()
        if mode not in ('auto', 'manual'):
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text='Ведомости ПАД по группе', callback_data='setup:auto')],
                [InlineKeyboardButton(text='Добавить свои таблицы', callback_data='setup:manual')],
            ])
            await message.answer('Выбери способ настройки таблиц.', reply_markup=keyboard)
            return
        await select_mode(message, state, message.from_user.id, mode)

    @router.callback_query(F.data.in_({'setup:auto', 'setup:manual'}))
    async def setup_choice(query: CallbackQuery, state: FSMContext) -> None:
        await query.answer()
        if isinstance(query.message, Message) and query.message.chat.id == query.from_user.id:
            await select_mode(query.message, state, query.from_user.id, query.data.split(':')[1])

    @router.message(Command('name'))
    async def set_name(message: Message, command: CommandObject) -> None:
        fio = normalize(command.args)
        if not 3 <= len(fio) <= 120 or len(fio.split()) < 2 or not all(c.isalpha() or c in " -'’" for c in fio):
            await message.answer('Введи /name Фамилия Имя Отчество. Если отчества нет, достаточно фамилии и имени.')
            return
        database.set_sheet_preferences(message.from_user.id, fio=fio)
        refresh()
        await message.answer('ФИО сохранено. Статус привязки оценок — /grades.', protect_content=True)

    @router.message(Command('add_sheet'))
    async def begin(message: Message, state: FSMContext) -> None:
        user = database.user(message.from_user.id)
        if not user or not user['audience'] or user['sheet_mode'] != 'manual':
            await message.answer('Сначала укажи /group и выбери /setup manual.')
            return
        if sync is None:
            await message.answer('Чтение таблиц ещё не настроено на сервере.')
            return
        await state.set_data({})
        await state.set_state(SheetSetup.link)
        await message.answer('Пришли ссылку на документ Google Sheets. /cancel отменяет настройку.')

    @router.message(Command('cancel'))
    async def cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer('Настройка отменена.')

    @router.message(Command('sheets'))
    async def sheets(message: Message) -> None:
        entries = database.manual_sheets(message.from_user.id)
        if not entries:
            await message.answer('Личных блоков пока нет. Добавить — /add_sheet.')
            return
        for entry in entries:
            config = json.loads(entry['profile'])
            await message.answer(f"{config['course']} · {config['range']}\nУдалить — /remove_sheet {entry['source']}",
                                 protect_content=True)

    @router.message(Command('remove_sheet'))
    async def remove(message: Message, command: CommandObject) -> None:
        ok = database.remove_manual_sheet(message.from_user.id, (command.args or '').strip())
        await message.answer('Личный блок удалён.' if ok else 'Такого личного блока нет. Список — /sheets.')

    input_text = F.text & ~F.text.startswith('/')

    @router.message(SheetSetup.link, input_text)
    async def link(message: Message, state: FSMContext) -> None:
        try:
            spreadsheet = workbook_id(message.text)
            user = database.user(message.from_user.id)
            tabs = await sync.sheet_data(Sheet('', spreadsheet, ''), user, reader=read_tabs)
            if not tabs:
                raise SourceError('В книге нет видимых вкладок')
        except (httpx.HTTPError, ValueError) as exc:
            await message.answer(error_label(exc))
            return
        await state.update_data(spreadsheet=spreadsheet, tabs=tabs)
        await state.set_state(SheetSetup.tab)
        for start in range(0, len(tabs), 15):
            await message.answer('Выбери вкладку по номеру.\n' + '\n'.join(
                f'{number}. {tab[:120]}' for number, tab in enumerate(tabs[start:start + 15], start + 1)), protect_content=True)

    @router.message(SheetSetup.tab, input_text)
    async def tab(message: Message, state: FSMContext) -> None:
        tabs = (await state.get_data())['tabs']
        value = message.text.strip()
        if not (value.isascii() and value.isdecimal() and len(value) <= 6 and 1 <= int(value) <= len(tabs)):
            await message.answer('Введи номер вкладки из списка.')
            return
        await state.update_data(tab=tabs[int(value) - 1])
        await state.set_state(SheetSetup.span)
        await message.answer('Укажи диапазон и строку заголовков. Например A1:K100 2. Строку можно опустить, если она первая в диапазоне.')

    @router.message(SheetSetup.span, input_text)
    async def range_setup(message: Message, state: FSMContext) -> None:
        draft = await state.get_data()
        try:
            span, header_span, header_row = sheet_ranges(draft['tab'], normalize(message.text))
            sheet = Sheet('', draft['spreadsheet'], span, header_row)
            user = database.user(message.from_user.id)
            rows = await sync.sheet_data(replace(sheet, range=header_span), user)
            if not rows or not any(rows[0]):
                raise SourceError('В выбранной строке нет заголовков')
        except (httpx.HTTPError, ValueError) as exc:
            await message.answer(error_label(exc))
            return
        await state.update_data(range=span, header_row=header_row, headers=rows[0])
        await state.set_state(SheetSetup.kind)
        courses = ', '.join(CATALOG)
        await message.answer(f'Укажи тип и предмет. Например grades english или assignments calculus.\nПредметы — {courses}.')

    @router.message(SheetSetup.kind, input_text)
    async def kind(message: Message, state: FSMContext) -> None:
        parts = normalize(message.text).casefold().split()
        if len(parts) != 2 or parts[0] not in ('grades', 'assignments') or parts[1] not in CATALOG:
            await message.answer('Используй формат grades english или assignments calculus.')
            return
        await state.update_data(kind=parts[0], course=parts[1])
        await state.set_state(SheetSetup.columns)
        instructions = ('Пришли ID | Название | Дедлайн | Ссылка. Для ссылки можно поставить -.' if parts[0] == 'assignments'
                        else 'Первая строка — ФИО | Группа | Email. Дальше по строке на показатель в формате '
                             'Подпись | Балл | Максимум | Статус. Ставь - вместо необязательной колонки. Для оценок можно указать @J.')
        await message.answer('Возьми названия колонок из выбранной строки таблицы.\n' + instructions, protect_content=True)

    @router.message(SheetSetup.columns, input_text)
    async def columns(message: Message, state: FSMContext) -> None:
        draft = await state.get_data()
        try:
            profile = manual_profile(draft, message.text)
        except SourceError as exc:
            await message.answer(str(exc))
            return
        user_id = message.from_user.id
        source = f'user-{secrets.token_hex(8)}'
        database.add_manual_sheet(user_id, source, draft['kind'], {**profile, 'id': source})
        await state.clear()
        refresh()
        if draft['kind'] == 'grades' and user_id != personal_owner_id and not profile.get('email_column'):
            await message.answer(f'Блок {source} сохранён. Для ведомости без email нужна одноразовая привязка от администратора.')
        else:
            await message.answer('Личный блок сохранён. Свежесть чтения — /status.')

    return router
