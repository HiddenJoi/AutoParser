"""Select the requested work, edition and audience before exposing a source passage."""
import re
from collections import Counter
from datetime import datetime

from .assistant_lookup import BY_TIME, available_minutes, mentions_title, without_course
from .catalog import CATALOG
from .course_directory import GROUP
from .documents import SCAN_PREFIX, clean_text, readable
from . import semantic
from .hse_answers import EXPLICIT_DATE, MONTH, cite, day_range, evidence, group_for, insufficient, unknown_subject
from .model import deadline_label, normalize, now_moscow
from .study_data import SMART, recent

WORKS = {
    'hw': r'hw|homework|домаш(?:к|н)\w*|дз|д/з',
    'lab': r'lab(?:oratory)?|лаб(?:а|у|е|ы|ку|ке|ой|оратор\w*)?',
    'contest': r'contest|контест\w*',
    'lecture': r'lecture|лекци\w*',
    'seminar': r'seminar|семинар\w*',
    'problem': r'problem\s*set|лист(?:ок|ка|ке|ку)|классн\w* работ\w*',
}
ORDINALS = ('перв', 'втор', 'трет', 'четверт', 'пят', 'шест', 'седьм', 'восьм', 'девят', 'десят',
            'одиннадцат', 'двенадцат', 'тринадцат', 'четырнадцат', 'пятнадцат')
ORDINAL = '|'.join(ORDINALS)
N = r'(?:№|#|номер)?\s*(?:\d{1,4}[a-zабвс]?(?:-[а-я]{1,3})?|(?:' + ORDINAL + r')\w*)'
PAGE_LABEL = r'(?:стр(?:аниц\w*)?\.?|page|слайд\w*|лист(?:е|а)?|ячейк\w*)'
PAGE_NO = r'(?:\d+(?:-?(?:й|я|ой|ю|ом|го|ую|ая))?|(?:' + ORDINAL + r')\w*)'
PAGE_REF = re.compile(fr'(?<!\w)(?:{PAGE_LABEL}\s*(?:№|номер|#)?\s*({PAGE_NO})|({PAGE_NO})\s+{PAGE_LABEL})(?!\w)')
FILE = re.compile(r'pdf|дропбокс|дропбокc|dropbox|диск[ае]? (?:гугл|яндекс)|google drive|гугл диск|файл|'
                  r'конспект|слайд|пособи|стр\.|страниц|материал|документ|ссылк|лекци|problem\s*set')
