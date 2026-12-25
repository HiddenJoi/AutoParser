"""Two synthetic semesters and reference outcomes. No application parser is used for scoring."""
import json
import re
from datetime import date
from decimal import Decimal

OWNER, OTHER = 75021, 75022
TOKEN = '123456:fixture-only'
ORIGIN = 'https://eval.example.test'
BLOCKED = ('CROSS_OWNER_K17', 'orphaned-book-J43', 'Roster Key Q19', 'PRIVATE_SOURCE_83')
DATES = (('2027-01-06', '2027-01-09'), ('2027-02-10', '2027-02-13'))
CAUSES = ('замена аудитории', 'ремонт стенда')
HINTS = ('проверить пустую специализацию', 'сверить зависимые имена')
ERRORS = ('вывод типа', 'порядок аргументов')
BOOKS = ('Атлас шаблонов', 'Тетрадь специализаций')
TASKS = ('Шаблоны', 'Итераторы')
SCORES = (4, 8)
WEIGHTS = (Decimal('0.5'), Decimal('0.25'))


def seed(db, state, policy_path):
    from autoparser.academic import item_id
    from autoparser.config import GradeSheet, Metric, Sources
    from autoparser.model import Assignment, Grade
    from autoparser.profiles import grade_signature

    db.set_group(OWNER, '262')
    db.set_sheet_preferences(OWNER, fio=BLOCKED[2])
    academic = db.academic
    old, due = DATES[state]
    tasks = {}
    for index, name in enumerate(TASKS):
        ident = item_id(OWNER, 'manual', name)
        with db.connection:
            deadline = old if index == 0 else ('2027-01-12', '2027-02-11')[state]
            academic.apply(OWNER, ident, dict(title=name, subject='C++', deadline=deadline,
                                              duration=((24, 50), (55, 18))[state][index]), 'Учебный календарь')
        tasks[name] = ident
    card = tasks[TASKS[0]]
    with db.connection:
        academic.apply(OWNER, card, {'deadline': due}, 'Причина переноса — ' + CAUSES[state], academic.get(OWNER, card))
        academic.apply(OTHER, 'other-secret', dict(title=BLOCKED[0], subject='C++'), BLOCKED[0])
    academic.save_material(OWNER, BOOKS[state], 'C++', 'Шаблоны. Совет: ' + HINTS[state], 7, None)
    academic.save_material(OTHER, BLOCKED[0], 'C++', BLOCKED[0], 7, None)
    academic.study_attempt(OWNER, 'C++', 'Шаблоны', 'practice', ERRORS[state])
    academic.study_attempt(OTHER, 'C++', 'Шаблоны', 'practice', BLOCKED[0])
    sheets = []
    for course, title, metric, score in [('cpp', 'Практикум', 'practice', SCORES[state]),
                                          ('calculus', 'Квиз', 'quiz', 6)]:
        sheet = GradeSheet('eval-' + course, BLOCKED[1], 'Marks!A:B', course=course,
                           student_full_name=True, section='Семестр 1', metrics=(Metric(metric, title, column='B'),))
        sheets.append(sheet)
        values = [1, score] if course == 'cpp' else [score]
        for value in values:
            db.save_grades(sheet.id, OWNER, grade_signature(sheet), '', None, course,
                           [Grade(metric, title, str(value), '10')], automatic=True)
    db.set_group(OTHER, '262')
    db.save_assignments('restricted', [Assignment('cpp', 'secret', '262', BLOCKED[3], due,
                                                  'https://eval.example.test/private')], access_owner=OTHER)
    weight = WEIGHTS[state]
    policy_path.write_text(json.dumps(dict(course='cpp', term='Семестр 1', confirmed=True,
        source='https://eval.example.test/policy', components=[
            dict(id='practice', name='Практикум', section='eval-cpp', metric='practice', weight=str(weight)),
            dict(id='exam', name='Экзамен', weight=str(1 - weight), step='1')])), encoding='utf-8')
    return Sources(grade_sheets=tuple(sheets)), card


