"""Extractive study notes and self-test cards from the current student's library.

Only the event loop reads SQLite. The background encoder receives one source at a
time, never a connection, and never needs network access or an API token.
"""
import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from itertools import batched, groupby, zip_longest

from aiohttp import web

from . import semantic
from .documents import clean_text, readable
from .learning import graph_resources


LOG = logging.getLogger(__name__)
RULES = 'Локальные правила'
RESPONSE_SECONDS = .05
CANDIDATES = 12
HIGHLIGHTS = 4


def _identity(*parts):
    encoded = json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def _visible(database, owner):
    # Assignments, answers and private workspace notes are never summarised.
    return {(r['kind'], r['id']): r for r in graph_resources(database, owner, items=())
            if r['kind'] in ('material', 'document')}


@dataclass(frozen=True)
class Source:
    owner: int
    kind: str
    id: str
    title: str
    course: str
    passages: tuple

    @property
    def key(self):
        return _identity('note', self.owner, self.kind, self.id)

    @property
    def version(self):
        # The checked timestamp has second precision and can miss a replacement.
        # Include ordered text, filenames and page references, not FTS row IDs.
        return _identity(self.key, self.title, self.course, self.passages)


def _read(database, owner, resource, positions=None):
    db = database.connection
    kind, identity = resource['kind'], resource['id']
    if kind == 'material':
        rows = db.execute("SELECT '',page,body FROM academic_materials WHERE user_id=? AND id=?", (owner, identity))
    else:
        sql = 'SELECT filename,page,text FROM study_passage WHERE document=?'
        if positions is None:
            rows = db.execute(sql + ' ORDER BY rowid', (identity,))
        else:
            rows = (row for batch in batched(positions, 500)
                    for row in db.execute(sql + ' AND rowid IN (' + ','.join('?' for _ in batch)
                                          + ') ORDER BY rowid', (identity, *batch)))
    return Source(owner, kind, identity, resource['title'], resource['course'], tuple(map(tuple, rows)))


def source_version(database, owner_id, source_kind, source_id):
    """Synchronous permission and content check for a later flashcard review."""
    row = _visible(database, owner_id).get((source_kind, source_id))
    if row:
        source = _read(database, owner_id, row)
        if source.passages:
            return source.version
    return None


async def _positions(db, visible):
    # FTS5's document field is UNINDEXED. Find row IDs in one pass per group of
    # documents rather than doing a full table scan for each individual source.
    result = {key: [] for kind, key in visible if kind == 'document'}
    for batch in batched(result, 700):
        where = ','.join('?' for _ in batch)
        cursor = 0
        while True:
            rows = db.execute('SELECT rowid,document FROM study_passage WHERE rowid>? AND document IN ('
                              + where + ') ORDER BY rowid LIMIT 512', (cursor, *batch)).fetchall()
            for cursor, key in rows:
                result[key].append(cursor)
            if len(rows) < 512:
                break
            await asyncio.sleep(0)
    return result


# Protect complete math fragments before splitting sentences, including display
# equations which span several lines of a PDF. Never cut a formula in the middle.
MATH = re.compile(r'\$\$[\s\S]{1,2048}?\$\$|\$[^$\n]{1,2048}\$|\\\([\s\S]{1,2048}?\\\)|\\\[[\s\S]{1,2048}?\\\]')
MARK = re.compile(r'\ue000(\d+)\ue001')
SPLIT = re.compile(r'\n+|(?<=[.!?])\s+(?=[А-ЯЁA-Z])')
PREFIX = re.compile(r'^(?:[\s#>*•–—-]+|\d{1,3}[.)]\s+|(?:определение|definition)\s*\d*[.:]\s*)+', re.I)
BOILERPLATE = re.compile(
    r'https?://|www\.|\S+@\S+|(?:token|secret|password|пароль)\s*[:=]|<[/!]?[a-z][^>]*>|'
    r'^\s*(?:содержание|оглавление|список литературы|copyright|all rights reserved|references|'
    r'нажмите|перейдите|войдите|страница \d+|table of contents)\b', re.I)
DEFINITION = re.compile(
    r'^(.{2,85}?)(?::\s+|\s+[—–-]\s+(?:это\s+)?|\s+(?:это|означает|представляет собой|'
    r'is(?: defined as)?|are(?: defined as)?|means)\s+)(.{5,})$', re.I)
