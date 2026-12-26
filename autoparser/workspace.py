"""The study desk: all lookups start from the student's currently visible resources."""
import re
from collections import defaultdict
from datetime import datetime
from uuid import uuid4

from aiohttp import web

from .academic import item_id
from .assistant_lookup import search_terms
from .focus import Focus
from .learning import COURSES, Learning, exam_dates, graph_resources
from .model import SourceError, https_url, stamp
from .performance_analytics import active_sections

PAGE_SIZE = 12
PAPERS = ('material', 'document')
REFERENCE = re.compile(r'\[\[([^\[\]\n]{1,180})]]')


def _number(request, name, maximum=1000000):
    value = request.query.get(name, '0')
    if not re.fullmatch('[0-9]{1,8}', value) or int(value) > maximum:
        raise SourceError('Проверь номер страницы.')
    return int(value)


def _fold(text):
    return ' '.join(text.casefold().replace('ё', 'е').split())


def excerpt(text, terms, limit=135):
    clean = ' '.join(text.split())
    found = [i for t in terms if (i := _fold(clean).find(t)) != -1]
    first = max(0, min(found, default=0) - 30)
    return ('…' if first else '') + clean[first:first+limit] + ('…' if first+limit < len(clean) else '')


def _pair(kind, key):
    if not isinstance(kind, str) or not isinstance(key, str):
        raise SourceError('Проверь ссылку.')
    return kind, key


