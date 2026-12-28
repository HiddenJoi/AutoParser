from datetime import datetime, timedelta
import unittest
from unittest.mock import patch
from uuid import uuid4

from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import Sources
from autoparser.miniapp import make_miniapp
from autoparser.model import Assignment, MOSCOW
from autoparser.schedule_routes import study_blocks
from autoparser.store import Database
from test_miniapp import ORIGIN, OTHER, OWNER, TOKEN, signed_data


FIRST = '2026-12-21'
LAST = '2026-12-27'
NOW = datetime(2026, 12, 21, 8, 0, tzinfo=MOSCOW)


def event(**fields):
    return {'id': str(uuid4()), 'version': 0, 'item_id': None, 'title': 'Тренировка',
            'start': FIRST + 'T09:00+03:00', 'end': FIRST + 'T10:00+03:00'} | fields


class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.clock = NOW
        self.enterContext(patch('autoparser.schedule_routes.now_moscow', side_effect=lambda: self.clock))
        self.enterContext(patch('autoparser.focus.now_moscow', side_effect=lambda: self.clock))
        self.db.set_group(OWNER, '262-1')
        self.db.set_group(OTHER, '261')
        app = make_miniapp(self.db, Sources(), TOKEN, OWNER, ORIGIN, OWNER)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.headers = {'Authorization': 'tma ' + signed_data()}

    async def week(self, start=FIRST, status=200):
        response = await self.client.get('/api/schedule?start=' + start, headers=self.headers)
        result = await response.json()
        self.assertEqual(response.status, status, result)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        return result

    async def post(self, payload, status=200, path='events'):
        response = await self.client.post('/api/schedule/' + path, headers=self.headers, json=payload)
        result = await response.json()
        self.assertEqual(response.status, status, result)
        return result

    async def timer(self, identity, action, active=None, minutes=0):
        self.clock += timedelta(minutes=minutes)
        body = {'item_id': identity, 'action': action}
        if active:
            body.update(id=active['id'], version=active['version'])
        response = await self.client.post('/api/workspace/focus', headers=self.headers, json=body)
        self.assertEqual(response.status, 200)
        return (await response.json())['active']

    async def test_deadline_change_partial_credit_and_confirmed_move_across_weeks(self):
        with self.db.connection:
            self.db.academic.apply(OWNER, 'work', dict(title='Отчёт', subject='C++', duration=100,
                                                       deadline='2026-12-29'), '')
        late = event(item_id='work', start='2026-12-28T09:00+03:00', end='2026-12-28T09:40+03:00')
        await self.post({'save': [event(item_id='work'), late]})
        before = await self.week()
        self.assertEqual(before['usable'], {'work': 100})
        with self.db.connection:
            self.db.academic.apply(OWNER, 'edit', dict(deadline=FIRST + 'T06:25Z'), '',
                                   self.db.academic.get(OWNER, 'work'))
        result = await self.week()
        self.assertEqual(result['allocated'], {'work': 100})
        self.assertEqual(result['usable'], {'work': 25})
        self.assertEqual(result['items'][0]['remaining_minutes'], 75)
        self.assertEqual([x['unusable_minutes'] for x in result['misplaced']], [35, 40])
        self.assertNotEqual(before['plan_version'], result['plan_version'])
        moved = late | dict(start=FIRST + 'T08:10+03:00', end=FIRST + 'T08:50+03:00', version=1)
        batch = dict(save=[moved], week_start=FIRST, plan_version=result['plan_version'])
        await self.post(batch, 409)
        moved['move'] = True
        await self.post(batch | dict(plan_version=before['plan_version']), 409)
        await self.post(batch)
        await self.post(batch)
        self.assertEqual((await self.week())['usable'], {'work': 65})
        self.assertEqual((await self.week('2026-12-28'))['events'], [])

    async def test_manual_windows_share_progress_reservations_travel_and_daily_limit(self):
        with self.db.connection:
            self.db.academic.apply(OWNER, 'work', dict(title='Эссе', subject='C++', duration=120), '')
            self.db.academic.apply(OWNER, 'due', dict(title='Отчёт', subject='C++', duration=30, deadline=FIRST), '')
        lesson = dict(date=FIRST, beginLesson='10:00', endLesson='11:00', discipline='Анализ',
                      kindOfWork='Лекция', lecturer='', auditorium='А-101', building='Покровка')
        self.db.study.save('schedule:262', dict(start=FIRST, end=LAST, lessons=[lesson]))
        await self.post(dict(start='09:00', end='19:00', commute=30, limit=80), path='preferences')
        await self.post({'save': [event(item_id='work', start=FIRST + 'T12:00+03:00', end=FIRST + 'T12:20+03:00'),
                                  event(start=FIRST + 'T09:00+03:00', end=FIRST + 'T09:10+03:00'),
                                  event(item_id='work', start='2026-12-20T12:00+03:00',
                                        end='2026-12-20T12:30+03:00')]})

        async def plan():
            window = dict(start=FIRST + 'T08:00', end=FIRST + 'T19:00')
            resp = await self.client.post('/api/plan', headers=self.headers, json=dict(windows=[window]))
            self.assertEqual(resp.status, 200)
            return await resp.json()

        active = await self.timer('work', 'start')
        self.assertEqual((await plan())['blocks'], [])
        await self.timer('work', 'finish', active, 10)
        result = await plan()
        self.assertEqual([(b['start'][11:16], b['minutes']) for b in result['blocks']],
                         [('09:10', 20), ('11:30', 30)])
        self.assertEqual({row['id']: row['remaining'] for row in result['unplanned']}, {'due': 30, 'work': 40})
        task = next(item for item in (await self.week())['items'] if item['id'] == 'work')
        self.assertEqual((task['remaining_minutes'], task['missed_minutes']), (90, 20))
        self.assertEqual(len((await self.week())['events']), 2)

    async def test_focus_estimates_require_two_finished_works_and_never_rewrite_manual_blocks(self):
        with self.db.connection:
            for key in ('a', 'b', 'c', 'manual'):
                self.db.academic.apply(OWNER, key, dict(title='Лабораторная ' + key, subject='C++',
                                                       duration=55 if key == 'manual' else None), '')
            self.db.academic.apply(OWNER, 'essay', dict(title='Эссе', subject='C++'), '')

        async def card(key):
            return next(row for row in (await self.week())['items'] if row['id'] == key)

        for key, minutes in [('a', 10), ('a', 10), ('b', 40)]:
            active = await self.timer(key, 'start')
            await self.timer(key, 'finish', active, minutes)
        self.db.academic.set_done(OWNER, 'a', True)
        self.assertIsNone((await card('c'))['estimate'])  # Two sessions, one completed work.
        self.db.academic.set_done(OWNER, 'b', True)
        self.assertEqual((await card('c'))['estimate'], dict(count=2, minutes=30, similar=True))
        self.assertIsNone((await card('essay'))['estimate'])  # Same course, different work.
        self.assertIsNone((await card('manual'))['estimate'])
        self.assertEqual((await card('manual'))['duration'], 55)

        await self.post({'save': [event(item_id='c', end=FIRST + 'T09:20+03:00')]})
        original = (await self.week())['events']
        active = await self.timer('c', 'start')
        self.assertTrue((await card('c'))['focus_active'])
        paused = await self.timer('c', 'pause', active, 5)
        self.assertEqual((await card('c'))['focused_minutes'], 0)
        self.assertTrue((await card('c'))['focus_active'])
        resumed = await self.timer('c', 'resume', paused, 5)
        await self.timer('c', 'finish', resumed, 5)
        self.assertFalse((await card('c'))['focus_active'])
        self.assertEqual((await card('c'))['focused_minutes'], 10)
        # At 09:15 only 5 minutes of this block remain. Recorded work is counted once.
        self.assertEqual((await self.week())['allocated'], {'c': 5})
        active = await self.timer('c', 'start')
        await self.timer('c', 'discard', active, 10)
        self.assertEqual((await card('c'))['focused_minutes'], 10)
        self.assertEqual((await self.week())['allocated'], {})
        self.db.academic.set_done(OWNER, 'b', False)
        self.assertIsNone((await card('c'))['estimate'])
        self.assertEqual((await self.week())['events'], original)
        self.assertIsNone((await card('c'))['duration'])

    async def test_preview_conflicts_after_focus_and_other_tab_and_retries_are_idempotent(self):
        with self.db.connection:
            self.db.academic.apply(OWNER, 'work', dict(title='Лабораторная', subject='C++', duration=90), '')
        await self.post({'save': [event(item_id='work', end=FIRST + 'T09:20+03:00')]})
        original = await self.week()
        slot = event(item_id='work', start=FIRST + 'T11:00+03:00', end=FIRST + 'T11:30+03:00')
        batch = dict(save=[slot], plan_version=original['plan_version'], week_start=FIRST)
        active = await self.timer('work', 'start')
        await self.post(batch, 409)
        await self.timer('work', 'finish', active, 10)
        await self.post(batch, 409)
        refreshed = await self.week()
        self.assertEqual(refreshed['events'], original['events'])
        batch['plan_version'] = refreshed['plan_version']
        await self.post(batch)
        await self.post(batch)  # Lost response. The user retried the same submission.
        await self.post(batch | dict(save=[slot | {'id': str(uuid4())}]), 409)
        latest = await self.week()
        self.assertEqual(latest['allocated'], {'work': 50})
        self.assertEqual(len(latest['events']), 2)
        self.assertEqual(latest['events'][0], original['events'][0])
        changed = original['events'][0] | {'end': FIRST + 'T09:50+03:00'}
        await self.post(dict(save=[changed], plan_version=latest['plan_version'], week_start=FIRST), 409)
        self.assertEqual((await self.week())['events'], latest['events'])

    async def test_expired_preview_does_not_save_a_block_that_already_started(self):
        with self.db.connection:
            self.db.academic.apply(OWNER, 'work', dict(title='Отчёт', subject='C++', duration=60), '')
        original = await self.week()
        self.clock = NOW + timedelta(hours=1, minutes=5)
        batch = dict(save=[event(item_id='work')], plan_version=original['plan_version'], week_start=FIRST)
        await self.post(batch, 409)
        self.assertEqual((await self.week())['events'], [])

    async def test_only_owner_and_strict_inputs(self):
        for headers, status in [({}, 401), ({'Authorization': 'tma ' + signed_data(OTHER)}, 403)]:
            response = await self.client.get('/api/schedule', headers=headers)
            self.assertEqual(response.status, status)
            response = await self.client.post('/api/schedule/events', headers=headers, json={'save': [event()]})
            self.assertEqual(response.status, status)
        for start in ('2026-13-41', '20260101', '2026-02-29', '9999-12-31'):
            await self.week(start, 422)
        for body in ([], 2, 'x'):
            await self.post(body, 400)
        for body in ({}, {'save': [{}]}, {'remove': 42}, {'save': [None]}, {'save': [event()] * 65}):
            await self.post(body, 422)
        for fields in (
            {'title': '\n'}, {'title': 'A' * 161}, {'title': 'injection\nBEGIN:VEVENT'}, {'title': 3},
            {'start': '2026-12-21T09:30'}, {'end': '2026-12-21T05:30Z'},
            {'end': '2026-12-22T00:01+03:00'}, {'start': '2026-12-21T06:00:01Z'},
            {'version': False}, {'id': 'snip'},
        ):
            await self.post({'save': [event(**fields)]}, 422)
        self.assertEqual((await self.week())['events'], [])

    async def test_preferences_are_local_and_validated(self):
        self.assertIsNone((await self.week())['timetable'])
        prefs = {'start': '08:15', 'end': '17:00', 'commute': 0, 'limit': 90}
        await self.post(prefs, path='preferences')
        for change in ({'commute': True}, {'commute': -1}, {'limit': 0}, {'start': '08:73'},
                       {'start': '17:00'}, {'end': '24:00'}):
            await self.post(prefs | change, 422, 'preferences')
        self.assertEqual((await self.week())['prefs'], prefs)
        self.assertIsNone(self.db.connection.execute(
            'SELECT * FROM schedule_pref WHERE user_id=?', (OTHER,)).fetchone())

    async def test_group_cache_and_exams(self):
        lesson = dict(date=FIRST, beginLesson='09:30', endLesson='10:50', discipline='Анализ',
                      kindOfWork='Экзамен', lecturer='', auditorium='А-101', building='Покровка')
        self.db.study.save('schedule:262', dict(start=FIRST, end='2027-01-03',
                            lessons=[lesson, lesson | {'date': '2026-12-28'}]))
        self.db.study.save('schedule:261', dict(start=FIRST, end=LAST, lessons=[lesson | {'discipline': 'Чужой'}]))
        self.db.save_assignments('wiki:cpp', [
            Assignment('cpp', 'one', '262', 'Устный зачёт', LAST, 'https://example.test/a'),
            Assignment('cpp', 'two', '261', 'Экзамен', LAST, 'https://example.test/b'),
        ])
        with self.db.connection as db:
            db.executemany('INSERT INTO learning_exams VALUES (?,?,?,?,?,?)',
                           [(uid, 'exam-' + str(uid), 'Личный', 'cpp', LAST, 1) for uid in (OWNER, OTHER)])
        result = await self.week()
        self.assertEqual(result['group'], '262-1')
        self.assertFalse(result['timetable']['stale'])
        self.assertEqual(len(result['timetable']['lessons']), 1)
        self.assertTrue(result['timetable']['lessons'][0]['exam_id'].startswith('hse:'))
        self.assertEqual(result['timetable']['lessons'][0]['discipline'], 'Анализ')
        self.assertEqual(len(result['items']), 1)
        self.assertTrue(result['items'][0]['exam_id'].startswith('task:'))
        self.assertEqual([row['id'] for row in result['exams']], ['exam-' + str(OWNER)])
        self.db.study.fail('schedule:262', 'private diagnostic')
        stale = await self.week()
        self.assertTrue(stale['timetable']['stale'])
        self.assertNotIn('private diagnostic', str(stale))

    async def test_edit_conflict_retry_and_atomic_delete(self):
        original = event(start=FIRST + 'T06:00Z')
        for _ in range(2):
            await self.post({'save': [original]})
        saved, = (await self.week())['events']
        self.assertEqual(saved['version'], 1)
        self.assertEqual(saved['start'], FIRST + 'T09:00+03:00')
        self.assertEqual(study_blocks(self.db, OWNER, FIRST, LAST), [])
        changed = saved | {'end': FIRST + 'T10:30+03:00'}
        for _ in range(2):
            await self.post({'save': [changed]})
        await self.post({'save': [event(), saved | {'title': 'Конфликт'}]}, 409)
        await self.post({'save': [event()], 'remove': [saved]}, 409)
        await self.post({'save': [changed], 'remove': [changed]}, 422)
        latest, = (await self.week())['events']
        self.assertEqual(latest['version'], 2)
        self.assertEqual(latest['minutes'], 90)
        for _ in range(2):
            await self.post({'remove': [latest]})
        self.assertEqual((await self.week())['events'], [])
        await self.post({'save': [latest]}, 409)

    async def test_planner_does_not_change_source_dates_or_expose_other_groups(self):
        self.db.save_assignments('wiki:cpp', [
            Assignment('cpp', 'cpp-lab', '262', 'Лабораторная', LAST, 'https://example.test/lab'),
        ])
        task, = (await self.week())['items']
        key = task['id']
        block = event(item_id=key, title='Это название не попадёт в календарь')
        previous = event(item_id=key, start='2026-12-20T08:00+03:00', end='2026-12-20T09:00+03:00')
        later = event(item_id=key, start='2026-12-28T10:00+03:00', end='2026-12-28T10:30+03:00')
        await self.post({'save': [block, previous, later, event()]})
        result = await self.week()
        self.assertEqual(result['allocated'], {key: 90})
        self.assertEqual(len(result['events']), 2)
        self.assertEqual(len((await self.week('2026-12-28'))['events']), 1)
        planned, = study_blocks(self.db, OWNER, FIRST, LAST)
        self.assertEqual(planned['title'], task['title'])
        self.assertEqual(planned['minutes'], 60)
        self.assertEqual(study_blocks(self.db, OTHER, FIRST, LAST), [])
        self.assertIsNone(self.db.connection.execute(
            'SELECT title FROM schedule_event WHERE id=?', (block['id'],)).fetchone()['title'])
        await self.post({'save': [planned | {'start': LAST + 'T09:30+03:00', 'end': LAST + 'T10:00+03:00'}]})
        self.assertEqual(self.db.academic.items(OWNER)[0]['deadline'], LAST)
        self.assertEqual(study_blocks(self.db, OWNER, LAST, LAST)[0]['minutes'], 30)
        self.db.academic.set_done(OWNER, key, True)
        await self.post({'save': [event(item_id=key)]}, 409)
        self.db.set_group(OWNER, '261')
        self.assertEqual((await self.week())['allocated'], {})
        self.assertEqual(study_blocks(self.db, OWNER, FIRST, LAST), [])
        await self.post({'save': [event(item_id=key)]}, 404)
        await self.post({'remove': [planned]}, 404)
        with self.db.connection:
            self.db._drop_shared_assignment('wiki:cpp')
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM schedule_event').fetchone()[0], 1)
