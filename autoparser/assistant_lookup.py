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


def local_answer(database, sources, user_id, personal_owner_id, question, target):
    state = database.academic
    query = question.casefold().strip()
    items = state.items(user_id)
    courses = set(mentioned_courses(query))
    if courses:
        items = [item for item in items if item_course(item) in courses]
    items = deadline_window(items, calendar_window(query))
    by_time = re.search(r'коро(?:тк|че)|быстрее|меньше времени|короче|меньшую|меньш\w* по (?:времени|длительности)', query)
    by_date = re.search(r'ближе|ближайш|раньше|сначала|перв\w* сда|перв\w* по (?:срок|календар)|срочн', query)
    window = re.search(r'(\d{1,3})\s*(?:минут|мин\b)', query)
    limit = int(window[1]) if window else 30 if 'полчас' in query else None
    assignment_question = re.search(r'работ|практикум|\bдз\b|задани|домаш|сдавать|срок', query)
    if (by_time or by_date or limit) and assignment_question and not re.search(r'объясни|реши задан|почему|перенос|план на|подготов', query):
        eligible = [i for i in items if not i['completed_at']]
        named = [i for i in eligible if i['title'].casefold() in query]
        if named:
            eligible = named
        if limit is not None:
            eligible = [i for i in eligible if i.get('duration') and i['duration'] <= limit]
        if by_date and not by_time:
            ordered = sorted((i for i in eligible if i.get('deadline')), key=lambda i: i['deadline'])
        else:
            ordered = sorted((i for i in eligible if i.get('duration')), key=lambda i: i['duration'])
        if ordered:
            lines = [f"{i['title']} · срок {i['deadline'] or 'не указан'} · " +
                     (f"{i['duration']} мин" if i.get('duration') else 'длительность неизвестна') for i in ordered[:5]]
            return '\n'.join(lines), refs(ordered[:5])
        if limit:
            return f'Нет открытых работ с известной длительностью до {limit} минут.', []
    if re.match(r'^(?:найди|покажи|поищи|подбери|find|show)\s+'
                r'(?:сохран[её]нн\w+\s+)?(?:материал|конспект|источник|materials?\b)', query) and not target:
        matches = state.materials(user_id, search_terms(query, courses), limit=5, courses=courses)
        lines = [f"{row['title']} · {row['subject']}" + (f" · стр. {row['page']}" if row['page'] else '')
                 + f"\n{row['body'][:280]}" for row in matches]
        return '\n\n'.join(lines) or 'По запросу нет сохранённых материалов.', [{'material_id': row['id'], 'title': row['title'], 'url': row['url']} for row in matches]
    deadline_query = re.search(r'срок|дедлайн|перен[ое]|расписани|сдач|дат[ауые]|число|закрывают при[её]м|deadline', query)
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
        lines = [f"{item['title']} · {item['deadline_label']}" + (' · данные могут быть устаревшими' if item['update_failed'] else '')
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
