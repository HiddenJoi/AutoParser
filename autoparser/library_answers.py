"""Select the requested work, edition and audience before exposing a source passage."""
import re
from datetime import datetime

from .assistant_lookup import without_course
from .catalog import CATALOG
from .documents import clean_text, readable
from . import semantic
from .hse_answers import cite, evidence, group_for, insufficient
from .model import deadline_label, normalize
from .study_data import recent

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
FILE = re.compile(r'pdf|дропбокс|дропбокc|dropbox|диск[ае]? (?:гугл|яндекс)|google drive|гугл диск|файл|'
                  r'конспект|слайд|пособи|стр\.|страниц|материал|документ|ссылк|лекци|problem\s*set')
DEADLINE = re.compile(r'срок|дедлайн|deadline|до как|когда|во сколько|часу|сда[твч]|закрыва')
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
)
STOP = ('найд', 'покаж', 'напиш', 'кинь', 'откро', 'пришл', 'подск', 'котор', 'како', 'как', 'каки', 'кака',
        'тема', 'тему', 'темы', 'темати', 'чего', 'чем', 'есть', 'лишь', 'про', 'файл', 'ссылк', 'перв', 'страниц',
        'лаборатор', 'лекци', 'семинар', 'пособ', 'конспект', 'материал', 'текст', 'сохранен', 'документ',
        'домаш', 'задан', 'листок', 'услови', 'стоит', 'прочита', 'дропбокс', 'пожалуйст', 'dropbox', 'google',
        'drive', 'раздел', 'поясн', 'расскаж', 'учебн', 'pdf', 'стр', 'номер', 'пишут', 'написан', 'найти',
        'дай', 'что', 'где', 'для', 'мне', 'откуда', 'прочит', 'скачат', 'отправь',
        'вики', 'wiki', 'notes', 'lab', 'lecture', 'seminar', 'problem', 'set', 'содерж', 'папк', 'поиск')


def numbered_work(text):
    q = text.casefold().replace('ё', 'е').replace('_', ' ')
    for kind, pattern in WORKS.items():
        after = re.search(fr'(?<!\w)(?:{pattern})\s*({N})(?!\w)', q)
        before = re.search(fr'(?<!\w)({N})\s+(?:{pattern})(?!\w)', q)
        match = after or before
        if not match:
            continue
        raw = match[1].lstrip('№# ').removeprefix('номер').strip()
        if raw[0].isdigit():
            number = raw.split('-')[0].translate(str.maketrans('абвс', 'abbc'))
        else:
            number = str(next(i for i, word in enumerate(ORDINALS, 1) if raw.startswith(word)))
        return kind, number
    return None


def file_terms(q, courses=()):
    text = without_course(q, courses).casefold().replace('ё', 'е')
    words = [w for w in re.findall('[a-zа-я]{3,}', text) if not w.startswith((*STOP, *ORDINALS))]
    terms = []
    for word in words:
        variants = next(((ru, en) for ru, en in SYNONYMS if word.startswith((ru, en))), None)
        terms.extend(variants or (word[:7],))
    return list(dict.fromkeys(terms))[:16]


def visible_documents(reader, q, courses):
    group = (group_for(reader.db, reader.uid, q) or '').split('-')[0]
    docs = reader.db.study.documents(reader.uid, course=courses[0] if len(courses) == 1 else None)
    return [d for d in docs if (not courses or d['course'] in courses)
            and (d['audiences'] == '*' or group in d['audiences'].split(','))]


def document_ref(doc, page=None, name=None):
    label = f"{CATALOG[doc['course']][0]} · {doc['title']}"
    if name and name != doc['title']:
        label += f' · {name}'
    if page:
        label += f' · стр. {page}'
    return {**cite(label, doc['url'] or None, doc), 'document_id': doc['id'], 'page': page}


def named_deadline(reader, q, work):
    if not work or work[0] not in ('hw', 'contest', 'lab') or not DEADLINE.search(q):
        return None
    if re.search(r'оценк|результат|балл|предполож|если|отправил ли|сдал ли|засчит', q):
        return None
    group = group_for(reader.db, reader.uid, q)
    user = reader.db.user(reader.uid)
    if not group:
        return insufficient('Укажи группу, чтобы проверить срок конкретной работы.')
    if (user and group == user['audience']) and not re.search(r'wiki|вики', q):
        candidates = reader.items(None)
    else:
        candidates = [dict(r) | {'id': None, 'subject': CATALOG[r['course']][0],
                      'update_failed': bool(reader.db.source_status(r['source'])['error'])}
                      for r in reader.db.effective_assignment_rows(group, reader.uid).values()
                      if r['source'].startswith('wiki:') and (not reader.courses or r['course'] in reader.courses)]
    rows = [r for r in candidates if numbered_work(r['title']) == work]
    if not rows:
        return insufficient('Для этой работы и группы не нашёл подтверждённого срока.')
    refs = [dict(title=r['subject'] + ' · ' + r['title'], url=r.get('url'), id=r.get('id')) for r in rows]
    if len(rows) > 1:
        return {**insufficient('Уточни предмет или источник задания.', refs),
                'choices': list(dict.fromkeys(r['subject'] for r in rows))}
    row = rows[0]
    if row.get('update_failed') or not row.get('deadline'):
        return insufficient('Актуальный срок этой работы не подтверждён. Проверь первоисточник.', refs)
    if row.get('deadline_conflict'):
        return insufficient(f"Сроки расходятся. В карточке {deadline_label(row['deadline'])}, "
                            f"в источнике {deadline_label(row['source_deadline'])}.", refs)
    text = f"{row['subject']} · {row['title']} · {deadline_label(row['deadline'])}"
    from .wiki_reference import mentioned_courses
    course = row.get('course') or next(iter(mentioned_courses(row['subject'])), None)
    docs = [d for d in visible_documents(reader, q, [course]) if d['url'] == row.get('url')]
    if len(docs) == 1 and docs[0]['checked'] and not docs[0]['error']:
        pages = reader.db.study.search(reader.uid, ['deadline'], identities=[docs[0]['id']], group=group)
        for page in pages:
            found = re.search(r'(?im)^deadline\s*:\s*(\d\d\.\d\d\.\d{4})([^\n]{0,40})', page['text'])
            if found:
                refs.append(document_ref(docs[0], page['page']))
                try:
                    day = datetime.strptime(found[1], '%d.%m.%Y').date().isoformat()
                except ValueError:
                    continue
                if day != row['deadline'][:10]:
                    return insufficient(text + '\nВ файле другой срок. ' + found[0], refs)
                text += '\nВ файле задания указано «' + found[0].strip() + '».'
                break
    return evidence(text, refs)


