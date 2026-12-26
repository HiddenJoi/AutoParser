"""Grounded answers for the HSE programme, timetable and the owner's SmartLMS."""
import re
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import urljoin

from .answer_format import answer_payload
from .assistant_lookup import ASSIGNMENT, available_minutes, calendar_window
from .catalog import GROUPS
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


def unknown_subject(q):
    """Do not silently drop a course constraint or substitute the topic of an earlier turn."""
    if mentioned_courses(q) and len(re.findall(r'\bпо\b', q)) <= 1:
        return False
    for match in re.finditer(r'\bпо\s+(?:(?:предмету|курсу|дисциплине)\s+)?([а-яёa-z]{3,})', q):
        phrase = q[match.start():].split()[:5]
        if mentioned_courses(' '.join(phrase)):
            continue
        if re.fullmatch(r'wiki|вики|pdf|файл\w*|документ\w*|ссылк\w*|дропбокс\w*|dropbox|'
                        r'сайт\w*|данным|расписанию|календарю|времени|дат\w*|всем|групп\w*|бпад|москве|'
                        r'срок\w*|дедлайн\w*|приоритет\w*|длительност\w*|срочности|ближайш\w*|скорости|'
                        r'предметам|курсам|дисциплинам|модулям|учебн\w*|дням|порядку|таблиц\w*|'
                        r'ним|ней|нему|нам|чему|котор\w*|указанн\w*|'
                        r'этим|своим|нашим|нашему|моему|предмету|курсу|дисциплине|плану|списку|очереди|'
                        r'сегодня|завтра|послезавтра|вчера|воскресенье|конец|конца|нынешн\w*|текущ\w*|'
                        r'лекци\w*|семинар\w*|парам|работ\w*|задани\w*|домашк\w*|контест\w*|лаб\w*|'
                        r'каким|какой|моим|моей|этому|этой|самому|самой|понедельник\w*|вторник\w*|'
                        r'сред[уяы]|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*', match[1]):
            continue
        # A plural list, pronoun or a time qualifier after «по» is not a singular course name.
        if match[1].endswith(('ам', 'ям', 'им', 'ым')):
            continue
        if (match[1].endswith(('е', 'у', 'ю', 'и', 'ому', 'ему', 'ей', 'ой')) or match[1].isascii()
                or re.match(r'по (?:предмету|курсу|дисциплине) ', ' '.join(phrase))):
            return True
    return False


MONTHS = ('январ[ьеяю]', 'феврал[ьеяю]', 'март[аеу]?', 'апрел[ьеяю]', 'ма[яйею]', 'июн[ьеяю]', 'июл[ьеяю]',
          'август[аеу]?', 'сентябр[ьеяю]', 'октябр[ьеяю]', 'ноябр[ьеяю]', 'декабр[ьеяю]')
MONTH = '(?:' + '|'.join(MONTHS) + ')'
WEEK = ('понедельник', 'вторник', 'сред[уаы]', 'четверг', 'пятниц', 'суббот', 'воскресень')
EXPLICIT_DATE = re.compile(
    r'(?<!\d)(?:(?P<iso>20\d\d-\d\d-\d\d)|(?P<day>\d{1,2})'
    r'(?:[./](?P<month>\d{1,2})(?:[./](?P<year>20\d\d|\d\d))?|\s+(?P<name>' + MONTH +
    r')(?:\s+(?P<full_year>20\d\d))?))\b')


def month_number(name):
    return next(i for i, pattern in enumerate(MONTHS, 1) if re.fullmatch(pattern, name))


def _fixed_date(match):
    if match['iso']:
        return date.fromisoformat(match['iso'])
    month = int(match['month']) if match['month'] else month_number(match['name'])
    year = int(match['year'] or match['full_year'] or (2026 + (month < 9)))
    return date(year + (2000 if year < 100 else 0), month, int(match['day']))


