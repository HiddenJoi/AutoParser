"""Personal study map, exam cards and timed self-assessment. No model or external requests."""
from datetime import datetime, timedelta
from uuid import uuid4
import random
import re

from aiohttp import web

from .academic import item_course, item_id
from .catalog import CATALOG
from .model import SourceError, now_moscow, parse_deadline
from .study_data import recent


SCHEMA = '''
CREATE TABLE IF NOT EXISTS learning_reviews (
    user_id INTEGER NOT NULL, card_id TEXT NOT NULL, due TEXT NOT NULL,
    minutes INTEGER NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY (user_id,card_id)
);
CREATE TABLE IF NOT EXISTS learning_digest_cache (
    user_id INTEGER NOT NULL, source_kind TEXT NOT NULL, source_id TEXT NOT NULL,
    source_version TEXT NOT NULL, profile TEXT NOT NULL, spans TEXT NOT NULL,
    PRIMARY KEY (user_id,source_kind,source_id)
);
CREATE INDEX IF NOT EXISTS learning_digest_source ON learning_digest_cache(source_kind,source_id);
CREATE TRIGGER IF NOT EXISTS learning_digest_remove_material AFTER DELETE ON academic_materials
BEGIN
    DELETE FROM learning_digest_cache WHERE user_id=old.user_id AND source_kind='material' AND source_id=old.id;
END;
CREATE TRIGGER IF NOT EXISTS learning_digest_remove_document AFTER DELETE ON study_document
BEGIN
    DELETE FROM learning_digest_cache WHERE source_kind='document' AND source_id=old.id;
END;
CREATE TABLE IF NOT EXISTS learning_topics (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, course TEXT NOT NULL,
    mastery TEXT NOT NULL, updated_at TEXT NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY (user_id,id)
);
CREATE TABLE IF NOT EXISTS learning_links (
    user_id INTEGER NOT NULL, topic_id TEXT NOT NULL, kind TEXT NOT NULL, target_id TEXT NOT NULL,
    PRIMARY KEY (user_id,topic_id,kind,target_id)
);
CREATE TABLE IF NOT EXISTS learning_exams (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, course TEXT NOT NULL,
    deadline TEXT NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY (user_id,id)
);
CREATE TABLE IF NOT EXISTS learning_tickets (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, exam_id TEXT NOT NULL, title TEXT NOT NULL,
    prompt TEXT NOT NULL, reference TEXT NOT NULL, topic_id TEXT, version INTEGER NOT NULL,
    PRIMARY KEY (user_id,id)
);
CREATE INDEX IF NOT EXISTS learning_ticket_exam ON learning_tickets(user_id,exam_id);
CREATE TABLE IF NOT EXISTS learning_ticket_skills (
    user_id INTEGER NOT NULL, ticket_id TEXT NOT NULL, skill TEXT NOT NULL,
    PRIMARY KEY (user_id,ticket_id)
);
CREATE TRIGGER IF NOT EXISTS learning_delete_skill AFTER DELETE ON learning_tickets
BEGIN
    DELETE FROM learning_ticket_skills WHERE user_id=old.user_id AND ticket_id=old.id;
END;
CREATE TABLE IF NOT EXISTS learning_rounds (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, exam_id TEXT NOT NULL, mode TEXT NOT NULL,
    started_at TEXT NOT NULL, deadline TEXT, sealed_at TEXT, completed_at TEXT,
    PRIMARY KEY (user_id,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS learning_single_active ON learning_rounds(user_id,exam_id)
    WHERE completed_at IS NULL;
CREATE TABLE IF NOT EXISTS learning_responses (
    user_id INTEGER NOT NULL, round_id TEXT NOT NULL, ticket_id TEXT NOT NULL,
    title TEXT NOT NULL, prompt TEXT NOT NULL, reference TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0,
    result TEXT, mistake TEXT, tried_at TEXT, streak INTEGER, review_on TEXT,
    PRIMARY KEY (user_id,round_id,ticket_id)
);
CREATE INDEX IF NOT EXISTS learning_revision ON learning_responses(user_id,ticket_id,tried_at DESC);
CREATE TABLE IF NOT EXISTS learning_check_details (
    user_id INTEGER NOT NULL, round_id TEXT NOT NULL, ticket_id TEXT NOT NULL,
    ticket_version INTEGER NOT NULL, skill TEXT NOT NULL,
    PRIMARY KEY (user_id,round_id,ticket_id)
);
CREATE TRIGGER IF NOT EXISTS learning_delete_check AFTER DELETE ON learning_responses
BEGIN
    DELETE FROM learning_check_details
    WHERE user_id=old.user_id AND round_id=old.round_id AND ticket_id=old.ticket_id;
END;
'''

