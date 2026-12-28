from datetime import datetime, timedelta
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from autoparser.learning import Learning, SCHEMA, add_learning_routes, exam_dates, graph_resources
from autoparser.miniapp import json_object
from autoparser.model import SourceError, stamp
from autoparser.store import Database


class LearningTests(TestCase):
    def setUp(self):
        self.database = Database(':memory:')
        self.addCleanup(self.database.close)
        self.db = self.database.connection
        self.db.executescript(SCHEMA)
        self.database.set_group(1, '262-1')
        self.database.set_group(2, '263-2')
        self.learning = Learning(self.database, 1)
        self.other = Learning(self.database, 2)
        self.now = datetime.fromisoformat('2027-01-19T23:59:30+03:00')
        clock = patch('autoparser.learning.now_moscow', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def write(self, action, **data):
        return self.learning.change(dict(action=action, **data))

    def topic(self, title='Пределы', **kwargs):
        return self.write('topic', title=title, course='calculus', mastery='new', **kwargs)['id']

    def exam(self, **kwargs):
        return self.write('exam', title='Математический анализ', course='calculus',
                          deadline='2027-01-21T11:00', **kwargs)['id']

    def ticket(self, exam, title='Непрерывность', **kwargs):
        return self.write('ticket', title=title, exam_id=exam, prompt='Сформулируй определение',
                          reference='Мой личный ответ', **kwargs)['id']

    def test_graph_is_scoped_and_rechecks_resource_visibility(self):
        topic = self.topic()
        material = self.database.academic.save_material(1, 'Лекция', 'Calculus 1', 'Мой конспект', 1, None)
        hidden = self.database.academic.save_material(2, 'Скрытый', 'cpp', 'Другая запись', 1, None)
        public = self.database.study.register(0, 'wiki', 'cpp', 'Книга', 'wiki-1', audiences='262,264')
        self.database.study.register(0, 'wiki', 'cpp', 'Иная группа', 'wiki-2', audiences='263')
        self.database.study.register(2, 'lms', 'cpp', 'Чужой документ', 'wiki-3')
        failed = self.database.study.register(0, 'wiki', 'cpp', 'Ошибка', 'wiki-4')
        with self.db:
            self.db.execute('UPDATE study_document SET checked=?', (stamp(),))
            self.db.execute("UPDATE study_document SET error='Нет доступа' WHERE id=?", (failed,))
            self.database.academic.apply(1, 'manual', {'title': 'Лаба', 'subject': 'cpp'}, '')
            self.database.academic.apply(2, 'foreign', {'title': 'Другой', 'subject': 'cpp'}, '')
        self.database.study.register(1, 'lms', 'cpp', 'Не проиндексирован', 'wiki-5')
        resources = graph_resources(self.database, 1)
        self.assertEqual({row['id'] for row in resources}, {public, material, 'manual'})
        self.assertNotIn('Мой конспект', repr(resources))
        for kind, target in [('item', 'manual'), ('document', public), ('material', material)]:
            self.write('link', topic_id=topic, kind=kind, target_id=target)
        self.assertEqual(len(self.learning.overview()['links']), 3)
        self.assertEqual(self.other.overview()['links'], [])
        self.database.set_group(1, '263-1')
        self.assertEqual(len(self.learning.overview()['links']), 2)
        for kind, target in [('item', 'foreign'), ('material', hidden), ('document', public)]:
            with self.assertRaises(web.HTTPNotFound):
                self.write('link', topic_id=topic, kind=kind, target_id=target)
        self.write('unlink', topic_id=topic, kind='material', target_id=material)
        self.assertEqual(len(self.learning.overview()['links']), 1)

    def test_prerequisites_are_acyclic_idempotent_and_versioned(self):
        first, second, third = self.topic(), self.topic('Производные'), self.topic('Экстремумы')
        for source, target in [(second, first), (third, second), (third, second)]:
            self.write('link', topic_id=source, kind='topic', target_id=target)
        for target in (first, third):
            with self.assertRaisesRegex(SourceError, 'цикл'):
                self.write('link', topic_id=first, kind='topic', target_id=target)
        self.assertEqual(len(self.learning.overview()['links']), 2)
        with self.assertRaises(SourceError):
            self.topic('пРеделЫ')
        self.topic('Новые пределы', id=first, version=1)
        with self.assertRaises(web.HTTPConflict):
            self.topic('Старое название', id=first, version=1)
        self.write('remove', kind='topic', id=second, version=1)
        self.assertEqual(self.learning.overview()['links'], [])

    def test_graph_resolves_aliases_once_per_distinct_subject_in_each_request(self):
        for i in range(10):
            self.database.academic.save_material(1, str(i), 'МатАн', 'Конспект', 1, None)
        with patch('autoparser.learning.item_course', return_value='calculus') as resolve:
            nodes = self.learning.overview()['resources']
            self.assertEqual([row['course'] for row in nodes], ['calculus'] * 10)
            self.assertEqual(resolve.call_count, 1)
            graph_resources(self.database, 1)
            self.assertEqual(resolve.call_count, 2)

    def test_workspace_links_are_read_only_and_resolved_under_the_owner(self):
        topic = self.topic()
        material = self.database.academic.save_material(1, 'Конспект', 'cpp', 'Пример', 1, None)
        document = self.database.study.register(0, 'wiki', 'cpp', 'Методичка', 'cpptest', audiences='262')
        self.database.study.index(document, [('primer.pdf', 2, 'Стек и очередь')])
        with self.db:
            for owner, identity in ((1, 'n1'), (1, 'n2'), (2, 'foreign')):
                self.db.execute('INSERT INTO workspace_notes VALUES(?,?,?,?,?,?,?,?)',
                                (owner, identity, identity, 'Личные записи', 'cpp', 0, stamp(), 1))
            self.db.executemany('INSERT INTO workspace_links (user_id,note_id,kind,target_id) VALUES(?,?,?,?)', [
                (1, 'n1', 'topic', topic), (1, 'n1', 'note', 'n2'), (1, 'n1', 'note', 'foreign'),
                (2, 'foreign', 'topic', topic), (1, 'n2', 'document', document),
            ])
            self.db.execute('INSERT INTO workspace_edges VALUES(?,?,?,?,?)',
                            (1, 'document', document, 'material', material))
        graph = self.learning.overview()
        self.assertNotIn('foreign', repr(graph))
        self.assertNotIn('Личные записи', repr(graph))
        self.assertEqual(len(graph['links']), 4)
        self.assertTrue(all(row['readonly'] for row in graph['links']))
        self.assertEqual(self.other.overview()['links'], [])
        self.write('unlink', topic_id=topic, kind='note', target_id='n1')
        self.assertEqual(self.learning.overview()['links'], graph['links'])
        self.database.set_group(1, '263-1')
        self.assertEqual(len(self.learning.overview()['links']), 2)
        self.write('remove', kind='topic', id=topic, version=1)
        self.assertEqual(len(self.learning.overview()['links']), 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workspace_links WHERE user_id=2").fetchone()[0], 1)

    def test_tutor_results_and_errors_are_visible_only_in_matching_topic(self):
        self.database.academic.study_attempt(1, 'Calculus 1', 'Пределы', 'practice', 'Забыл условие')
        self.database.academic.study_attempt(2, 'Calculus 1', 'Пределы', 'practice', 'Чужая ошибка')
        self.database.academic.study_attempt(1, 'cpp', 'Пределы', 'practice', 'Другой предмет')
        self.assertEqual(len(self.learning.overview()['suggestions']), 2)
        identity = self.topic()
        overview = self.learning.overview()
        self.assertEqual(len(overview['suggestions']), 1)
        self.assertEqual(overview['topics'][0]['tutor']['mistake'], 'Забыл условие')
        errors = self.learning.errors(identity)['errors']
        self.assertEqual([row['mistake'] for row in errors], ['Забыл условие'])
        with self.assertRaises(web.HTTPNotFound):
            self.other.errors(identity)

    def test_exam_dates_preserve_date_only_and_hide_unconfirmed_events(self):
        self.exam()
        self.write('exam', title='Устная часть', course='cpp', deadline='2027-03-01')
        lesson = dict(date='2027-01-20', beginLesson='18:00', discipline='Calculus 1', kindOfWork='Экзамен')
        self.database.study.save('schedule:262', dict(lessons=[
            lesson, dict(lesson, auditorium='101'), dict(lesson, kindOfWork='Консультация перед экзаменом'),
            dict(lesson, beginLesson='Уточняется'), dict(lesson, kindOfWork='Лекция'),
        ]))
        self.database.study.fail('schedule:262', 'Устарело')
        with self.db:
            for index, title in enumerate(['Final exam', 'Подготовка к экзамену', 'Экзамен отменён',
                                           'Exam results', 'Пробный экзамен', 'Консультация к зачёту']):
                self.database.academic.apply(1, str(index), dict(title=title, subject='cpp', deadline='2027-02-01'), '')
            self.database.academic.apply(1, 'notime', dict(title='Зачёт', subject='cpp'), '')
        dates = exam_dates(self.database, 1)
        self.assertEqual([row['origin'] for row in dates], ['schedule', 'personal', 'task', 'personal'])
        self.assertEqual(dates[0]['course'], 'calculus')
        self.assertIn('устареть', dates[0]['warning'])
        self.assertEqual(dates[1]['deadline'], '2027-01-21T11:00+03:00')
        self.assertEqual(dates[2]['source_id'], '0')
        self.assertEqual(dates[3]['deadline'], '2027-03-01')
        self.assertEqual(exam_dates(self.database, 2), [])
        self.ticket(dates[0]['id'])
        self.database.set_group(1, '263-1')
        archive = self.learning.overview()['exams'][-1]
        self.assertEqual(archive['origin'], 'archive')
        self.assertIsNone(archive['deadline'])
        self.assertNotIn('Calculus', repr(archive))

    def test_timed_mock_seals_on_server_and_hides_references_until_review(self):
        exam = self.exam()
        topic = self.topic()
        tickets = [self.ticket(exam, 'Билет ' + str(i), topic_id=topic) for i in range(3)]
        identity = self.write('start', exam_id=exam, mode='mock', count=2, minutes=1)['id']
        active = self.learning.session(identity)
        selected = {row['ticket_id'] for row in active['answers']}
        self.assertEqual(len(selected), 2)
        self.assertTrue(selected <= set(tickets))
        self.assertEqual(active['phase'], 'active')
        self.assertNotIn('Мой личный ответ', repr(active))
        self.assertNotIn('Мой личный ответ', repr(self.learning.overview()))
        first, second = sorted(selected)
        answer = dict(id=identity, ticket_id=first, revision=0, answer='    int i;')
        self.assertEqual(self.write('answer', **answer)['revision'], 1)
        with self.assertRaises(web.HTTPConflict):
            self.write('answer', **answer)
        with self.assertRaises(web.HTTPConflict):
            self.write('grade', id=identity, ticket_id=first, result='practice')
        with self.assertRaises(web.HTTPConflict):
            self.write('start', exam_id=exam, mode='ticket')
        with self.assertRaises(web.HTTPConflict):
            self.ticket(exam)
        self.now += timedelta(minutes=1)
        self.assertEqual(self.learning.overview()['rounds'][0]['phase'], 'review')
        review = self.learning.session(identity)
        self.assertEqual(review['phase'], 'review')
        self.assertIn('    int i;', repr(review))
        self.assertIn('Мой личный ответ', repr(review))
        with self.assertRaises(web.HTTPConflict):
            self.write('answer', **dict(answer, revision=1))
        self.assertFalse(self.write('grade', id=identity, ticket_id=first, result='ready')['finished'])
        with self.assertRaises(web.HTTPConflict):
            self.write('grade', id=identity, ticket_id=first, result='ready')
        with self.assertRaises(SourceError):
            self.write('discard', id=identity)
        self.assertTrue(self.write('grade', id=identity, ticket_id=second, result='practice',
                                   mistake='Забыл условие')['finished'])
        overview = self.learning.overview()
        self.assertEqual(overview['topics'][0]['mastery'], 'practice')
        self.assertEqual(overview['topics'][0]['review_on'], '2027-01-21')
        self.assertEqual(overview['rounds'][0]['correct'], 1)
        self.assertEqual(self.learning.errors(topic)['errors'][0]['mistake'], 'Забыл условие')
        self.assertEqual(self.learning.session(identity)['phase'], 'finished')

    def test_skill_is_versioned_and_prior_evidence_cannot_score_a_new_question(self):
        exam = self.exam()
        topic = self.topic()
        with self.assertRaises(SourceError):
            self.ticket(exam, skill='invented')
        ticket = self.ticket(exam, topic_id=topic, skill='theory')
        first = self.write('start', exam_id=exam, mode='ticket')['id']
        self.assertEqual(self.learning.session(first)['answers'][0]['skill'], 'theory')
        self.write('seal', id=first)
        self.write('grade', id=first, ticket_id=ticket, result='ready')
        previous = self.learning.overview()['tickets'][0]
        self.assertEqual((previous['round_id'], previous['skill'], previous['result']), (first, 'theory', 'ready'))
        self.ticket(exam, 'Вычисли предел', topic_id=topic, skill='problem', id=ticket, version=1)
        current = self.learning.overview()['tickets'][0]
        self.assertEqual(current['skill'], 'problem')
        for key in ('round_id', 'result', 'review_on', 'streak'):
            self.assertIsNone(current[key])
        self.assertEqual(self.learning.session(first)['answers'][0]['skill'], 'theory')
        second = self.write('start', exam_id=exam, mode='ticket')['id']
        self.write('seal', id=second)
        self.write('grade', id=second, ticket_id=ticket, result='ready')
        self.assertEqual(self.learning.overview()['tickets'][0]['streak'], 1)
        self.assertEqual(self.other.overview()['tickets'], [])
        self.write('remove', kind='exam', id=exam, version=1)
        for table in ('learning_ticket_skills', 'learning_check_details'):
            self.assertEqual(self.db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)

    def test_legacy_untyped_responses_survive_schema_reapplication(self):
        exam = self.exam()
        ticket = self.ticket(exam)
        session = self.write('start', exam_id=exam, mode='ticket')['id']
        self.write('seal', id=session)
        self.write('grade', id=session, ticket_id=ticket, result='practice', mistake='Ошибка')
        with self.db:
            self.db.execute('DELETE FROM learning_check_details')
            self.db.executescript(SCHEMA)
        record = self.learning.overview()['tickets'][0]
        self.assertEqual((record['skill'], record['result'], record['mistake']), ('general', 'practice', 'Ошибка'))
        active = self.write('start', exam_id=exam, mode='ticket')['id']
        self.assertIsNone(self.learning.overview()['tickets'][0]['mistake'])
        self.write('discard', id=active)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM learning_check_details').fetchone()[0], 0)

    def test_repetition_streak_resets_and_history_retains_ticket_snapshot(self):
        exam = self.exam()
        topic = self.topic()
        ticket = self.ticket(exam, topic_id=topic)
        with self.assertRaises(SourceError):
            self.write('remove', kind='topic', id=topic, version=1)
        for result, days in [('ready', 1), ('ready', 3), ('ready', 7), ('ready', 14), ('ready', 30),
                             ('ready', 30), ('practice', 1), ('ready', 1)]:
            identity = self.write('start', exam_id=exam, mode='ticket', ticket_id=ticket)['id']
            self.write('seal', id=identity)
            grade = self.write('grade', id=identity, ticket_id=ticket, result=result)
            self.now += timedelta(days=days)
            self.assertEqual(grade['review_on'], self.now.date().isoformat())
        self.ticket(exam, 'Новая редакция', id=ticket, version=1)
        self.assertEqual(self.learning.session(identity)['answers'][0]['title'], 'Непрерывность')
        self.write('remove', kind='ticket', id=ticket, version=2)
        self.assertEqual(len(self.learning.overview()['rounds']), 8)
        self.write('remove', kind='exam', id=exam, version=1)
        self.assertEqual(self.learning.overview()['rounds'], [])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM learning_responses').fetchone()[0], 0)

    def test_validation_cancellation_and_foreign_ids(self):
        for value in ('2027-02-29', '2027-01-10T24:61', '1 января', None, False):
            with self.assertRaises(SourceError):
                self.write('exam', title='Зачёт', course='cpp', deadline=value)
        exam = self.exam()
        with self.assertRaises(SourceError):
            self.write('start', mode='ticket', exam_id=exam)
        ticket = self.ticket(exam)
        for count, minutes in [(0, 20), (1, True), (2, 1), (1, 241)]:
            with self.assertRaises(SourceError):
                self.write('start', mode='mock', exam_id=exam, count=count, minutes=minutes)
        identity = self.write('start', mode='ticket', exam_id=exam)['id']
        with self.assertRaises(web.HTTPNotFound):
            self.other.session(identity)
        for payload in [
                dict(action='ticket', exam_id=exam, title='Скрытый'),
                dict(action='start', mode='ticket', exam_id=exam),
                dict(action='remove', kind='exam', id=exam, version=1),
                dict(action='remove', kind='ticket', id=ticket, version=1),
                dict(action='answer', id=identity, ticket_id=ticket, answer='x', revision=0),
                dict(action='discard', id=identity)]:
            with self.assertRaises(web.HTTPNotFound):
                self.other.change(payload)
        self.write('discard', id=identity)
        self.assertEqual(self.learning.overview()['rounds'], [])


class LearningRoutes(IsolatedAsyncioTestCase):
    async def test_learning_routes_use_authenticated_owner_for_every_operation(self):
        db = Database(':memory:')
        self.addCleanup(db.close)
        app = web.Application()
        add_learning_routes(app, db, None, 1, None, json_object)
        async with TestClient(TestServer(app)) as client:
            async def write(action, **fields):
                reply = await client.post('/api/learning', json=dict(action=action, user_id=2, **fields))
                self.assertEqual(reply.status, 200)
                return await reply.json()

            exam = await write('exam', title='Зачёт', course='cpp', deadline='2027-01-19')
            topic = await write('topic', title='Стек', course='cpp', mastery='new')
            ticket = await write('ticket', exam_id=exam['id'], topic_id=topic['id'], title='Сложность',
                                 reference='Собственный ответ')
            session = await write('start', exam_id=exam['id'], mode='ticket')
            session_path = '/api/learning/rounds/' + session['id']
            active = await (await client.get(session_path)).json()
            self.assertNotIn('reference', active['answers'][0])
            self.assertNotIn('Собственный ответ', repr(await (await client.get('/api/learning?user_id=2')).json()))
            await write('seal', **session)
            self.assertIn('Собственный ответ', repr(await (await client.get(session_path)).json()))
            await write('grade', **session, ticket_id=ticket['id'], result='practice', mistake='Повторить операции')
            history = await (await client.get('/api/learning/topics/' + topic['id'] + '/errors')).json()
            self.assertEqual(history['errors'][0]['mistake'], 'Повторить операции')
            self.assertFalse(Learning(db, 2).overview()['rounds'])
            self.assertEqual((await client.post('/api/learning', json=[])).status, 400)
            self.assertEqual((await client.post('/api/learning', data='{}')).status, 415)
            self.assertEqual((await client.get('/api/learning/rounds/other')).status, 404)