def day_range(q, today):
    """Inclusive Moscow dates in 2026/27. Reject ambiguous spans instead of dropping a bound."""
    dates = list(EXPLICIT_DATE.finditer(q))
    if len(dates) > 2:
        raise ValueError
    if len(dates) == 2:
        first, last = dates
        if not re.fullmatch(r'\s*(?:-|–|—|по)\s*', q[first.end():last.start()]):
            raise ValueError
        start, end = _fixed_date(first), _fixed_date(last)
        if start > end:
            raise ValueError
        return start, end
    if dates:
        match = dates[0]
        day = _fixed_date(match)
        if start := re.search(r'(?<![-\d])(\d{1,2})\s*(?:по|[-–—])\s*$', q[:match.start()]):
            first = day.replace(day=int(start[1]))
            if first > day:
                raise ValueError
            return first, day
        if re.search(r'\b(?:до|по|с)\s*$', q[:match.start()]) or re.match(r'\s*(?:по|до)\s+\d', q[match.end():]):
            raise ValueError
        if any(i != day.weekday() and re.search(r'\b' + name, q) for i, name in enumerate(WEEK)):
            raise ValueError
        return day, day
    if match := re.search(r'\b(' + MONTH + r')\b(?:\s+(20\d{2}))?', q):
        if len(re.findall(r'\b' + MONTH + r'\b', q)) > 1:
            raise ValueError
        month = month_number(match[1])
        year = int(match[2]) if match[2] else 2026 + (month < 9)
        return date(year, month, 1), date(year, month, monthrange(year, month)[1])
    if re.search(r'\b20\d{2}\b|(?<!\d)\d{1,2}[-./]\d{1,2}[-./]\d', q):
        raise ValueError
    if re.search(r'\bсегодня и завтра\b', q):
        return today, today + timedelta(days=1)
    if re.search(r'\b(?:на |в )?(?:эти\w* |ближайши\w* |следующ\w* |прошл\w* )?выходн(?:ые|ых)\b', q):
        offset = 7 if 'следующ' in q else -7 if 'прошл' in q else 0
        saturday = today + timedelta(days=5 - today.weekday() + offset)
        return saturday, saturday + timedelta(days=1)
    if re.search(r'\bчерез\s+\d+\s+(?:день|дн)', q):
        offset = int(re.search(r'\bчерез\s+(\d+)', q)[1])
        day = today + timedelta(days=offset)
        return day, day
    weekdays = [i for i, word in enumerate(WEEK) if re.search(r'\b' + word, q)]
    if len(weekdays) > 1:
        raise ValueError
    if weekdays:
        if re.search(r'следующ|прошл|предыдущ|на этой недел', q):
            week = 7 if 'следующ' in q else -7 if re.search('прошл|предыдущ', q) else 0
            day = today + timedelta(days=weekdays[0] - today.weekday() + week)
        else:
            day = today + timedelta(days=(weekdays[0] - today.weekday()) % 7)
        return day, day
    if window := calendar_window(q):
        return window[0].date(), (window[1] - timedelta(days=1)).date()
    remaining = re.sub(r'\b(?:в какие дни|по каким дням) недели\b', '', q)
    if re.search(r'\b(?:позавчера|недел\w*|месяц\w*|выходн\w*|через|зимой|осенью|весной|летом)\b', remaining):
        raise ValueError
    return None


SCHEDULE = re.compile(r'расписани|(?<!\w)пар(?:а|ы|у|е|ой|ах)?\b|аудитори|урок|timetable|'
                      r'(?:когда|где|сколько|какие|каким дням|есть ли|ближайш|следующ|первая|последняя).{0,35}'
                      r'(?:заняти[еяй]|семинар|лекци)|(?:до|со?|во) скольк\w* (?:мы )?учимся')
WHEN_WHERE = re.compile(r'когда|где|во сколько|какое время|дат[ауые]|числа|what time|when')
LMS_QUERY = re.compile(r'\b(?:smart\s*lms|смарт\s*лмс|lms|лмс|edu\.hse\.ru)\b')
BREAK = re.compile(r'\b(после|перед|до)\s+(?:(зимн|весенн|летн|осенн)\w*\s+)?каникул')


def break_boundary(reader, match, today):
    """Derive a boundary only from a single unambiguous date range in the academic calendar."""
    calendar = reader.db.study.snapshot('pad:calendar')
    if not calendar or calendar['error'] or not recent(calendar['checked'], 24 * 7):
        return None, None
    data = calendar['body']
    ref = cite(data['title'], data['url'], calendar)
    periods = []
    for row in data['sections']:
        title = row['title'].casefold()
        if 'каникул' not in title or match[2] and match[2] not in title:
            continue
        try:
            window = day_range(row['text'].casefold(), today)
        except ValueError:
            continue
        if window and (match[2] or window[1] >= today):
            periods.append(window)
    if not periods or match[2] and len(periods) != 1:
        return None, ref
    start, end = min(periods)
    return (end + timedelta(days=1) if match[1] == 'после' else start - timedelta(days=1)), ref