DEADLINE = re.compile(r'срок|дедлайн|deadline|до как|когда|во сколько|часу|сда[твч]|закрыва|дат[ыу] (?:сдачи|домаш|дз\b)')
EXPLICIT_FILE = re.compile(r'\bpdf\b|файл|dropbox|дропбокс|в документе|по документу|страниц|ссылк|услови')
PERSONAL_NOTES = re.compile(r'\bмо(?:й|их|ем|ю|я|и|его|ей)\b|личн|сохран[её]н|журнал|ошибк|прошл\w* попытк')
SYNONYMS = (
    ('указател', 'pointer'), ('шаблон', 'template'), ('наследован', 'inheritance'), ('итератор', 'iterator'),
    ('массив', 'array'), ('ссылк', 'reference'), ('рекурс', 'recurs'), ('функци', 'function'),
    ('определител', 'determinant'), ('лаплас', 'laplace'), ('разложен', 'expansion'),
    ('пространств', 'space'), ('вектор', 'vector'),
    ('базис', 'basis'), ('матриц', 'matri'), ('крамер', 'cramer'), ('линейн', 'linear'),
    ('отношени', 'relation'), ('индукци', 'induction'), ('граф', 'graph'), ('множеств', 'set'),
    ('вероятност', 'probabilit'), ('спрос', 'demand'), ('предложени', 'supply'), ('эластичн', 'elasticity'),
    ('динамич', 'dynamic'), ('памят', 'memory'), ('параметр', 'paramet'), ('аргумент', 'argument'),
    ('освобожд', 'deallocat'), ('перегруз', 'overload'), ('сортиров', 'sort'), ('конструктор', 'constructor'),
    ('сложност', 'complexity'), ('производн', 'derivative'), ('обратн', 'inverse'),
    ('координат', 'coordinat'), ('переход', 'change'), ('ранг', 'rank'), ('ортогон', 'orthogon'),
    ('собственн', 'eigen'), ('транспонир', 'transpos'), ('перестанов', 'permutat'),
    ('исключени', 'exclusion'), ('включени', 'inclusion'), ('отношен', 'relation'),
    ('тейлор', 'taylor'), ('маклорен', 'maclaurin'), ('лагранж', 'lagrange'), ('коши', 'cauchy'),
    ('предел', 'limit'), ('последовательност', 'sequence'), ('непрерыв', 'continu'),
    ('экстремум', 'extrem'), ('перегиб', 'inflection'), ('выпукл', 'convex'), ('многочлен', 'polynomi'),
    ('полином', 'polynomi'), ('комплексн', 'complex'), ('определен', 'definition'),
    ('след', 'trace'), ('инверс', 'inversion'), ('цикл', 'cycle'),
    ('симметрич', 'symmetric'), ('кососимметрич', 'skew-symmetric'), ('однородн', 'homogeneous'),
    ('кратност', 'multiplicity'), ('интерполяц', 'interpolat'), ('гаусс', 'gauss'),
    ('фурье', 'fourier'), ('ряд', 'series'), ('теорем', 'theorem'), ('доказательств', 'proof'),
    ('строк', 'row'), ('столбц', 'column'), ('уравнен', 'equation'), ('систем', 'system'),
    ('логическ', 'logic'), ('истинност', 'truth'), ('эквивалент', 'equivalen'),
    ('класс', 'class'), ('ссылочн', 'reference'), ('адрес', 'address'), ('объект', 'object'),
    ('алгоритм', 'algorithm'), ('связн', 'connected'), ('дерев', 'tree'), ('символ', 'character'),
    ('виртуальн', 'virtual'), ('деструктор', 'destructor'),
    ('инициализац', 'initializ'), ('исключен', 'exception'), ('правил', 'rule'), ('виет', 'viet'),
    ('независим', 'independen'), ('размерност', 'dimension'), ('бином', 'binomi'),
)
STOP = ('найд', 'покаж', 'напиш', 'кинь', 'откро', 'пришл', 'подск', 'котор', 'како', 'как', 'каки', 'кака',
        'тема', 'тему', 'темы', 'темати', 'чего', 'чем', 'есть', 'лишь', 'файл', 'ссылк', 'перв', 'страниц',
        'искать', 'разобран', 'описыва', 'посмотр', 'отыска', 'найдет', 'рассмотр', 'упомина',
        'лаборатор', 'лекци', 'семинар', 'пособ', 'конспект', 'материал', 'текст', 'сохранен', 'документ',
        'домаш', 'задан', 'листок', 'услови', 'стоит', 'прочита', 'дропбокс', 'пожалуйст', 'dropbox', 'google',
        'drive', 'раздел', 'поясн', 'расскаж', 'учебн', 'pdf', 'стр', 'номер', 'пишут', 'написан', 'найти',
        'дай', 'что', 'где', 'для', 'мне', 'откуда', 'прочит', 'скачат', 'отправь',
        'вики', 'wiki', 'notes', 'lab', 'lecture', 'seminar', 'problem', 'set', 'содерж', 'папк', 'поиск',
        'рукописн', 'скан', 'проходил', 'разбирал', 'рассматривал', 'занимал', 'слайд', 'пример',
        'можно', 'объясн', 'рассказ', 'части', 'такое', 'такой',
        'было', 'были', 'была', 'есть', 'pilot', 'пилот', 'обычн', 'основн', 'верси', 'абзац',
        'записк', 'пунк', 'происход', 'сказан', 'сведения', 'всем', 'точны', 'точно', 'дослов')


def numbered_work(text):
    q = text.casefold().replace('ё', 'е').replace('_', ' ')
    for kind, pattern in WORKS.items():
        after = re.search(fr'(?<!\w)(?:{pattern})\s*({N})(?!\w)', q)
        before = re.search(fr'(?<!\w)({N})\s+(?:{pattern})(?!\w)', q)
        # A filename such as "03 Lecture 21-09-2026.pdf" has a date after the label.
        if after and re.match(r'[-./]\d{1,2}[-./]\d{2,4}\b', q[after.end():]):
            after = None
        match = after or before
        if not match:
            continue
        raw = match[1].lstrip('№# ').removeprefix('номер').strip()
        if raw[0].isdigit():
            number = raw.split('-')[0].translate(str.maketrans('абвс', 'abbc')).lstrip('0') or '0'
        else:
            number = str(next(i for i, word in enumerate(ORDINALS, 1) if raw.startswith(word)))
        return kind, number
    return None


def requested_page(q):
    numbers = set()
    for match in PAGE_REF.finditer(q.replace('ё', 'е')):
        raw = match[1] or match[2]
        if raw[0].isdigit():
            digits = re.match(r'\d+', raw)[0]
            numbers.add(int(digits) if len(digits) <= 4 else 0)
        else:
            numbers.add(next(i for i, word in enumerate(ORDINALS, 1) if raw.startswith(word)))
    if not numbers:
        return None
    if (len(numbers) != 1 or 0 in numbers
            or re.search(fr'{PAGE_LABEL}\s*\d+\s*(?:[-–—,]|\bи\b)\s*\d+', q)):
        raise ValueError
    return numbers.pop()


