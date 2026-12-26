"""On-demand, owner-scoped semantic labelling. No prompts, downloads or hosted inference."""
import asyncio
import hashlib
import logging
import re
import threading
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
from itertools import zip_longest

from aiohttp import web

from . import semantic
from .learning import graph_resources

LOG = logging.getLogger(__name__)
# Bound work per event-loop response and per matrix block, not the size of the student's library.
RESPONSE_SECONDS = 2.0
BLOCK = 128
NEIGHBOURS = 32
# The seed descriptions calibrate the common direction of E5 embeddings as well as
# proposing Russian labels for bilingual lectures. Students' own topics extend them.
SEEDS = {
    'пределы': 'Предел функции и последовательности, сходимость. Limits and convergence',
    'непрерывность': 'Непрерывные функции, точки разрыва. Continuity',
    'производные': 'Производная функции, дифференцирование, касательная. Derivatives',
    'интегралы': 'Определённый интеграл, первообразная, интегрирование. Integration',
    'ряды': 'Числовые ряды, ряд Тейлора. Series',
    'матрицы': 'Матрица, обратная матрица, определитель, ранг матрицы. Matrices and determinants',
    'линейные системы': 'Системы линейных уравнений, метод Гаусса. Gaussian elimination',
    'векторы': 'Векторы, базис и линейные пространства, скалярное произведение. Vector spaces',
    'собственные значения': 'Собственные значения и собственные векторы. Eigenvalues',
    'графы': 'Графы, вершины, рёбра, обход в ширину и глубину. Graph theory, DFS, BFS',
    'кратчайшие пути': 'Кратчайшие пути в графах, алгоритм Дейкстры. Dijkstra shortest paths',
    'комбинаторика': 'Комбинаторика, перестановки и сочетания. Counting combinations',
    'логика': 'Математическая логика, высказывания, предикаты. Propositional logic',
    'множества': 'Теория множеств, отношения, отображения. Set theory',
    'вероятность': 'Случайные события, вероятность, условная вероятность. Probability',
    'указатели': 'Указатели и ссылки в C++, динамическая память. Pointers and references',
    'стек и очередь': 'Стек, очередь, дек и приоритетная очередь. Stack and queue',
    'контейнеры STL': 'Векторы и итераторы в C++, стандартная библиотека шаблонов STL. std::vector and iterators',
    'деревья': 'Двоичные деревья поиска, куча, сбалансированные деревья. Binary search tree',
    'сортировка': 'Алгоритмы сортировки массива. Sorting algorithms',
    'рекурсия': 'Рекурсия и рекурсивные вызовы. Recursion',
    'классы': 'Объектно-ориентированное программирование, классы и наследование. OOP classes',
    'динамическое программирование': 'Динамическое программирование, мемоизация. Dynamic programming',
    'сложность': 'Асимптотика, вычислительная сложность алгоритма. Time complexity',
    'анализ данных': 'Анализ данных на Python, pandas и NumPy. Data analysis',
    'машинное обучение': 'Машинное обучение, модели, нейронные сети. Machine learning',
    'статистика': 'Описательная статистика, выборка, гипотеза, дисперсия. Statistics',
    'тестирование': 'Модульные тесты, отладка и проверка программ. Software testing',
    'управление версиями': 'Git, ветки репозитория и слияние изменений. Version control',
    'спрос и предложение': 'Экономика спроса и предложения, рыночное равновесие. Supply and demand',
    'инфляция': 'Макроэкономика, инфляция, экономический рост. Inflation',
    'эссе': 'Академическое письмо на английском, эссе, аргументация. English essay writing',
    'грамматика': 'Грамматика английского языка, времена глаголов. English grammar',
    'история России': 'История России, исторические события, реформы. Russian history',
}
WORD = re.compile(r'[^\W\d_]{3,}', re.UNICODE)
NOISE = frozenset('''лекция лекции лекций семинар семинара задание задания задач задачи задача домашняя
домашнее домашней работа работы лабораторная лабораторные практическая контрольная контрольной билет
номер тест тема записки заметка конспект конспекты материалы материал экзамен вопросы ответ решение
зачет пример примеры введение основы урок занятие новый презентация раздел модуль методичка файл
нужно сделать сдать pdf docx pptx для без над или под как это что чтобы при где через есть еще
новая неделе отмена занятия занятиям изучение разбор основных неделя повторение раздела
применение примерах помощь хочу мои моя разборе общий общая примером
найти проверить повторить решить показать определить написать составить выполнить использовать
когда какой какая какое какие каждый первый второй третий часть потому этого будет
если всем можно этом время вариант
все были так его наша после the and this that with for from lecture seminar homework assignment task
lesson quiz exam test notes chapter exercises introduction exercise solution document week part'''.split())
# These words are useful in phrases like "теорема Байеса", but by themselves
# they say very little about the subject of two different lectures.
GENERIC = frozenset('''закон законы теорема теоремы лемма метод методы правило правила
theorem law laws lemma method methods rule rules'''.split())
PRIVATE = re.compile(r'https?://\S+|\S+@\S+|(?:token|secret|password|ключ|пароль)\s*[:=]\s*\S+|\b\S{55,}\b', re.I)
VECTOR_CONTAINER = re.compile(r'\b(?:итератор|iterator|stl\b|std::vector|push_back)', re.I)
VECTOR_SPACE = re.compile(r'скалярн|базис|пространств|линейн|dot product|vector space', re.I)