class Desk:
    def __init__(self, database, owner):
        self.database = database
        self.db = database.connection
        self.owner = owner

    def rows(self, sql, *params):
        return self.db.execute(sql, (self.owner, *params))

    @property
    def audience(self):
        user = self.database.user(self.owner)
        return user['audience'] if user else None

    def resources(self):
        resources = {(r['kind'], r['id']): r for r in graph_resources(self.database, self.owner)}
        for row in self.rows('SELECT id, title, course, mastery FROM learning_topics WHERE user_id=?'):
            resources['topic', row['id']] = dict(row, kind='topic')
        for row in self.rows('SELECT id, pinned, version, updated_at FROM workspace_notes WHERE user_id=?'):
            resources['note', row['id']].update(dict(row), pinned=bool(row['pinned']))
        for ref in self.rows('SELECT kind, target_id FROM workspace_pins WHERE user_id=?'):
            if tuple(ref) in resources:
                resources[tuple(ref)]['pinned'] = True
        return resources

    def location(self, key, row):
        # Archive members and even chunks of a long page may share a page number.
        # A stable content reference survives re-indexing without exposing filenames in URLs.
        return dict(filename=row['filename'], page=row['page'],
                    anchor=item_id(self.owner, 'passage', key, row['filename'], row['page'], row['text']))

    def index(self, query=''):
        refs = self.resources()
        if not query:
            return dict(resources=list(refs.values()), courses=COURSES)
        for exam in exam_dates(self.database, self.owner):
            refs['exam', exam['id']] = dict(kind='exam', id=exam['id'], title=exam['title'], course=exam['course'])
        terms = _fold(query).split()[:8]
        texts = {}
        for kind, table in (('note', 'workspace_notes'), ('material', 'academic_materials')):
            for row in self.rows(f'SELECT id,body FROM {table} WHERE user_id=?'):
                texts[kind, row[0]] = row[1]
        subjects = set()
        for item in self.database.academic.items(self.owner):
            if all(word in _fold(item['subject']) for word in terms):
                subjects.add(item['subject'])
            texts['item', item['id']] = item['subject'] + ' ' + (item.get('requirements') or '')
        for row in self.database.study.search(self.owner, re.findall(r'\w{2,50}', _fold(query)),
                                              limit=80, group=self.audience):
            ref = 'document', row['id']
            if ref in refs and ref not in texts:
                texts[ref] = row['text']
                refs[ref].update(self.location(row['id'], row))
        result = []
        for ref, row in refs.items():
            name, body = _fold(row['title']), texts.get(ref, '')
            haystack = _fold(body + ' ' + COURSES.get(row['course'], ''))
            if all(word in name or word in haystack for word in terms):
                score = sum(t in name for t in terms) * 2 + bool(row.get('pinned')) + (name == _fold(query)) * 4
                result.append((score, dict(row, excerpt=excerpt(body, terms))))
        result.sort(key=lambda pair: -pair[0])
        return dict(resources=[row for _, row in result[:40]], courses=COURSES, subjects=sorted(subjects)[:10])

    def edges(self):
        for row in self.rows("SELECT 'note',note_id,kind,target_id FROM workspace_links WHERE user_id=?"):
            yield tuple(row[:2]), tuple(row[2:])
        for row in self.rows("SELECT 'topic',topic_id,kind,target_id FROM learning_links WHERE user_id=?"):
            yield tuple(row[:2]), tuple(row[2:])
        for row in self.rows('SELECT from_kind,from_id,kind,target_id FROM workspace_edges WHERE user_id=?'):
            yield tuple(row[:2]), tuple(row[2:])

    def read(self, kind, key, *, offset=0, page=0, anchor=''):
        refs = self.resources()
        ref = kind, key
        if ref not in refs:
            raise web.HTTPNotFound(reason='Материал недоступен.')
        data = dict(refs[ref], links=[], backlinks=[])
        for start, end in self.edges():
            if start == ref and end in refs:
                data['links'].append(refs[end])
            if end == ref and start in refs:
                data['backlinks'].append(refs[start])
        if kind == 'note':
            data['body'] = self.rows('SELECT body FROM workspace_notes WHERE user_id=? AND id=?', key).fetchone()[0]
            derived = {tuple(row) for row in self.rows(
                'SELECT kind,target_id FROM workspace_links WHERE user_id=? AND note_id=? AND from_text=1', key)}
            for link in data['links']:
                link['from_text'] = (link['kind'], link['id']) in derived
        elif kind == 'material':
            data.update(dict(self.rows('SELECT body,page,url,subject,created_at FROM academic_materials '
                                       'WHERE user_id=? AND id=?', key).fetchone()))
        elif kind == 'document':
            doc = self.database.study.document(self.owner, key)
            if page or anchor:
                if anchor and not re.fullmatch('[a-f0-9]{32}', anchor):
                    raise SourceError('Проверь ссылку на фрагмент.')
                choices = self.db.execute('SELECT rowid,filename,page,text FROM study_passage '
                                          'WHERE document=? AND coalesce(page,0)=? ORDER BY rowid', (key, page))
                hit = next((row for row in choices if not anchor or self.location(key, row)['anchor'] == anchor), None)
                if not hit:
                    raise web.HTTPConflict(reason='Документ обновился. Повтори поиск, чтобы открыть нужный фрагмент.')
                first = self.db.execute('SELECT COUNT(*) FROM study_passage WHERE document=? AND rowid < ?',
                                        (key, hit['rowid'])).fetchone()[0]
                offset = first // PAGE_SIZE * PAGE_SIZE
                data['match'] = first % PAGE_SIZE
            rows = self.db.execute('SELECT page,filename,text FROM study_passage WHERE document=? '
                                   'ORDER BY rowid LIMIT ? OFFSET ?', (key, PAGE_SIZE + 1, offset)).fetchall()
            data.update(origin=doc['origin'], url=doc['url'], checked=doc['checked'], offset=offset,
                        next=offset+PAGE_SIZE if len(rows) > PAGE_SIZE else None,
                        previous=max(0, offset-PAGE_SIZE) if offset else None,
                        passages=[dict(r) for r in rows[:PAGE_SIZE]])
        if data.get('url') and not https_url(data['url']):
            data['url'] = None
        return data

    def note(self, data):
        key = data.get('id')
        if key is not None and (not isinstance(key, str) or not key):
            raise SourceError('Проверь идентификатор заметки.')
        with self.db as db:
            db.execute('BEGIN IMMEDIATE')
            if key:
                prior = self.rows('SELECT version FROM workspace_notes WHERE user_id=? AND id=?', key).fetchone()
                if not prior:
                    raise web.HTTPNotFound(reason='Заметка не найдена.')
                if type(data.get('version')) is not int or data['version'] != prior['version']:
                    raise web.HTTPConflict(reason='Заметка уже изменилась в другой вкладке. Скопируй свою версию перед обновлением.')
                if data.get('delete') is True:
                    self.rows('DELETE FROM workspace_notes WHERE user_id=? AND id=?', key)
                    self.rows("DELETE FROM workspace_links WHERE user_id=? AND "
                              "(note_id=? OR (kind='note' AND target_id=?))", key, key)
                    self.rows("DELETE FROM learning_links WHERE user_id=? AND kind='note' AND target_id=?", key)
                    return dict(deleted=True)
                version = prior['version'] + 1
            else:
                key, version = uuid4().hex, 1
            title, body, course = data.get('title'), data.get('body'), data.get('course', 'other')
            pinned, links = data.get('pinned', False), data.get('links', [])
            if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 160 or re.search(r'[\r\n\x00]', title) or
                    not isinstance(body, str) or len(body) > 32000 or '\x00' in body or
                    re.search(r'[\ud800-\udfff]', title + body) or
                    not isinstance(course, str) or course not in COURSES or type(pinned) is not bool):
                raise SourceError('Проверь заголовок, предмет и текст заметки (до 32 000 символов).')
            if not isinstance(links, list) or len(links) > 80 or not all(isinstance(r, dict) for r in links):
                raise SourceError('Допустимо до 80 ссылок в заметке.')
            refs = self.resources()
            names = defaultdict(list)
            for ref, row in refs.items():
                if ref != ('note', key):
                    names[_fold(row['title'])].append(ref)
            explicit = {_pair(x.get('kind'), x.get('target_id')) for x in links}
            targets = explicit.copy()
            for text in REFERENCE.findall(body):
                choices = names[_fold(text)]
                if len(choices) == 1:
                    targets.add(choices[0])
            if len(targets) > 80 or ('note', key) in targets or targets - refs.keys():
                raise SourceError('Проверь ссылки. Одна из них недоступна или ведёт на эту же заметку.')
            self.rows('INSERT OR REPLACE INTO workspace_notes VALUES (?,?,?,?,?,?,?,?)',
                      key, title.strip(), body, course, pinned, stamp(), version)
            self.rows('DELETE FROM workspace_links WHERE user_id=? AND note_id=?', key)
            db.executemany('INSERT INTO workspace_links VALUES (?,?,?,?,?)',
                           ((self.owner, key, kind, target, (kind, target) not in explicit)
                            for kind, target in sorted(targets)))
        return self.read('note', key)

    def pin(self, body):
        ref = _pair(body.get('kind'), body.get('id'))
        if ref[0] not in PAPERS or type(body.get('pinned')) is not bool:
            raise SourceError('Выбери материал и действие.')
        with self.db as db:
            db.execute('BEGIN IMMEDIATE')
            if ref not in self.resources():
                raise web.HTTPNotFound(reason='Материал недоступен.')
            if body['pinned']:
                self.rows('INSERT OR IGNORE INTO workspace_pins VALUES (?,?,?)', *ref)
            else:
                self.rows('DELETE FROM workspace_pins WHERE user_id=? AND kind=? AND target_id=?', *ref)
        return dict(ok=True)

    def link(self, body):
        start = _pair(body.get('from_kind'), body.get('from_id'))
        end = _pair(body.get('kind'), body.get('target_id'))
        if (start[0] not in PAPERS or end[0] not in (*PAPERS, 'item') or start == end
                or type(body.get('linked')) is not bool):
            raise SourceError('Проверь типы материалов.')
        with self.db as db:
            db.execute('BEGIN IMMEDIATE')
            refs = self.resources()
            if start not in refs or end not in refs:
                raise web.HTTPNotFound(reason='Источник или цель недоступны.')
            if body['linked']:
                self.rows('INSERT OR IGNORE INTO workspace_edges VALUES (?,?,?,?,?)', *start, *end)
            else:
                self.rows('DELETE FROM workspace_edges WHERE user_id=? AND from_kind=? AND from_id=? '
                          'AND kind=? AND target_id=?', *start, *end)
        return dict(ok=True)

    def changes(self, sources, personal_owner_id, category, offset):
        if category not in ('all', 'task', 'grade', 'material'):
            raise SourceError('Проверь фильтр событий.')
        refs = self.resources()
        events = []
        if category != 'material':
            user = self.database.user(self.owner)
            grades = active_sections(self.database, sources, user, personal_owner_id) if category != 'task' else {}
            for row in self.database.academic.changes(self.owner, include_grades=bool(grades), limit=10000,
                                                      field='grade' if category == 'grade' else None):
                if row['field'] == 'grade':
                    if row['source'] not in grades:
                        continue
                elif ('item', row['item_id']) not in refs:
                    continue
                events.append({k: row[k] for k in ('id', 'item_id', 'title', 'field', 'previous', 'current',
                                                     'observed_at', 'course')})
        if category in ('all', 'material'):
            papers = self.rows('SELECT id, created_at FROM academic_materials WHERE user_id=?')
            docs = self.db.execute('SELECT document, published_at FROM workspace_publications')
            for kind, rows in (('material', papers), ('document', docs)):
                for key, published in rows:
                    if (kind, key) in refs:
                        ref = refs[kind, key]
                        events.append(dict(id=key, kind=kind, title=ref['title'], course=ref['course'],
                                           observed_at=published, field='material'))
        # Stable tie break: multiple events from a single sync can share a timestamp.
        events.sort(key=lambda e: (datetime.fromisoformat(e['observed_at']), e['field'] != 'material',
                                   int(e['id']) if e['field'] != 'material' else e['id']), reverse=True)
        return dict(events=events[offset:offset+40], courses=COURSES,
                    next=offset+40 if len(events) > offset+40 else None)

    def review(self, round_id, ticket, enabled):
        session = Learning(self.database, self.owner).session(round_id)
        if session['phase'] != 'finished':
            raise web.HTTPConflict(reason='Сначала заверши попытку.')
        answer = next((a for a in session['answers'] if a['ticket_id'] == ticket and a['answer'].strip()), None)
        exam = next((e for e in exam_dates(self.database, self.owner) if e['id'] == session['exam_id']), None)
        if not answer or not exam:
            raise web.HTTPNotFound(reason='Ответ или экзамен недоступен.')
        terms = search_terms(answer['title'] + ' ' + answer['prompt'])
        refs = self.resources()
        course = exam['course']
        excerpts = []
        if terms:
            for row in self.database.study.search(self.owner, terms, group=self.audience, limit=24,
                                                  courses=() if course == 'other' else (course,)):
                if ('document', row['id']) in refs:
                    excerpts.append(dict(kind='document', id=row['id'], title=row['title'], **self.location(row['id'], row),
                                         text=excerpt(row['text'], terms, 1500)))
            for row in self.database.academic.materials(self.owner, terms):
                ref = refs.get(('material', row['id']))
                if ref and (course == 'other' or ref['course'] == course):
                    excerpts.append(dict(kind='material', id=row['id'], title=row['title'], page=row['page'],
                                         text=excerpt(row['body'], terms, 1500)))
        excerpts.sort(key=lambda x: -sum(term in _fold(x['text'] + ' ' + x['title']) for term in terms))
        return dict(ai_enabled=enabled, title=answer['title'], prompt=answer['prompt'], answer=answer['answer'],
                    subject=exam['subject'], excerpts=excerpts[:5])


