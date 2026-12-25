import re
from datetime import datetime

from .catalog import CATALOG
from .model import MOSCOW, SourceError
from .sheets import numeric_score
from .store import grade_label
from .student_grades import decimal, load_policy, simulate
from .views import grade_section_data, grade_setup_hint, grade_subjects

GRADE_TERMS = re.compile(r'оценк|балл|итог|рейтин|контрольн|коллоквиум|квиз|лаб(?:а|у|е|оратор)|экзамен|'
                         r'\b(?:grade|grades|marks|final|cw[12]?|hw\d+|quiz|score)\b')
RULE_TERMS = re.compile(r'как (?:счита|рассчит|выставля)|формул|порог|проходн|сколько (?:нужно|надо)|'
                        r'что нужно для|what (?:score|grade) do i need|how is .*calculated')
WORK = {
    'контрольн': r'контрольн|\bcw\s*\d{0,2}|control work',
    'коллоквиум': r'коллоквиум|colloc',
    'экзамен': r'экзамен|\bexam\b',
    'квиз': r'квиз|quiz',
    'лаб': r'лаб|\blab',
    'дз': r'домашн|\bдз\b|\bhw|homework',
    'контест': r'контест|contest',
    'мидтерм': r'мидтерм|midterm',
    'практик': r'практик|практич|practic',
    'тест': r'\bтест|\btest\b',
}
ORDINAL = {
    'перв': '1', 'втор': '2', 'трет': '3', 'четверт': '4', 'пят': '5', 'шест': '6',
}
PERIOD_KIND = r'семестр[а-яё]*|semesters?|модул[а-яё]*|modules?'
ENGLISH_ORDINAL = dict(zip(('first', 'second', 'third', 'fourth', 'fifth', 'sixth'), ORDINAL.values()))
PERIOD_NUMBER = r'\d+(?:\s*[–—-]\s*\d+)?(?:st|nd|rd|th|-?(?:й|м|го|ом|я))?'
PERIOD_ORDINAL = r'(?:' + '|'.join(ORDINAL) + r')\w*|' + '|'.join(ENGLISH_ORDINAL)
PERIOD_VALUE = rf'(?:{PERIOD_NUMBER}|{PERIOD_ORDINAL})'
PERIOD = re.compile(rf'\b(?:(?P<before>{PERIOD_VALUE})\s*(?P<unit>{PERIOD_KIND})|'
                    rf'(?P<first_unit>{PERIOD_KIND})(?:[\s-]*(?P<after>{PERIOD_VALUE}))?)\b', re.I)


def grade_sections_for(database, sources, user, personal_owner_id, courses):
    for course, sheets in grade_subjects(database, sources, user).items():
        if courses and course not in courses:
            continue
        for sheet in sheets:
            yield sheet, *grade_section_data(database, sources, sheet, user, personal_owner_id)


def work_match(question):
    for key, pattern in WORK.items():
        query_pattern = r'\b' + key if key != 'дз' else r'\bдз\b'
        match = re.search(query_pattern + '|' + pattern, question)
        if not match:
            continue
        end = match.end()
        if match[0][-1].isalpha():
            end += len(re.match(r'[a-zа-яё]*', question[end:], re.I)[0])
        adjacent = re.match(r'\s*(?:№\s*)?(\d{1,2})\b', question[end:])
        included = re.search(r'\d+', match[0])
        preceding = re.search(r'\b(\w+)\s+$', question[:match.start()])
        number = next((value for prefix, value in ORDINAL.items()
                       if preceding and preceding[1].startswith(prefix)), None)
        expected = number or (adjacent[1] if adjacent else included[0] if included else None)
        return pattern, expected
    return None, None


def personal_grade_question(question, courses):
    if RULE_TERMS.search(question):
        return False
    own = re.search(r'\b(?:у меня|мои|моя|мой|мне|my)\b', question)
    if re.search(r'^(?:что|сколько) у меня по\b', question):
        return bool(courses)
    work = work_match(question)[0]
    if work and re.search(r'оценили|оцен[её]н|выставлен|результат|сколько (?:у меня )?(?:за|по)|сколько .*балл', question):
        return True
    return bool((GRADE_TERMS.search(question) or work) and (
        own or re.match(r'^(?:покажи\s+|какие\s+|какая\s+)?(?:оценк|итогов)', question)
        or re.match(r'^(?:сколько (?:за|по)|(?:мой|покажи) итог)\b', question)
    ))


