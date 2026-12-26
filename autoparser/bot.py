import asyncio
import time
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .catalog import AUDIENCES, CATALOG, wiki_url
from .answer_format import https_link
from .assistant_chat import StudyAssistant
from .config import Sources
from .google import Google, PURPOSES
from .miniapp import MENU_LABEL, menu_button
from .model import MOSCOW, SourceError
from .profiles import grade_profiles
from .setup import setup_router
from .store import Database, grade_label
from .sync import WIKI_COURSES, Sync
from .views import (
    compact_text, grade_section_hint, grade_section_token, grade_setup_hint, grade_subjects, homework_items, section_labels,
    overall_rank_text, overall_ranking,
)

COMMANDS = {
    'start': 'Начать работу', 'id': 'Показать мой Telegram ID', 'group': 'Указать группу или подгруппу',
    'ask': 'Спросить по курсам ВШЭ',
    'homework': 'Ближайшие задания', 'grades': 'Мои оценки', 'ranking': 'Общий рейтинг', 'courses': 'Предметы и ссылки',
    'google': 'Подключить Google', 'disconnect': 'Отключить Google',
    'notifications': 'Включить или отключить уведомления', 'status': 'Свежесть документов',
    'setup': 'Режим настройки таблиц',
    'name': 'Указать своё ФИО', 'add_sheet': 'Добавить личный блок таблицы', 'sheets': 'Мои блоки таблиц',
}

GRADES_PER_PAGE = 8
SECTIONS_PER_PAGE = 10


def freshness(status) -> str:
    if status is None or not status['last_success']:
        return status['error'] if status and status['error'] else 'ожидает обновления'
    updated = datetime.fromisoformat(status['last_success']).astimezone(MOSCOW).strftime('%d.%m %H:%M МСК')
    if status['error']:
        return f'{updated} · данные сохранены, обновление не удалось ({status["error"]})'
    return updated


def study_message(payload):
    """Keep the text and the first few source links inside Telegram's message limit."""
    links = []
    for ref in payload.get('sources', []):
        url = ref.get('url')
        if url and https_link(url) and url not in links and len(url) <= 850:
            links.append(url)
        if len(links) == 3:
            break
    details = '\n'.join(links)
    if payload.get('choices'):
        details = ' · '.join(payload['choices'])[:360] + '\n' + details
    suffix = '\n\n' + details.strip() if details.strip() else ''
    budget = 4000 * 2 - len(suffix.encode('utf-16-le'))
    text = payload['answer'].encode('utf-16-le')
    if len(text) > budget:
        return text[:budget - 2].decode('utf-16-le', errors='ignore') + '…' + suffix
    return payload['answer'] + suffix


async def answer_list(message: Message, heading: str, lines: list[str], private: bool = False) -> None:
    text = heading
    for line in lines:
        if len(text) + len(line) > 3900:
            await message.answer(text, protect_content=private)
            text = heading
        text += '\n\n' + line[:3500]
    await message.answer(text, protect_content=private)


def grade_menu_prefix(user) -> str:
    return f'gr:{user["audience"]}:{user["sheet_mode"]}:'