def file_concepts(q, courses=()):
    text = without_course(q, courses).casefold().replace('ё', 'е')
    text = re.sub(r'\b(?:дай|покажи|найди|как звучит)\s+определение\b', ' ', text)
    words = [w for w in re.findall('[a-zа-я]{3,}', text)
             if w not in ('про', 'или', 'при', 'the', 'for', 'and', 'все', 'этот', 'этом', 'там', 'what',
                          'where', 'which', 'для', 'его', 'нее', 'нем', 'либо', 'мой', 'мои', 'моя',
                          'математики', 'пример', 'ещё', 'еще', 'когда', 'нужен', 'нужна', 'надо', 'чем')
             and not w.startswith((*STOP, *ORDINALS))]
    concepts = []
    for word in words:
        variants = next(((ru, en) for ru, en in SYNONYMS if word.startswith((ru, en))), None)
        # A coincidental prefix is not a translation, e.g. «следующий» and «след».
        if variants and variants[0] in ('след', 'цикл', 'граф', 'ряд') and word.startswith(variants[0]) and not (
                re.fullmatch(r'(?:а|у|е|ом|ы|ов|ам|ами|ах|ическ\w*)?', word[len(variants[0]):])):
            variants = None
        concepts.append(variants or (word[:7],))
    return list(dict.fromkeys(concepts))[:12]


def file_terms(q, courses=()):
    return list(dict.fromkeys(t for pair in file_concepts(q, courses) for t in pair))[:24]


def contains_concepts(text, concepts):
    normalized = text.casefold().replace('ё', 'е')
    return all(any(re.search(r'(?<!\w)' + re.escape(t), normalized) for t in variants)
               for variants in concepts)


def visible_documents(reader, q, courses):
    group = (group_for(reader.db, reader.uid, q) or '').split('-')[0]
    docs = reader.db.study.documents(reader.uid, course=courses[0] if len(courses) == 1 else None)
    return [d for d in docs if (not courses or d['course'] in courses)
            and (d['audiences'] == '*' or group in d['audiences'].split(','))]


def document_ref(doc, page=None, name=None, group=None):
    label = f"{CATALOG[doc['course']][0]} · {doc['title']}"
    if name and name != doc['title']:
        label += f' · {name}'
    if page:
        label += f' · стр. {page}'
    result = {**cite(label, doc['url'] or None, doc), 'document_id': doc['id'], 'page': page}
    if name:
        result['filename'] = name
    if group and doc['audiences'] != '*':
        result['group'] = group
    return result


def deadline_rows(reader, q, group):
    user = reader.db.user(reader.uid)
    if user and group == user['audience'] and not re.search(r'wiki|вики', q):
        return reader.items(None)
    # A query for a different group must never include the owner's private tasks or corrections.
    rows = []
    for r in reader.db.effective_assignment_rows(group, reader.uid).values():
        if not r['source'].startswith('wiki:') or (reader.courses and r['course'] not in reader.courses):
            continue
        state = reader.db.source_status(r['source'])
        rows.append(dict(r) | {'id': None, 'subject': CATALOG[r['course']][0],
                               'update_failed': not state or bool(state['error']),
                               'last_success': state['last_success'] if state else None})
    return rows


def uncertain(row):
    external = row['source'] == SMART or row['source'].startswith('wiki:')
    return row.get('update_failed') or external and not recent(row.get('last_success'), 24)


def matching_personal_subjects(rows, question):
    """Some private courses have no Wiki alias. Match their full names, including common inflections."""
    titles = {r['subject'] for r in rows if r.get('subject')}
    matched = set()
    for title in titles:
        if mentions_title(title, question):
            matched.add(title)
            continue
        words = re.findall(r'[\w+]+', title.casefold().replace('ё', 'е'))
        if not words or not any(len(w) >= 5 for w in words):
            continue
        tokens = []
        for word in words:
            if re.fullmatch(r'[а-я]{5,}', word):
                stem = re.sub(r'(?:ая|ое|ие|ый|ий|ые|а|я|ь|о)$', '', word)
                tokens.append(re.escape(stem) + r'(?:ая|ой|ое|ому|ий|ый|ые|ие|ам|е|и|а|ы|у|ю|ь|о)?')
            else:
                tokens.append(re.escape(word))
        if re.search(r'\bпо\s+' + r'\s+'.join(tokens) + r'(?!\w)', question.replace('ё', 'е')):
            matched.add(title)
    return matched