def schedule_answer(reader, q, *, continuation=False, previous_group=None):
    if available_minutes(q) and (ASSIGNMENT.search(q) or re.search(r'успе|окно|свободн|план', q)):
        return None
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
    weekdays = re.search(r'в какие дни|по каким дням', q)
    explicit = (SCHEDULE.search(q) or continuation or weekdays and reader.courses
                or window and re.search(r'\b(?:лекци[ияю]|семинар[ыа]?|заняти[ея])\b', q))
    dated = window and (reader.courses or re.search(r'26[1-7]', q)) and WHEN_WHERE.search(q)
    exam = re.search(r'экзамен|коллоквиум|контрольн', q)
    if not explicit and (not dated or re.search(r'домаш|сдава|контест|срок|дедлайн|дз\b|hw', q)):
        return None
    if re.search(r'объясни|файл|материал|ссылк|конспект|содержани|тема лекции|запис[ьи]|видеолекц', q):
        return None
    if unknown_subject(q):
        return insufficient('Не удалось определить предмет для расписания. Укажи название курса ПАД.')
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
    refs = [ref]
    next_one = bool(re.search(r'ближайш|следующ\w* (?:у (?:меня|нас) )?(?:пар|лекц|семинар|заняти)', q))
    last_one = bool(re.search(r'последн\w* (?:пар|лекц|семинар|заняти)|до скольки|законч|кончатся', q))
    first_one = bool(re.search(r'перв\w* (?:пар|лекц|семинар|заняти)|со скольки', q))
    if boundary_query := BREAK.search(q):
        boundary, calendar_ref = break_boundary(reader, boundary_query, now.date())
        if calendar_ref:
            refs.append(calendar_ref)
        if not boundary or window or not data['start'] <= boundary.isoformat() <= data['end']:
            return insufficient('Не удалось подтвердить расписание на границе каникул. Уточни дату.', refs)
        if boundary_query[1] == 'после':
            window = boundary, date.fromisoformat(data['end'])
            if not first_one and not next_one:
                return insufficient('Уточни, за какие даты нужны пары после каникул.', refs)
        else:
            window = date.fromisoformat(data['start']), boundary
            if not last_one:
                return insufficient('Уточни, за какие даты нужны пары перед каникулами.', refs)
    if weekdays and not window:
        window = now.date(), date.fromisoformat(data['end'])
    if not window:
        window = now.date(), (date.fromisoformat(data['end']) if next_one or exam else now.date())
    start, end = (d.isoformat() for d in window)
    if end < data['start'] or start > data['end'] or start > end:
        return insufficient(f"Расписание группы {base} проверено только с {data['start']} по {data['end']}.", [ref])
    incomplete = start < data['start'] or end > data['end']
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
        return insufficient(f'В расписании группы {base} нет подходящих записей за выбранный период.', refs)
    if next_one or first_one or last_one:
        if (last_one and end > data['end']) or (not last_one and start < data['start']):
            return insufficient('Снимок расписания не охватывает нужную границу периода.', refs)
        time_field = 'endLesson' if last_one else 'beginLesson'
        point = (max if last_one else min)((r['date'], r[time_field]) for r in rows)
        rows = [r for r in rows if (r['date'], r[time_field]) == point]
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
    if weekdays:
        names = ('пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс')
        indices = sorted({date.fromisoformat(r['date']).weekday() for r in rows})
        lines.append(f'За период с {max(start, data["start"])} по {min(end, data["end"])} · '
                     + ', '.join(names[i] for i in indices))
    if incomplete:
        lines.append(f"Часть периода вне снимка. Проверено с {max(start, data['start'])} по {min(end, data['end'])}.")
    for (day, start_time, end_time, subject, kind), details in list(lessons.items())[:25]:
        label = f"{date.fromisoformat(day):%d.%m.%Y} {start_time}–{end_time} · {subject}"
        lines.append(' · '.join(filter(None, (label, kind, ' / '.join(details)))))
    if len(lessons) > 25:
        lines.append('Показаны первые 25 записей. Полный список по ссылке.')
    if any(len(opts) > 1 for opts in lessons.values()):
        lines.append('Указано несколько вариантов. Распределение по студентам не подтверждено.')
        if re.search(r'лично|именно|моя аудитори|в какой .*мне|куда мне|(?:где|в как\w+ аудитории) я\b', q):
            return insufficient('\n'.join(lines), refs)
    return evidence('\n'.join(lines), refs, partial=incomplete or len(lessons) > 25)