def add_workspace_routes(app, database, sources, owner_id, personal_owner_id, ai, json_object):
    desk = Desk(database, owner_id)
    timer = Focus(database, owner_id)

    async def index(request):
        return web.json_response(desk.index(request.query.get('q', '').strip()[:140]))

    async def read(request):
        return web.json_response(desk.read(request.match_info['kind'], request.match_info['id'],
                                           offset=_number(request, 'offset'), page=_number(request, 'page'),
                                           anchor=request.query.get('anchor', '')))

    async def changes(request):
        return web.json_response(desk.changes(sources, personal_owner_id, request.query.get('filter', 'all'),
                                              _number(request, 'offset')))

    async def review(request):
        return web.json_response(desk.review(request.match_info['round'], request.match_info['ticket'], ai is not None))

    async def focus(request):
        if request.method == 'GET':
            return web.json_response(timer.status(request.query.get('item_id')))
        return web.json_response(timer.change(await json_object(request)))

    async def note(request):
        # A JSON serializer can encode one Unicode character as two escaped surrogates.
        return web.json_response(desk.note(await json_object(request, maximum=400 * 1024)))

    async def pin(request):
        return web.json_response(desk.pin(await json_object(request)))

    async def link(request):
        return web.json_response(desk.link(await json_object(request)))

    app.router.add_get('/api/workspace', index, allow_head=False)
    app.router.add_get('/api/workspace/read/{kind}/{id}', read, allow_head=False)
    app.router.add_get('/api/workspace/changes', changes, allow_head=False)
    app.router.add_get('/api/workspace/review/{round}/{ticket}', review, allow_head=False)
    app.router.add_get('/api/workspace/focus', focus, allow_head=False)
    app.router.add_post('/api/workspace/focus', focus)
    app.router.add_post('/api/workspace/notes', note)
    app.router.add_post('/api/workspace/pin', pin)
    app.router.add_post('/api/workspace/link', link)