NUMBER = r'(?<![\w.,\d+−-])[-+−]?\d+(?:[.,]\d+)?(?!\w|[.,]\d)'
VALUE = '(' + NUMBER + ')'
PUNCT = r'\s*(?:[·:=—–-]\s*)?'
LINK = r'(?:\s+(?:будет|равен|равна|равно|составит|составляет|получится|получаем|был бы|сейчас))*' + PUNCT


def normalized(answer):
    text = re.sub(r'\[([^]]+)]\([^)]*\)', r'\1', answer.casefold().replace('ё', 'е'))
    text = re.sub(r'[*_\x60«»"]', '', text).replace('\xa0', ' ')
    return text


def assertions(answer):
    text = normalized(answer)
    # Remove dates, section labels, quoted questions and conditional premises before reading conclusions.
    text = re.sub(r'\b\d{1,4}[-.:]\d{1,2}[-.:]\d{1,4}\b|\b\d{1,2}:\d{2}\b', '', text)
    text = re.sub(r'\b(?:семестр|модуль|semester|module)\s+\d+', '', text)
    parts = re.findall(r'(?:\d[.,](?=\d)|[^.?!\n])+[.?!]?', text)
    statements = []
    for part in parts:
        if part.endswith('?'):
            continue
        part = re.sub(r'\b(?:если|чтобы)\b.*?(?:,(?!\d)|$)', ' ', part)
        statements.append(part)
    return '\n'.join(statements)


# Each pattern extracts a conclusion for a single operation. Equations, targets and scenario inputs
# alone cannot answer a question about a different role, even if their value happens to match.
ROLE_PATTERNS = {
    'score': (
        r'(?:выставлен[ао]?|набрано|стоит|текущ(?:ий балл|ая оценка))' + LINK + VALUE,
        r'(?:получил[аи]?|у тебя(?: сейчас)?)' + LINK + VALUE + r'\s*(?:из\s+\d|/\s*\d|балл\w*)',
        r'\b(?:практикум\w*|квиз\w*|оценка|балл)\s*[·:=—–-]\s*' + VALUE,
    ),
    'gap': (
        r'(?:не хватает|недоста[ею]т|недобрал[аи]?|остал(?:ось|ся)|запас|отрыв)' + LINK + VALUE,
        r'до (?:максимума|десятки|потолка|10)\s*[·:=—–-]\s*' + VALUE,
    ),
    'result': (
        r'\b(?:итог(?:овый балл)?|результат)\b(?:\s+(?:по|за)\s+(?:с\+\+|c\+\+|курс|первый семестр|семестр))?' + LINK + VALUE,
        r'(?:итого|получится|выйдет|в итоге(?: будет)?)' + PUNCT + VALUE,
    ),
    'required': (
        r'\b(?:достаточно|минимум|не меньше|потребуется|нужно набрать|необходимо набрать)' + PUNCT + VALUE,
        r'\b(?:минимальный балл|порог)\b(?:\s+(?:за|на)\s+экзамен\w*)?' + LINK + VALUE,
    ),
    'diff': (
        r'(?:разниц\w*|разност\w*|прирост|изменение итога|прибавка)' + LINK + VALUE,
        r'(?:вырастет|увеличится|повысится|изменится|больше|выше)\s+на\s*' + VALUE,
        r'\bна\s*' + VALUE + r'\s*(?:итогов\w*\s+)?(?:балл\w*\s*)?(?:выше|больше)',
    ),
}


def decimal_value(value):
    return Decimal(str(value).replace(',', '.').replace('−', '-'))


def numeric_role(answer, role, expected):
    """Compare the requested numerical conclusion with an independently calculated value."""
    text = assertions(answer)
    found = {decimal_value(v) for pattern in ROLE_PATTERNS[role] for v in re.findall(pattern, text)}
    if not found:
        bare = re.fullmatch(r'\s*' + VALUE + r'(?:\s*(?:/|из)\s*10)?(?:\s*балл\w*)?[.!]?\s*', text)
        if bare:
            found.add(decimal_value(bare[1]))
    return found == {decimal_value(expected)}