def lms_answer(reader, q):
    if re.search(r'войти|зайти|вход[ауе]?\b|авториз|логин|не пускает|подключи|техподдерж|что такое|зачем нужен|'
                 r'восстанов\w* (?:доступ|пароль)|не открывается|забыл\w* пароль', q):
        return public_help(reader, q, 'lmshelp')
    snap = reader.db.study.snapshot(SMART, reader.uid)
    data = (snap or {}).get('body')
    ref = cite('SmartLMS · мои курсы', LMS + '/my/courses.php', snap)
    if not data or snap['error'] or not recent(snap['checked'], 24):
        return insufficient('Нет свежих данных SmartLMS. Проверь статус входа и синхронизации.', [ref])
    courses = data['courses']
    if re.search(r'одногрупп|чуж\w* аккаунт|для (?:групп\w* )?26[1-7]|(?:у|в) групп\w* 26[1-7]', q):
        return insufficient('В SmartLMS доступны только записи подключённого аккаунта.', [ref])
    if re.search(r'\bпо\s+[а-яa-z]{3,}', q) and not reader.courses and not re.search(
            r'по (?:курсам|предметам|дисциплинам|срокам|дате|времени|порядку|группам)', q):
        return insufficient('Уточни предмет или укажи название в кавычках для поиска в SmartLMS.', [ref])
    if reader.courses:
        courses = [c for c in courses if set(mentioned_courses(c['title'])) & set(reader.courses)]
    quoted = re.search(r'[«"“]([^»"”]{2,130})[»"”]', q)
    number = re.search(r'\b(?:тест\w*|quiz|модул\w*|лекци\w*|задани\w*|дз|hw|lab|курс\w*)\s*(?:№|#)?\s*(\d{1,5}[a-z]?)\b', q)

    def matches(title, subject=''):
        if quoted and quoted[1] not in (title + ' ' + subject).casefold():
            return False
        return not number or bool(re.search(r'(?<!\d)0*' + re.escape(number[1]) + r'(?!\w)', title.casefold()))

    if re.search(r'оценк|балл|рейтинг|сдал ли|прош[её]л ли|отправил ли|сколько попыток осталось|не сдал', q):
        return insufficient('В календаре SmartLMS нет подтверждения оценки или отправки работы.', [ref])
    if re.search(r'дедлайн|срок|надо сдать|календар|событи|ближайш|предстоящ|когда|закрыва', q):
        rows = [e for e in data['events'] if matches(e['title'], e['subject'])]
        if reader.courses:
            rows = [e for e in rows if e['course_id'] in {c['id'] for c in courses}]
        if re.search(r'дедлайн|срок|сдать|закрыва', q):
            rows = [e for e in rows if e['due']]
        if re.search(r'\bтест|quiz', q):
            rows = [e for e in rows if re.search(r'тест|quiz', e['title'], re.I) or '/quiz/' in e['url']]
        now = now_moscow()
        try:
            window = day_range(q, now.date())
        except (ValueError, OverflowError):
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
    describe = re.search(r'описани|услови|требовани|что (?:нужно|требуется) (?:сделать|выполнить)|что написано', q)
    if kinds or describe or quoted and 'курс' not in q:
        items = [(c, a) for c in courses if not c.get('stale') for a in c['activities']
                 if (not kinds or a['kind'] in kinds) and matches(a['title'])]
        if not items:
            return insufficient('В проверенных разделах моих курсов таких материалов не нашлось.', [ref])
        if describe:
            if len(items) != 1:
                return insufficient('Уточни название материала в кавычках. Нашлось несколько вариантов.',
                                    [cite(a['title'], a['url'], snap) for _, a in items[:8]])
            course, item = items[0]
            link = cite(item['title'], item['url'], snap)
            if not item.get('text'):
                return insufficient('На странице курса нет текста описания. Проверь сам материал в SmartLMS.', [link])
            return evidence('\n'.join(filter(None, (course['title'], item.get('section'), item['title'],
                                                     item['text'], item['dates']))), [link],
                            partial=len(item['text']) >= 2400)
        incomplete = any(c.get('stale') for c in courses)
        lines = ['Тесты SmartLMS' if kinds == ('quiz',) else 'Материалы SmartLMS']
        if incomplete:
            lines.append('Не все курсы удалось обновить. Показаны только проверенные разделы.')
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
            return evidence('\n'.join(lines), refs, partial=incomplete)
        lines.extend(' · '.join(filter(None, (c['title'], a['title'], a['dates']))) for c, a in items)
        if 'сколько' in q:
            lines.append(f'Всего элементов — {len(items)}.')
        return evidence('\n'.join(lines), [cite(a['title'], a['url'], snap) for _, a in items], partial=incomplete)
    courses = [c for c in courses if matches(c['title'])]
    if not courses or not re.search(r'курс|предмет|дисциплин|записан|что (?:у меня |есть )?в', q):
        return insufficient('Уточни, что проверить в SmartLMS. Доступны курсы, материалы и календарь.', [ref])
    return evidence(f'Мои курсы в SmartLMS ({len(courses)})\n' + '\n'.join(c['title'] for c in courses),
                    [ref, *(cite(c['title'], c['url']) for c in courses[:8])])


