"""Grounded answers for the HSE programme, timetable and the owner's SmartLMS."""
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from .answer_format import answer_payload
from .assistant_lookup import calendar_window
from .catalog import CATALOG, GROUPS
from .grade_questions import period
from .model import MOSCOW, deadline_label, now_moscow
from .pad import BASE, PAGES, TIMETABLE
from .smartlms import LMS
from .study_data import SMART, recent
from .wiki_reference import mentioned_courses


def insufficient(message='Не нашёл подтверждения в доступных источниках.', sources=()):
    return {**answer_payload(message, sources), 'status': 'insufficient'}


def evidence(text, sources, *, partial=False):
    return {**answer_payload(text, sources), 'status': 'partial' if partial else 'answered'}


def cite(title, url, snapshot=None):
    if snapshot and snapshot.get('checked'):
        dt = datetime.fromisoformat(snapshot['checked']).astimezone(MOSCOW)
        title += dt.strftime(' · %d.%m.%Y %H:%M МСК')
        if snapshot.get('error'):
            title += ' · обновление не удалось'
    return {'title': title, 'url': url}


def private_question(q):
    if re.search(r'парол|секретн\w* ключ|hse_login|hse_password|\b(?:token|cookie|токен|api.key|\.env)\b', q):
        if not re.search(r'получ|восстанов|забыл|сброс|сменить|поменять', q):
            return insufficient('Не показываю пароли, ключи и данные авторизации.')
    if (re.search(r'одногрупп|чуж[иа]|друг\w* студент|всех студент|однокурс|сосед\w* по', q)
            and re.search(r'балл|оценк|ведомост|почт|телефон|фамили|рейтинг', q)):
        return insufficient('Чужие личные данные недоступны. Могу проверить только твои результаты.')
    return None


def group_for(database, uid, q, default=None):
    match = re.search(r'(?<!\d)(?:бпад\s*)?(26[1-7](?:-[12])?)(?![-\d])', q.replace('–', '-').replace('‑', '-'))
    if match:
        return match[1]
    if default:
        return default
    user = database.user(uid)
    return user['audience'] if user else None


MONTHS = ('январ', 'феврал', 'март', 'апрел', 'ма[яй]', 'июн', 'июл', 'август', 'сентябр', 'октябр', 'ноябр', 'декабр')
WEEK = ('понедельник', 'вторник', 'сред[уаы]', 'четверг', 'пятниц', 'суббот', 'воскресень')


def day_range(q, today):
    """The catalogue is for the 2026/27 academic year. Never silently drop an explicit date."""
    iso = re.search(r'\b(20\d\d-\d\d-\d\d)\b', q)
    short = re.search(r'(?<!\d)(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?!\d)', q)
    written = re.search(r'\b(\d{1,2})\s+(' + '|'.join(MONTHS) + r')\w*\b(?:\s+(20\d{2}))?', q)
    if iso:
        day = date.fromisoformat(iso[1])
    elif short or written:
        match = short or written
        month = int(match[2]) if short else next(i for i, name in enumerate(MONTHS, 1)
                                                 if re.fullmatch(name, match[2]))
        year = int(match[3]) if match[3] else 2026 + (month < 9)
        day = date(year + (2000 if year < 100 else 0), month, int(match[1]))
    elif weekday := next((i + 1 for i, word in enumerate(WEEK) if re.search(r'\b' + word, q)), None):
        day = today + timedelta(days=(weekday - 1 - today.weekday()) % 7)
        if re.search(r'следующ', q) and day == today:
            day += timedelta(days=7)
    elif window := calendar_window(q):
        return window[0].date(), (window[1] - timedelta(days=1)).date()
    elif re.search(r'\b20\d{2}\b', q):
        raise ValueError
    else:
        return None
    return day, day


SCHEDULE = re.compile(r'расписани|(?<!\w)пар(?:а|ы|у|е|ой|ах)?\b|аудитори|(?:когда|где|сколько|какие).{0,23}'
                      r'(?:занятия|семинар|лекци)|первая пара|урок|timetable')
WHEN_WHERE = re.compile(r'когда|где|во сколько|какое время|дат[ауые]|числа|what time|when')
LMS_QUERY = re.compile(r'\b(?:smart\s*lms|смарт\s*лмс|lms|лмс|edu\.hse\.ru)\b')