COURSES = {code: entry[0] for code, entry in CATALOG.items()} | {'other': 'Другой предмет'}
EXAM = re.compile(r'\b(?:экзамен(?:а|ы|ов)?|зач[её]т|дифзач[её]т|exam(?:ination)?s?)\b', re.I)
EXCLUDE = re.compile(r'пробн|практик[ау] к|подготов|регистрац|отмен|предварительн|консультац|'
                     r'под вопросом|не подтверж|расписани|результат|билет|вопрос|registration|practice|mock|'
                     r'questions?|review|results?|prep\b|'
                     r'tentative|cancel|preparation|consultation|sample', re.I)


def _has(db, name):
    return db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?', ('table', name)).fetchone()


def _group(database, owner):
    user = database.user(owner)
    return ((user['audience'] if user else None) or '').split('-')[0]


def _course(item, subjects=None):
    row = {'subject': '', **item}
    if row.get('course'):
        return row['course'] if row['course'] in COURSES else 'other'
    # Resolving a free-form name scans each alias in the course catalogue. Bound the work to
    # distinct subject names in the current request without retaining private labels in memory.
    subject = row['subject'] or ''
    if not subject:
        return 'other'
    if subjects is not None and subject in subjects:
        return subjects[subject]
    key = item_course({'subject': subject})
    course = key if key in COURSES else 'other'
    if subjects is not None:
        subjects[subject] = course
    return course


def graph_resources(database, owner_id, *, items=None):
    """Derive visibility each time. Edges only hold opaque IDs, never copied titles or excerpts."""
    db = database.connection
    group = _group(database, owner_id)
    if items is None:
        items = database.academic.items(owner_id)
    subjects = {}
    nodes = [
        dict(kind='item', id=row['id'], title=row['title'], course=_course(row, subjects),
             done=bool(row['completed_at'])) for row in items
    ]
    for row in db.execute('SELECT id,title,subject,created_at FROM academic_materials WHERE user_id=?', (owner_id,)):
        nodes.append(dict(kind='material', id=row['id'], title=row['title'], course=_course(row, subjects),
                          available_at=row['created_at']))
    for doc in database.study.documents(owner_id):
        if not doc['checked'] or doc['error'] or (
                doc['audiences'] != '*' and group not in doc['audiences'].split(',')):
            continue
        nodes.append(dict(kind='document', id=doc['id'], title=doc['title'], course=_course(doc), pages=doc['pages'],
                          available_at=doc['checked']))
    if _has(db, 'workspace_notes'):
        for row in db.execute('SELECT id, title, course FROM workspace_notes WHERE user_id=?', (owner_id,)):
            nodes.append(dict(kind='note', id=row['id'], title=row['title'], course=row['course'] or 'other'))
    return nodes