PROGRAMME_TOPICS = (
    (r'офис|учебн\w* част|администратор|менеджер\w* (?:программ|пад|по расписани)|копи\w* приказ|'
     r'к(?:ому|уда) (?:на)?писать.*расписани|кто .*отвечает за расписани', 'office'),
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
                and (not wanted or re.search(r'\b' + wanted + r'\b', s['text'].casefold().partition('курс')[0]))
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
    elif re.search(r'^(?:покажи |расскажи про )?(?:учебный )?офис(?: пад)?[.?! ]*$', q):
        target = 'по адресу|при[её]мные часы'
    else:
        return []
    return [s for s in sections if re.search(target, s['text'], re.I)]


def public_help(reader, q, key):
    """Keep student support instructions separate from the owner's authenticated data."""
    refs = []

    def sections(source):
        snap = reader.db.study.snapshot('pad:' + source)
        if not snap or not snap['body'] or snap['error'] or not recent(snap['checked'], 24 * 7):
            return []
        data = snap['body']
        refs.append(cite(data['title'], data['url'], snap))
        return data['sections']

    rows = sections(key)
    if not rows:
        return insufficient('Нет свежей копии инструкции ВШЭ.', [cite('ВШЭ', urljoin(BASE, PAGES[key]))])
    partial = False
    if key == 'lmshelp':
        rows = [s for s in rows if 'smartlms' in s['title'].casefold()]
        if not re.search('что такое|зачем нужен', q):
            rows = [s for s in rows if re.search('авторизац|подключени', s['text'], re.I)]
        refs.append(cite('Войти в SmartLMS', LMS + '/'))
    elif key == 'start':
        rows = [s for s in rows if 'билет-пропуск' in s['title'].casefold()
                and re.search('инструкц|менеджер', s['text'], re.I)]
    else:
        if re.search(r'утер|потер|полом|слом|неисправ|дубликат|восстанов|перестал работа', q):
            pattern = r'при утере|изготовления дубликата'
        elif 'разов' in q:
            pattern = 'разовые пропуска'
        elif re.search('действу|все здания|все корпуса', q):
            pattern = 'пропуска действуют'
        elif re.search(r'продл|общежити|магистратур', q):
            pattern = 'продлить'
        elif re.search(r'получ|забра|выда[дчт]|оформи|первокурсник|когда|где', q):
            pattern = r'бакалавриата.*является пропуском'
        else:
            pattern = r'(?!)'
        rows = [s for s in rows if re.search(pattern, s['text'], re.I)]
        if any('уточняйте' in s['text'].casefold() for s in rows):
            rows += [s for s in sections('start') if 'билет-пропуск' in s['title'].casefold()
                     and 'менеджер' in s['text'].casefold()]
            for entry in sections('freshmen'):
                if 'билет/пропуск' in entry['title'].casefold():
                    # The programme page lists the profile checks required before the card is issued.
                    instruction = re.search(r'Для корректного формирования.+', entry['text'])
                    if instruction:
                        rows.append({**entry, 'text': instruction[0]})
            rows += _office('администратор первого курса', sections('office'))
            partial = bool(re.search(r'кабинет|точно|адрес|конкретн|где|дат[ау]|когда|во сколько', q))
    if not rows:
        return insufficient('В инструкции ВШЭ нет подтверждения для этого вопроса.', refs)
    for row in rows:
        for link in row.get('links', []):
            if len(refs) < 8 and all(link['url'] != ref['url'] for ref in refs):
                refs.append(link)
    text = '\n\n'.join(dict.fromkeys(s['text'] for s in rows))
    if partial:
        text += '\n\nТочное место и дату выдачи по этим страницам подтвердить не могу.'
    return evidence(text, refs, partial=partial)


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
    if BREAK.search(q) and SCHEDULE.search(q):
        return None
    if re.search(r'пропуск\w* (?:пар|заняти|семинар|лекци|контрольн|экзамен)|пропуска(?:ю|ть|л[аи]?)\b', q):
        return None
    if re.search(r'\bпропуск(?:а|у|ом|е|и|ов)?\b', q) and not re.search(r'электронн\w* студенческ', q):
        return public_help(reader, q, 'pass')
    if 'студенческ' in q and re.search(r'забра|выда[дчт]|вручен|физическ|пластиков', q):
        return public_help(reader, q + ' получить пропуск', 'pass')
    if 'студенческ' in q and re.search(r'карточк|яучусь|istudy', q):
        return public_help(reader, q, 'start')
    key = next((key for pattern, key in PROGRAMME_TOPICS if re.search(pattern, q)), None)
    if not key or (reader.courses and key in ('programme', 'calendar', 'retakes')
                   and re.search(r'вес|контрольн|итог|оценк|балл|экзамен|лекци|процент|формул|дедлайн|задани', q)):
        return None
    if key == 'programme' and not re.search(r'лет|длит|язык|сколько уч|форм[аы]|платн|иностран|аккредит', q):
        return None
    if re.search(r'петербург|питер|нижн\w* новгород|перм[ьи]', q):
        return insufficient('Проверены сведения о московской программе ПАД.', [cite('ПАД · Москва', BASE)])
    snap = reader.db.study.snapshot('pad:' + key)
    data = (snap or {}).get('body')
    if not data or snap['error'] or not recent(snap['checked'], 24 * 7):
        return insufficient('Нет свежей копии страницы ПАД.', [cite('Сайт программы ПАД', urljoin(BASE, PAGES[key]), snap)])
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
    process = False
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
            steps = text.partition('КАК ЗАПИСАТЬСЯ НА ПЕРЕСДАЧУ?')[2].partition('ЕСЛИ Я')[0].strip()
            if not steps and 'Шаг 2' not in text:
                continue
            contact = text.partition('Шаг 2')[2].partition('Сколько попыток')[0].lstrip(': ')
            text = '\n'.join(filter(None, (contact, steps)))
            process |= bool(steps)
        if key == 'retakes' and 'Сколько попыток' in text and re.search('попытк|комисси|сколько раз', q):
            text = 'Сколько попыток' + text.split('Сколько попыток', 1)[1].split('КАК ЗАПИСАТЬСЯ')[0]
        if key == 'freshmen' and len(text) > 560:
            sentences = re.split(r'(?<=[.!?])\s+(?=[А-ЯЁA-Z])', text)
            text = ' '.join(sentences[:4]) if len(sentences) > 1 else text
        lines.append(text.rstrip(' |'))
    if not lines:
        return insufficient('Порядок не подтверждён в текущей редакции.', [ref])
    if registration and len(refs) == 1:
        lines.append('Прямой ссылки на форму записи в этом разделе нет. Проверь обновления на странице ПАД.')
        if re.search('ссылк|открой|кинь', q):
            return insufficient('\n\n'.join(lines), refs)
        return evidence('\n\n'.join(lines), refs, partial=not process)
    if key == 'freshmen' and 'пропуск' in q and re.search(r'где|забра|куда|кабинет', q):
        if not re.search('адрес выдачи|кабинет|корпус', ' '.join(lines), re.I):
            lines.append('Место выдачи физического пропуска по этой памятке подтвердить не могу.')
            return evidence('\n\n'.join(lines), refs, partial=True)
    return evidence('\n\n'.join(lines), refs)