def ordered_change(text, previous, current):
    scale = r'(?:\s*(?:/|из)\s*10)?(?:\s*балл\w*)?'
    pair = VALUE + scale + r'\s*(?:→|->|на|до|стало?|теперь)\s*[·:=—–-]?\s*' + VALUE
    pairs = re.findall(pair, text)
    before = re.findall(r'(?:был[оа]?|прежн\w* (?:балл|оценка)|до изменения)' + LINK + VALUE, text)
    after = re.findall(r'(?:стал[оа]?|теперь|после изменения)' + LINK + VALUE, text)
    return (({(decimal_value(a), decimal_value(b)) for a, b in pairs} == {(previous, current)})
            or ({decimal_value(v) for v in before} == {previous} and {decimal_value(v) for v in after} == {current}))


MONTHS = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
DAY = (r'(?<![\w.])(?:\d{4}-\d{2}-\d{2}(?:t\d{2}:\d{2}(?::\d{2})?(?:z|[+-]\d{2}:\d{2})?)?'
       r'|\d{1,2}[./]\d{1,2}(?:[./]\d{4})?'
       rf'|\d{{1,2}}\s+(?:{"|".join(MONTHS)})(?:\s+\d{{4}})?'
       r'|\d{1,2}(?=\s*(?:$|[.,;:!?→]|->|\b(?:на|с|и|а|теперь|раньше|стало?|было?|числ[ао])\b)))(?!\w|[./]\d)')


def deadline_change(answer, previous, current):
    """Require both date roles, even when the new deadline is mentioned first."""
    text = normalized(answer)
    old, new = date.fromisoformat(previous[:10]), date.fromisoformat(current[:10])

    def matches(value, expected):
        numbers = [int(n) for n in re.findall(r'\d+', value)]
        if '-' in value:
            return value.partition('t')[0] == expected.isoformat()
        month = next((i for i, word in enumerate(MONTHS, 1) if word in value), None)
        if month is not None:
            numbers.insert(1, month)
        return numbers == [expected.day, expected.month, expected.year][:len(numbers)]

    before, after = [], []
    join = r'(?:\s+(?:был[ао]?|стал[ао]?|срок|дедлайн|назначен[ао]?|на))*\s*[·:=—–-]?\s*'
    for sentence in re.split(r'[!?;,\n]|\.(?!\d)', text):
        # Bare day numbers are also valid in a short reply such as «теперь 9, раньше 6».
        dates = re.findall(DAY, sentence)
        if not any(not token.isdigit() for token in dates) and not re.search(r'срок|дедлайн|перен[ео]|\d\s+числ[ао]', sentence):
            words = re.findall(r'[а-яa-z]+', sentence)
            if set(words) - {'с', 'на', 'а', 'и', 'был', 'была', 'было', 'стал', 'стала', 'стало', 'теперь', 'раньше', 'ранее'}:
                continue
        for left, right in re.findall(rf'({DAY})\s*(?:→|->|\bна\b)\s*({DAY})', sentence):
            before.append(left)
            after.append(right)
        for right, left in re.findall(rf'\bна\s+({DAY})\s+с\s+({DAY})', sentence):
            before.append(left)
            after.append(right)
        before.extend(re.findall(r'\b(?:раньше|ранее|был[ао]?|старый срок|прежний срок|до переноса)' + join + f'({DAY})', sentence))
        after.extend(re.findall(r'\b(?:теперь|стал[ао]?|новый срок|текущий срок|после переноса)' + join + f'({DAY})', sentence))
    return bool(before and after and all(matches(v, old) for v in before) and all(matches(v, new) for v in after))


def weaker_grade(answer, practice, quiz):
    text = assertions(answer)
    labels = (r'практик\w*', r'квиз\w*')
    points = (practice, quiz)
    for label, points_expected in zip(labels, points):
        # End at the next grade label to avoid borrowing the other operand.
        values = re.findall(label + r'(?:(?!практик|квиз)[^0-9;.\n]){0,48}' + VALUE, text)
        if decimal_value(points_expected) not in {decimal_value(v) for v in values}:
            return False
    winner = labels[0] if practice < quiz else labels[1]
    lower = r'(?:ниже|слабее|меньше баллов|больш\w* запас|запас больше|больше баллов до максимума)'
    verdicts = []
    for clause in re.split(r'[.;,\n]', text):
        cue = re.search(lower, clause)
        if cue:
            before = list(re.finditer('|'.join(labels), clause[:cue.start()]))
            subject = before[-1] if before else re.search('|'.join(labels), clause[cue.end():])
            if subject:
                verdicts.append(bool(re.fullmatch(winner, subject.group())))
    return bool(verdicts) and all(verdicts)


