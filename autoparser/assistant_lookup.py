import re
from datetime import datetime, timedelta

from .academic import item_course
from .catalog import CATALOG
from .model import deadline_label, now_moscow
from .wiki_reference import ALIASES, mentioned_courses


def calendar_window(query, *, history=False):
    """Return Moscow [start, end) boundaries explicitly requested in the question."""
    now = now_moscow()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    query = query.casefold()
    # A single turn can ask for yesterday's changes and tomorrow's deadlines.
    clauses = re.split(r'[?;.!]|,?\s+(?:и|а)\s+', query)
    changes = [part for part in clauses if re.search(r'измен|перен[ое]|пропуст|истори', part)]
    deadlines = [part for part in clauses if part not in changes and re.search(r'задани|работ|срок|дедлайн|сда[тв]', part)]
    if changes and deadlines:
        query = ' '.join(changes if history else deadlines)
    days = timedelta(days=1)
    for pattern, offset in ((r'\b(?:сегодня|today)\b', 0), (r'\b(?:вчера|yesterday)\b', -1),
                            (r'\b(?:завтра|tomorrow)\b', 1), (r'\bпослезавтра\b', 2)):
        if re.search(pattern, query, re.I):
            return today + offset * days, today + (offset + 1) * days
    week = re.search(r'\b(эт\w*|текущ\w*|прошл\w*|предыдущ\w*|следующ\w*)\s+недел\w*', query, re.I)
    if week:
        monday = today - today.weekday() * days
        if week[1].startswith(('прошл', 'предыдущ')):
            monday -= 7 * days
        elif week[1].startswith('следующ'):
            monday += 7 * days
        return monday, monday + 7 * days
    count = re.search(r'\b(?:за|на|в)\s+(?:(?:последни[ех]|ближайши[ех]|следующие)\s+)?'
                      r'(\d{1,3}|два|две|три|четыре|пять|семь)\s+(?:дн[яе]\w*|день)\b', query, re.I)
    if count:
        words = {'два': 2, 'две': 2, 'три': 3, 'четыре': 4, 'пять': 5, 'семь': 7}
        length = int(count[1]) if count[1].isdigit() else words[count[1].casefold()]
    elif re.search(r'\b(?:за|на)\s+неделю\b', query, re.I):
        length = 7
    else:
        return None
    return (now - length * days, None) if history else (today, today + length * days)


def deadline_window(items, window):
    if not window:
        return items
    start, end = (d.date().isoformat() for d in window)
    return [item for item in items if item['deadline'] and start <= item['deadline'][:10] < end]


def available_minutes(query):
    """Only explicit durations are planning windows. A word like «сейчас» is not a request for an hour."""
    minutes = re.search(r'\b(\d{1,4})\s*(?:минут\w*|мин)\b', query)
    if re.search(r'\b(?:полтор[аы]\s+час|час\s+с\s+половиной)', query):
        return 90
    if re.search(r'\bпол(?:овин[ау]\s+|[- ]?)час[а-я]*\b', query):
        return 30
    hours = re.search(r'\b(\d{1,2}|один|два|три|четыре)\s*(?:час(?:а|ов)?|ч)\b', query)
    total = int(minutes[1]) if minutes else 0
    if hours:
        words = ('один', 'два', 'три', 'четыре')
        total += 60 * (int(hours[1]) if hours[1].isdigit() else words.index(hours[1]) + 1)
    elif re.search(r'\b(?:есть|свободен|свободные?|свободный|за|на|целый|окно в|в)\s+час\b|'
                   r'\b(?:до|меньше|не больше|не дольше) часа\b', query):
        total += 60
    return total if 0 < total <= 1440 else None


BY_TIME = re.compile(r'коро(?:тк|че)|быстрее|быстр\w* (?:задач|работ)|меньше времени|меньш\w*|'
                     r'недолг|минимальн\w* длительност|кратчайш|сам\w* быстр|по длительности|'
                     r'наименее трудо[её]м|меньше всего|затрат\w* времени|сравни.*по времени')