@dataclass(frozen=True)
class Node:
    kind: str
    id: str
    title: str
    body: str
    course: str

    @property
    def ref(self):
        return self.kind, self.id

    @property
    def text(self):
        return ' '.join(PRIVATE.sub(' ', self.title + '\n' + self.body).split())[:640]


def words(text):
    return [w for w in WORD.findall(text.casefold().replace('ё', 'е')) if w not in NOISE and len(w) <= 35]


def stems(text):
    return {re.sub(r'(?<=.{4})(?:ами|ями|ыми|ая|ые|ый|ое|ах|ях|ов|ей|ом|ам|ы|и|а|у|е)$', '', w)[:7]
            for w in words(text)}


def extended_labels(nodes, candidates):
    """Propose new vocabulary from recurring titles, never arbitrary substrings of private notes."""
    counts = Counter()
    existing = set().union(*(stems(label) for label in candidates))
    for node in nodes:
        title = PRIVATE.sub(' ', node.title)
        tokens = words(title)[:12]
        phrases = {w for w in tokens if w not in GENERIC and
                   ((len(w) >= 5 and not w.endswith(('ого', 'ах', 'ов', 'а'))) or w.upper() in title)}
        phrases.update(f'{a} {b}' for a, b in zip(tokens, tokens[1:]) if len(a) + len(b) <= 42)
        counts.update(sorted(phrases))
    for phrase, count in counts.most_common(96):
        if count < 2:
            break
        if stems(phrase).isdisjoint(existing):
            candidates.setdefault(phrase, phrase)


