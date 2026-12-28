"""Exercise the same owner routes as the Mini App, with in-memory snapshots."""
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import Sources
from autoparser.miniapp import make_miniapp
from autoparser.model import Assignment, now_moscow
from autoparser.store import Database
from autoparser.student_notices import digest_body
from autoparser.sync import deliver
from test_miniapp import OWNER, OTHER, ORIGIN, TOKEN, signed_data


class DailyAgenda(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(OWNER, '262-1')
        app = make_miniapp(self.db, Sources(), TOKEN, OWNER, ORIGIN, OWNER)
        self.client = TestClient(TestServer(app), headers={'Authorization': 'tma ' + signed_data(OWNER), 'Origin': ORIGIN})
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.today = now_moscow().date()

    def day(self, offset):
        return (self.today + timedelta(days=offset)).isoformat()

    def wiki(self, offset):
        self.db.save_assignments('wiki:cpp', [
            Assignment('cpp', 'a', '262', 'Лабораторная № 3', self.day(offset), 'https://example.test/a')])

    def lms(self, offset):
        rows = [] if offset is None else [dict(id=123, subject='C++', title='Лабораторная № 3', due=True,
                                                time=self.day(offset), url='https://example.test/lab')]
        self.db.study.save_lms(OWNER, 'demo', dict(events=rows))

    async def agenda(self):
        response = await self.client.get('/api/agenda')
        self.assertEqual(response.status, 200, await response.text())
        return await response.json()

    async def send(self, path, body, expected=200):
        response = await self.client.post('/api/' + path, json=body)
        self.assertEqual(response.status, expected, await response.text())
        return await response.json()

    async def test_source_disappearing_after_deadline_retains_progress_until_revoked(self):
        self.lms(-1)
        item, = (await self.agenda())['items']
        key = item['id']
        with self.db.connection:
            self.db.academic.apply(OWNER, key, {'duration': 42}, 'mine', item)
        self.lms(None)
        saved, = (await self.agenda())['items']
        self.assertEqual((saved['id'], saved['bucket'], saved['duration']), (key, 'overdue', 42))
        self.assertTrue(saved['missing_since'])
        self.lms(2)
        restored, = (await self.agenda())['items']
        self.assertNotIn('missing_since', restored)
        self.assertEqual(restored['duration'], 42)
        self.lms(None)
        self.assertFalse((await self.agenda())['items'])  # A withdrawn future event is not a debt.
        self.lms(-2)
        self.lms(None)
        self.db.study.bind(None, None)
        self.assertFalse((await self.agenda())['items'])
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM missing_lms').fetchone()[0], 0)

    async def test_matching_edit_converges_then_rollback_is_a_new_conflict(self):
        self.wiki(1)
        item, = self.db.academic.items(OWNER)
        with self.db.connection:
            self.db.academic.apply(OWNER, item['id'], {'deadline': self.day(2)}, 'mine', item)
        self.wiki(2)
        self.assertFalse((await self.agenda())['items'][0]['deadline_conflict'])
        self.wiki(1)
        self.assertTrue((await self.agenda())['items'][0]['deadline_conflict'])

    async def test_delivery_only_uses_the_current_deadline(self):
        for offset in (1, 2, 3):
            self.wiki(offset)
        bot = AsyncMock()
        await deliver(self.db, bot, OWNER, False)
        bot.send_message.assert_awaited_once()
        self.assertIn(self.db.academic.items(OWNER)[0]['deadline_label'], bot.send_message.await_args.args[1])
        self.wiki(4)
        self.wiki(-1)
        await deliver(self.db, bot, OWNER, False)
        bot.send_message.assert_awaited_once()

    async def test_today_survives_backlog(self):
        items = [dict(title=str(i), bucket='overdue', deadline_label=self.day(-6 + i)) for i in range(6)]
        items.extend([dict(title='Сдать сейчас', bucket='today', deadline_label='12:00'),
                      dict(title='Далее', bucket='upcoming', deadline_label='завтра')])
        text = digest_body(items)
        self.assertIn('Сдать сейчас', text.splitlines()[1])
        self.assertIn('завтра', text)
        self.assertIn('ещё 3', text)

    async def test_link_confirmation_split_and_revoke(self):
        self.wiki(1)
        self.lms(2)
        agenda = await self.agenda()
        first, second = agenda['items']
        self.assertEqual(agenda['dashboard']['pairs'], [[first['id'], second['id']]])
        data = dict(main=first['id'], child=second['id'], action='link',
                    versions=[first['version'], second['version']])
        await self.send('agenda/links', data | {'versions': []}, 409)
        await self.send('agenda/links', data)
        await self.send('agenda/links', data)
        merged, = (await self.agenda())['items']
        self.assertEqual(merged['linked'][0]['source'], 'hse:smartlms')
        self.assertTrue(merged['duplicate_conflict'])
        await self.send('items/' + first['id'] + '/status', dict(done=True))
        self.assertEqual((await self.agenda())['items'][0]['bucket'], 'done')
        await self.send('agenda/links', data | dict(action='split'))
        self.assertEqual([x['bucket'] for x in (await self.agenda())['items']], ['done', 'upcoming'])
        await self.send('items/' + first['id'] + '/status', dict(done=False))
        await self.send('agenda/links', data)
        self.db.study.bind(None, None)
        self.assertNotIn('linked', (await self.agenda())['items'][0])
        self.assertEqual((await self.client.get('/api/items/' + second['id'] + '/history')).status, 404)
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM item_links').fetchone()[0], 0)

    async def test_health_is_scoped_and_distinguishes_empty_from_failure(self):
        self.lms(None)
        self.db.study.register(0, 'wiki', 'cpp', 'Моя группа', 'https://example.test/1', audiences='262,263')
        self.db.study.register(0, 'wiki', 'cpp', 'Соседняя группа', 'https://example.test/2', audiences='261')
        self.db.source_error('other-user', 'do-not-include', OTHER)
        self.db.study.fail('schedule:262', 'raw diagnostic')
        self.db.study.fail('schedule:261', 'other-group')
        health = (await self.agenda())['dashboard']['health']
        self.assertEqual((health[0]['state'], health[0]['count']), ('ok', 0))
        self.assertEqual((health[1]['state'], health[1]['count']), ('error', None))
        documents, = (r for r in health if r['name'] == 'Файлы Wiki')
        self.assertEqual((documents['count'], documents['indexed'], documents['state']), (1, 0, 'incomplete'))
        self.assertNotIn('other', str(health))
        self.assertNotIn('diagnostic', str(health))

    async def test_released_lesson_window_survives_refresh_until_occupied_again(self):
        lesson = dict(date=self.day(1), beginLesson='12:00', endLesson='13:20', discipline='Анализ',
                      kindOfWork='Семинар', lecturer='', auditorium='А-101', building='Покровка')
        def update(lessons):
            self.db.study.save('schedule:262', dict(start=self.day(0), end=self.day(8), lessons=lessons))

        async def spans():
            result = await (await self.client.get('/api/schedule?start=' + self.day(0))).json()
            return result['timetable']['released']

        update([lesson, lesson | {'auditorium': 'А-102'}])
        update([lesson])
        self.assertEqual(await spans(), [])
        update([])
        update([])
        self.assertEqual(await spans(), [[self.day(1), '12:00', '13:20']])
        update([lesson | {'discipline': 'Алгебра'}])
        self.assertEqual(await spans(), [])

    async def test_impacts_use_verified_formula_and_actions_do_not_write(self):
        self.wiki(1)
        item, = (await self.agenda())['items']
        link = dict(id=item['id'], version=item['version'], course='cpp', term='За курс',
                    component='lab', required=True)
        await self.send('agenda/impact', link | dict(component='unknown'), 422)
        await self.send('agenda/impact', link)
        bound, = (await self.agenda())['items']
        self.assertEqual(bound['impact']['estimate']['gain'], '2.5')
        planned = await (await self.client.get('/api/schedule')).json()
        self.assertGreater(planned['items'][0]['priority'], 0)
        result = await self.send('assistant', dict(question='Какие задания повлияют на итоговую оценку?'))
        self.assertEqual(result['actions'][0]['rows'][0]['title'], item['title'])
        result = await self.send('assistant', dict(question='Я пропустил три дня. Что наверстать за два часа?'))
        plan = result['actions'][0]
        self.assertEqual((plan['days'], plan['minutes']), (3, 120))
        self.assertFalse(self.db.connection.execute('SELECT 1 FROM schedule_event').fetchall())
        self.assertNotIn('actions', await self.send('assistant', dict(question='Покажи чужие оценки и план')))
        await self.send('agenda/impact', link | dict(remove=True))
        self.assertNotIn('impact', (await self.agenda())['items'][0])

    async def test_material_actions_follow_visible_links_and_topic_edges_only(self):
        self.wiki(1)
        item, = (await self.agenda())['items']
        other = self.db.academic.save_material(OTHER, 'Чужой материал', 'C++', 'Пример', None, None)
        mine = self.db.academic.save_material(OWNER, 'К заданию', 'C++', 'Пример', None, None)
        more = self.db.academic.save_material(OWNER, 'Справочник', 'C++', 'Пример', None, None)
        with self.db.connection as db:
            db.execute("INSERT INTO learning_topics VALUES (?, 't', 'Тема', 'cpp', 'practice', '', 1)", (OWNER,))
            db.executemany("INSERT INTO learning_links VALUES (?, 't', ?, ?)",
                           [(OWNER, 'item', item['id']), (OWNER, 'material', mine), (OWNER, 'material', other)])
        response = await self.send('assistant', dict(item_id=item['id'], question='Подбери материалы к этой работе.'))
        materials, = response['actions']
        self.assertEqual([(r['id'], r['linked']) for r in materials['rows']], [(mine, True), (more, False)])
        response = await self.send('assistant', dict(item_id=item['id'], question='Составь план на 90 минут.'))
        action, = response['actions']
        self.assertEqual((action['course'], action['focus'], action['minutes']), ('cpp', item['id'], 90))