BY_DATE = re.compile(r'ближе|ближайш|сам\w* близк|раньше|сначала|сперва|перв\w* сда|перв\w* по (?:срок|календар)|срочн|'
                     r'ближ\w* срок|горит|приоритет|перв\w* (?:дедлайн|срок)|по срок|с чего (?:лучше |мне )?начать|'
                     r'за что (?:мне )?взяться|скорее сда|кратчайш\w* срок|в первую очередь|скорее всего сдавать')
ASSIGNMENT = re.compile(r'работ|практикум|\bдз\b|задани|домаш|задач|сдавать|сдать|срок|дедлайн|'
                        r'успею|успеть|закрыть|выбра[тл]|поместит|из них|улож|возьм|взять|сдела|'
                        r'с чего (?:лучше |мне )?начать|чем занят|свободн\w* окн|влез|умест|занимает|займ[её]т')


def prioritizing(query):
    return bool(BY_TIME.search(query) or BY_DATE.search(query) or available_minutes(query)
                or re.search(r'из них|успею|выбра[тл]|поместит', query))


def mentions_title(title, query):
    """Keep number boundaries and recognize simple case endings when comparing two named tasks."""
    title = title.strip().casefold().replace('ё', 'е')
    if not title:
        return False
    pattern = re.escape(title)
    if re.search(r'[а-я]{5,}[ая]$', title):
        pattern = re.escape(title[:-1]) + (r'(?:а|у|е|ы|и|ой)' if title[-1] == 'а' else r'(?:я|ю|и|ей)')
    return bool(re.search(r'(?<!\w)' + pattern + r'(?!\w)', query.casefold().replace('ё', 'е')))