def grade_page(items: list, size: int, index: int, callback: str) -> tuple[list, list[InlineKeyboardButton]]:
    last = max(0, (len(items) - 1) // size)
    index = min(index, last)
    buttons = []
    if index > 0:
        buttons.append(InlineKeyboardButton(text='←', callback_data=f'{callback}:{index - 1}'))
    if last:
        buttons.append(InlineKeyboardButton(text=f'{index + 1}/{last + 1}', callback_data='gr:page'))
    if index < last:
        buttons.append(InlineKeyboardButton(text='→', callback_data=f'{callback}:{index + 1}'))
    return items[index * size:(index + 1) * size], buttons


def make_router(database: Database, sources: Sources, google: Google | None, owner_id: int | None,
                open_cohort: bool, refresh, sync: Sync | None = None, miniapp_url: str = '') -> Router:
    router = Router()
    router.message.filter(F.chat.type == 'private', F.from_user)
    personal_owner_id = None if open_cohort else owner_id

    @router.message(Command('id'))
    async def telegram_id(message: Message) -> None:
        await message.answer(f'Твой Telegram ID — {message.from_user.id}')

    users = Router()
    users.callback_query.filter(F.message.chat.type == 'private')
    if not open_cohort:
        users.message.filter(F.from_user.id == owner_id)
        users.callback_query.filter(F.from_user.id == owner_id)
    router.include_router(users)
    users.include_router(setup_router(sync, database, refresh, personal_owner_id))

    # Telegram text commands always use local data. The Mini App handles opt-in cloud explanations.
    assistant = StudyAssistant(database, sources, owner_id, personal_owner_id, None, asyncio.Lock())
    discussion, last, question_lock = {}, 0, asyncio.Lock()

    @users.message(Command('ask'), F.from_user.id == owner_id)
    async def ask(message: Message, command: CommandObject) -> None:
        nonlocal last
        question = (command.args or '').strip()
        if not 0 < len(question) <= 2000:
            await message.answer('Добавь вопрос до 2000 символов. Например, /ask Какая у меня следующая пара?\n'
                                 'Для сброса контекста введи /ask новый разговор.')
            return
        async with question_lock:
            reset = question.casefold() == 'новый разговор'
            if reset or time.monotonic() - last > 7200:
                discussion.clear()
            last = time.monotonic()
            if reset:
                reply = 'Контекст сброшен. Задай новый вопрос через /ask.'
            else:
                reply = study_message(await assistant.answer({'question': question}, discussion))
        await message.answer(reply, protect_content=True)

    @users.message(Command('app'), F.from_user.id == owner_id)
    async def miniapp(message: Message) -> None:
        if not miniapp_url:
            await message.answer('Укажи MINIAPP_URL в настройках бота и перезапусти его.')
            return
        button = menu_button(miniapp_url)
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=button.text, web_app=button.web_app),
        ]])
        await message.answer(MENU_LABEL, reply_markup=keyboard, protect_content=True)

    @users.message(CommandStart())
    async def start(message: Message, command: CommandObject) -> None:
        if command.args and command.args.startswith('link_'):
            try:
                linked = database.redeem_invite(command.args[5:], message.from_user.id)
            except SourceError:
                await message.answer('Эта строка ведомости уже привязана. Обратись к администратору.')
                return
            if not linked:
                await message.answer('Ссылка недействительна, уже использована или выдана другому аккаунту.')
                return
            refresh()
            await message.answer('Студент подтверждён. Подключи Google через /google и открой /grades.')
            return
        audience = database.user(message.from_user.id)
        selected = f'Твоя группа — {audience["audience"]}.' if audience and audience['audience'] else 'Укажи группу командой /group 262-1.'
        await message.answer(f'ПАД · 1 курс · 2026/27\n{selected}\n\n/homework — ДЗ и дедлайны\n'
                             '/setup — настройка таблиц\n/grades — личные оценки')

    @users.message(Command('group'))
    async def set_group(message: Message, command: CommandObject) -> None:
        audience = (command.args or '').strip()
        if audience not in AUDIENCES[1:]:
            await message.answer('Введи /group 262 или /group 262-1. Доступны группы 261–267 и подгруппы 1, 2.')
            return
        database.set_group(message.from_user.id, audience)
        if message.from_user.id == owner_id:
            async with question_lock:
                discussion.clear()
        refresh()
        await message.answer(f'Группа {audience} сохранена. Ближайшие задания — /homework.')

    @users.message(Command('homework', 'hw'))
    async def homework(message: Message) -> None:
        user = database.user(message.from_user.id)
        audience = user['audience'] if user else None
        tasks = homework_items(database, message.from_user.id, audience)
        if not tasks:
            await message.answer('Сейчас нет ближайших заданий. Источники — /status. Группа — /group.')
            return
        lines = [f"{item['label']} · {item['title']}\n{item['deadline_label']}\n{item['url']}" for item in tasks]
        await answer_list(message, f'Ближайшие задания · {audience}' if audience else 'Ближайшие задания',
                          lines, private=True)

    @users.message(Command('courses'))
    async def courses(message: Message) -> None:
        lines = [f'{title} · модули {modules}\n{wiki_url(course)}' for course, (title, _, modules) in CATALOG.items()]
        await answer_list(message, 'Предметы · ПАД 2026/27', lines)

    @users.message(Command('google'))
    async def google_login(message: Message, command: CommandObject) -> None:
        if google is None:
            await message.answer('Для входа в Google заполни параметры OAuth в .env.')
            return
        purpose = (command.args or 'identity').strip().casefold()
        if purpose not in PURPOSES:
            await message.answer('/google или /google identity — подтвердить аккаунт\n/google sheets — подключить закрытые таблицы')
            return
        url = google.begin(message.from_user.id, purpose)
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Войти через Google', url=url)]])
        browser = ('Открой ссылку в обычном браузере на компьютере, где запущен бот. '
                   if google.settings.local_redirect else 'Открой ссылку в обычном браузере. ')
        await message.answer(browser + 'Войди на странице Google и верни команду подтверждения из браузера в этот чат.',
                             reply_markup=keyboard, protect_content=True)

    @users.message(Command('google_confirm'))
    async def google_confirm(message: Message, command: CommandObject) -> None:
        if google is None or not google.confirm(message.from_user.id, (command.args or '').strip()):
            await message.answer('Код недействителен или просрочен. Начни вход заново через /google.')
            return
        refresh()
        await message.answer('Google подключён. Если настраиваешь оценки, введи ФИО через /name.')

    @users.message(Command('disconnect'))
    async def disconnect(message: Message) -> None:
        if google is not None:
            google.disconnect(message.from_user.id)
        else:
            database.set_credential(message.from_user.id, None)
        await message.answer('Google отключён. Доступ к закрытым таблицам отключён.')

    def render_grades(user, action: str, target: str = '', page: int = 0) -> tuple[str, InlineKeyboardMarkup | None] | None:
        courses = grade_subjects(database, sources, user)
        prefix = grade_menu_prefix(user)
        if action == 'subjects':
            if not courses:
                return 'Для выбранной группы пока нет ведомостей. Источники — /status.', None
            buttons = [[InlineKeyboardButton(text=CATALOG[course][0], callback_data=f'{prefix}course:{course}:0')]
                       for course in courses]
            return 'Мои оценки\nВыбери предмет.', InlineKeyboardMarkup(inline_keyboard=buttons)

        back = [InlineKeyboardButton(text='К предметам', callback_data=f'{prefix}subjects')]
        if action == 'course':
            sheets = courses.get(target, [])
            if not sheets:
                return None
            if len(sheets) > 1:
                visible, arrows = grade_page(list(zip(sheets, section_labels(sheets))), SECTIONS_PER_PAGE,
                                             page, f'{prefix}course:{target}')
                buttons = [[InlineKeyboardButton(text=label, callback_data=f'{prefix}section:{grade_section_token(sheet)}:0')]
                           for sheet, label in visible]
                return CATALOG[target][0], InlineKeyboardMarkup(inline_keyboard=buttons + ([arrows] if arrows else []) + [back])
            target, page = grade_section_token(sheets[0]), 0

        matched = [(sheets, index, sheet) for sheets in courses.values() for index, sheet in enumerate(sheets)
                   if grade_section_token(sheet) == target]
        if len(matched) != 1:
            return None
        sheets, index, sheet = matched[0]
        if len(sheets) > 1:
            back.insert(0, InlineKeyboardButton(text='К разделам',
                                               callback_data=f'{prefix}course:{sheet.course}:{index // SECTIONS_PER_PAGE}'))
        title = f'{CATALOG[sheet.course][0]}\n{section_labels(sheets)[index]}'
        if hint := grade_section_hint(database, sources, sheet, user, personal_owner_id):
            return f'{title}\n\n{hint}', InlineKeyboardMarkup(inline_keyboard=[back])

        status = database.source_status(sheet.id, user['id'])
        grades = database.read_grades(sheet.id, user['id'])
        visible, arrows = grade_page(grades, GRADES_PER_PAGE, page, f'{prefix}section:{target}')
        lines = [title, compact_text(freshness(status), 230)]
        if visible:
            finals = {metric.id for metric in sheet.metrics if metric.course_final}
            for grade in visible:
                label = f'Итог за предмет · {grade.title}' if grade.key in finals else grade.title
                line = compact_text(f'{label} — {grade_label(grade)}', 200)
                if grade.ranking:
                    group, cohort = grade.ranking['group'], grade.ranking['cohort']
                    if group:
                        scope = 'Подгруппа' if '-' in group['audience'] else 'Группа'
                        line += f"\n{scope} {group['audience']} · {group['place']} из {group['count']}"
                    if cohort:
                        line += (f"\nПоток · {cohort['place']} из {cohort['count']}"
                                 f" (групп с оценкой: {cohort['groups']})")
                lines.append(line)
        elif status and status['last_success']:
            lines.append('В ведомости пока нет оценок.')
        return '\n\n'.join(lines), InlineKeyboardMarkup(inline_keyboard=([arrows] if arrows else []) + [back])

    @users.message(Command('grades'))
    async def grades(message: Message) -> None:
        user = database.user(message.from_user.id)
        hint = grade_setup_hint(user, personal_owner_id)
        if hint:
            await message.answer(hint, protect_content=True)
            return
        text, buttons = render_grades(user, 'subjects')
        await message.answer(text, reply_markup=buttons, protect_content=True)

    @users.message(Command('ranking'))
    async def ranking(message: Message) -> None:
        user = database.user(message.from_user.id)
        text = grade_setup_hint(user, personal_owner_id)
        if not text:
            text = overall_rank_text(overall_ranking(database, sources, user, personal_owner_id))
        await message.answer(f'Общий рейтинг\n\n{text}', protect_content=True)

    @users.callback_query(F.data.startswith('gr:'))
    async def navigate_grades(query: CallbackQuery) -> None:
        if not isinstance(query.message, Message) or query.message.chat.id != query.from_user.id or query.data == 'gr:page':
            await query.answer()
            return
        user = database.user(query.from_user.id)
        if grade_setup_hint(user, personal_owner_id) or not query.data.startswith(grade_menu_prefix(user)):
            await query.answer('Открой /grades заново.', show_alert=True)
            return
        parts = query.data.removeprefix(grade_menu_prefix(user)).split(':')
        if parts == ['subjects']:
            view = render_grades(user, 'subjects')
        elif (len(parts) == 3 and parts[0] in ('course', 'section')
              and parts[2].isascii() and parts[2].isdecimal() and len(parts[2]) <= 8):
            view = render_grades(user, parts[0], parts[1], int(parts[2]))
        else:
            view = None
        if view is None:
            await query.answer('Раздел недоступен. Открой /grades заново.', show_alert=True)
            return
        text, buttons = view
        await query.answer()
        try:
            await query.message.edit_text(text, reply_markup=buttons)
        except TelegramBadRequest as exc:
            if 'message is not modified' not in exc.message.casefold():
                raise

    @users.message(Command('notifications'))
    async def notifications(message: Message, command: CommandObject) -> None:
        value = (command.args or '').strip().lower()
        if value not in ('on', 'off'):
            await message.answer('Введи /notifications on или /notifications off.')
            return
        database.set_notifications(message.from_user.id, value == 'on')
        await message.answer('Уведомления включены.' if value == 'on' else 'Уведомления отключены.')

    @users.message(Command('status'))
    async def status(message: Message) -> None:
        user_id = message.from_user.id
        user = database.user(user_id)
        lines = [f'{CATALOG[course][0]} · Wiki · {freshness(database.source_status(f"wiki:{course}"))}'
                 for course in WIKI_COURSES]
        lines.extend(f'{sheet.id} · Google Sheets · {freshness(database.source_status(sheet.id))}'
                     for sheet in sources.assignment_sheets)
        if user and user['audience']:
            available = grade_profiles(database, sources, user)
            if user['sheet_mode'] == 'auto':
                for course in ('calculus', 'cpp', 'discrete', 'linear', 'english', 'economics'):
                    if all(sheet.course != course for sheet in available):
                        if course == 'english' and '-' not in user['audience']:
                            lines.append('English Language · укажи подгруппу, чтобы выбрать её ведомость')
                        else:
                            lines.append(f'{CATALOG[course][0]} · ведомость для {user["audience"]} ещё не подключена')
            else:
                lines.extend(f"Личная таблица · {item['source']} · {freshness(database.source_status(item['source'], user_id))}"
                             for item in database.manual_sheets(user_id) if item['kind'] == 'assignments')
            lines.extend(f'{CATALOG[sheet.course][0]} · {sheet.section or sheet.id} · '
                         f'{freshness(database.source_status(sheet.id, user_id))}' for sheet in available)
        await answer_list(message, 'Источники и обновление данных', lines, private=True)

    if not open_cohort:
        @router.message(CommandStart(), F.from_user.id != owner_id)
        async def restricted(message: Message) -> None:
            await message.answer('Этот бот доступен владельцу. Свой Telegram ID можно узнать через /id.')

    return router