def schedule_answer(reader, q, *, continuation=False, previous_group=None):
    if re.search(r'практ[иу]к|закрыт|задани|дедлайн|домаш|успею|длительност|сдач[аиу]', q) and not re.search(
            r'аудитори|расписание (?:пар|занят)|когда .*пара', q):
        return None
    if (re.search(r'менеджер|по вопросам расписани|пересдач|график учебного|расписание сдачи|расписание дедлайн|'
                  r'wiki|вики|семинар\w* \d+.*(?:pdf|файл)|офис|грамматик|'
                  r'пар[ауые] (?:работ|задач|практикум|задани|домаш)|(?:работ|задач|практикум).*минут', q)
            or reader.focus or LMS_QUERY.search(q)):
        return None
    now = now_moscow()
    try:
        window = day_range(q, now.date())
    except (ValueError, OverflowError):
        if SCHEDULE.search(q):
            return insufficient('Уточни дату расписания в формате ДД.ММ.ГГГГ.')
        return None
    explicit = SCHEDULE.search(q) or continuation
    dated = window and (reader.courses or re.search(r'26[1-7]', q)) and WHEN_WHERE.search(q)
    exam = re.search(r'экзамен|коллоквиум|контрольн', q)
    if not explicit and (not dated or re.search(r'домаш|сдава|контест|срок|дедлайн|дз\b|hw', q)):
        return None
    if re.search(r'объясни|файл|материал|ссылк|конспект|содержани|тема лекции', q):
        return None
    groups = set(re.findall(r'(?<!\d)26[1-7](?!\d)', q))
    audience = group_for(reader.db, reader.uid, q, previous_group if continuation else None)
    if (not audience or len(groups) > 1 or re.search(r'\b(?:групп\w*\s*|бпад\s*)(?!26[1-7]\b)\d{3}', q)
            or re.search(r'(?<!\d)26[1-7][-–‑](?![12]\b)\d+|(?<!\d)26[089](?!\d)', q)):
        return {**insufficient('Для какой группы ПАД показать расписание?'), 'choices': list(GROUPS)}
    base = audience.split('-')[0]
    snap = reader.db.study.snapshot('schedule:' + base)
    data = (snap or {}).get('body')
    ref = cite('Расписание ПАД · ' + base, data['url'] if data else TIMETABLE, snap)
    if not data or snap['error'] or not recent(snap['checked'], 24):
        return insufficient(f'Нет свежего снимка расписания группы {base}. Открой официальный сайт.', [ref])
    next_one = bool(re.search(r'следующ\w* пар|ближайш|следующ\w* (?:лекц|семинар)', q))
    if not window:
        window = now.date(), (date.fromisoformat(data['end']) if next_one or exam else now.date())
    start, end = (d.isoformat() for d in window)
    if start < data['start'] or end > data['end'] or start > end:
        return insufficient(f"Расписание группы {base} проверено только с {data['start']} по {data['end']}.", [ref])
    rows = [r for r in data['lessons'] if start <= r['date'] <= end]
    if reader.courses:
        rows = [r for r in rows if set(mentioned_courses(r['discipline'].replace('_', ' '))) & set(reader.courses)]
    for what, pattern in ((r'коллоквиум', r'коллоквиум'), (r'экзамен', r'экзамен'),
                          (r'контрольн', r'контрольн|рубежный контроль'), (r'семинар', r'семинар'),
                          (r'лекци', r'лекци')):
        if re.search(what, q):
            rows = [r for r in rows if re.search(pattern, r['discipline'] + ' ' + r['kindOfWork'], re.I)]
            break
    if next_one:
        rows = [r for r in rows if r['date'] + 'T' + r['beginLesson'] > now.strftime('%Y-%m-%dT%H:%M')]
    if not rows:
        return insufficient(f'В расписании группы {base} нет подходящих записей за выбранный период.', [ref])
    if next_one or re.search(r'перв\w* пар|последн\w* пар', q):
        first = rows[-1] if 'последн' in q else rows[0]
        rows = [r for r in rows if (r['date'], r['beginLesson']) == (first['date'], first['beginLesson'])]
    lessons = defaultdict(list)
    for r in rows:
        key = (r['date'], r['beginLesson'], r['endLesson'], r['discipline'], r['kindOfWork'])
        details = ', '.join(filter(None, [r['auditorium'], r['building'], r['lecturer']]))
        if details not in lessons[key]:
            lessons[key].append(details)
    scope = f'Расписание БПАД{base} · МСК'
    if '-' in audience:
        scope += f'. Для {audience} доступно общее расписание группы'
    lines = [scope]
    for (day, start_time, end_time, subject, kind), details in list(lessons.items())[:25]:
        label = f"{date.fromisoformat(day):%d.%m.%Y} {start_time}–{end_time} · {subject}"
        lines.append(' · '.join(filter(None, (label, kind, ' / '.join(details)))))
    if len(lessons) > 25:
        lines.append('Показаны первые 25 записей. Полный список по ссылке.')
    if any(len(opts) > 1 for opts in lessons.values()):
        lines.append('Указано несколько вариантов. Распределение по студентам не подтверждено.')
        if re.search(r'лично|именно|моя аудитори|в какой .*мне', q):
            return insufficient('\n'.join(lines), [ref])
    return evidence('\n'.join(lines), [ref], partial=len(lessons) > 25)