def local_answer(database, sources, user_id, personal_owner_id, question, target):
    state = database.academic
    query = question.casefold().strip()
    items = state.items(user_id)
    courses = set(mentioned_courses(query))
    if courses:
        items = [item for item in items if item_course(item) in courses]
    items = deadline_window(items, calendar_window(query))
    by_time, by_date = BY_TIME.search(query), BY_DATE.search(query)
    limit = available_minutes(query)
    assignment_question = ASSIGNMENT.search(query)
    if ((by_time or by_date or limit) and (assignment_question or by_time or by_date and ' или ' in query)
            and not re.search(r'объясни|реши задан|перенос|план на|подготов|ошибк|измен|конспект', query)):
        eligible = [i for i in items if not i['completed_at']]
        named = [i for i in eligible if mentions_title(i['title'], query)]
        if named:
            eligible = named
        if limit is not None:
            strict = bool(re.search(r'(?<!не )\b(?:меньше|короче|менее)\s+(?:\d+|полчаса|часа)', query))
            eligible = [i for i in eligible if i.get('duration') and i['duration'] <= limit - int(strict)]
        if len(named) > 1 and re.search(r'сравни|разниц', query):
            eligible.sort(key=lambda i: (i.get('duration') or float('inf')) if by_time
                          else i.get('deadline') or '9999')
            if eligible:
                details = [f"{i['title']} · срок {i['deadline_label']} · " +
                           (f"{i['duration']} мин" if i.get('duration') else 'длительность неизвестна')
                           for i in eligible[:5]]
                return '\n'.join(details), refs(eligible[:5])
        if by_date and not by_time:
            if not named and not re.search('просроч|опозд|долг', query):
                eligible = [i for i in eligible if i['bucket'] != 'overdue']
            ordered = sorted((i for i in eligible if i.get('deadline')), key=lambda i: i['deadline'])
            if not ordered and limit:
                # If no deadline is known, recommend a feasible duration and make the missing date clear.
                ordered = sorted(eligible, key=lambda i: i['duration'])
        else:
            ordered = sorted((i for i in eligible if i.get('duration')), key=lambda i: i['duration'])
        if ordered:
            if (by_time or by_date) and len(ordered) > 1:
                criterion = 'deadline' if by_date and not by_time else 'duration'
                ordered = [i for i in ordered if i[criterion] == ordered[0][criterion]]
            lines = [f"{i['title']} · срок {i['deadline'] or 'не указан'} · " +
                     (f"{i['duration']} мин" if i.get('duration') else 'длительность неизвестна') +
                     (' · обновление не удалось' if i['update_failed'] else '') for i in ordered[:5]]
            if by_time:
                lines.insert(0, 'Из работ с известной длительностью меньше всего времени требуется на следующие.')
            elif by_date and ordered[0].get('deadline'):
                lines.insert(0, 'По ближайшему известному сроку сдачи.')
            elif limit and len(ordered) > 1:
                lines.insert(0, f'Каждый вариант отдельно укладывается в {limit} мин.')
            return '\n'.join(lines), refs(ordered[:5])
        if limit:
            return f'Нет открытых работ с известной длительностью до {limit} минут.', []
        if assignment_question and not ordered and (by_time or by_date):
            return 'Не нашёл открытых работ с подтверждённым сроком или длительностью для сравнения.', []
    if re.match(r'^(?:найди|покажи|поищи|подбери|find|show)\s+'
                r'(?:сохран[её]нн\w+\s+)?(?:материал|конспект|источник|materials?\b)', query) and not target:
        matches = state.materials(user_id, search_terms(query, courses), limit=5, courses=courses)
        lines = [f"{row['title']} · {row['subject']}" + (f" · стр. {row['page']}" if row['page'] else '')
                 + f"\n{row['body'][:280]}" for row in matches]
        return '\n\n'.join(lines) or 'По запросу нет сохранённых материалов.', [{'material_id': row['id'], 'title': row['title'], 'url': row['url']} for row in matches]
    deadline_query = re.search(r'срок|дедлайн|перен[ое]|расписани|сдач|сдавать|дат[ауые]|число|'
                               r'когда|прежн|объявлен|закрывают при[её]м|deadline', query)
    reason = re.search(r'основан|причин|почему|откуда|источник|why', query)
    if target and (deadline_query or reason or 'истори' in query) and not re.search(r'план|сначала|сравни|успею', query):
        since, until = calendar_window(query, history=True) or (None, None)
        events = state.changes(user_id, identity=target['id'], field='deadline', since=since, until=until, limit=1)
        lines = [f"{target['title']} · текущий срок: {target['deadline'] or 'не указан'}."]
        if events:
            change = events[0]
            lines.append(f"До переноса: {change['previous'] or 'не указан'}. После переноса: {change['current'] or 'не указан'}.")
            if change['evidence']:
                lines.append(change['evidence'])
        elif since:
            lines.append('За этот период переносов в истории нет.')
        elif target.get('evidence'):
            lines.append(target['evidence'])
        elif reason:
            lines.append('Основание изменения в истории не указано.')
        return '\n'.join(lines), refs([target])
    if re.match(r'^(?:что (?:изменилось|перенесли|я пропустил)|последние изменения|changes?\b)', query):
        since, until = calendar_window(query, history=True) or (now_moscow() - timedelta(days=7), None)
        field = 'deadline' if query.startswith('что перенесли') else None
        changes = state.changes(user_id, courses=courses, since=since, until=until, limit=10, field=field)
        return ('\n'.join(map(change_text, changes)) or 'За этот период изменений нет.'), refs(changes)
    if match := re.search(r'^(?:что (?:можно |я могу )?(?:сделать|успеть) за |есть )'
                          r'(\d{1,3})\s*(?:минут|мин\b)', query):
        limit = int(match[1])
        eligible = [item for item in items if not item['completed_at'] and item.get('duration') and item['duration'] <= limit]
        eligible.sort(key=lambda item: (item['bucket'] == 'undated', item['deadline'] or '', item['duration']))
        return ('\n'.join(f"{item['title']} · {item['duration']} мин · срок {item['deadline_label']}" for item in eligible[:5])
                or 'Подходящих заданий с указанной длительностью пока нет.'), refs(eligible[:5])
    if re.match(r'^(?:(?:сегодня|завтра|вчера|послезавтра|today|tomorrow|yesterday|на этой неделе)[?!\s]*$|'
                r'(?:мои |открытые |ближайшие |(?:покажи|какие) (?:у меня )?)?'
                r'(?:задания|дедлайны|домашка)\b|что (?:(?:у меня |нужно |надо )?(?:сдать|сделать)\b|'
                r'(?:у меня )?на (?:сегодня|завтра)\b)|(?:my )?assignments?\b|what (?:is due|do i have)\b)',
                without_course(query, courses).strip()):
        visible = [item for item in items if not item['completed_at']]
        if re.search('просроч|опоздал', query):
            visible = [i for i in visible if i['bucket'] == 'overdue']
        elif not calendar_window(query):
            visible.sort(key=lambda i: i['bucket'] == 'overdue')
        lines = [f"{item['subject']} · {item['title']} · {item['deadline_label']}" + (' · данные могут быть устаревшими' if item['update_failed'] else '')
                 + (' · просрочено' if item['bucket'] == 'overdue' else '')
                 for item in visible[:12]]
        return '\n'.join(lines) or 'Открытых заданий на этот период нет.', refs(visible[:12])
    return None


