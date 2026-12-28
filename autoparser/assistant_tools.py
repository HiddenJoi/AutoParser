"""Read-only tools for the student's current turn. Identifiers are resolved on each call."""
import json
import re
from datetime import datetime, timedelta

from .academic import item_course
from .assistant_lookup import calendar_window, deadline_window, without_course
from .catalog import CATALOG
from .course_rules import forecast, rules
from .grade_questions import model_grade_fields, grade_answer, grade_sections_for
from .model import SourceError, now_moscow
from .student_ai import ReadTool
from .student_planning import make_plan
from .study_data import SMART
from .wiki_reference import mentioned_courses, search_references, wiki_topics


def terms(text):
    skip = {'найди', 'покажи', 'какие', 'меня', 'задание', 'работа', 'источник', 'материалы'}
    return [word[:6] for word in re.findall(r'[\w+]+', (text or '').casefold()) if len(word) >= 2 and word not in skip]


def pick_rows(rows, query, fields):
    if not query:
        return rows
    words = terms(query)
    scored = []
    for row in rows:
        text = ' '.join(str(row.get(key) or '') for key in fields).casefold()
        score = sum(word in text for word in words)
        if score:
            scored.append((score, row))
    return [row for _, row in sorted(scored, key=lambda pair: -pair[0])]