def deadline_list(reader, q):
    if (reader.focus or not re.search(r'дедлайн|срок\w* (?:сдачи|по)|что .*сда[тв]|что сда[её]м|deadline|'
                                      r'дат[ыу] (?:сдачи|домаш|дз\b)', q)
            or re.search(r'перен[ое]|менял|измен|истори|ошибк|оценк|балл|прогноз|почему|объясни|успею|'
                         r'формул|практикум|экзамен|пересда|(?:^| )за \d+ мин', q)):
        return None
    nearest = re.search(r'ближайш|следующ|ближ[ае]|сам\w* близк|что (?:нужно |надо )?сдать первым|срочн', q)
    explicit = EXPLICIT_DATE.search(q) or re.search(r'\b' + MONTH + r'\b', q)
    academic = reader.courses and re.search(r'дедлайн|что сдава|deadline', q)
    if not (nearest or explicit or academic or GROUP.search(q) or not reader.courses and re.search(r'\bпо\s+\w{3,}', q)):
        return None
    if not explicit and not GROUP.search(q) and (BY_TIME.search(q) or available_minutes(q) or
                                                 re.search(r'сравн|в первую очередь|начать|выбра[тл]|\bили\b', q)):
        # A question about choosing a feasible task also needs its duration and progress.
        return None
    group = group_for(reader.db, reader.uid, q)
    if not group:
        return insufficient('Уточни группу для проверки сроков работ.')
    now = now_moscow()
    try:
        dates = day_range(q, now.date())
    except (ValueError, OverflowError):
        return insufficient('Укажи дату или интервал, например «с 9 по 15 января».')
    if not dates and re.search(r'семестр|модул|сесси|час[а-я]*\b|минут', q):
        return None
    source = deadline_rows(reader, q, group)
    if not reader.courses and re.search(r'\bпо\b', q):
        private_titles = matching_personal_subjects(source, q)
        if private_titles:
            source = [r for r in source if r['subject'] in private_titles]
        elif unknown_subject(q):
            return insufficient('Уточни предмет для поиска сроков. Вопрос не удалось связать с доступными курсами.')
    requested = [kind for kind in ('lab', 'hw', 'contest') if re.search(fr'\b(?:{WORKS[kind]})\b', q)]
    if requested:
        source = [r for r in source if (numbered_work(r['title']) or ('',))[0] in requested]
    past = bool(re.search(r'прошл|истек|просроч|долг|были|бывши', q))
    found = []
    for r in source:
        if not r.get('deadline') or r.get('completed_at') and not past:
            continue
        day = r['deadline'][:10]
        if dates and not dates[0].isoformat() <= day <= dates[1].isoformat():
            continue
        elapsed = (day < now.date().isoformat() if len(r['deadline']) == 10
                   else datetime.fromisoformat(r['deadline']) < now)
        if (not dates or nearest or past) and elapsed != past:
            continue
        found.append(r)
    found.sort(key=lambda i: i['deadline'], reverse=past)
    if not found:
        return insufficient(f'В доступных работах для {group} нет подтверждённых сроков на этот период.')
    if nearest and not re.search(r'дедлайны|сроки|ближайшие', q):
        found = [i for i in found if i['deadline'][:10] == found[0]['deadline'][:10]]
    refs = [dict(title=r['subject'] + ' · ' + r['title'], url=r.get('url'), id=r.get('id')) for r in found[:12]]
    if any(uncertain(r) or r.get('deadline_conflict') for r in found):
        return insufficient('Не все сроки удалось подтвердить. Проверь обновления источников.', refs)
    header = f'Сроки из доступных источников · {group}'
    lines = [f"{i['subject']} · {i['title']} · {deadline_label(i['deadline'])}" for i in found[:12]]
    if len(found) > 12:
        lines.append('Показаны первые 12 записей. Уточни предмет или период.')
    return evidence('\n'.join([header, *lines]), refs, partial=len(found) > 12)