def lms_answer(reader, q):
    snap = reader.db.study.snapshot(SMART, reader.uid)
    data = (snap or {}).get('body')
    ref = cite('SmartLMS · мои курсы', LMS + '/my/courses.php', snap)
    if not data or snap['error'] or not recent(snap['checked'], 24):
        return insufficient('Нет свежих данных SmartLMS. Проверь статус входа и синхронизации.', [ref])
    courses = data['courses']
    if reader.courses:
        courses = [c for c in courses if set(mentioned_courses(c['title'])) & set(reader.courses)]
    if re.search(r'оценк|балл|рейтинг|сдал ли|прош[её]л ли|отправил ли', q):
        return insufficient('В календаре SmartLMS нет подтверждения оценки или отправки работы.', [ref])
    if re.search(r'дедлайн|срок|надо сдать|календар|событи|ближайш|предстоящ|когда|закрыва', q):
        rows = data['events']
        if reader.courses:
            rows = [e for e in rows if e['course_id'] in {c['id'] for c in courses}]
        if re.search(r'дедлайн|срок|сдать|закрыва', q):
            rows = [e for e in rows if e['due']]
        if re.search(r'\bтест|quiz', q):
            rows = [e for e in rows if re.search(r'тест|quiz', e['title'], re.I) or '/quiz/' in e['url']]
        now = now_moscow()
        try:
            window = day_range(q, now.date())
        except ValueError:
            return insufficient('Проверь дату в вопросе о SmartLMS.', [ref])
        rows = [e for e in rows if datetime.fromisoformat(e['time']) >= now
                and (not window or window[0] <= date.fromisoformat(e['time'][:10]) <= window[1])]
        rows.sort(key=lambda e: e['time'])
        if not rows:
            return insufficient('В ближайших событиях SmartLMS подходящих записей не найдено.', [ref])
        return evidence('\n'.join(f"{e['subject']} · {e['title']} · {deadline_label(e['time'])}" for e in rows[:15]),
                        [cite(e['title'], e['url'], snap) for e in rows[:15]], partial=len(rows) > 15)
    kinds = next((names for pattern, names in (
        (r'\bтест|quiz', ('quiz',)), (r'задани|домаш|\bдз\b', ('assign',)),
        (r'файл|ресурс|материал|документ|лекци|презентац', ('resource', 'folder', 'book', 'page', 'url')),
        (r'форум|объявлен', ('forum',)), (r'ссылк', ('url',))) if re.search(pattern, q)), None)
    if kinds:
        items = [(c, a) for c in courses if not c.get('stale') for a in c['activities'] if a['kind'] in kinds]
        if not items:
            return insufficient('В проверенных разделах моих курсов таких материалов не нашлось.', [ref])
        lines = ['Тесты SmartLMS' if kinds == ('quiz',) else 'Материалы SmartLMS']
        if len(items) > 20:
            # Provide a full course directory rather than arbitrarily truncating the first course.
            directory = defaultdict(list)
            for course, item in items:
                directory[course['id']].append(item)
            refs = []
            for c in courses:
                if entries := directory.get(c['id']):
                    lines.append(f"{c['title']} · {len(entries)}")
                    refs.append(cite(c['title'], c['url'], snap))
            lines.append(f'Всего элементов — {len(items)}. Уточни предмет, чтобы открыть список.')
            return evidence('\n'.join(lines), refs)
        lines.extend(' · '.join(filter(None, (c['title'], a['title'], a['dates']))) for c, a in items)
        return evidence('\n'.join(lines), [cite(a['title'], a['url'], snap) for _, a in items])
    if not courses or not re.search(r'курс|предмет|дисциплин|записан|что (?:у меня |есть )?в', q):
        return insufficient('Уточни, что проверить в SmartLMS. Доступны курсы, материалы и календарь.', [ref])
    return evidence(f'Мои курсы в SmartLMS ({len(courses)})\n' + '\n'.join(c['title'] for c in courses),
                    [ref, *(cite(c['title'], c['url']) for c in courses[:8])])