def period(text):
    matches = list(PERIOD.finditer(text.casefold().replace('ё', 'е')))
    if not matches:
        return None
    match = next((m for m in matches if m['before'] or m['after']), matches[0])
    unit = match['unit'] or match['first_unit']
    value = match['before'] or match['after'] or ''
    digits = tuple(re.findall(r'\d+', value))
    if value and not digits:
        ordinal = ENGLISH_ORDINAL.get(value) or next(n for prefix, n in ORDINAL.items() if value.startswith(prefix))
        digits = (ordinal,)
    return ('semester' if unit.startswith(('семестр', 'semester')) else 'module', digits)


def matching_grades(sections, question):
    final = bool(re.search(r'\bитог(?:ов\w*|\b)|\bfinal\b', question))
    pattern, number = work_match(question)
    requested_period = period(question)
    result = []
    for sheet, hint, status, grades in sections:
        final_keys = {metric.id for metric in sheet.metrics if metric.course_final}
        for grade in grades:
            if requested_period:
                actual_period = period(grade.title) or period(sheet.section or '') or period(sheet.id)
                if actual_period != requested_period:
                    continue
            if final:
                if requested_period:
                    if not re.search(r'\b(?:итог\w*|final)\b', grade.title, re.I):
                        continue
                    if not pattern and work_match(grade.title.casefold())[0]:
                        continue
                elif grade.key not in final_keys:
                    continue
            if pattern:
                if not re.search(pattern, grade.title, re.I):
                    continue
                if number and work_match(grade.title.casefold())[1] != number:
                    continue
            result.append((sheet, status, grade))
    return result


def cloud_grade_fields(sections, question):
    requested_period = period(question)
    if requested_period and not requested_period[1]:
        return []
    matches = matching_grades(sections, question)
    if specific_grade(question) and len(matches) != 1:
        return []
    selected = []
    for sheet, status, grade in matches:
        if status['error'] or not numeric_score(grade.value or ''):
            continue
        selected.append({'work': grade.title[:120], 'score': grade.value,
                         'maximum': grade.maximum if numeric_score(grade.maximum or '') else None,
                         'final': any(metric.course_final and metric.id == grade.key for metric in sheet.metrics)})
    return selected[:16]


def specific_grade(question):
    return bool(work_match(question)[0] or re.search(r'\bитог(?:ов\w*|\b)|\bfinal\b', question))


def grade_choice(sheet, grade):
    return f'{CATALOG[sheet.course][0]} · {grade.title} ({sheet.section or sheet.id})'