RELATION = re.compile(
    r'^(.{2,115}?\s+(?:называется|называют|определяется|обозначается|является|равн[аоы]|равен|'
    r'используется для|позволяет|показывает|состоит из|по принципу|вычисляется по формуле|'
    r'is called|is equal to|consists of|equals|requires)\s+)(.+?)([.!]?)$', re.I)
WORD = re.compile(r'[а-яёa-z]{3,}', re.I)
UNPAIRED = re.compile(r'\$|\\[()[\]]')
LABEL = re.compile(r'^(?:тема|лекция|семинар|пример|вопрос|задача|ответ|итого|замечание|'
                   r'lecture|question|exercise|example|solution)(?:\s+\d+)?$', re.I)


def _sentences(text):
    formulas = []

    def store(match):
        formulas.append(match.group())
        return '\ue000' + str(len(formulas) - 1) + '\ue001'

    text = MATH.sub(store, clean_text(text).replace('\ue000', '').replace('\ue001', ''))
    # Undo line wraps from PDF extraction only outside protected formulae.
    text = re.sub(r'\*\*([^*\n]+)\*\*', r'\1', text)
    text = re.sub(r'(?<=[а-яёa-z])-\n(?=[а-яёa-z])', '', text)
    text = re.sub(r'(?<=[а-яёa-z,])\n(?=[а-яёa-z])', ' ', text)
    lead = ''
    for fragment in SPLIT.split(text):
        line = PREFIX.sub('', fragment.strip()).strip()
        if not line or len(line) > 500 or BOILERPLATE.search(line) or UNPAIRED.search(line):
            lead = ''
            continue
        if lead:
            line = lead + ' ' + line
            lead = ''
        if len(line) <= 120 and line.endswith((':', '—', '–', '=')):
            lead = line
            continue
        if len(line) > 500:
            continue
        line = MARK.sub(lambda m: formulas[int(m[1])], line)
        if len(line) <= 750:
            yield line


@dataclass(frozen=True)
class Fact:
    text: str
    page: int | None
    filename: str
    front: str
    back: str
    category: str
    weight: float


def _equation(formula):
    """Hide the RHS of an isolated equality, skipping indices such as the lower limit of a sum."""
    for left, right in (('$$', '$$'), ('$', '$'), (r'\(', r'\)'), (r'\[', r'\]')):
        if not formula.startswith(left):
            continue
        inside = formula[len(left):-len(right)].strip()
        depth = 0
        for i, char in enumerate(inside):
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
            elif char == '=' and depth == 0 and i and inside[i-1] not in '<>!=' and inside[i+1:].strip():
                prompt = left + inside[:i].rstrip() + r' = \ldots' + right
                return 'Восстановите равенство.\n\n' + prompt, formula, 'Формулы', 2.8
        break