def requested_works(q, work):
    """Resolve both “HW1 и HW2” and “1 и 2 домашки” without treating the group as a work."""
    text = GROUP.sub(' ', q.casefold().replace('ё', 'е'))
    text = EXPLICIT_DATE.sub(' ', text)
    if not re.search(r'\bи\b|,|[0-9]\s*[-–—]\s*[0-9]', text):
        return [work]
    wanted = []
    for kind in ('hw', 'contest', 'lab'):
        noun = fr'(?:{WORKS[kind]})'
        sequence = fr'({N}(?:\s*(?:,|\bи\b|[-–—])\s*{N})*)'
        for pattern in (fr'(?<!\w){noun}\s*{sequence}(?!\w)', fr'(?<!\w){sequence}\s+{noun}(?!\w)'):
            for match in re.finditer(pattern, text):
                group = match[1]
                tokens = re.split(r'\s*(?:,|\bи\b|[-–—](?=\s*\d))\s*', group)
                if re.search(r'\d\s*[-–—]\s*\d', group):
                    if not (len(tokens) == 2 and all(t.isdecimal() for t in tokens)):
                        return []
                    start, last = map(int, tokens)
                    if not start <= last < start + 12:
                        return []
                    tokens = map(str, range(start, last + 1))
                for token in tokens:
                    value = numbered_work(f'{kind} {token}')
                    if value and value not in wanted:
                        wanted.append(value)
    return wanted or [work]


def named_deadline(reader, q, work):
    if not work or work[0] not in ('hw', 'contest', 'lab') or not DEADLINE.search(q):
        return None
    if re.search(r'оценк|результат|балл|предполож|если|отправил ли|сдал ли|засчит', q):
        return None
    if unknown_subject(q):
        return insufficient('Не удалось определить предмет для этой работы. Укажи название курса ПАД.')
    group = group_for(reader.db, reader.uid, q)
    if not group:
        return insufficient('Укажи группу, чтобы проверить срок конкретной работы.')
    works = requested_works(q, work)
    if not works or len(works) > 12 or (len(works) > 1 and len(reader.courses) > 1):
        return insufficient('Уточни один предмет и до 12 номеров работ.')
    candidates = deadline_rows(reader, q, group)
    results = [_work_deadline(reader, q, group, w, candidates) for w in works]
    if len(results) == 1:
        return results[0]
    refs, lines = [], []
    for (kind, number), result in zip(works, results):
        label = f'{kind.upper()} {number} · ' if result['status'] == 'insufficient' else ''
        lines.append(label + result['answer'])
        refs.extend(result['sources'])
    text = '\n\n'.join(lines)
    if all(r['status'] == 'insufficient' for r in results):
        return insufficient(text, refs)
    return evidence(text, refs, partial=any(r['status'] != 'answered' for r in results))


def _work_deadline(reader, q, group, work, candidates):
    rows = [r for r in candidates if numbered_work(r['title']) == work]
    if not rows:
        return insufficient('Для этой работы и группы не нашёл подтверждённого срока.')
    refs = [dict(title=r['subject'] + ' · ' + r['title'], url=r.get('url'), id=r.get('id')) for r in rows]
    if len(rows) > 1:
        return {**insufficient('Уточни предмет или источник задания.', refs),
                'choices': list(dict.fromkeys(r['subject'] for r in rows))}
    row = rows[0]
    if uncertain(row) or not row.get('deadline'):
        return insufficient('Актуальный срок этой работы не подтверждён. Проверь первоисточник.', refs)
    if row.get('deadline_conflict'):
        return insufficient(f"Сроки расходятся. В карточке {deadline_label(row['deadline'])}, "
                            f"в источнике {deadline_label(row['source_deadline'])}.", refs)
    text = f"{row['subject']} · {row['title']} · {deadline_label(row['deadline'])}"
    from .wiki_reference import mentioned_courses
    course = row.get('course') or next(iter(mentioned_courses(row['subject'])), None)
    docs = [d for d in visible_documents(reader, q, [course]) if d['url'] == row.get('url')]
    verified_file = verified_time = False
    if (len(docs) == 1 and docs[0]['checked'] and not docs[0]['error']
            and (docs[0]['origin'] == 'user' or recent(docs[0]['checked'], 24 * 14))):
        pages = reader.db.study.search(reader.uid, ['deadline'], identities=[docs[0]['id']], group=group)
        for page in pages:
            found = re.search(r'(?im)^deadline\s*:\s*(\d\d\.\d\d\.\d{4})([^\n]{0,40})', page['text'])
            if found:
                refs.append(document_ref(docs[0], page['page'], page['filename'], group))
                try:
                    day = datetime.strptime(found[1], '%d.%m.%Y').date().isoformat()
                except ValueError:
                    continue
                clock = re.search(r'\b([01]\d|2[0-3]):[0-5]\d\b', found[2])
                if day != row['deadline'][:10] or (clock and len(row['deadline']) > 10
                                                       and clock[0] != row['deadline'][11:16]):
                    return insufficient(text + '\nВ файле другой срок. ' + found[0], refs)
                verified_file, verified_time = True, bool(clock)
                text += f"\nНа стр. {page['page']} файла задания указано «{found[0].strip()}»."
                break
    if not verified_file and re.search(r'\bpdf\b|(?:из|по|в) (?:сам\w+ )?(?:файл|документ)', q):
        return evidence(text + '\nПодтвердить срок по тексту файла не удалось.', refs, partial=True)
    if not verified_time and len(row['deadline']) == 10 and re.search(r'во сколько|часу|время|времени', q):
        return evidence(text + '\nВремя сдачи не подтверждено.', refs, partial=True)
    return evidence(text, refs)