PROGRAMME_TOPICS = (
    (r'офис|учебн\w* част|администратор|менеджер\w* (?:программ|по расписани)|копи\w* приказ', 'office'),
    (r'каникул|сесси[ияюе]|праздничн\w* д|график учебного|академическ\w* календар|'
     r'(?:дат[ыа]|начина|начал|конец|конча|заканч|длится|продолжит|когда).*модул|'
     r'модул\w*.*(?:начина|конец|каникул|сессия)|долг\w* за|период\w* пересдач', 'calendar'),
    (r'пересдач|пересда[тм]|академическ\w* задолж', 'retakes'),
    (r'\bелк\b|почт\w* (?:вшэ|студент)|корпоративн\w* почт|@edu\.hse\.ru|первокурсник|'
     r'студенческ\w* билет|читательск\w* билет|пропуск|библиотек|карт\w* москвич|'
     r'справк\w* (?:об обучени|из универ)|стипендиальн\w* карт|яндекс 360', 'freshmen'),
    (r'специализац|траектор|кем (?:буду|можно)|цель программ|трудоустройств|обучение по годам', 'about'),
    (r'\bпми\b|чем (?:отличается|отличаются) пад|\blse\b|отсрочк\w* от|сложно ли учиться на английском', 'faq'),
    (r'восстановлени\w* на|перевестись|перевод\w* (?:на (?:программ|пад)|с друг)', 'transfer'),
    (r'учебн\w* практик|практическ\w* подготовк|прохождени\w* практик', 'practice'),
    (r'\bпад(?:е|а|у)?\b|прикладн\w* анализ\w* данн|dsba', 'programme'),
)
FRESHMEN_TERMS = (
    (r'справк|заказ.*документ', 'справк'), (r'библиотек|читательск', 'читательск'),
    (r'москвич', 'москвича'), (r'пропуск|студенческ\w* билет', 'студенческий билет'),
    (r'стипендиальн\w* карт', 'стипендиальн'), (r'елк|личн\w* кабинет', 'елк'),
    (r'почт|домен|яндекс', 'почт'),
)


def _office(q, sections):
    if re.search(r'администратор', q):
        ordinal = re.search(r'\b(\d+|перв\w*|втор\w*|трет\w*|четв[её]рт\w*)(?:-?(?:го|й|ого))?\s+курс', q)
        wanted = None
        if ordinal:
            wanted = ordinal[1] if ordinal[1].isdigit() else str(1 + ('перв', 'втор', 'трет', 'четв').index(ordinal[1][:4]))
        return [s for s in sections if re.search('администратор', s['text'], re.I)
                and (not wanted or re.search(r'\b' + wanted + r'\b', s['text']))
                and ('@' in s['text'] or 'сотрудник' in s['title'].casefold())]
    if re.search(r'приказ|документ|заказ|передать|забрать|посещени|записаться|визит', q):
        target = r'документ|приказ|визит|получение|посещение'
    elif 'расписан' in q:
        target = 'менеджер по расписанию'
    elif 'менеджер' in q:
        target = 'менеджер программы'
    elif re.search(r'при[её]м|работа[ею]т|час|перерыв|дни|выходн|открыт|закрыт|когда', q):
        target = 'при[её]мные часы|перерыв'
    elif re.search(r'где|кабинет|адрес|корпус|найти|находится|как пройти', q):
        target = 'по адресу|мы находимся'
    elif re.search('связа|контакт|написать|email|почт|телефон', q):
        target = '@'
    else:
        target = 'по адресу|при[её]мные часы'
    return [s for s in sections if re.search(target, s['text'], re.I)]


def _calendar(q, sections):
    if re.search(r'пересда|задолж|долг', q):
        return [s for s in sections if 'пересдач' in s['title'].casefold()]
    if re.search(r'каникул|празднич', q):
        season = re.search('зимн|летн|весенн|осенн|празднич', q)
        return [s for s in sections if (season[0] if season else 'каникул') in s['title'].casefold()]
    requested = period(q)
    numbers = set(requested[1]) if requested and requested[0] == 'module' else set()
    if not numbers and 'зимн' in q and 'сесси' in q:
        numbers = {'2'}
    return [s for s in sections if 'модул' in s['title'].casefold()
            and (not numbers or s['title'].split('-')[0] in numbers)]