def _question(text):
    # Answers always come from the same statement as the prompt.
    plain = MATH.sub(' ', text)
    if text.endswith('?'):
        return None
    formula = max(MATH.finditer(text), key=lambda m: len(m.group()), default=None)
    if not readable(plain):
        if formula and not WORD.search(plain):
            return _equation(formula.group())
        if not formula or not WORD.search(plain):
            return None
    definition = DEFINITION.match(text)
    if definition:
        term, meaning = definition.groups()
        clean_term = MATH.sub('', term)
        if (WORD.search(clean_term) and WORD.search(MATH.sub('', meaning)) and
                not UNPAIRED.search(clean_term) and not LABEL.match(clean_term.strip())):
            return f'Что означает «{term}»?', meaning, 'Определения', 3
    if formula and len(formula.group()) >= 5:
        question = text[:formula.start()] + '[…]' + text[formula.end():]
        return 'Восстановите формулу.\n\n' + question, formula.group(), 'Формулы', 2.8
    relation = RELATION.match(text)
    if relation:
        start, answer, ending = relation.groups()
        if len(answer) >= 3 and WORD.search(answer):
            return start + '[…]' + ending, answer, 'Главное', 2
    # Keep both the cue and the missing phrase substantial. Abbreviated OCR
    # scraps and headings provide no useful self-test and are best skipped.
    words = list(WORD.finditer(plain))
    if len(words) >= 6 and len(text) >= 44 and not MATH.search(text):
        pos = words[len(words) * 3 // 5].start()
        return text[:pos].rstrip() + ' […]', text[pos:], 'Главное', 1
    return None


def _candidates(source):
    title = {word[:5] for word in WORD.findall(source.title.casefold())}
    best, sections = {}, {}
    offset = 0
    for (filename, page), parts in groupby(source.passages, key=lambda row: row[:2]):
        # A long page may span several consecutive FTS rows. A single formula or
        # definition may cross that storage boundary, never the source reference.
        section = offset * 4 // len(source.passages)
        fragments = [part[2] for part in parts]
        offset += len(fragments)
        text = '\n'.join(fragments)
        for line in _sentences(text):
            key = ' '.join(line.casefold().split())
            if key in best:
                continue
            pair = _question(line)
            if not pair:
                continue
            front, back, category, weight = pair
            overlap = title.intersection(w[:5] for w in WORD.findall(key))
            weight += min(.6, .2 * len(overlap)) + .3 * (45 <= len(line) <= 280)
            best[key] = Fact(line, page, filename, front, back, category, weight)
            if section not in sections or weight >= sections[section][1].weight:
                sections[section] = key, best[key]
            if len(best) > CANDIDATES:
                # A bounded shortlist per source keeps a large PDF from monopolising the encoder.
                lowest = min(reversed(best), key=lambda k: best[k].weight)
                del best[lowest]
    # Reserve one strong candidate from each part of a long document so that
    # equally scored statements at the start do not crowd out later chapters.
    if len(best) < CANDIDATES:
        return list(best.values())
    shortlist = dict(sections.values())
    shortlist.update(sorted(best.items(), key=lambda pair: -pair[1].weight))
    return list(shortlist.values())[:CANDIDATES]


def _semantic_weights(encoder, title, facts):
    import numpy as np

    # Compare passages to the source heading and the shared topic of the candidate
    # sentences. Relative scores avoid treating E5's high cosine baseline as confidence.
    query = np.asarray(encoder.encode([title], query=True))[0]
    vectors = np.asarray(encoder.encode([fact.text for fact in facts], query=False))
    scores = vectors @ (.7 * query + .3 * vectors.mean(axis=0))
    if not np.isfinite(scores).all():
        raise ValueError('Invalid local vectors')
    return (3 * (scores - scores.min()) / max(.035, float(np.ptp(scores)))).tolist()


class Extractor:
    def __init__(self, configured):
        self.enabled = configured
        self.encoder = None

    def batch(self, entries):
        results = []
        for ref, source, cached in entries:
            version = source.version
            if cached is None or cached[0] != version:
                cached = version, *self.digest(source, version)
            results.append((ref, cached))
        return results

    def digest(self, source, version):
        facts = _candidates(source)
        if not facts:
            return None, RULES
        weights = [0.] * len(facts)
        method = RULES
        if self.enabled:
            try:
                if self.encoder is None:
                    self.encoder = semantic.local_encoder()
                if self.encoder is None:
                    self.enabled = False
                else:
                    weights = _semantic_weights(self.encoder, source.title, facts)
                    method = semantic.MODEL
            except Exception as exc:
                LOG.warning('Study digest falling back to local rules (%s)', type(exc).__name__)
                self.enabled = False

        remaining = {fact: fact.weight + boost for fact, boost in zip(facts, weights, strict=True)}
        chosen = []
        seen = set()
        while remaining and len(chosen) < HIGHLIGHTS:
            fact = max(remaining, key=remaining.get)
            del remaining[fact]
            if fact.front.casefold() in seen:
                continue
            seen.add(fact.front.casefold())
            chosen.append(fact)
            for other in remaining:
                if fact.page == other.page and fact.filename == other.filename:
                    remaining[other] -= .55
                if fact.category == other.category:
                    remaining[other] -= .45

        cards, groups = [], {}
        note_id = source.key
        multiple_files = len({fact.filename for fact in chosen}) > 1
        for fact in chosen:
            card = dict(id=_identity('card', note_id, fact.front, fact.back), front=fact.front, back=fact.back)
            location = [fact.filename] if multiple_files and fact.filename else []
            if fact.page:
                card['page'] = fact.page
                location.append(f'стр. {fact.page}')
            cards.append(card)
            citation = ' *(' + ', '.join(location) + ')*' if location else ''
            groups.setdefault(fact.category, []).append('- ' + fact.text + citation)
        body = [f'## {heading}\n\n' + '\n'.join(lines) for heading, lines in groups.items()]
        body.append('Источник — ' + source.title)
        note = dict(id=note_id, title=source.title, course=source.course, source_kind=source.kind,
                    source_id=source.id, source_version=version, body='\n\n'.join(body), cards=cards)
        if chosen[0].page:
            note['page'] = chosen[0].page
        return note, method


class Digest:
    """One progressive build per owner. Only current summaries survive a rebuild."""
    def __init__(self, database, owner):
        self.database = database
        self.db = database.connection
        self.owner = owner
        self.task = None
        self.revision = None
        self.cache = {}
        self.notes = []
        self.methods = set()
        self.progress = 0
        self.closed = False
        self.review_writes = 0

    def _revision(self):
        # total_changes covers this connection. data_version covers other writers.
        return (self.db.total_changes - self.review_writes, self.db.execute('PRAGMA data_version').fetchone()[0],
                semantic.configured(), str(semantic.model_dir()))

    async def _run(self):
        while not self.closed:
            revision = self._revision()
            if self.revision and self.revision[2:] != revision[2:]:
                self.cache.clear()
            self.revision = revision
            self.notes = []
            self.methods = set()
            self.progress = 0
            visible = _visible(self.database, self.owner)
            self.cache = {ref: value for ref, value in self.cache.items() if ref in visible}
            extractor = Extractor(revision[2])
            positions = await _positions(self.db, visible)
            # Interleave uploaded materials and library documents so both appear early.
            materials = (ref for ref in visible if ref[0] == 'material')
            documents = (ref for ref in visible if ref[0] == 'document')
            queue = (ref for pair in zip_longest(materials, documents) for ref in pair if ref)
            count = 0
            while count < len(visible):
                if self.closed or revision != self._revision():
                    break
                # Publish the first result immediately. Bound later batches by both
                # source count and text size, even for hundreds of long PDFs.
                batch, length = [], 0
                size = 1 if not count else (4 if extractor.enabled else 24)
                for ref in queue:
                    source = _read(self.database, self.owner, visible[ref], positions.get(ref[1], []))
                    batch.append((ref, source, self.cache.get(ref)))
                    length += sum(len(text) for _, _, text in source.passages)
                    if len(batch) >= size or length >= 64_000:
                        break
                for ref, record in await asyncio.to_thread(extractor.batch, batch):
                    self.cache[ref] = record
                    _, note, method = record
                    if note:
                        self.notes.append(note)
                        self.methods.add(method)
                count += len(batch)
                self.progress = min(99, count * 100 // len(visible))
            if revision == self._revision():
                self.progress = 100
                return

    async def close(self, app):
        self.closed = True
        if self.task:
            await asyncio.gather(self.task, return_exceptions=True)
        self.notes.clear()
        self.cache.clear()

    async def payload(self):
        # The request never waits for a full model load. Concurrent polls reuse one job.
        if self.task is None or (self.task.done() and self.revision != self._revision()):
            self.task = asyncio.create_task(self._run())
        job = self.task
        if not job.done():
            await asyncio.wait([job], timeout=RESPONSE_SECONDS)
        if job.done() and (error := job.exception()):
            if self.task is job:
                self.task = None
            LOG.warning('Study digest unavailable (%s)', type(error).__name__)
            raise web.HTTPServiceUnavailable(reason='Не удалось подготовить конспекты. Попробуй ещё раз.')
        # Revocation can happen mid-inference, even while the request is waiting.
        # Publish no previous text during a change of permissions or source version.
        visible = _visible(self.database, self.owner)
        if self.task is not job or self.revision != self._revision():
            return dict(model=RULES, notes=[], pending=True, progress=0)
        notes = [dict(note, cards=[dict(card) for card in note['cards']]) for note in self.notes
                 if (note['source_kind'], note['source_id']) in visible]
        model = ' + '.join(sorted(self.methods)) or RULES
        return dict(model=model, notes=notes, pending=not job.done(), progress=self.progress)


def add_digest_routes(app, database, owner_id, json_object, decorate=None):
    digest = Digest(database, owner_id)
    app.on_cleanup.append(digest.close)

    async def get(request):
        payload = await digest.payload()
        status = 202 if payload['pending'] else 200
        return web.json_response(decorate(payload) if decorate else payload, status=status,
                                 dumps=lambda value: json.dumps(value, ensure_ascii=False, separators=(',', ':')))

    app.router.add_get('/api/study-digest', get, allow_head=False)
    return digest