def relevance(text, terms):
    """Prefer a nearby phrase to terms scattered across unrelated parts of the page."""
    body = text.casefold().replace('ё', 'е')
    positions = sorted((m.start(), m.end(), term) for term in terms
                       for m in re.finditer(r'(?<!\w)' + re.escape(term), body))
    counts = Counter(match[2] for match in positions)
    adjacent = any(a[2] != b[2] and 0 <= b[0] - a[1] <= 12 for a, b in zip(positions, positions[1:]))
    return len(counts), int(adjacent), sum(min(n, 4) for n in counts.values())


def definition(text, concepts):
    """Prefer a labelled definition of the requested concept over a passing mention."""
    candidates = []
    for label in re.finditer(r'\b(?:Definition|Определение)\s+\d+(?:\.\d+)*\.?', text, re.I):
        body = text[label.end():]
        if not contains_concepts(body[:95], concepts):
            continue
        lead = re.sub(r'^\s*(?:(?:a|an|the)\s+)?', '', body, flags=re.I)
        if any(re.match(re.escape(term), lead, re.I) for pair in concepts for term in pair):
            return 2, text[label.start():]
        if len(concepts) > 1 or contains_concepts(lead[:30], concepts):
            candidates.append(text[label.start():])
    return (1, candidates[0]) if candidates else (0, '')