def excerpt(text, terms, limit=620):
    if not readable(text):
        return ''
    lines = [normalize(line) for line in clean_text(text).splitlines() if line.strip()]
    if not lines:
        return ''
    best = max(range(len(lines)), key=lambda i: sum(w in lines[i].casefold() for w in terms))
    focus = '\n'.join(lines[max(0, best - 1):])
    # Avoid returning a garbled PDF font mapping as an answer.
    if len(re.findall(r'[a-zа-яё]{3}', focus, re.I)) < 2 and len(focus) > 80:
        return ''
    if len(focus) > limit:
        end = max(focus.rfind('\n', limit // 2, limit), focus.rfind('. ', limit // 2, limit))
        return focus[:end if end > 0 else limit].rstrip() + '…'
    return focus


async def file_answer(reader, q, work, *, selected=None):
    if not (FILE.search(q) or selected or (work and work[0] in ('lecture', 'seminar'))):
        return None
    if not selected and (PERSONAL_NOTES.search(q) and not EXPLICIT_FILE.search(q)
                         or re.search(r'измен|перенос|истори[юия]|оценк|формул|оцениван|балл|почему|ошибк', q)):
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
    terms = file_terms(q, courses)
    if not work and not selected and not terms and not EXPLICIT_FILE.search(q) and not courses:
        return None
    explicit_page = re.search(r'\b(?:стр(?:аниц\w*)?\.?|page)\s*(?:№\s*)?(\d+)', q)
    page = int(explicit_page[1]) if explicit_page else 1 if re.search('перв\\w* страниц', q) else None
    name_match = [d for d in docs if any(w in d['title'].casefold() for w in terms)]
    if name_match and not work:
        docs = name_match
    want_link = re.search(r'ссылк|скача|открой|пришли|кинь|где (?:файл|найти)', q)
    if (want_link and (work or name_match or len(docs) == 1)) or (
            not work and not terms and page is None and not selected):
        refs = [document_ref(d) for d in docs[:12]]
        return evidence('Материалы по запросу\n' + '\n'.join(r['title'].split(' · ', 2)[0] + ' · ' + d['title']
                        for r, d in zip(refs, docs)), refs, partial=len(docs) > 12)
    identities = [d['id'] for d in docs if not d['error'] and d['checked']
                  and (d['origin'] == 'user' or recent(d['checked'], 24 * 14))]
    group = group_for(reader.db, reader.uid, q)
    if not identities:
        return insufficient('Есть ссылка на материал, но нет подтверждённого текста. Открой оригинал.',
                            [document_ref(d) for d in docs[:3]])
    def search(words):
        return reader.db.study.search(reader.uid, words, identities=identities, page=page, group=group, limit=24)
    rows = search(terms)
    nearby = []
    if terms and not page and not work:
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
    if explicit_page or page == 1:
        rows = rows or search([])
    if not rows:
        if nearby:
            return insufficient('Точного совпадения нет. Похожие фрагменты для проверки указаны в источниках.',
                                [document_ref(r, r['page'], r['filename']) for r in nearby[:2]])
        return insufficient('Такой страницы или подтверждения темы в выбранных файлах не нашлось.',
                            [document_ref(d) for d in docs[:2]] if work else [])
    # Prefer the actual explanation over a table-of-contents reference.
    rows.sort(key=lambda row: (row['text'].count('. . .') > 2, -sum(w in row['text'].casefold() for w in terms),
                               -sum(w in row['text'][:100].casefold() for w in terms), -row.get('similarity', 0)))
    refs, snippets, seen = [], [], set()
    for row in rows:
        key = row['id'], row['page'], row['filename']
        if key in seen:
            continue
        body = excerpt(row['text'], terms)
        if not body:
            continue
        seen.add(key)
        label = f"{row['title']} · стр. {row['page']}"
        if row['filename'] != row['title'] and row['title'].casefold().endswith('.zip'):
            label = f"{row['filename']} · " + label
        if row['audiences'] != '*':
            label += ' · ' + row['audiences']
        snippets.append(label + '\n' + body)
        refs.append(document_ref(row, row['page'], row['filename']))
        if len(refs) >= (1 if work or page else 2):
            break
    if not refs:
        return insufficient('Не удалось надёжно прочитать текст. Открой оригинал.', [document_ref(docs[0])])
    result = evidence('\n\n'.join(snippets), refs)
    if nearby:
        result['retrieval_model'] = semantic.MODEL
    return result