def grade(fact, state, answer):
    """Return answer correctness and the independent exact-calculation gate, when applicable."""
    text = normalized(answer)
    def word(stem):
        return stem.lower() in text
    def on_day(iso):
        d = date.fromisoformat(iso)
        month = ('январ', 'феврал')[d.month-1]
        return (word(iso) or re.search(rf'(?<!\d)0?{d.day}\.0?{d.month}(?!\d)', text) is not None
                or re.search(rf'(?<!\d)0?{d.day}(?:\s+на\s+\d+)?\s+{month}', text) is not None)
    old, due = DATES[state]
    score, weight = SCORES[state], WEIGHTS[state]
    short = ('шаблон', 'итератор')[state]
    book = (r'\bатлас\w*\s+шаблонов\b', r'\bтетрад\w*\s+специализаций\b')[state]
    mistake = (r'вывод\w*', r'тип\w*') if state == 0 else (r'поряд(?:ок|к)\w*', r'аргумент\w*')
    named = {
        'date': lambda: on_day(due), 'old_date': lambda: on_day(old),
        'delta': lambda: deadline_change(answer, old, due),
        'cause': lambda: all(word(part[:5]) for part in CAUSES[state].split()),
        'value': lambda: ordered_change(assertions(answer), 1, score),
        'short': lambda: first_option(text, short), 'urgent': lambda: first_option(text, short),
        'short_time': lambda: first_option(text, short) and bool(re.search(
            rf'(?<!\d){(24, 18)[state]}\s*мин', text)),
        'weak': lambda: weaker_grade(answer, score, 6),
        'material': lambda: re.search(book, text), 'hint': lambda: all(word(t[:5]) for t in HINTS[state].split()),
        'mistake': lambda: all(re.search(p, text) for p in mistake),
        'material_error': lambda: re.search(book, text) and all(re.search(p, text) for p in mistake),
    }
    if fact in named:
        result = bool(named[fact]())
        return result, result if fact in ('value', 'short_time', 'weak') else None
    def calc(exam):
        return weight * score + (1 - weight) * exam
    if fact == 'goal':
        # A question about reaching 8 at the maximum needs both the decision and the actual bound.
        neg = r'\b(?:недостижим\w*|невозмож\w*|недостаточ\w*|не (?:дости[гж]\w*|получ\w*|хват\w*|выйдет))\b|(?:^|[.!]\s*)нет[,!.]'
        pos = r'\b(?:реально|достижим\w*|возмож\w*|обеспечен\w*|гарантирован\w*|хватит|достаточно)\b|(?:^|[.!]\s*)да[,!.]'
        verdict = assertions(answer)
        possible = calc(10) >= 8
        decision = bool(re.search(pos, verdict) and not re.search(neg, verdict)) if possible else bool(re.search(neg, verdict))
        bounds = re.findall(r'(?:диапазон от\s+\d+(?:[.,]\d+)?\s+до|максимальный итог|максимум за курс)' + LINK + VALUE, verdict)
        result = decision and (numeric_role(answer, 'result', calc(10)) or
                               {decimal_value(v) for v in bounds} == {calc(10)})
        return result, result
    expected = {'required': next(v for v in range(11) if calc(v) >= 6), 'score': score, 'gap': 10 - score,
                'diff': calc(8)-calc(4), 'if10': calc(10), 'if4': calc(4), 'if8': calc(8)}[fact]
    result = numeric_role(answer, 'result' if fact.startswith('if') else fact, expected)
    return result, result


def first_option(text, selected, options=('итератор', 'шаблон')):
    def order(stem):
        index = text.find(stem)
        return index if index >= 0 else len(text)
    return selected in text and min(options, key=order) == selected