def grade_operation(database, sources, user, owner, query, courses):
    """Resolve an observed change, distance to maximum, or comparison in the user's own sheets."""
    when_marked = re.search(r'когда|какого числа|какую дату', query) and re.search(r'выставил|поставил|опубликовал|появил', query)
    history = when_marked or re.search(r'измен|исправ|до и после|раньше|прежн|был[аои]? .*стал|пересчита|поменял', query)
    gap = re.search(r'не[д ]?добрал|не хватает|отделяет|запас|до (?:максимум|потолка|десятк)|разрыв', query)
    compare = len(courses) >= 2 and re.search(r'сравн|ниже|выше|слабее|лучше|хуже|запас|разниц|больше|меньше', query)
    if not (history or gap or compare) or not (GRADE_TERMS.search(query) or work_match(query)[0] or 'ведомост' in query):
        return None
    if hint := grade_setup_hint(user, owner):
        return hint, []
    sections = list(grade_sections_for(database, sources, user, owner, courses))
    if history and not compare:
        from .assistant_lookup import calendar_window
        visible = {sheet.id: sheet for sheet, hint, status, _ in sections
                   if not hint and status and status['last_success'] and status['access_kind'] != 'unknown'}
        pattern, number = work_match(query)
        requested = period(query)
        since, until = calendar_window(query, history=True) or (None, None)
        rows = database.academic.changes(user['id'], courses=courses, field='grade', since=since, until=until, limit=300)
        changes = [r for r in rows if r['source'] in visible
                   and (not pattern or re.search(pattern, r['title'].split(' · ')[-1], re.I))
                   and (not number or number == work_match(r['title'].split(' · ')[-1].casefold())[1])
                   and (not requested or requested == (period(r['title']) or period(visible[r['source']].section or '')))]
        if not changes:
            return 'В доступной истории нет изменения этой оценки.', []
        labels = [f"{r['title']}: было {r['previous'] or 'не выставлено'}, стало {r['current'] or 'не выставлено'}." for r in changes[:5]]
        if when_marked:
            labels = [f"{datetime.fromisoformat(r['observed_at']).astimezone(MOSCOW):%d.%m.%Y %H:%M МСК} · {label}"
                      for r, label in zip(changes, labels)]
            labels.insert(0, 'Бот зафиксировал изменения ведомости в это время.')
        return '\n'.join(labels), [{'title': 'История ведомости · ' + r['title']} for r in changes[:5]]
    if compare:
        # A comparison can refer to a different work in each course.
        from .wiki_reference import mentioned_courses
        parts = re.split(r'[,;:]|\s+(?:или|чем|и|против)\s+', query)
        operands = []
        for course in courses:
            scope = [section for section in sections if section[0].course == course]
            clause = next((p for p in parts if mentioned_courses(p) == [course]), query)
            matches = matching_grades(scope, clause)
            if len(matches) != 1:
                which = 'Уточни работу' if matches else 'Нет выставленной оценки'
                return f'{which} по предмету {CATALOG[course][0]}.', []
            operands.extend(matches)
    else:
        operands = matching_grades(sections, query)
        if len(operands) != 1:
            return grade_answer(database, sources, user, owner, query, courses) if operands else ('Нет оценки за указанную работу.', [])
    values, refs = [], []
    for sheet, status, grade in operands:
        title = CATALOG[sheet.course][0] + ' · ' + grade.title
        value = numeric_score(grade.value or '')
        maximum = numeric_score(grade.maximum or '')
        if status['error'] or not value or (gap and not maximum):
            return f'Для «{title}» нет свежих данных для сравнения баллов' + (' с максимумом.' if gap else '.'), []
        if gap and (value[1] != maximum[1] or maximum[0] <= 0):
            return f'Для «{title}» нужно уточнить шкалу оценки и максимум.', []
        score = max(0, maximum[0] - value[0]) if gap else value[0]
        description = grade_label(grade)
        if gap:
            if score:
                unit = ' п. п.' if value[1] == '%' else ''
                description += f', до максимума не хватает {score:f}{unit}'
            else:
                description += ', максимум уже достигнут'
        values.append((score, title, description, (value[1], maximum)))
        refs.append({'title': 'Ведомость · ' + title})
    if not compare:
        return f'{values[0][1]}: {values[0][2]}.', refs
    if len({v[3] for v in values}) != 1:
        return 'Шкалы оценок различаются. ' + '; '.join(f'{title}: {description}' for _, title, description, _ in values), refs
    higher = bool(re.search(r'выше|лучше|больше|больший', query)) or bool(gap and 'меньш' not in query)
    ranking = sorted(values, key=lambda row: row[0], reverse=higher)
    criterion = ('Больше' if higher else 'Меньше') + ' баллов до максимума' if gap else ('Выше оценка' if higher else 'Ниже оценка')
    conclusion = 'Одинаковый результат' if ranking[0][0] == ranking[-1][0] else criterion + ' у «' + ranking[0][1] + '»'
    return conclusion + '. ' + '; '.join(f'{title}: {description}' for _, title, description, _ in ranking) + '.', refs