def keyword_score(text, q):
    stop = ('сколько', 'когда', 'котор', 'како', 'каки', 'кака', 'покаж', 'подскаж', 'найди', 'расскаж',
            'меня', 'моей', 'моих', 'можно', 'нужно', 'будет', 'учебн', 'пад', 'вшэ', 'студент', 'програм')
    stems = {w[:6] for w in re.findall(r'[а-яёa-z]{3,}', q) if not w.startswith(stop)}
    return sum(1 for w in stems if w in text.casefold().replace('ё', 'е'))


def programme_answer(reader, q):
    if re.search(r'\b(?:wiki|вики)\b', q) or LMS_QUERY.search(q):
        return None
    key = next((key for pattern, key in PROGRAMME_TOPICS if re.search(pattern, q)), None)
    if not key or (reader.courses and key in ('programme', 'calendar', 'retakes')
                   and re.search(r'вес|контрольн|итог|оценк|балл|экзамен|лекци|процент|формул|дедлайн|задани', q)):
        return None
    if key == 'programme' and not re.search(r'лет|длит|язык|сколько уч|форм[аы]|платн|иностран|аккредит', q):
        return None
    snap = reader.db.study.snapshot('pad:' + key)
    data = (snap or {}).get('body')
    if not data or snap['error'] or not recent(snap['checked'], 24 * 7):
        return insufficient('Нет свежей копии страницы ПАД.', [cite('Сайт программы ПАД', BASE + PAGES[key], snap)])
    ref = cite(data['title'], data['url'], snap)
    sections = data['sections']
    if key == 'office':
        sections = _office(q, sections)
    elif key == 'calendar':
        if re.search(r'\b(?:202[0-5]|202[89]|203\d)\b', q):
            return insufficient('График проверен только на 2026/27 учебный год.', [ref])
        sections = _calendar(q, sections)
    elif key == 'freshmen':
        match = next((t for pattern, t in FRESHMEN_TERMS if re.search(pattern, q)), None)
        if match:
            sections = [s for s in sections if match in s['title'].casefold()]
        else:
            return evidence('Памятка первокурсника ПАД\n' + '\n'.join(dict.fromkeys(s['title'] for s in sections)), [ref])
    elif key == 'retakes':
        target = (r'попытк|удовлетворительн|комисси' if re.search(r'попытк|комисси|сколько раз', q)
                  else r'запись|записаться|шаг \d')
        sections = [s for s in sections if re.search(target, s['text'], re.I)]
    elif key == 'about' and re.search(r'специализац|траектор', q):
        sections = [s for s in sections if re.search('специализац', s['text'][:75], re.I)]
    elif key != 'programme':
        ranked = [(3 * keyword_score(s['title'], q) + 2 * keyword_score(s['text'][:75], q)
                   + keyword_score(s['text'], q), s) for s in sections]
        best = max((score for score, _ in ranked), default=0)
        sections = [s for score, s in ranked if score == best and score > 0][:2]
    if not sections:
        return insufficient('На странице ПАД нет подтверждения для этого вопроса.', [ref])
    refs = [ref]
    registration = key == 'retakes' and 'запис' in q
    for s in sections:
        for link in s.get('links', []):
            if registration and not re.search('запис|пересдач', link['title'], re.I):
                continue
            if link not in refs and len(refs) < 5:
                refs.append(link)
    lines = []
    for s in sections:
        text = s['text']
        if key == 'calendar' and 'модул' in s['title'].casefold() and text.count(' | ') == 2:
            module, classes, exams = text.split(' | ')
            text = f'{module} · занятия {classes}, сессия {exams}.'
        if key == 'office' and len(text) > 700:
            text = text.split('Передача документов')[0] if re.search('получ|заказ|копи', q) else text
        if registration:
            if 'Шаг 2' not in text:
                continue
            text = text.split('Сколько попыток')[0]
        if key == 'retakes' and 'Сколько попыток' in text and re.search('попытк|комисси|сколько раз', q):
            text = 'Сколько попыток' + text.split('Сколько попыток', 1)[1]
        if key == 'freshmen' and len(text) > 560:
            sentences = re.split(r'(?<=[.!?])\s+(?=[А-ЯЁA-Z])', text)
            text = ' '.join(sentences[:4]) if len(sentences) > 1 else text
        lines.append(text.rstrip(' |'))
    if not lines:
        return insufficient('Порядок не подтверждён в текущей редакции.', [ref])
    if registration and len(refs) == 1:
        lines.append('Прямой ссылки на форму записи в этом разделе нет. Проверь обновления на странице ПАД.')
        return evidence('\n\n'.join(lines), refs, partial=True)
    return evidence('\n\n'.join(lines), refs)