def snapshot(database, owner):
    """Short, permission-checked reads; the worker never receives a SQLite connection."""
    db = database.connection
    by_kind = defaultdict(list)
    by_kind['topic'] = [dict(row, kind='topic') for row in db.execute(
        'SELECT id,title,course FROM learning_topics WHERE user_id=? ORDER BY updated_at DESC,id', (owner,))]
    items = database.academic.items(owner)
    for row in graph_resources(database, owner, items=items):
        by_kind[row['kind']].append(row)
    for kind, table, column in (('note', 'workspace_notes', 'updated_at'),
                                ('material', 'academic_materials', 'created_at')):
        recent = {r[0]: i for i, r in enumerate(db.execute(
            f'SELECT id FROM {table} WHERE user_id=? ORDER BY {column} DESC,id', (owner,)))}
        by_kind[kind].sort(key=lambda row: recent[row['id']])
    groups = (by_kind['topic'], by_kind['note'], by_kind['document'], by_kind['material'], by_kind['item'])
    selected = [r for batch in zip_longest(*groups) for r in batch if r is not None]
    bodies = {}
    for kind, table in (('note', 'workspace_notes'), ('material', 'academic_materials')):
        bodies.update({(kind, r[0]): r[1] for r in db.execute(
            f'SELECT id,substr(body,1,700) FROM {table} WHERE user_id=?', (owner,))})
    bodies.update({('item', x['id']): x.get('requirements') or '' for x in items})
    docs = {r['id'] for r in by_kind['document']}
    if docs:
        # A cover page alone says little. Sample the beginning, middle and end in
        # one scan, fetching text only for those rows and only for visible files.
        parts = defaultdict(list)
        user = database.user(owner)
        group = ((user['audience'] if user else None) or '').split('-')[0]
        for doc, body in db.execute('''
            WITH numbered AS (
              SELECT p.rowid AS pid, row_number() OVER w AS pos, count(*) OVER w AS n
              FROM study_passage p JOIN study_document d ON d.id=p.document
              WHERE d.owner IN (0,?) AND d.checked IS NOT NULL AND d.error IS NULL
                AND (d.audiences='*' OR instr(','||d.audiences||',', ','||?||',')>0)
              WINDOW w AS (PARTITION BY p.document ORDER BY p.rowid ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
            )
            SELECT document,substr(text,1,700) FROM study_passage WHERE rowid IN
              (SELECT pid FROM numbered WHERE pos IN (1,(n+1)/2,n)) ORDER BY rowid
        ''', (owner, group)):
            if doc in docs:
                parts[doc].append(' '.join(body.split()))
        for doc, fragments in parts.items():
            bodies['document', doc] = ' '.join(s[:640 // len(fragments)] for s in fragments)
    nodes = tuple(Node(r['kind'], r['id'], r['title'][:180],
                       bodies.get((r['kind'], r['id']), '')[:700], r['course']) for r in selected)
    manual = {frozenset((('topic', r[0]), (r[1], r[2]))) for r in db.execute(
        'SELECT topic_id,kind,target_id FROM learning_links WHERE user_id=?', (owner,))}
    manual.update(frozenset((('note', r[0]), (r[1], r[2]))) for r in db.execute(
        'SELECT note_id,kind,target_id FROM workspace_links WHERE user_id=?', (owner,)))
    manual.update(frozenset(((r[0], r[1]), (r[2], r[3]))) for r in db.execute(
        'SELECT from_kind,from_id,kind,target_id FROM workspace_edges WHERE user_id=?', (owner,)))
    return nodes, manual, sum(map(len, groups))


def key_for(*parts):
    return hashlib.sha256('\0'.join(parts).encode()).hexdigest()[:32]


class Vectors:
    """Small in-memory cache per Mini App instance. No raw text retained after inference."""
    def __init__(self):
        self.cache = OrderedDict()
        self.lock = threading.Lock()
        self.progress = 0
        self.stop = threading.Event()

    def __call__(self, texts):
        # Cancelling an HTTP request does not interrupt an already running worker.
        with self.lock:
            return self.encode(texts)

    def encode(self, texts):
        import numpy as np
        self.progress = 0
        model = semantic.local_encoder()
        if model is None:
            raise RuntimeError('Model unavailable')
        keys = [key_for(semantic.INDEX_VERSION, t) for t in texts]
        missing = {key: t for key, t in zip(keys, texts, strict=True) if key not in self.cache}
        for key in keys:
            if key in self.cache:
                self.cache.move_to_end(key)
        # Bucket by length so short titles do not get padded to a full lecture fragment.
        batches = sorted(missing, key=lambda key: len(missing[key]))
        for offset in range(0, len(batches), 8):
            if self.stop.is_set():
                raise RuntimeError('Application closed')
            batch = batches[offset:offset+8]
            vectors = model.encode([missing[key] for key in batch], query=True)
            self.cache.update(zip(batch, vectors, strict=True))
            self.progress = .95 * (offset + len(batch)) / len(batches)
        self.progress = .95
        result = np.stack([self.cache[key] for key in keys])
        while len(self.cache) > 8192:
            self.cache.popitem(last=False)
        return result


def _label_scores(nodes, candidates, topic_end, texts, titles, embed):
    """Encode full records once. Use heading evidence for distinct user topics."""
    import numpy as np

    # A long body can dilute a precise, translated heading. Only compare short
    # headings separately when a student has added concepts outside the seeds.
    headings = {i: ' '.join(PRIVATE.sub(' ', node.title).split()) for i, node in enumerate(nodes)
                if topic_end > len(SEEDS) and node.body and titles[i]}
    vectors = embed([*candidates.values(), *SEEDS.keys(), *headings.values(), *texts])
    width = len(candidates)
    heading_start = width + len(SEEDS)
    first = heading_start + len(headings)
    base = (vectors[:len(SEEDS)].mean(axis=0) + vectors[width:heading_start].mean(axis=0)) / 2
    # E5 has a high baseline cosine even between unrelated strings. Compare directions
    # relative to the same set of anchors, including when there are only two nodes.
    centered = vectors - base
    centered /= np.maximum(np.linalg.norm(centered, axis=1, keepdims=True), 1e-8)
    scores = centered[first:] @ centered[:width].T
    short_scores = centered[first:] @ centered[width:heading_start].T
    if headings:
        by_title = centered[heading_start:first] @ centered[len(SEEDS):topic_end].T
        for i, row in zip(headings, by_title, strict=True):
            best = int(row.argmax())
            j = len(SEEDS) + best
            # Require support in the body and a clear winner among competing
            # topics. Leave the original full-text score intact on a tie.
            clear = len(row) == 1 or row[best] - np.partition(row, -2)[-2] >= .06
            if clear and row[best] >= .45 and scores[i, j] >= .18:
                scores[i, j] = max(scores[i, j], .7 * row[best] + .3 * scores[i, j])
    return vectors[first:], centered[first:], scores, short_scores


def suggestions(nodes, manual, embed):
    if not nodes:
        return [], []
    import numpy as np

    candidates = dict(SEEDS)
    topics = defaultdict(list)
    for node in nodes:
        if node.kind == 'topic' and 2 <= len(node.title) <= 50 and words(node.title) and not PRIVATE.search(node.title):
            label = ' '.join(node.title.casefold().split())
            if len(topics) < 512 or label in topics:
                topics[label].append(node.id)
                candidates.setdefault(label, node.title)
    topic_end = len(candidates)
    extended_labels(nodes, candidates)
    labels = list(candidates)
    names = [stems(label) for label in labels]
    column = {name: j for j, name in enumerate(labels)}
    texts = [n.text for n in nodes]
    terms = [stems(text) for text in texts]
    keywords = [{w for w in words(text) if len(w) >= 5} for text in texts]
    titles = [set(words(node.title)) for node in nodes]
    vectors, content, scores, short_scores = _label_scores(nodes, candidates, topic_end, texts, titles, embed)
    tags, assigned, anchors = [], [], {}
    for i, node in enumerate(nodes):
        chosen = []
        assigned.append(chosen)
        if not terms[i]:
            continue
        for j in range(len(SEEDS)):
            if names[j] <= terms[i]:
                scores[i, j] = max(scores[i, j], short_scores[i, j]) + .11
        for j in np.argsort(-scores[i]):
            score, tag = scores[i, j], labels[j]
            if score < .24 or (chosen and score < scores[i].max() * .35):
                break
            if not names[j] <= terms[i] and score < (.42 if chosen else .37):
                continue
            # A C++ vector container is not, on its own, a linear algebra concept.
            if tag == 'векторы' and VECTOR_CONTAINER.search(texts[i]) and not VECTOR_SPACE.search(texts[i]):
                continue
            if tag == 'контейнеры STL' and VECTOR_SPACE.search(texts[i]) and not VECTOR_CONTAINER.search(texts[i]):
                continue
            if j >= len(SEEDS):
                # Do not label one named law or theorem as another. A phrase
                # mined from recurring titles needs actual lexical evidence.
                if node.kind == 'topic' or (j >= topic_end and not names[j] <= terms[i]):
                    continue
                if not names[j] <= terms[i] and score < (.65 if names[j] & terms[i] else .40):
                    continue
            if any(names[j] <= stems(other) or stems(other) <= names[j] for other in chosen):
                continue
            chosen.append(tag)
            tags.append(dict(kind=node.kind, id=node.id, tag=tag, key=key_for('tag', *node.ref, tag)))
            if len(chosen) == 3:
                break
        if node.kind == 'topic' and len(chosen) < 3:
            label = ' '.join(node.title.casefold().split())
            if label not in SEEDS and topics.get(label) == [node.id]:
                anchors[label] = i
    # Filtering by a custom tag should show both the material and its topic.
    # Avoid self-tags with no matching resource and ambiguous duplicate topics.
    used = {entry['tag'] for entry in tags if entry['kind'] != 'topic'}
    for label, i in anchors.items():
        if label in used:
            assigned[i].append(label)
            tags.append(dict(kind='topic', id=nodes[i].id, tag=label, key=key_for('tag', *nodes[i].ref, label)))
    pairs = []
    # Keep a bounded set of nearest neighbours for each node. A large document
    # collection never allocates a full N×N similarity matrix.
    def nearest():
        keep = min(NEIGHBOURS + 1, len(nodes))
        for start in range(0, len(nodes), BLOCK):
            if isinstance(embed, Vectors):
                if embed.stop.is_set():
                    raise RuntimeError('Application closed')
                embed.progress = .95 + .04 * start / len(nodes)
            rows = content[start:start+BLOCK] @ content.T
            for i, scores_here in enumerate(rows, start):
                neighbours = np.argpartition(scores_here, -keep)[-keep:]
                # Do not crowd out the actual topic when a class has many
                # similarly worded assignments. At most three anchors per row.
                for tag in assigned[i]:
                    if tag in anchors and i != anchors[tag]:
                        j = anchors[tag]
                        yield min(i, j), max(i, j), float(scores_here[j])
                for j in neighbours:
                    if j != i and scores_here[j] >= .055:
                        yield min(i, int(j)), max(i, int(j)), float(scores_here[j])

    seen = set()
    generic_terms = stems(' '.join(GENERIC))
    for i, j, match in nearest():
        if (i, j) in seen:
            continue
        seen.add((i, j))
        a, b = nodes[i], nodes[j]
        if not terms[i] or not terms[j] or frozenset((a.ref, b.ref)) in manual:
            continue
        common = set(assigned[i]) & set(assigned[j])
        overlap = (terms[i] & terms[j]) - generic_terms
        shared = (keywords[i] & keywords[j]) - GENERIC
        anchored = bool(common) and 'topic' in (a.kind, b.kind)
        if a.kind == b.kind == 'topic' and len(overlap) < 2 and not common and match < .65:
            continue
        # A shared, high-confidence concept can bridge languages when words differ.
        if common:
            # Compare confidence in the same tag. The strongest unrelated tags on
            # the two nodes should never amplify a weak shared secondary label.
            strength = max(min(scores[i, column[t]], scores[j, column[t]]) for t in common)
            if match < .12 and strength < .4 and not (anchored and overlap):
                continue
            if match < .23 and not overlap and strength < .39:
                continue
            if all(column[t] >= topic_end for t in common) and len(overlap) < 2 and match < .45:
                continue
        elif a.course != b.course and len(shared) < 2 and not shared & (titles[i] | titles[j]):
            # A common format (e.g. two quizzes) or a short stem like определ- in
            # "определитель"/"определение" alone is weak evidence across courses.
            # One coincident word in the bodies is insufficient without a title match.
            continue
        elif match < (.37 if len(overlap) > 1 else .48 if overlap else .55):
            continue
        rank = match + .11 * bool(common) + .15 * anchored + .03 * (a.course == b.course != 'other')
        pairs.append((rank, i, j, common))
    edges, degree = [], defaultdict(int)
    for _, i, j, common in sorted(pairs, reverse=True):
        a, b = sorted((nodes[i].ref, nodes[j].ref))
        if any(degree[ref] >= (6 if ref[0] == 'topic' else 3) for ref in (a, b)):
            continue
        degree[a] += 1
        degree[b] += 1
        edges.append(dict(from_kind=a[0], from_id=a[1], to_kind=b[0], to_id=b[1],
                          tags=sorted(common)[:2], score=round(min(1., float(vectors[i] @ vectors[j])), 4),
                          key=key_for('edge', *a, *b)))
    if isinstance(embed, Vectors):
        embed.progress = 1
    return tags, edges


def add_graph_routes(app, database, owner_id, json_object):
    db = database.connection
    embed = Vectors()
    guard = asyncio.Lock()
    known = set()
    cache = None
    worker = None

    def fingerprint(nodes, manual, total):
        return key_for(repr(nodes), repr(sorted(tuple(sorted(edge)) for edge in manual)), str(total))

    async def close(_app):
        embed.stop.set()
        if worker:
            await asyncio.gather(worker[1], return_exceptions=True)

    app.on_cleanup.append(close)

    async def graph(request):
        nonlocal cache, worker
        ref = None
        if 'id' in request.query or 'kind' in request.query:
            ref = request.query.get('kind'), request.query.get('id')
            if ref[0] not in ('topic', 'item', 'note', 'material', 'document') or not ref[1]:
                raise web.HTTPBadRequest(reason='Укажи узел графа.')
        if worker and guard.locked():
            return web.json_response(dict(pending=True, progress=int(embed.progress * 100)), status=202)
        async with guard:
            response = dict(model=semantic.MODEL, available=False, reason='', total=0,
                            indexed=0, tags=[], edges=[], rejected=[])
            if not semantic.configured():
                cache = None
                known.clear()
                response['reason'] = 'Локальная модель отключена или ещё не установлена.'
                return web.json_response(response)
            if not worker:
                nodes, manual, total = snapshot(database, owner_id)
                identity = fingerprint(nodes, manual, total)
                if not cache or identity != cache[0]:
                    cache = None
                    embed.progress = 0
                    worker = identity, asyncio.create_task(asyncio.to_thread(suggestions, nodes, manual, embed))
            if worker:
                identity, task = worker
                finished, _ = await asyncio.wait([task], timeout=RESPONSE_SECONDS)
                if not finished:
                    # A student can continue using the manual map on slow CPUs. Polls
                    # share one job and do not replay identifiers or partial private data.
                    return web.json_response(dict(pending=True, progress=int(embed.progress * 100)), status=202)
                worker = None
                try:
                    tags, edges = task.result()
                except Exception as exc:
                    LOG.warning('Local graph inference unavailable (%s)', type(exc).__name__)
                    response['reason'] = 'Не удалось запустить локальную модель.'
                    response['total'] = snapshot(database, owner_id)[2]
                    return web.json_response(response)
                # Sources can be revoked, groups switched or notes changed during inference.
                nodes, manual, total = snapshot(database, owner_id)
                if identity != fingerprint(nodes, manual, total):
                    if ref:
                        # The editor may have just saved a new version while an earlier
                        # card was being encoded. The next poll starts from fresh inputs.
                        return web.json_response(dict(pending=True, progress=0), status=202)
                    raise web.HTTPConflict(reason='Граф изменился во время анализа. Открой его заново.')
                cache = identity, tags, edges
            _, tags, edges = cache
            if ref and not any(n.ref == ref for n in nodes):
                raise web.HTTPNotFound(reason='Запись недоступна.')
            rejected = {row[0] for row in db.execute('SELECT key FROM graph_dismissals WHERE user_id=?', (owner_id,))}
            hidden = {(t['kind'], t['id'], t['tag']) for t in tags if t['key'] in rejected}
            known.clear()
            for group, rows in (('tags', tags), ('edges', edges)):
                for row in rows:
                    known.add(row['key'])
                    if ref:
                        if row['key'] in rejected:
                            continue
                        if group == 'tags' and (row['kind'], row['id']) != ref:
                            continue
                        if group == 'edges' and not any(
                                (row[k + '_kind'], row[k + '_id']) == ref for k in ('from', 'to')):
                            continue
                    if group == 'edges' and hidden and row.get('tags'):
                        row = dict(row, tags=[label for label in row['tags'] if all(
                            (row[end + '_kind'], row[end + '_id'], label) not in hidden for end in ('from', 'to'))])
                    response['rejected' if row['key'] in rejected else group].append(row)
            response.update(available=True, total=total, indexed=len(nodes))
            return web.json_response(response)

    async def dismiss(request):
        body = await json_object(request)
        key = body.get('key')
        if not isinstance(key, str) or not re.fullmatch('[a-f0-9]{32}', key) or type(body.get('reject')) is not bool:
            raise web.HTTPBadRequest(reason='Укажи связь или тег и действие.')
        with db:
            if body['reject']:
                if key not in known:
                    raise web.HTTPConflict(reason='Обнови граф, чтобы увидеть актуальные связи.')
                db.execute('INSERT OR IGNORE INTO graph_dismissals VALUES (?,?)', (owner_id, key))
            else:
                db.execute('DELETE FROM graph_dismissals WHERE user_id=? AND key=?', (owner_id, key))
        return web.json_response({'ok': True})

    app.router.add_get('/api/graph-ai', graph, allow_head=False)
    app.router.add_post('/api/graph-ai', dismiss)