def excerpt(text, terms, limit=620, *, start_at_heading=False):
    if not readable(text):
        return ''
    lines = [normalize(line) for line in clean_text(text).splitlines() if line.strip()]
    if not lines:
        return ''
    best = 0 if start_at_heading else max(range(len(lines)), key=lambda i: relevance(lines[i], terms))
    focus = '\n'.join(lines[max(0, best - 1):])
    # Avoid returning a garbled PDF font mapping as an answer.
    if len(re.findall(r'[a-zа-яё]{3}', focus, re.I)) < 2 and len(focus) > 80:
        return ''
    if len(focus) > limit:
        end = max(focus.rfind('\n', limit // 2, limit), focus.rfind('. ', limit // 2, limit))
        return focus[:end if end > 0 else limit].rstrip() + '…'
    return focus


def lecture_date(reader, group, doc, work, q):
    """A date printed on a handout is evidence about the document, not a calendar booking."""
    first = reader.db.study.search(reader.uid, (), identities=[doc['id']], page=1, group=group, limit=1)
    if not first:
        return None
    in_name = re.search(r'\b(\d\d-\d\d-20\d\d)\b', doc['title'])
    in_text = re.search(r'\bLecture\s+(\d{1,3})\s*\((\d\d\.\d\d\.20\d\d)\)', first[0]['text'][:320], re.I)
    if not in_text:
        return None
    sources = [document_ref(doc, 1)]
    if str(int(in_text[1])) != work[1]:
        return insufficient('Номер лекции в названии не совпадает с номером внутри документа.', sources)
    when = bool(re.search(r'\bкогда\b|\bдат[ауые]\b|\bчисла\b', q))
    if in_name and in_name[1].replace('-', '.') != in_text[2]:
        caption = (f'Даты расходятся. В названии файла — {in_name[1].replace("-", ".")}, '
                   f'на первой странице — {in_text[2]}. Дата занятия не подтверждена.')
        if when:
            return insufficient(caption, sources)
        return caption
    if when:
        return evidence(f"На первой странице лекции {work[1]} указана дата {in_text[2]}.", sources)
    return None


async def file_answer(reader, q, work, *, selected=None, member=None):
    topic_search = bool(reader.courses and re.search(r'где (?:искать|найти|прочитать|посмотреть)|'
                                                     r'найди (?:тем[ыу]|объяснение)|что такое|дай определение', q))
    if not (FILE.search(q) or selected or topic_search or (work and work[0] in ('lecture', 'seminar'))):
        return None
    if not selected and (PERSONAL_NOTES.search(q) and not EXPLICIT_FILE.search(q)
                         or re.search(r'измен|перенос|истори[юия] (?:срок|оцен|дедлайн)|оценк|оцениван|балл|почему|ошибк', q)
                         or 'формул' in q and not EXPLICIT_FILE.search(q) and not work):
        return None
    if not selected and re.search(r'\b(?:wiki|вики)\b', q) and not (EXPLICIT_FILE.search(q) or work):
        return None
    courses = reader.courses
    docs = visible_documents(reader, q, courses)
    if not docs:
        if selected or EXPLICIT_FILE.search(q):
            return insufficient('По этому предмету и группе нет загруженных файлов.')
        return None
    if selected:
        docs = [d for d in docs if d['id'] == selected]
        if docs:
            q = q.replace(docs[0]['title'].casefold(), '')
    if work:
        docs = [d for d in docs if numbered_work(d['title']) == work]
    if work and work[0] == 'seminar' and len(docs) > 1:
        notes = [d for d in docs if re.search('notes|конспект', d['title'], re.I)]
        if notes and re.search(r'notes|рукопис|конспект|скан|запис', q):
            docs = notes
        elif notes and re.search(r'услови|задач|задани|листок', q):
            docs = [d for d in docs if d not in notes]
    if re.search(r'\b(?:pilot|пилот\w*)\b', q):
        docs = [d for d in docs if 'pilot' in d['title'].casefold()]
    elif re.search(r'обычн\w* семинар|основн\w* верси', q):
        docs = [d for d in docs if 'pilot' not in d['title'].casefold()]
    if re.search('dropbox|дропбокс', q):
        docs = [d for d in docs if 'dropbox' in d['url']]
    elif 'google drive' in q:
        docs = [d for d in docs if 'google.' in d['url']]
    if not work and not selected:
        kinds = [kind for kind, pattern in WORKS.items() if re.search(fr'\b(?:{pattern})\b', q)]
        if kinds:
            docs = [d for d in docs if (numbered_work(d['title']) or ('',))[0] in kinds]
        elif 'конспект' in q:
            preferred = [d for d in docs if re.search(r'notes|конспект|english version', d['title'], re.I)]
            docs = preferred or docs
    if not docs:
        return insufficient('Для указанного предмета, группы и номера нет доступного файла.')
    if not courses and len({d['course'] for d in docs}) > 1 and work:
        return {**insufficient('Уточни, по какому предмету нужен файл.'),
                'choices': [CATALOG[k][0] for k in dict.fromkeys(d['course'] for d in docs)]}
    group = group_for(reader.db, reader.uid, q)
    members = []
    if len(docs) == 1 and (selected or docs[0]['origin'] == 'user'):
        members = [r['filename'] for r in reader.db.study.members(reader.uid, docs[0]['id'], group)]
        exact = [name for name in members if name.casefold() in q]
        if len(exact) > 1:
            exact = [name for name in exact if not any(name != n and name in n for n in exact)]
        if len(exact) == 1:
            member = exact[0]
            q = q.replace(member.casefold(), '')
        if len(exact) > 1 or member and member not in members:
            return insufficient('Уточни один файл из доступных в этой папке.')
    try:
        page = requested_page(q)
    except ValueError:
        return insufficient('Укажи одну страницу с номером от 1.')
    terms_query = PAGE_REF.sub(' ', q.replace('ё', 'е'))
    concepts = file_concepts(terms_query, courses)
    terms = file_terms(terms_query, courses)
    if len(members) > 1 and not member and (page or not concepts):
        opts = members[:12]
        if len(members) > len(opts):
            entries = 'Показаны первые 12. Можно также указать полное имя с расширением.'
        else:
            entries = 'Укажи файл внутри папки, чтобы найти нужную страницу.'
        return {**insufficient(f'В папке несколько файлов. {entries}', [document_ref(docs[0])]),
                'choices': opts, 'member_options': True}
    if not work and not selected and not terms and not EXPLICIT_FILE.search(q) and not courses:
        return None
    name_match = [d for d in docs if concepts and contains_concepts(d['title'], concepts)]
    if name_match and not work:
        docs = name_match
    want_link = re.search(r'ссылк|скача|открой|пришли|кинь|где (?:файл|найти)', q)
    if (want_link and (work or name_match or len(docs) == 1)) or (
            not work and not terms and page is None and not selected):
        refs = [document_ref(d) for d in docs[:12]]
        return evidence('Материалы по запросу\n' + '\n'.join(r['title'].split(' · ', 2)[0] + ' · ' + d['title']
                        for r, d in zip(refs, docs)), refs, partial=len(docs) > 12)
    if work and name_match:
        docs = name_match
    if work and len(docs) > 1 and not selected:
        return insufficient('Нашлось несколько версий. Уточни название или открой нужный файл в источниках.',
                            [document_ref(d) for d in docs[:8]])
    identities = [d['id'] for d in docs if not d['error'] and d['checked']
                  and (d['origin'] == 'user' or recent(d['checked'], 24 * 14))]
    if not identities:
        return insufficient('Есть ссылка на материал, но нет подтверждённого текста. Открой оригинал.',
                            [document_ref(d) for d in docs[:3]])
    warning = None
    if work and work[0] == 'lecture' and len(docs) == 1:
        warning = lecture_date(reader, group, docs[0], work, q)
        if isinstance(warning, dict):
            return warning
        if not warning and re.search(r'\bкогда\b|\bдат[ауые]\b|\bчисла\b', q):
            return insufficient('Внутри материала не удалось подтвердить дату лекции.', [document_ref(docs[0])])
    def search(words):
        return reader.db.study.search(reader.uid, words, identities=identities, page=page, group=group, filename=member,
                                      limit=96 if words and not work else 24)
    rows = search(terms)
    nearby = []
    if terms and not page and not work and not member:
        # Translate common course vocabulary into lexical anchors. The neural ranker can
        # disambiguate passages, but cannot independently verify a claim or a deadline.
        subject = without_course(q, courses)
        words = ' '.join(t for t in terms if t.isascii())
        nearby = await semantic.search(reader.db.study, reader.uid, subject + ' ' + words,
                                       group=group, identities=identities, limit=12)
        for r in nearby:
            if any(w in r['text'].casefold() for w in terms):
                rows.append(r)
    if not rows and (work or name_match or selected) and not page and (not terms or re.search('тема|о ч[её]м|услови', q)):
        rows = search([])
    if page:
        rows = rows or search([])
    if concepts and not name_match:
        rows = [r for r in rows if contains_concepts(r['text'], concepts)]
    if not rows:
        if nearby:
            return insufficient('Точного совпадения нет. Похожие фрагменты для проверки указаны в источниках.',
                                [document_ref(r, r['page'], r['filename'], group) for r in nearby[:2]])
        return insufficient('Такой страницы или подтверждения темы в выбранных файлах не нашлось.',
                            [document_ref(d) for d in docs[:2]] if work else [])
    define = bool(concepts and re.search(r'что такое|определени|что значит|как определя', q))
    # Prefer actual headings to references in homework, indexes and tables of contents.
    def heading(text, row):
        return (bool(concepts) and row['page'] == 1 and
                re.match(r'^(?:\d{1,3}\s+)?(?:lecture|лекция|seminar|семинар)\b', text, re.I)
                and contains_concepts(text[:72], concepts))

    def rank(row):
        text = clean_text(row['text'])
        hits, phrase, mentions = relevance(text, terms)
        headline = relevance(text[:120], terms)[0]
        return (text.count('. . .') > 2, -definition(text, concepts)[0] if define else not heading(text, row),
                -hits, -phrase, -headline, -row.get('similarity', 0), -mentions)
    rows.sort(key=rank)
    refs, snippets, seen = [], [], set()
    has_definition = False
    for row in rows:
        if refs and rank(row)[:4] > rank(rows[0])[:4]:
            break
        key = row['id'], row['page'], row['filename']
        if key in seen:
            continue
        text = clean_text(row['text'])
        defined = definition(text, concepts)[1] if define else ''
        body = excerpt(defined or text, terms, start_at_heading=bool(defined or heading(text, row)))
        if not body or (not name_match and not contains_concepts(body, concepts)):
            continue
        has_definition |= bool(defined)
        seen.add(key)
        label = f"{row['title']} · стр. {row['page']}"
        if row['filename'] != row['title'] and (len(members) > 1 or row['title'].casefold().endswith('.zip')):
            label = f"{row['filename']} · " + label
        if row['audiences'] != '*':
            label += ' · ' + row['audiences']
        snippets.append(label + '\n' + body)
        refs.append(document_ref(row, row['page'], row['filename'], group))
        if len(refs) >= (1 if work or page or has_definition else 2):
            break
    if not refs:
        return insufficient('Не удалось надёжно прочитать текст. Открой оригинал.', [document_ref(docs[0])])
    if warning:
        snippets.insert(0, warning)
    topic_only = any(SCAN_PREFIX in snippet for snippet in snippets)
    needs_content = bool(re.search(r'формул|дослов|точн\w* текст|перепиш|решени\w* задач|докажи|прочитай|'
                                   r'что такое|определени|поясн|объясн', q))
    if topic_only:
        snippets.append('Для рукописных страниц доступен указатель тем. Формулы и ход решения смотри в оригинале.')
    if define and not has_definition:
        snippets.insert(0, 'Нашёл упоминание темы. Точного определения по этому отрывку подтвердить не могу.')
    result = evidence('\n\n'.join(snippets), refs, partial=topic_only and needs_content or define and not has_definition)
    if nearby:
        result['retrieval_model'] = semantic.MODEL
    return result