def change_text(change):
    previous = change['previous'] or 'не указан'
    current = change['current'] or 'не указан'
    if change['field'] == 'deadline':
        previous = deadline_label(change['previous'])
        current = deadline_label(change['current'])
    return f"{change['title']} · {previous} → {current}" if change['previous'] or change['field'] in ('grade', 'deadline') else change['title']


def refs(items):
    return [{'id': item.get('item_id', item.get('id')), 'title': item['title'], 'url': item['url']}
            for item in items if item.get('url') or item.get('item_id') or item.get('id')]


def without_course(query, courses):
    for course in courses:
        for name in (*ALIASES[course], CATALOG[course][0], course):
            query = re.sub(r'(?<!\w)(?:по\s+)?' + re.escape(name) + r'(?!\w)', ' ', query, flags=re.I)
    return query


def search_terms(query, courses=()):
    query = without_course(query, courses)
    words = re.findall(r'[а-яa-z0-9]{3,}', query.casefold().replace('ё', 'е'))
    terms = [word for word in words if not word.startswith(('материал', 'конспект', 'найди', 'покажи', 'источник', 'materials'))]
    return tuple(dict.fromkeys((word[:-1] if len(word) > 4 and word[-1] in 'аеуыию' else word)[:7]
                               for word in terms))[:8]


def wiki_citations(sections):
    links = {}
    for section in sections:
        date = section['copied'] or section['checked']
        try:
            checked = datetime.fromisoformat(date).astimezone(now_moscow().tzinfo).strftime('%d.%m.%Y %H:%M МСК')
        except ValueError:
            checked = date
        freshness = 'копия зеркала' if section['mirror'] and section['copied'] else (
            'зеркало, проверено' if section['mirror'] else 'проверено')
        if section['stale']:
            freshness += ', обновление не удалось'
        title = f"{CATALOG[section['course']][0]} · {section['title']} ({freshness} {checked})"
        links.setdefault(section['url'], {'title': title, 'url': section['url']})
    return list(links.values())


