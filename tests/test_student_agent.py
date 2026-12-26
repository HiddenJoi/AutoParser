import io
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import httpx

from qwen_fixture import completion, message, model
from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import Sources
from autoparser.answer_format import answer_payload
from autoparser.miniapp import make_miniapp
from autoparser.model import MOSCOW, Assignment, PersonalTask, SourceError
from autoparser.store import Database
from autoparser.student_ai import validate_extraction
from autoparser.student_grades import decimal, simulate, validate_policy
from autoparser.student_notices import delivery_status, enqueue, set_preferences
from autoparser.student_planning import make_plan
from autoparser.student_routes import pdf_preview
from test_miniapp import ORIGIN, OTHER, OWNER, TOKEN, signed_data


NOW = datetime(2026, 11, 25, 9, tzinfo=MOSCOW)
URL = 'https://example.test/homework'


def work(deadline):
    return Assignment('cpp', 'hw1', '262', 'Задачи 1–12', deadline, URL)


class AcademicTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(OWNER, '262-1')
        self.enterContext(patch('autoparser.academic.now_moscow', return_value=NOW))

    def test_progress_and_history_survive_snapshot_replacement(self):
        self.db.set_notifications(OWNER, False)
        self.db.save_assignments('wiki:cpp', [work('2026-11-24')], 10)
        item, = self.db.academic.items(OWNER)
        self.assertEqual(item['bucket'], 'overdue')
        self.assertEqual(self.db.academic.changes(OWNER), [])
        self.db.academic.set_done(OWNER, item['id'], True)
        self.db.save_assignments('wiki:cpp', [work('2026-11-26')], 11)
        self.db.save_assignments('wiki:cpp', [work('2026-11-26')], 11)
        new, = self.db.academic.items(OWNER)
        self.assertEqual((new['id'], new['bucket']), (item['id'], 'done'))
        change, = self.db.academic.changes(OWNER)
        self.assertEqual((change['previous'], change['current'], change['url']), ('2026-11-24', '2026-11-26', URL))
        self.assertEqual(self.db.academic.set_done(OWNER, item['id'], False)['bucket'], 'upcoming')
        self.assertIsNone(self.db.academic.set_done(OTHER, item['id'], True))

    def test_private_source_revocation_purges_progress_proposals_and_history(self):
        self.db.set_credential(OWNER, b'one', 'first')
        self.db.set_sheet_preferences(OWNER, mode='manual')
        self.db.add_manual_sheet(OWNER, 'user-tasks', 'assignments', {})
        user = self.db.user(OWNER)
        for deadline in ('2026-11-24', '2026-11-26'):
            self.db.save_personal_tasks(user, 'user-tasks', 'C++', [PersonalTask('1', 'Работа', deadline, URL)])
        item, = self.db.academic.items(OWNER)
        self.db.academic.set_done(OWNER, item['id'], True)
        self.db.academic.propose(OWNER, 'proposal', {'title': 'Правка'}, 'Цитата', item)
        self.db.personal_source_error(user, 'user-tasks', 'Отозвано', True)
        self.assertEqual(self.db.academic.items(OWNER), [])
        self.assertEqual(self.db.academic.changes(OWNER), [])
        self.assertIsNone(self.db.academic.proposal(OWNER, 'proposal'))

    def test_oauth_assignment_sheet_is_visible_only_to_its_owner(self):
        self.db.set_credential(OWNER, b'one', 'first')
        self.db.set_group(OTHER, '262-1')
        self.db.save_assignments('private-sheet', [work('2026-11-26')], access_owner=OWNER)
        self.db.save_assignments('private-sheet', [work('2026-11-27')], access_owner=OWNER)
        self.assertEqual(len(self.db.academic.items(OWNER)), 1)
        self.assertEqual(self.db.academic.items(OTHER), [])
        self.assertEqual(self.db.homework('262-1', OTHER), [])
        self.assertEqual(self.db.academic.changes(OTHER), [])
        self.db.set_credential(OWNER, None)
        self.assertEqual(self.db.academic.items(OWNER), [])
        self.assertEqual(self.db.academic.changes(OWNER), [])

    def test_reminder_moves_with_deadline_and_respects_quiet_hours(self):
        set_preferences(self.db, OWNER, dict(digest_hour=-1, quiet_start=22, quiet_end=8, reminders=True))
        self.db.save_assignments('wiki:cpp', [work('2026-11-25T11:00:00+03:00')])
        enqueue(self.db, OWNER, NOW.replace(hour=7))
        self.assertEqual(self.db.pending(), [])
        enqueue(self.db, OWNER, NOW)
        enqueue(self.db, OWNER, NOW)
        first, = self.db.pending()
        self.db.save_assignments('wiki:cpp', [work('2026-11-25T12:00:00+03:00')])
        self.assertEqual(delivery_status(self.db, first, NOW), 'drop')
        enqueue(self.db, OWNER, NOW)
        keys = [row['topic'] for row in self.db.pending() if row['topic'].startswith('study:')]
        self.assertEqual(len(set(keys)), 2)

    def test_group_changes_keep_only_shared_variant(self):
        from dataclasses import replace
        original = work('2026-11-26')
        self.db.set_group(OWNER, '262')
        self.db.save_assignments('wiki:cpp', [original])
        shared, = self.db.academic.items(OWNER)
        self.db.academic.set_done(OWNER, shared['id'], True)
        self.db.set_group(OWNER, '262-1')
        self.assertIsNotNone(self.db.academic.items(OWNER)[0]['completed_at'])
        self.db.save_assignments('wiki:cpp', [original, replace(original, audience='262-1')])
        variant, = self.db.academic.items(OWNER)
        self.assertNotEqual(variant['id'], shared['id'])
        self.assertIsNone(variant['completed_at'])

    def test_public_tasks_survive_oauth_and_selective_revocation(self):
        self.db.set_sheet_preferences(OWNER, mode='manual')
        task = PersonalTask('1', 'Моя работа', None, URL)
        for source in ('public', 'private'):
            self.db.add_manual_sheet(OWNER, source, 'assignments', {})
        self.db.save_personal_tasks(self.db.user(OWNER), 'public', 'C++', [task], access_owner=None)
        item, = self.db.academic.items(OWNER)
        self.db.academic.set_done(OWNER, item['id'], True)
        with self.db.connection:
            self.db.academic.apply(OWNER, 'duration', {'duration': 20}, 'Правка', item)
        self.db.set_credential(OWNER, b'one', 'one')
        old_user = self.db.user(OWNER)
        self.db.save_personal_tasks(old_user, 'private', 'C++', [task], access_owner=OWNER)
        self.assertEqual(len(self.db.academic.items(OWNER)), 2)
        self.db.set_credential(OWNER, None)
        self.db.save_personal_tasks(old_user, 'private', 'C++', [task], access_owner=OWNER)
        item, = self.db.academic.items(OWNER)
        self.assertTrue(item['completed_at'])
        self.assertEqual(item['duration'], 20)

    def test_settings_preserve_pending_reminder_until_delivery(self):
        settings = dict(digest_hour=-1, quiet_start=22, quiet_end=8, reminders=True)
        set_preferences(self.db, OWNER, settings)
        self.db.save_assignments('wiki:cpp', [work('2026-11-25T11:00:00+03:00')])
        enqueue(self.db, OWNER, NOW)
        set_preferences(self.db, OWNER, settings)
        pending, = self.db.pending()
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM academic_notice_sent').fetchone()[0], 0)
        self.db.delivered(pending)
        enqueue(self.db, OWNER, NOW)
        self.assertEqual(self.db.pending(), [])

    def test_grade_removal_is_recorded_once(self):
        from autoparser.model import Grade
        def save(grades):
            self.db.save_grades('scores', OWNER, 'sig', '', None, 'cpp', grades, automatic=True)
        save([Grade('cw', 'CW', '0', None, 'Зачтено')])
        self.db.source_error('scores', 'HTTP 503', OWNER)
        self.assertFalse(self.db.academic.changes(OWNER))
        save([])
        save([])
        change, = self.db.academic.changes(OWNER)
        self.assertEqual((change['previous'], change['current']), ('0 · Зачтено', None))
        event, = self.db.pending()
        self.assertIn('Снята оценка', event['body'])

    def test_date_cannot_be_invented(self):
        note = 'Переносим на воскресенье'
        data = dict(title=None, requirements=None, deadline_phrase='на воскресенье', quote=note)
        fields, _ = validate_extraction(data, note, 'Дискретная математика', date(2026, 11, 25), {'update': True})
        self.assertEqual(fields, {'deadline': '2026-11-29'})
        with self.assertRaises(SourceError):
            validate_extraction({**data, 'deadline_phrase': '2026-11-27'}, note, 'Дискретная математика', date(2026, 11, 25))

    def test_grade_targets_and_blocking_threshold_are_deterministic(self):
        policy = validate_policy({'confirmed': True, 'source': URL, 'course': 'cpp', 'term': '1', 'blocked_cap': 3,
                                  'components': [{'id': 'current', 'weight': '0.6'},
                                                 {'id': 'exam', 'weight': '0.4', 'minimum': 4}]})
        observed = {'current': decimal(7)}
        self.assertEqual(simulate(policy, observed, {}, '8', 'exam')['required'], '10')
        result = simulate(policy, observed, {'exam': '0'})
        self.assertEqual((result['result'], result['blocked_by']), ('3', ['exam']))
        self.assertEqual(simulate(policy, observed, {'exam': None})['missing'], ['exam'])

    def test_plan_respects_cutoff_and_reports_unplanned_time(self):
        tasks = [{'id': 'a1', 'title': 'Задачи', 'completed_at': None, 'duration': 60,
                  'deadline': '2026-11-25T10:00:00+03:00', 'bucket': 'today'}]
        windows = [{'start': '2026-11-25T09:20', 'end': '2026-11-25T10:20'}]
        result = make_plan(tasks, windows, now=NOW)
        self.assertEqual([block['minutes'] for block in result['blocks']], [40])
        self.assertEqual(result['unplanned'][0]['remaining'], 20)
        with self.assertRaises(SourceError):
            make_plan(tasks, windows * 2, now=NOW)

    def test_pdf_preview_reads_only_requested_page(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        output = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(200, 200)
        page = writer.add_blank_page(200, 200)
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 12 100 Td (Linear algebra) Tj ET')
        page.replace_contents(stream)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({
            NameObject('/F1'): DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                                NameObject('/Subtype'): NameObject('/Type1'),
                                                NameObject('/BaseFont'): NameObject('/Helvetica')})})})
        writer.write(output)
        self.assertEqual(pdf_preview(output.getvalue(), 2)['text'], 'Linear algebra')
        with self.assertRaises(SourceError):
            pdf_preview(output.getvalue(), 1)


class StudentApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'autoparser-v2.sqlite3'
        self.db = Database(self.path)
        self.addCleanup(self.db.close)
        self.requests = []
        provider = httpx.AsyncClient(transport=httpx.MockTransport(self.reply))
        self.addAsyncCleanup(provider.aclose)
        ai = model(provider)
        self.client = TestClient(TestServer(make_miniapp(self.db, Sources(), TOKEN, OWNER, ORIGIN, OWNER, ai)))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()

    def reply(self, request):
        payload = json.loads(request.content)
        self.requests.append(payload)
        if 'response_format' not in payload:
            return httpx.Response(200, json=completion(message('Тестовый ответ')))
        note = json.loads(payload['messages'][-1]['content'])['note']
        result = dict(title='Задачи', requirements='Решить 1–12', deadline_phrase='к пятнице', quote=note)
        if 'необязательны' in note:
            result = dict(title=None, requirements='Решить 1–12, задачи 7 и 9 необязательны', deadline_phrase=None, quote=note)
        if 'воскресенье' in note:
            result = dict(title=None, requirements=None, deadline_phrase='на воскресенье', quote=note)
        return httpx.Response(200, json=completion(message(json.dumps(result))))

    async def call(self, method, path, body=None, user=OWNER):
        return await self.client.request(method, '/api' + path, json=body,
                                         headers={'Authorization': f'tma {signed_data(user)}', 'Origin': ORIGIN})

    async def test_manual_replay_and_deadline_resolution(self):
        self.db.set_group(OWNER, '262-1')
        self.db.save_assignments('wiki:cpp', [work('2026-11-25')])
        item, = self.db.academic.items(OWNER)
        edit = dict(mode='manual', request_id='76516fd7-9d96-483c-ac21-001a442d5b23', target_id=item['id'],
                    version=item['version'], deadline='2026-12-05', duration=20)
        first = await (await self.call('POST', '/imports', edit)).json()
        self.assertEqual((await self.call('POST', '/imports', edit)).status, 200)
        self.assertEqual((await self.call('POST', '/imports', {**edit, 'duration': 21})).status, 409)
        self.db.save_assignments('wiki:cpp', [work('2026-11-28')])
        conflict, = self.db.academic.items(OWNER)
        self.assertTrue(conflict['deadline_conflict'])
        path = '/items/' + item['id'] + '/deadline'
        self.assertEqual((await self.call('POST', path, dict(choice='keep', version=first['item']['version']))).status, 409)
        result = await (await self.call('POST', path, dict(choice='keep', version=conflict['version']))).json()
        self.assertFalse(result['deadline_conflict'])
        self.db.save_assignments('wiki:cpp', [work('2026-11-29')])
        conflict, = self.db.academic.items(OWNER)
        updated = await (await self.call('POST', path, dict(choice='source', version=conflict['version']))).json()
        self.assertEqual((updated['deadline'], updated['duration']), ('2026-11-29', 20))
        self.db.save_assignments('wiki:cpp', [work('2026-11-30')])
        self.assertEqual(self.db.academic.items(OWNER)[0]['deadline'], '2026-11-30')

    async def test_material_detail_and_all_attempts_are_private(self):
        text = 'Начало ' + 'слово ' * 90 + 'Конец'
        material = self.db.academic.save_material(OWNER, 'Алгебра', 'Курс', text, 3, None)
        response = await (await self.call('POST', '/assistant', {'question': 'Найди материалы по алгебре'})).json()
        self.assertEqual(response['sources'][0]['material_id'], material)
        path = '/materials/' + material
        detail = await (await self.call('GET', path)).json()
        self.assertEqual((detail['body'], detail['page']), (text, 3))
        self.assertEqual((await self.call('GET', path, user=OTHER)).status, 403)
        self.db.academic.study_attempt(OWNER, 'Курс', 'Тема', 'practice', 'Первая')
        self.db.academic.study_attempt(OTHER, 'Курс', 'Тема', 'ready', 'Чужая')
        self.db.academic.study_attempt(OWNER, 'Курс', 'Тема', 'ready', 'Вторая')
        path = '/tutor/attempts?subject=Курс&topic=Тема'
        attempts = (await (await self.call('GET', path)).json())['attempts']
        self.assertEqual([attempt['mistake'] for attempt in attempts], ['Вторая', 'Первая'])
        self.assertEqual((await self.call('GET', path, user=OTHER)).status, 403)

    async def test_replayed_creation_leaves_later_edits_and_one_event(self):
        body = dict(mode='manual', request_id='76516fd7-9d96-483c-ac21-001a442d5b23', title='Личная', subject='Курс')
        item = (await (await self.call('POST', '/imports', body)).json())['item']
        edit = {**body, 'request_id': '77816fd7-9d96-483c-ac21-001a442d5b23', 'target_id': item['id'],
                'version': item['version'], 'title': 'Новое название'}
        await self.call('POST', '/imports', edit)
        replay = (await (await self.call('POST', '/imports', body)).json())['item']
        self.assertEqual(replay['title'], 'Новое название')
        self.assertEqual([c['field'] for c in self.db.academic.changes(OWNER)], ['title', 'assignment'])
        await self.call('POST', '/imports', {'mode': 'extract', 'text': '7 и 9 необязательны', 'subject': 'Курс',
                                            'target_id': item['id']})
        sent = json.loads(self.requests[-1]['messages'][-1]['content'])
        self.assertEqual(sent, {'note': '7 и 9 необязательны', 'context': {'update': True}})

    async def test_extract_duplicate_and_confirm_once(self):
        body = {'mode': 'extract', 'text': 'Решить 1–12 к пятнице', 'subject': 'Дискретная математика',
                'reference_date': '2026-11-25'}
        denied = await self.call('POST', '/imports', {**body, 'mode': 'unknown'})
        self.assertEqual(denied.status, 422)
        self.assertEqual(self.requests, [])
        first = await (await self.call('POST', '/imports', body)).json()
        repeat = await (await self.call('POST', '/imports', body)).json()
        self.assertEqual(first['id'], repeat['id'])
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn('store', self.requests[0])
        self.assertEqual(self.requests[0]['response_format']['type'], 'json_schema')
        self.assertEqual(self.db.academic.items(OWNER), [])
        endpoint = f"/proposals/{first['id']}/decision"
        self.assertEqual((await self.call('POST', endpoint, {'decision': 'accept'}, OTHER)).status, 403)
        for _ in range(2):
            self.assertEqual((await self.call('POST', endpoint, {'decision': 'accept'})).status, 200)
        item, = self.db.academic.items(OWNER)
        self.assertEqual(item['deadline'], '2026-11-27')
        self.assertEqual(item['evidence'], body['text'])
        await self.client.close()
        self.db.close()
        reopened = Database(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.academic.get(OWNER, item['id'])['evidence'], body['text'])

    async def test_assistant_and_tutor_keep_user_initiated_ai(self):
        for endpoint, body in (
            ('/assistant', {'question': 'Объясни индукцию', 'reasoning': True}),
            ('/tutor', {'mode': 'diagnostic', 'subject': 'Математика', 'topic': 'Индукция', 'excerpt': 'База и шаг'}),
        ):
            response = await self.call('POST', endpoint, body)
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())['answer'], 'Тестовый ответ')
        self.assertEqual(len(self.requests), 2)

    async def test_general_questions_reach_ai_with_an_empty_agenda(self):
        questions = ('Объясни математическую индукцию', 'Реши задание: найди производную x²',
                     'Как оценить сложность алгоритма?', 'Объясни материал про графы за 5 минут')
        for question in questions:
            with self.subTest(question=question):
                response = await self.call('POST', '/assistant', {'question': question})
                self.assertEqual(response.status, 200)
                self.assertEqual((await response.json())['answer'], 'Тестовый ответ')
                payload = self.requests[-1]
                self.assertEqual(payload['messages'][1]['content'], question)
                self.assertIn('Для таких вопросов учебные записи не нужны', payload['messages'][0]['content'])
        self.assertEqual(len(self.requests), len(questions))

    async def test_personal_questions_stay_local_even_with_reasoning_enabled(self):
        self.db.set_group(OWNER, '262-1')
        self.db.save_assignments('wiki:cpp', [work('2026-12-01')])
        response = await self.call('POST', '/assistant', {'question': 'Какие у меня задания?', 'reasoning': True})
        self.assertEqual(response.status, 200)
        result = await response.json()
        self.assertIn('Задачи 1–12', result['answer'])
        self.assertEqual(result['sources'][0]['url'], URL)
        self.assertIsNone(result['model'])
        self.assertFalse(self.requests)

    async def test_general_why_does_not_expose_private_history_tools(self):
        response = await self.call('POST', '/assistant', {
            'question': 'Объясни одним предложением, какая структура данных работает по принципу FIFO и почему.'})
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn('tools', self.requests[0])
        self.assertNotIn('plan_window', self.requests[0]['messages'][0]['content'])

    def test_markdown_answer_keeps_format_and_escapes_untrusted_markup(self):
        rendered = answer_payload('## Итог\n\n- **Баллы**\n\n| A | B |\n| --- | --- |\n| 0 | 10 |\n'
                                  '\n```python\nx = 1\n```\n\n'
                                  '<img src=x> [bad](javascript:bad) ![x](https://example.test/a.png)\n'
                                  '[Wiki](https://example.test/wiki)', markdown=True)['answer_html']
        for tag in ('<h2>', '<ul>', '<strong>', '<table>', '<pre>', '<code', 'href="https://example.test/wiki"'):
            self.assertIn(tag, rendered)
        for tag in ('<img', 'href="javascript:'):
            self.assertNotIn(tag, rendered)
        self.assertIn('&lt;img', rendered)

    async def test_conflict_leaves_existing_assignment_unchanged(self):
        self.db.set_group(OWNER, '262-1')
        self.db.save_assignments('wiki:cpp', [work('2026-11-25')])
        item, = self.db.academic.items(OWNER)
        proposal = await (await self.call('POST', '/imports', {
            'mode': 'extract', 'target_id': item['id'], 'text': 'Решить 1–12 к пятнице',
            'subject': 'C++', 'reference_date': '2026-11-25',
        })).json()
        self.assertEqual(json.loads(self.requests[0]['messages'][-1]['content'])['context'], {'update': True})
        self.db.save_assignments('wiki:cpp', [work('2026-11-26')])
        response = await self.call('POST', f"/proposals/{proposal['id']}/decision", {'decision': 'accept'})
        self.assertEqual(response.status, 409)
        self.assertEqual(self.db.academic.items(OWNER)[0]['deadline'], '2026-11-26')

    async def test_duration_edit_does_not_freeze_imported_deadline(self):
        self.db.set_group(OWNER, '262-1')
        self.db.save_assignments('wiki:cpp', [work('2026-11-25T18:00:00+03:00')])
        item, = self.db.academic.items(OWNER)
        response = await self.call('POST', '/imports', {
            'mode': 'manual', 'request_id': '76516fd7-9d96-483c-ac21-001a442d5b23', 'target_id': item['id'],
            'version': item['version'], 'deadline': '2026-11-25T18:00', 'duration': 35,
        })
        self.assertEqual(response.status, 200)
        self.db.save_assignments('wiki:cpp', [work('2026-11-26')])
        updated, = self.db.academic.items(OWNER)
        self.assertEqual((updated['duration'], updated['deadline'], updated['source_conflict']), (35, '2026-11-26', False))

    async def test_linked_updates_keep_optional_tasks_and_evidence(self):
        base = {'mode': 'extract', 'subject': 'Дискретная математика', 'reference_date': '2026-11-25'}
        target = None
        for text in ('Решить 1–12 к пятнице', '7 и 9 необязательны', 'Переносим на воскресенье'):
            response = await self.call('POST', '/imports', {**base, 'text': text, 'target_id': target})
            self.assertEqual(response.status, 200)
            proposal = await response.json()
            decision = await self.call('POST', f"/proposals/{proposal['id']}/decision", {'decision': 'accept'})
            self.assertEqual(decision.status, 200)
            item, = self.db.academic.items(OWNER)
            target = item['id']
        self.assertEqual(item['deadline'], '2026-11-29')
        self.assertIn('7 и 9 необязательны', item['requirements'])
        evidence = {change['field']: change['evidence'] for change in self.db.academic.changes(OWNER, identity=target)}
        self.assertEqual(evidence['requirements'], '7 и 9 необязательны')
        self.assertEqual(evidence['deadline'], 'Переносим на воскресенье')