class StudyTools:
    def __init__(self, db, sources, uid, personal_owner, courses, detailed, policy_path, focus=None, term=None, *, question=''):
        self.db, self.sources, self.uid = db, sources, uid
        self.personal_owner, self.courses, self.detailed = personal_owner, courses, detailed
        self.policy_path, self.focus, self.term = policy_path, focus, term
        self.question = question
        self.citations = []
        self.selected = {}
        self.render_locally = None
        self.needs_course = False
        self.found_course = None
        self.model_scope = False

    def course(self, course):
        if course and (course not in CATALOG or self.courses and course not in self.courses):
            raise SourceError('Предмет вне контекста этого запроса')
        if course:
            self.found_course = course
        return course or (self.courses[0] if len(self.courses) == 1 else None)

    def cite(self, title, url=None, **ids):
        source = dict(title=title, url=url, **ids)
        if source not in self.citations and len(self.citations) < 16:
            self.citations.append(source)

    def items(self, course):
        scope = [course] if course else self.courses
        return [i for i in self.db.academic.items(self.uid) if (not scope or item_course(i) in scope)
                and (not self.model_scope or i.get('source') != SMART)]

    def assignments(self, course=None, query=None, minutes=None):
        rows = deadline_window(self.items(self.course(course)), calendar_window(self.question))
        rows = [r for r in rows if not r['completed_at'] and
                (minutes is None or r.get('duration') and r['duration'] <= minutes)]
        rows = pick_rows(rows, query, ('title', 'subject', 'requirements'))[:10]
        if query and len(rows) == 1:
            self.focus = rows[0]['id']
        for r in rows:
            self.cite(r['title'], r['url'], id=r['id'])
        return [{k: r.get(k) for k in ('id', 'title', 'subject', 'deadline', 'duration', 'bucket', 'update_failed')}
                for r in rows]

    def changes(self, course=None, query=None, days=None):
        course = self.course(course)
        since, until = calendar_window(self.question, history=True) or (
            now_moscow() - timedelta(days=days if days is not None else 7), None)
        changes = self.db.academic.changes(self.uid, courses=[course] if course else self.courses,
                                           since=since, until=until, limit=150,
                                           include_grades=self.detailed and self.courses == [course])
        if self.model_scope:
            changes = [r for r in changes if r.get('source') != SMART]
        if self.focus and query is None:
            focused = [r for r in changes if r['item_id'] == self.focus]
            if focused:
                changes = focused
        changes = pick_rows(changes, query, ('title', 'field'))[:10]
        for r in changes:
            self.cite(r['title'], r['url'], id=r['item_id'])
        return [{k: r[k] for k in ('title', 'field', 'previous', 'current', 'observed_at')} for r in changes]

    def wiki(self, course=None, query=None):
        course = self.course(course)
        sections = search_references(self.db, query or '', [course] if course else self.courses,
                                     wiki_topics(query or ''), term=self.term)
        for s in sections:
            self.cite(s['title'], s['url'])
        return [{k: s[k] for k in ('title', 'text', 'course', 'checked', 'stale')} for s in sections]

    def materials(self, course=None, query=None):
        course = self.course(course)
        courses = [course] if course else self.courses
        rows = self.db.academic.materials(self.uid, terms(without_course(query or '', courses)), limit=4, courses=courses)
        for r in rows:
            self.cite(r['title'], r['url'], material_id=r['id'])
        return [{k: r[k] for k in ('title', 'subject', 'page')} | {'excerpt': r['body'][:900]} for r in rows]

    def attempts(self, course=None, query=None):
        course = self.course(course)
        rows = [dict(r) for r in self.db.connection.execute(
            'SELECT subject,topic,mistake,result,tried_at,review_on FROM academic_study_attempts '
            'WHERE user_id=? ORDER BY id DESC LIMIT 100', (self.uid,))]
        if course or self.courses:
            rows = [r for r in rows if item_course(r) in ([course] if course else self.courses)]
        return pick_rows(rows, query, ('topic', 'subject', 'mistake'))[:6]

    def plan(self, course=None, start=None, minutes=None):
        if not minutes or minutes > 1440:
            raise SourceError('Укажи длительность свободного окна в минутах')
        course = self.course(course)
        now = now_moscow()
        try:
            begin = datetime.strptime(start, '%Y-%m-%dT%H:%M').replace(tzinfo=now.tzinfo) if start else now
        except ValueError as exc:
            raise SourceError('Время начала должно быть в формате ГГГГ-ММ-ДДTЧЧ:ММ по Москве') from exc
        if start is None:
            begin = begin.replace(second=0, microsecond=0) + timedelta(minutes=1)
        end = begin + timedelta(minutes=minutes)
        items = self.items(course)
        from .agenda import prioritize_calendar
        from .schedule_routes import planning_week
        calendar = planning_week(self.db, self.uid, now)
        if not self.model_scope:
            prioritize_calendar(calendar, self.db, self.sources, self.uid, self.personal_owner)
        data = make_plan(items, [{'start': begin.strftime('%Y-%m-%dT%H:%M'), 'end': end.strftime('%Y-%m-%dT%H:%M')}],
                         focus=self.focus, now=now, calendar=calendar)
        ids = {b['id'] for b in data['blocks']}
        for i in items:
            if i['id'] in ids:
                self.cite(i['title'], i['url'], id=i['id'])
        return {'blocks': data['blocks'][:18], 'unplanned': data['unplanned'][:10]}

    def choose_course(self, course):
        course = self.course(course)
        if course:
            return course
        from .views import grade_subjects
        candidates = list(grade_subjects(self.db, self.sources, self.db.user(self.uid)))
        if len(candidates) == 1:
            return candidates[0]
        self.needs_course = True
        raise SourceError('Уточни предмет' + (': ' + ', '.join(CATALOG[k][0] for k in candidates) if candidates else ''))

    def grades(self, course=None, query=None):
        course = self.choose_course(course)
        if not self.detailed or self.courses != [course]:
            answer, refs = grade_answer(self.db, self.sources, self.db.user(self.uid), self.personal_owner,
                                        (query or '').casefold(), [course])
            self.render_locally = (answer, refs)
            return {'status': 'local', 'message': 'Личные оценки приложение покажет локально.'}
        sections = grade_sections_for(self.db, self.sources, self.db.user(self.uid), self.personal_owner, [course])
        return model_grade_fields(sections, (query or '').casefold())

    def rulebook(self, course=None, term=None):
        data = rules(self.db, self.choose_course(course), term or self.term, policy_path=self.policy_path)
        for ref in data.get('sources', []):
            self.cite(ref['title'], ref.get('url'))
        return data

    def projection(self, course=None, term=None, target=None, assumptions=None, exact=None):
        course = self.choose_course(course)
        try:
            scores = json.loads(assumptions) if assumptions else {}
        except ValueError as exc:
            raise SourceError('Передай предположения как объект компонент:балл') from exc
        if not isinstance(scores, dict) or len(scores) > 30:
            raise SourceError('Проверь список предполагаемых баллов')
        result = forecast(self.db, self.sources, self.db.user(self.uid), self.personal_owner, course, term or self.term,
                          target, scores, policy_path=self.policy_path, exact=exact == 'yes', detailed=self.detailed)
        self.selected = {'course': course, 'term': term or self.term, 'goal': target, 'scores': scores,
                         'intent': 'forecast', 'exact': exact == 'yes'}
        self.render_locally = (result['answer_ru'], result.get('sources', []))
        return {'status': 'local', 'message': 'Расчёт будет показан приложением.'}

    def resolve_course(self, query):
        matches = mentioned_courses(query or '')
        candidates = self.courses or list(CATALOG)
        return [{'id': key, 'name': CATALOG[key][0]} for key in candidates if not query or key in matches
                or query.casefold() in CATALOG[key][0].casefold()]

    def available(self, question='', *, teaching=False):
        text = {'type': ['string', 'null']}
        number = {'type': ['integer', 'null']}
        course = {'type': ['string', 'null'], 'enum': [*(self.courses or CATALOG), None]}
        def tool(description, fn, **params):
            return ReadTool(description, {'course': course, **params}, fn)
        tools = {
            'search_assignments': tool('Открытые работы. query: короткая часть названия или null. minutes: ограничение длительности.',
                                       self.assignments, query=text, minutes=number),
            'get_changes': tool('История событий, старое и новое значение. Период days в днях.', self.changes, query=text, days=number),
            'find_materials': tool('Найти фрагменты личных учебных материалов по теме.', self.materials, query=text),
            'study_attempts': tool('Найти предыдущие попытки и ошибки по теме.', self.attempts, query=text),
            'resolve_course': ReadTool('Найти предмет по названию или сокращению. Возвращает ID и название.',
                                      {'query': text}, self.resolve_course),
            'find_wiki': tool('Публичные разделы Wiki курса по вопросу.', self.wiki, query=text),
            'course_rules': tool('Проверенные правила оценивания, компоненты, веса и границы применимости.', self.rulebook, term=text),
            'read_grades': tool('Выставленные баллы за конкретную работу или период.', self.grades, query=text),
            'forecast': tool('Локальный калькулятор цели. target в шкале курса, assumptions — JSON по ID компонентов, exact=yes для ровно.',
                             self.projection, term=text, target=text, assumptions=text, exact={'type':['string','null'],'enum':['yes','no',None]}),
            'plan_window': tool('Составить план по открытым заданиям с учётом свободного времени. start по Москве или null для сейчас.',
                                self.plan, start=text, minutes=number),
        }
        domains = (
            (r'задани|работ|практикум|срок|дедлайн|успе|сда[тч]|минут|полчас|сначала|начать|приоритет|первым', ('search_assignments', 'plan_window')),
            (r'измен|перен[ое]|почему|прежн|раньше|истори|был[аои]?|основан', ('get_changes',)),
            (r'конспект|памятк|материал|пособи|подготов|повтор', ('find_materials',)),
            (r'ошибк|попытк|журнал|перепут|трудност|не вышло|подготов|повтор', ('study_attempts',)),
            (r'оцен|балл|результат|ведомост|успеваемост|итог|квиз', ('read_grades',)),
            (r'сценари|если|цел[ьи]|экзамен|прогноз|шанс|формул|правил|итог', ('forecast', 'course_rules')),
            (r'wiki|вики|правил|раздел', ('find_wiki', 'course_rules')),
        )
        relevant = {name for pattern, names in domains if re.search(pattern, question) for name in names}
        if teaching:
            return {key: tools[key] for key in ('find_materials', 'study_attempts') if key in relevant}
        return {name: tool for name, tool in tools.items() if not relevant or name in relevant}