def exam_dates(database, owner_id, *, items=None):
    """Return user-entered exams, date-bearing assignment cards and group schedule entries.

    The groups in HSE's timetable are larger than an individual student's subgroup.
    Avoid inventing a time for date-only assignments or translating Wiki prose into dates.
    """
    db = database.connection
    found = {}
    if _has(db, 'learning_exams'):
        for row in db.execute('SELECT * FROM learning_exams WHERE user_id=?', (owner_id,)):
            found[row['id']] = dict(id=row['id'], title=row['title'], subject=COURSES[row['course']],
                                    course=row['course'], deadline=row['deadline'], origin='personal',
                                    version=row['version'], source_id=None, warning='')
    if items is None:
        items = database.academic.items(owner_id)
    for row in items:
        if not row['deadline'] or not EXAM.search(row['title']) or EXCLUDE.search(row['title']):
            continue
        warnings = []
        if row.get('deadline_conflict'):
            warnings.append('Личная дата отличается от источника.')
        if row.get('update_failed'):
            warnings.append('Источник не обновился.')
        identity = 'task:' + row['id']
        found[identity] = dict(id=identity, title=row['title'], subject=row['subject'], course=_course(row),
                               deadline=row['deadline'], origin='task', source_id=row['id'], warning=' '.join(warnings))
    group = _group(database, owner_id)
    snap = database.study.snapshot('schedule:' + group) if group else None
    if snap and snap.get('body'):
        warning = f'Общее расписание группы {group}.'
        if snap.get('error') or not recent(snap.get('checked'), 24):
            warning += ' Данные могли устареть.'
        for row in snap['body'].get('lessons', []):
            kind, subject = row.get('kindOfWork') or '', row.get('discipline') or ''
            if not EXAM.search(kind) or EXCLUDE.search(kind) or not subject:
                continue
            try:
                due = parse_deadline(f"{row.get('date')}T{row.get('beginLesson')}")
            except (SourceError, OverflowError):
                continue
            if not due:
                continue
            identity = 'hse:' + item_id(owner_id, 'schedule-exam', group, subject, kind, due)
            found[identity] = dict(id=identity, title=kind, subject=subject, course=_course({'subject': subject}),
                                   deadline=due, origin='schedule', source_id=None, warning=warning)
    return sorted(found.values(), key=lambda row: (row['deadline'], row['title']))


def _text(data, key, limit, required=True):
    value = data.get(key, '')
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()) or '\0' in value:
        raise SourceError(f'Проверь поле «{key}» (до {limit} символов)')
    try:
        value.encode()
    except UnicodeError as exc:
        raise SourceError('Проверь кодировку текста') from exc
    return value if key in ('prompt', 'reference', 'answer') else value.strip()


def _choice(data, key, options):
    value = _text(data, key, 64)
    if value not in options:
        raise SourceError('Неизвестный вариант для поля «' + key + '»')
    return value


def _number(data, key, maximum):
    value = data.get(key)
    if type(value) is not int or not 1 <= value <= maximum:
        raise SourceError(f'Допустимый диапазон от 1 до {maximum}')
    return value


def _guard(row, data, field='version'):
    if type(data.get(field)) is not int or data[field] != row[field]:
        raise web.HTTPConflict(reason='Запись уже изменилась. Обнови раздел и проверь данные.')


def _phase(row, now):
    if row['completed_at']:
        return 'finished'
    if row['sealed_at'] or (row['deadline'] and now >= datetime.fromisoformat(row['deadline'])):
        return 'review'
    return 'active'