def study_history(database, user_id, query, courses, previous=None, *, local_only=False):
    """Read only the current owner's notes and attempts. Match the topic before truncation."""
    notes = bool(re.search(r'конспект|пособи|материал|памятк|заметк|методичк|шпаргалк', query))
    mistakes = bool(re.search(r'ошиб|попытк|журнал|перепут|не (?:вышло|получил|удалось|понял)|'
                              r'трудност|затруднен|в прошлый раз|не справил|застрял|споткнул|пробел', query))
    review = bool(re.search(r'повтор|подготов|освеж|потренир|перечит|что почитать|к чему вернуться', query))
    if not (notes or mistakes or review) or re.search(
            r'wiki|вики|dropbox|в файле|в pdf|когда .*экзамен|объясн|докажи|реши|придумай|напиши код', query):
        return None
    personal = bool(re.search(r'\b(?:я|мне|мо[ейяи]\w*|меня|мою)\b|сохран[её]н|личн|журнал|попытк|прошл', query))
    if not personal and not review and not previous:
        return None
    if not local_only and review and mistakes and not notes and not re.search(r'последн|журнал|попытк|перепут|прошл', query):
        # An open request for tutoring can still combine multiple read tools.
        return None
    terms = re.findall(r'[а-яa-z0-9]{3,}', without_course(query.casefold().replace('ё', 'е'), courses))
    ignore = ('сохран', 'личн', 'для', 'мне', 'как', 'помог', 'подбер', 'подготов', 'журнал',
              'ошиб', 'попыт', 'послед', 'совет', 'пособ', 'памят', 'прошл', 'повтор', 'через', 'учето',
              'восстан', 'подним', 'сдач', 'материа', 'практик', 'меня', 'замет', 'памят', 'работ',
              'труднос', 'перепут', 'проверь', 'назов', 'нужн', 'что', 'было', 'чем', 'вышло', 'учет',
              'конспект', 'источн', 'шпаргалк', 'методичк', 'ссылк', 'перечит', 'почит', 'освеж', 'вернут',
              'стоит', 'этой', 'этом', 'этот', 'этого', 'темы', 'тему', 'теме', 'найди', 'покаж',
              'где', 'како', 'каки', 'напомн', 'посмот', 'расскаж', 'изуч', 'давн', 'тогда', 'кака', 'делал',
              'опыт', 'споткнул', 'был', 'увид', 'материал', 'связа', 'вместе', 'запис')
    def stems(words):
        return [w[:6] for w in words if not w.startswith(ignore) and w not in {
            'про', 'раз', 'мне', 'мой', 'мои', 'мою', 'моя', 'моей', 'моем', 'моим', 'моего', 'моих', 'моими'}]
    keys = stems(terms)
    if previous and (not keys or re.search(r'прошл|тогда|этой|этот|последн|той же', query)):
        keys = list(dict.fromkeys(keys + stems(search_terms(previous, courses))))
    choices = database.academic.materials(user_id, (), limit=200, courses=courses)
    attempts = [dict(row) for row in database.connection.execute(
        'SELECT subject,topic,mistake,result,tried_at,review_on FROM academic_study_attempts '
        'WHERE user_id=? ORDER BY id DESC LIMIT 300', (user_id,))]
    if courses:
        attempts = [a for a in attempts if item_course(a) in courses]

    def ranked(rows, fields):
        scored = []
        for row in rows:
            text = ' '.join(row[key] or '' for key in fields).casefold().replace('ё', 'е')
            value = sum(1 for t in keys if t in text)
            scored.append((value, row))
        applicable = [r for value, r in sorted(scored, key=lambda pair: -pair[0]) if value > 0]
        if applicable:
            return applicable
        if not keys and (len(rows) == 1 or courses):
            return rows
        return []

    chosen = ranked(choices, ('title', 'body'))
    practice = ranked(attempts, ('topic', 'mistake'))
    if not chosen and not practice:
        return None
    if practice and (review or notes and mistakes) and (not keys or not chosen):
        # A previous mistake can point to the relevant note even when the question only names the course.
        words = re.findall(r'[а-яa-z0-9]{4,}', (practice[0]['topic'] + ' ' + (practice[0]['mistake'] or '')).casefold())
        related = stems(words)
        if related:
            keys = related
            chosen = ranked(choices, ('title', 'body'))
    lines, citations = [], []
    if (mistakes or review) and practice:
        row = practice[0]
        detail = row['mistake'] or ('Освоено' if row['result'] == 'ready' else 'Нужна практика')
        when = datetime.fromisoformat(row['tried_at']).astimezone(now_moscow().tzinfo).strftime('%d.%m.%Y')
        lines.append(f"Журнал · {row['subject']} · {row['topic']} · {when}\n{detail}")
        citations.append({'title': 'Личный журнал · ' + row['topic'], 'url': None})
    if (notes or review) and chosen:
        for row in chosen[:2]:
            page = f" · стр. {row['page']}" if row['page'] else ''
            lines.append(f"{row['title']}{page}\n{row['body'][:520]}")
            citations.append({'title': row['title'], 'url': row['url'], 'material_id': row['id']})
    if not lines:
        return None
    if mistakes and not practice:
        lines.append('В журнале нет подтверждённой ошибки по этой теме.')
    if notes and not chosen:
        lines.append('Подходящего сохранённого материала не нашёл.')
    citations.sort(key=lambda citation: not citation.get('material_id'))
    return '\n\n'.join(lines), citations