def grade_answer(database, sources, user, personal_owner_id, question, courses, *, selection=None):
    if hint := grade_setup_hint(user, personal_owner_id):
        return hint, []
    requested_period = period(question)
    if requested_period and not requested_period[1]:
        return 'Уточни номер семестра или модуля.', []
    sections = list(grade_sections_for(database, sources, user, personal_owner_id, courses))
    if not sections:
        return 'Для этого предмета пока нет подключённой ведомости.', []
    matches = matching_grades(sections, question)
    if selection:
        matches = [(sheet, status, grade) for sheet, status, grade in matches if grade_choice(sheet, grade) == selection]
    if specific_grade(question) and len(matches) > 1:
        options = [grade_choice(sheet, grade) for sheet, _, grade in matches[:6]]
        return 'Уточни предмет или работу. Подходят:\n' + '\n'.join(options), []
    if not matches:
        if all(hint for _, hint, _, _ in sections):
            return next(hint for _, hint, _, _ in sections), []
        if not any(status and status['last_success'] for _, _, status, _ in sections):
            if any(status and status['error'] for _, _, status, _ in sections):
                return 'Обновление ведомости не удалось. Статус источника доступен по /status.', []
            return 'Ведомость ещё не синхронизирована. Статус источника доступен по /status.', []
        return 'В доступной ведомости подходящая оценка ещё не выставлена или работа отсутствует.', []
    rows = {}
    for sheet, status, grade in matches[:24]:
        label = (sheet.course, sheet.section or sheet.id, status['last_success'], bool(status['error']))
        rows.setdefault(label, []).append(f'{grade.title} · {grade_label(grade) or "балл не выставлен"}')
    blocks = []
    for (course, section, checked, stale), grades in rows.items():
        timestamp = datetime.fromisoformat(checked).astimezone(MOSCOW).strftime('%d.%m.%Y %H:%M МСК')
        freshness = f'Снимок от {timestamp}' + (' · обновление не удалось' if stale else '')
        blocks.append(f'{CATALOG[course][0]} · {section}\n{freshness}\n' + '\n'.join(grades))
    if len(matches) > 24:
        blocks.append('Показаны 24 оценки. Уточни предмет или работу, чтобы сузить список.')
    return '\n\n'.join(blocks), [{'title': 'Ведомость · ' + CATALOG[course][0] + ' · ' + section}
                                  for course, section, _, _ in rows]


def scenario_data(database, sources, user, personal_owner_id, path, body):
    if not path:
        return {'available': False}
    policy = load_policy(path)
    observed = {}
    for sheet, hint, status, grades in grade_sections_for(database, sources, user, personal_owner_id, [policy['course']]):
        if hint or not status or status['error']:
            continue
        by_key = {grade.key: grade for grade in grades}
        for part in policy['components']:
            if part.get('section') != sheet.id or not (grade := by_key.get(part['metric'])) or grade.value is None:
                continue
            try:
                score = decimal(grade.value)
                maximum = decimal(grade.maximum) if grade.maximum else part['maximum']
            except SourceError:
                continue
            if maximum == part['maximum'] and 0 <= score <= maximum:
                observed[part['id']] = score
    answer = {'available': True, 'course': CATALOG.get(policy['course'], (policy['course'],))[0],
              'course_id': policy['course'], 'term': policy['term'], 'source': policy['source'],
              'scale': str(policy['scale']),
              'components': [{'id': part['id'], 'name': part.get('name', part['id']),
                              'maximum': str(part['maximum']), 'weight': str(part['weight']),
                              'observed': str(observed[part['id']]) if part['id'] in observed else None}
                             for part in policy['components']]}
    answer.update(simulate(policy, observed, body.get('scores', {}), body.get('target'), body.get('variable')))
    return answer


def scenario_answer(database, sources, user, personal_owner_id, path, question, courses):
    goal = re.search(r'(?:для|на|for)\s+(\d+(?:[,.]\d+)?)\b', question)
    if not goal or not re.search(r'сколько (?:нужно|надо)|what .* need', question):
        return None
    try:
        data = scenario_data(database, sources, user, personal_owner_id, path, {})
    except SourceError:
        return None
    if not data['available'] or courses and data['course_id'] not in courses:
        return None
    requested_period = period(question)
    if requested_period and (not requested_period[1] or requested_period != period(data['term'])):
        return None
    pattern, number = work_match(question)
    if not pattern:
        return None
    candidates = [part for part in data['components'] if re.search(pattern, part['name'], re.I)
                  and (not number or work_match(part['name'].casefold())[1] == number)]
    if len(candidates) != 1:
        return None
    variable = candidates[0]
    try:
        data = scenario_data(database, sources, user, personal_owner_id, path,
                             {'target': goal[1], 'variable': variable['id']})
    except SourceError as exc:
        return str(exc), []
    title = f"Сценарий · {data['course']} · {data['term']}"
    state = data['target_status']
    if state == 'possible':
        message = f"Для итогового {goal[1]} нужно набрать минимум {data['required']} за «{variable['name']}»."
    elif state == 'unreachable':
        message = f"С этими баллами цель {goal[1]} недостижима даже при максимальном балле за «{variable['name']}»."
    else:
        missing = [part['name'] for part in data['components']
                   if part['id'] != variable['id'] and part['observed'] is None]
        message = 'Для расчёта нужны баллы за: ' + ', '.join(missing) + '.'
    return f'{title}\n{message}', [{'title': 'Подтверждённая формула', 'url': data['source']}]