class Learning:
    def __init__(self, database, owner_id):
        self.database = database
        self.db = database.connection
        self.owner = owner_id

    def _query(self, sql, *args):
        return self.db.execute(sql, (self.owner, *args))

    def _row(self, table, identity):
        row = self._query(f'SELECT * FROM learning_{table} WHERE user_id=? AND id=?', identity).fetchone()
        if not row:
            raise web.HTTPNotFound(reason='Запись недоступна.')
        return row

    def _exams(self, items=None):
        rows = exam_dates(self.database, self.owner, items=items)
        live = {row['id'] for row in rows}
        # A moved timetable entry or disconnected course must not erase the user's own tickets.
        # Expose only their personal work, with no cached information from the old source.
        for entry in self._query('SELECT DISTINCT exam_id FROM learning_tickets WHERE user_id=?'):
            identity = entry['exam_id']
            if identity not in live:
                rows.append(dict(id=identity, title='Архив билетов', subject='Источник недоступен',
                                 deadline=None, course='other', origin='archive', source_id=None,
                                 warning='Дату больше нельзя подтвердить. Билеты и попытки сохранены.'))
        return rows

    def _exam(self, identity):
        exam = next((row for row in self._exams() if row['id'] == identity), None)
        if not exam:
            raise web.HTTPNotFound(reason='Экзамен недоступен.')
        return exam

    def _topics(self):
        topics = [dict(row) for row in self._query(
            'SELECT id,title,course,mastery,updated_at,version FROM learning_topics WHERE user_id=? ORDER BY title')]
        by_name = {(row['course'], row['title'].casefold()): row for row in topics}
        suggestions = []
        subjects = {}
        for attempt in self.database.academic.study_topics(self.owner):
            course = _course(attempt, subjects)
            topic = by_name.get((course, attempt['topic'].casefold()))
            if topic:
                topic['tutor'] = attempt
                topic['review_on'] = attempt['review_on']
                if datetime.fromisoformat(attempt['tried_at']) > datetime.fromisoformat(topic['updated_at']):
                    topic['mastery'] = attempt['result']
            else:
                suggestions.append(dict(course=course, title=attempt['topic'], mastery=attempt['result'],
                                        review_on=attempt['review_on']))
        return topics, suggestions

    def _links(self, topics, resources):
        visible = {(row['kind'], row['id']) for row in resources} | {('topic', row['id']) for row in topics}
        rows = [dict(row) for row in self._query(
            'SELECT topic_id,kind,target_id FROM learning_links WHERE user_id=?')
            if ('topic', row['topic_id']) in visible and (row['kind'], row['target_id']) in visible]
        if _has(self.db, 'workspace_links'):
            for link in self._query('SELECT note_id,kind,target_id FROM workspace_links WHERE user_id=?'):
                if ('note', link['note_id']) not in visible or (link['kind'], link['target_id']) not in visible:
                    continue
                if link['kind'] == 'topic':
                    rows.append(dict(topic_id=link['target_id'], kind='note', target_id=link['note_id'], readonly=True))
                else:
                    rows.append(dict(from_kind='note', from_id=link['note_id'], kind=link['kind'],
                                     target_id=link['target_id'], readonly=True))
        if _has(self.db, 'workspace_edges'):
            for link in self._query('SELECT from_kind,from_id,kind,target_id FROM workspace_edges WHERE user_id=?'):
                if (link['from_kind'], link['from_id']) in visible and (link['kind'], link['target_id']) in visible:
                    rows.append(dict(link, readonly=True))
        return rows

    def overview(self):
        now = now_moscow()
        topics, suggestions = self._topics()
        items = self.database.academic.items(self.owner)
        resources = graph_resources(self.database, self.owner, items=items)
        exams = self._exams(items)
        rounds = [dict(row, phase=_phase(row, now)) for row in self._query('''
            SELECT r.id,r.exam_id,r.mode,r.started_at,r.deadline,r.sealed_at,r.completed_at,
                   COUNT(*) AS count,SUM(CASE WHEN a.result='ready' THEN 1 ELSE 0 END) AS correct
              FROM learning_rounds r JOIN learning_responses a ON r.user_id=a.user_id AND r.id=a.round_id
             WHERE r.user_id=? GROUP BY r.id ORDER BY r.started_at DESC''')]
        in_progress = {row['exam_id'] for row in rounds if row['phase'] == 'active'}
        tickets = []
        by_id = {topic['id']: topic for topic in topics}
        for row in self._query('''
            SELECT t.id,t.exam_id,t.title,t.prompt,t.reference,t.topic_id,t.version,
                   COALESCE(s.skill,'general') AS skill,a.round_id,a.result,a.mistake,a.tried_at,a.review_on,a.streak
              FROM learning_tickets t
              LEFT JOIN learning_ticket_skills s ON s.user_id=t.user_id AND s.ticket_id=t.id
              LEFT JOIN learning_responses a ON a.rowid=(
                   SELECT b.rowid FROM learning_responses b
                   LEFT JOIN learning_check_details d
                     ON d.user_id=b.user_id AND d.ticket_id=b.ticket_id AND d.round_id=b.round_id
                   WHERE b.user_id=t.user_id AND b.ticket_id=t.id AND COALESCE(d.ticket_version,1)=t.version
                   AND b.result IS NOT NULL ORDER BY b.tried_at DESC, b.rowid DESC LIMIT 1)
             WHERE t.user_id=? ORDER BY t.rowid'''):
            data = dict(row)
            if data['exam_id'] in in_progress:
                data['reference'] = None
                data['mistake'] = None
            tickets.append(data)
            topic = by_id.get(data['topic_id'])
            if topic and data['review_on']:
                topic['review_on'] = min(topic.get('review_on', data['review_on']), data['review_on'])
        return dict(now=now.isoformat(), today=now.date().isoformat(), courses=COURSES,
                    topics=topics, suggestions=suggestions, resources=resources,
                    links=self._links(topics, resources), exams=exams, tickets=tickets, rounds=rounds)

    def session(self, identity):
        row = self._row('rounds', identity)
        now = now_moscow()
        phase = _phase(row, now)
        answers = []
        for entry in self._query('''SELECT a.ticket_id,title,prompt,reference,answer,revision,result,mistake,
                                          tried_at,review_on,COALESCE(d.skill,'general') AS skill
                                     FROM learning_responses a LEFT JOIN learning_check_details d
                                       ON d.user_id=a.user_id AND d.ticket_id=a.ticket_id AND d.round_id=a.round_id
                                     WHERE a.user_id=? AND a.round_id=? ORDER BY a.rowid''', identity):
            answer = dict(entry)
            if phase == 'active':
                answer.pop('reference')
            answers.append(answer)
        return dict(id=identity, mode=row['mode'], exam_id=row['exam_id'], started_at=row['started_at'],
                    deadline=row['deadline'], completed_at=row['completed_at'], phase=phase,
                    now=now.isoformat(), answers=answers)

    def errors(self, identity):
        """Only resolve personal mistakes when the user opens a topic's history."""
        topic = self._row('topics', identity)
        entries = [dict(row) for row in self._query('''
            SELECT t.exam_id, a.round_id, a.ticket_id, a.title, a.tried_at, a.result, a.mistake
              FROM learning_responses a JOIN learning_tickets t ON a.user_id=t.user_id AND a.ticket_id=t.id
             WHERE a.user_id=? AND t.topic_id=? AND (a.result='practice' OR a.mistake<>'')
             ORDER BY a.tried_at DESC LIMIT 100''', identity)]
        subjects = {}
        for row in self._query('''
            SELECT subject,topic,result,tried_at,mistake FROM academic_study_attempts
            WHERE user_id=? AND (result='practice' OR mistake<>'') ORDER BY id DESC'''):
            if row['topic'].casefold() == topic['title'].casefold() and _course(row, subjects) == topic['course']:
                entries.append(dict(title='Репетитор', tried_at=row['tried_at'], result=row['result'],
                                    mistake=row['mistake']))
                if len(entries) >= 200:
                    break
        entries.sort(key=lambda row: datetime.fromisoformat(row['tried_at']), reverse=True)
        return {'errors': entries[:100]}

    def _topic(self, data, now):
        identity = _text(data, 'id', 64, False)
        title = _text(data, 'title', 100)
        course = _choice(data, 'course', COURSES)
        mastery = _choice(data, 'mastery', ('new', 'practice', 'ready'))
        if identity:
            current = self._row('topics', identity)
            _guard(current, data)
            if course != current['course']:
                raise SourceError('Предмет у сохранённой темы менять нельзя.')
        for row in self._query('SELECT id,title FROM learning_topics WHERE user_id=? AND course=?', course):
            if row['id'] != identity and row['title'].casefold() == title.casefold():
                raise SourceError('Такая тема уже есть у этого предмета.')
        if identity:
            self.db.execute('''UPDATE learning_topics SET title=?, mastery=?, updated_at=?, version=version+1
                               WHERE user_id=? AND id=?''', (title, mastery, now.isoformat(), self.owner, identity))
        else:
            identity = uuid4().hex
            self._query('''INSERT INTO learning_topics(user_id,id,title,course,mastery,updated_at,version)
                           VALUES(?,?,?,?,?,?,1)''', identity, title, course, mastery, now.isoformat())
        return {'id': identity}

    def _link(self, data, remove):
        topic = _text(data, 'topic_id', 64)
        target = _text(data, 'target_id', 128)
        kind = _choice(data, 'kind', ('topic', 'document', 'material', 'note', 'item'))
        self._row('topics', topic)
        if remove:
            self._query('DELETE FROM learning_links WHERE user_id=? AND topic_id=? AND kind=? AND target_id=?',
                        topic, kind, target)
            return {'ok': True}
        if kind == 'topic':
            self._row('topics', target)
            if self._query('''
                WITH RECURSIVE needed(id) AS (
                    SELECT ?2 UNION SELECT l.target_id FROM learning_links l JOIN needed ON l.topic_id=needed.id
                    WHERE l.user_id=?1 AND l.kind='topic'
                )
                SELECT 1 FROM needed WHERE id=?3''', target, topic).fetchone():
                raise SourceError('Связь создаст цикл. Проверь порядок изучения тем.')
        elif not any(row['kind'] == kind and row['id'] == target for row in graph_resources(self.database, self.owner)):
            raise web.HTTPNotFound(reason='Материал недоступен.')
        self._query('INSERT OR IGNORE INTO learning_links VALUES(?,?,?,?)', topic, kind, target)
        return {'ok': True}

    def _exam_write(self, data):
        identity = _text(data, 'id', 64, False)
        course = _choice(data, 'course', COURSES)
        title = _text(data, 'title', 160)
        raw_date = _text(data, 'deadline', 25)
        if not re.fullmatch(r'\d{4}-\d\d-\d\d(?:T\d\d:\d\d(?:[+-]\d\d:\d\d)?)?', raw_date):
            raise SourceError('Укажи дату экзамена и при необходимости время по Москве.')
        try:
            due = parse_deadline(raw_date)
        except OverflowError as exc:
            raise SourceError('Дата вне допустимого диапазона.') from exc
        if identity:
            current = self._row('exams', identity)
            _guard(current, data)
            if current['course'] != course:
                raise SourceError('Предмет у сохранённого экзамена менять нельзя.')
            self.db.execute('UPDATE learning_exams SET title=?,deadline=?,version=version+1 WHERE user_id=? AND id=?',
                            (title, due, self.owner, identity))
        else:
            identity = uuid4().hex
            self._query('INSERT INTO learning_exams VALUES(?,?,?,?,?,1)', identity, title, course, due)
        return {'id': identity}

    def _inactive(self, exam):
        if self._query('SELECT id FROM learning_rounds WHERE user_id=? AND exam_id=? AND completed_at IS NULL',
                       exam).fetchone():
            raise web.HTTPConflict(reason='Сначала закончи текущую тренировку.')

    def _ticket(self, data):
        identity = _text(data, 'id', 64, False)
        exam_id = _text(data, 'exam_id', 64)
        exam = self._exam(exam_id)
        self._inactive(exam_id)
        skill = _choice(data, 'skill', ('general', 'theory', 'problem')) if 'skill' in data else None
        fields = (_text(data, 'title', 160), _text(data, 'prompt', 2000, False),
                  _text(data, 'reference', 2000, False), _text(data, 'topic_id', 64, False) or None)
        if fields[3] and self._row('topics', fields[3])['course'] != exam['course']:
            raise SourceError('Выбери тему этого предмета.')
        if identity:
            ticket = self._row('tickets', identity)
            _guard(ticket, data)
            if ticket['exam_id'] != exam_id:
                raise SourceError('Билет относится к другому экзамену.')
            self.db.execute('''UPDATE learning_tickets SET title=?,prompt=?,reference=?,topic_id=?,version=version+1
                               WHERE user_id=? AND id=?''', (*fields, self.owner, identity))
        else:
            identity = uuid4().hex
            self._query('INSERT INTO learning_tickets VALUES(?,?,?,?,?,?,?,1)', identity, exam_id, *fields)
        if skill:
            self._query('INSERT OR REPLACE INTO learning_ticket_skills VALUES(?,?,?)', identity, skill)
        return {'id': identity}

    def _remove(self, data):
        kind = _choice(data, 'kind', ('topic', 'ticket', 'exam'))
        identity = _text(data, 'id', 64)
        row = self._row(kind + 's', identity)
        _guard(row, data)
        if kind == 'topic':
            if self._query('SELECT 1 FROM learning_tickets WHERE user_id=? AND topic_id=?', identity).fetchone():
                raise SourceError('Сначала отвяжи билеты этой темы.')
            self._query("DELETE FROM learning_links WHERE user_id=? AND (topic_id=? OR (kind='topic' AND target_id=?))",
                        identity, identity)
            if _has(self.db, 'workspace_links'):
                self._query("DELETE FROM workspace_links WHERE user_id=? AND kind='topic' AND target_id=?", identity)
        elif kind == 'ticket':
            self._inactive(row['exam_id'])
        else:
            self._inactive(identity)
            self._query('DELETE FROM learning_tickets WHERE user_id=? AND exam_id=?', identity)
            self._query('''DELETE FROM learning_responses WHERE user_id=? AND round_id IN (
                               SELECT id FROM learning_rounds WHERE user_id=? AND exam_id=?)''', self.owner, identity)
            self._query('DELETE FROM learning_rounds WHERE user_id=? AND exam_id=?', identity)
        self._query(f'DELETE FROM learning_{kind}s WHERE user_id=? AND id=?', identity)
        return {'ok': True}

    def _start(self, data, now):
        exam = _text(data, 'exam_id', 64)
        self._exam(exam)
        self._inactive(exam)
        mode = _choice(data, 'mode', ('ticket', 'mock'))
        tickets = self._query('''SELECT t.*,COALESCE(s.skill,'general') AS skill FROM learning_tickets t
                                 LEFT JOIN learning_ticket_skills s ON s.user_id=t.user_id AND s.ticket_id=t.id
                                 WHERE t.user_id=? AND t.exam_id=?''', exam).fetchall()
        if not tickets:
            raise SourceError('Добавь хотя бы один билет.')
        deadline = None
        if mode == 'mock':
            duration = _number(data, 'minutes', 240)
            count = _number(data, 'count', min(40, len(tickets)))
            deadline = (now + timedelta(minutes=duration)).isoformat()
            chosen = random.sample(tickets, count)
        else:
            ticket = _text(data, 'ticket_id', 64, False)
            chosen = [t for t in tickets if t['id'] == ticket] if ticket else [random.choice(tickets)]
            if not chosen:
                raise web.HTTPNotFound(reason='Билет недоступен.')
        identity = uuid4().hex
        self._query('INSERT INTO learning_rounds VALUES(?,?,?,?,?,?,NULL,NULL)',
                    identity, exam, mode, now.isoformat(), deadline)
        self.db.executemany('''INSERT INTO learning_responses(user_id,round_id,ticket_id,title,prompt,reference)
                               VALUES(?,?,?,?,?,?)''', [(self.owner, identity, row['id'], row['title'], row['prompt'],
                                                       row['reference']) for row in chosen])
        self.db.executemany('INSERT INTO learning_check_details VALUES(?,?,?,?,?)', [
            (self.owner, identity, row['id'], row['version'], row['skill']) for row in chosen])
        return {'id': identity}

    def _training(self, data, now, action):
        identity = _text(data, 'id', 64)
        session = self._row('rounds', identity)
        phase = _phase(session, now)
        if phase == 'finished':
            raise web.HTTPConflict(reason='Тренировка уже завершена.')
        if action == 'discard':
            # Allow cancellation before scoring without erasing any recorded attempt.
            if self._query('SELECT 1 FROM learning_responses WHERE user_id=? AND round_id=? AND result IS NOT NULL',
                           identity).fetchone():
                raise SourceError('Оценки уже записаны. Заверши самопроверку.')
            self._query('DELETE FROM learning_responses WHERE user_id=? AND round_id=?', identity)
            self._query('DELETE FROM learning_rounds WHERE user_id=? AND id=?', identity)
            return {'ok': True}
        if action == 'seal':
            self.db.execute('UPDATE learning_rounds SET sealed_at=COALESCE(sealed_at,?) WHERE user_id=? AND id=?',
                            (now.isoformat(), self.owner, identity))
            return {'ok': True}
        ticket = _text(data, 'ticket_id', 64)
        response = self._query('SELECT * FROM learning_responses WHERE user_id=? AND round_id=? AND ticket_id=?',
                               identity, ticket).fetchone()
        if not response:
            raise web.HTTPNotFound(reason='Билет недоступен.')
        if action == 'answer':
            if phase != 'active':
                raise web.HTTPConflict(reason='Время вышло или началась самопроверка. Открой сохранённые ответы.')
            _guard(response, data, 'revision')
            answer = _text(data, 'answer', 3000, False)
            self.db.execute('''UPDATE learning_responses SET answer=?, revision=revision+1
                               WHERE user_id=? AND round_id=? AND ticket_id=?''', (answer, self.owner, identity, ticket))
            return {'revision': response['revision'] + 1}
        if phase != 'review' or response['result']:
            raise web.HTTPConflict(reason='Самопроверка ещё не началась или билет уже оценён.')
        result = _choice(data, 'result', ('ready', 'practice'))
        mistake = _text(data, 'mistake', 600, False)
        current = self._row('tickets', ticket)
        previous = self._query('''SELECT a.streak FROM learning_responses a
                                  LEFT JOIN learning_check_details d
                                    ON d.user_id=a.user_id AND d.ticket_id=a.ticket_id AND d.round_id=a.round_id
                                  WHERE a.user_id=? AND a.ticket_id=? AND COALESCE(d.ticket_version,1)=?
                                  AND a.result IS NOT NULL ORDER BY a.tried_at DESC, a.rowid DESC LIMIT 1''',
                               ticket, current['version']).fetchone()
        streak = (previous['streak'] if previous else 0) + 1 if result == 'ready' else 0
        delay = (1, 1, 3, 7, 14, 30)[min(streak, 5)]
        review = (now.date() + timedelta(days=delay)).isoformat()
        self.db.execute('''UPDATE learning_responses SET result=?,mistake=?,tried_at=?,streak=?,review_on=?
                           WHERE user_id=? AND round_id=? AND ticket_id=?''',
                        (result, mistake, now.isoformat(), streak, review, self.owner, identity, ticket))
        topic = current['topic_id']
        if topic:
            self.db.execute('UPDATE learning_topics SET mastery=?,updated_at=?,version=version+1 WHERE user_id=? AND id=?',
                            (result, now.isoformat(), self.owner, topic))
        finished = not self._query(
            'SELECT 1 FROM learning_responses WHERE user_id=? AND round_id=? AND result IS NULL', identity).fetchone()
        if finished:
            self.db.execute('UPDATE learning_rounds SET completed_at=? WHERE user_id=? AND id=?',
                            (now.isoformat(), self.owner, identity))
        return {'finished': finished, 'review_on': review}

    def change(self, data):
        action = _choice(data, 'action', ('topic', 'link', 'unlink', 'exam', 'ticket', 'remove', 'start',
                                          'discard', 'answer', 'seal', 'grade'))
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            now = now_moscow()
            if action == 'topic':
                return self._topic(data, now)
            if action in ('link', 'unlink'):
                return self._link(data, action == 'unlink')
            if action == 'exam':
                return self._exam_write(data)
            if action == 'ticket':
                return self._ticket(data)
            if action == 'remove':
                return self._remove(data)
            if action == 'start':
                return self._start(data, now)
            return self._training(data, now, action)


def add_learning_routes(app, database, sources, owner_id, personal_owner_id, json_object):
    learning = Learning(database, owner_id)

    async def endpoint(request):
        if request.method == 'POST':
            return web.json_response(learning.change(await json_object(request)))
        return web.json_response(learning.overview())

    async def training(request):
        return web.json_response(learning.session(request.match_info['id']))

    async def errors(request):
        return web.json_response(learning.errors(request.match_info['id']))

    app.router.add_get('/api/learning', endpoint, allow_head=False)
    app.router.add_post('/api/learning', endpoint)
    app.router.add_get('/api/learning/rounds/{id}', training, allow_head=False)
    app.router.add_get('/api/learning/topics/{id}/errors', errors, allow_head=False)
