"""Deterministic calendar, planning and academic history regressions on temporary SQLite state."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import UUID

from aiohttp import web

from autoparser.academic import deadline_bucket
from autoparser.focus import Focus
from autoparser.model import MOSCOW, Assignment, SourceError, parse_deadline
from autoparser.schedule_routes import _save_events, _set_preferences, _week, study_blocks
from autoparser.store import Database
from autoparser.student_planning import make_plan


NOW = datetime(2026, 12, 31, 10, 30, tzinfo=MOSCOW)
FIRST = '2026-12-28'
OWNER, OTHER = 17, 18


def task(identity, duration, deadline=None, completed=None):
    return dict(id=identity, title=identity, duration=duration, deadline=deadline, completed_at=completed,
                bucket=deadline_bucket(deadline, completed, NOW))


def window(start, end):
    return dict(start=f'2026-12-31T{start}', end=f'2026-12-31T{end}')


def event(number, **attrs):
    return {**dict(id=str(UUID(int=number)), version=0, title='Событие',
                   start='2026-12-31T10:00+03:00', end='2026-12-31T11:00+03:00'), **attrs}


class PlanningTests(unittest.TestCase):
    def test_invalid_span_or_overlap_never_produces_a_partial_plan(self):
        valid = window('10:45', '11:00')
        for spans in (
            None, [], [valid] * 22, [valid, None], [valid, {}], [window('11:00', '11:00')],
            [window('11:00', '10:59')], [window('24:00', '25:00')], [window('10:55', '11:20'), valid],
            [dict(start='2026-12-30T12:00', end='2026-12-31T10:00')],
            [dict(start='2027-01-06T12:00', end='2027-01-07T00:01')],
        ):
            with self.subTest(spans=spans), self.assertRaises(SourceError):
                make_plan([task('x', 30)], spans, now=NOW)

    def test_overdue_focus_breaks_and_unknown_lengths(self):
        items = [task('done', 40, completed='2026-12-30'), task('unknown', None), task('focus', 50),
                 task('late', 20, '2026-12-30'), task('short', 7)]
        spans = [window('12:00', '12:30'), window('09:00', '10:00'), window('10:00', '11:30')]
        plan = make_plan(items, spans, focus='focus', now=NOW)
        self.assertEqual([(b['id'], b['start'][11:16], b['minutes'], b['reason']) for b in plan['blocks']], [
            ('focus', '10:30', 45, 'Выбранная работа'), ('focus', '11:20', 5, 'Выбранная работа'),
            ('late', '12:00', 20, 'Ближайший срок'),
        ])
        self.assertEqual(plan['unplanned'], [dict(id='short', title='short', remaining=7),
                                             dict(id='unknown', title='unknown', remaining=None)])
        self.assertEqual([item['duration'] for item in items], [40, None, 50, 20, 7])

    def test_ignore_unusable_gap_and_respect_exact_utc_cutoff(self):
        plan = make_plan([task('essay', 30, '2026-12-31T08:03:00Z'), task('short', 8)],
                         [window('10:30', '10:39'), window('10:40', '11:30')], now=NOW)
        self.assertEqual([(b['id'], b['minutes']) for b in plan['blocks']], [('short', 8), ('essay', 23)])
        self.assertEqual(plan['blocks'][1]['end'], '2026-12-31T11:03:00+03:00')
        self.assertEqual(plan['unplanned'], [dict(id='essay', title='essay', remaining=7)])

    def test_date_only_deadline_allows_work_until_midnight(self):
        spans = [dict(start='2026-12-31T23:40', end='2027-01-01T00:45')]
        plan = make_plan([task('report', 30, '2026-12-31'), task('next', 45, '2027-01-01')], spans, now=NOW)
        self.assertEqual([b['minutes'] for b in plan['blocks']], [20, 40])
        self.assertEqual(plan['blocks'][0]['end'], '2027-01-01T00:00:00+03:00')
        self.assertEqual([b['remaining'] for b in plan['unplanned']], [10, 5])

    def test_deadlines_preserve_unresolved_dates_and_academic_year_transition(self):
        for value, expected in (
            ('(31.12)', '2026-12-31'), ('01/01 9:05', '2027-01-01T09:05+03:00'),
            ('02/01/27', '2027-01-02'), ('Jan. 1', '2027-01-01'), ('Sep 2, 2025', '2025-09-02'),
            ('2026-12-31T22:30Z', '2027-01-01T01:30+03:00'), ('??.01.27', None), ('TBD', None),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_deadline(value, 2026), expected)
        for value in ('29.02.27', '2027-01-01T25:00', 'tomorrow', '32/12'):
            with self.subTest(value=value), self.assertRaises(SourceError):
                parse_deadline(value, 2026)


class AcademicFixture(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(OWNER, '262-1')
        self.db.set_group(OTHER, '263-2')
        self.state = self.db.academic
        self.enterContext(patch('autoparser.academic.now_moscow', return_value=NOW))
        self.clock = self.enterContext(patch('autoparser.schedule_routes.now_moscow', return_value=NOW))

    def publish(self, deadline='2027-01-02'):
        work = Assignment('cpp', 'lab-1', '262', 'Лабораторная работа', deadline, 'https://example.test/task')
        self.db.save_assignments('wiki:cpp', [work], 10)
        item, = self.state.items(OWNER)
        return item

    def manual(self, uid=OWNER):
        with self.db.connection:
            self.state.apply(uid, 'work', dict(title='Отчёт', subject='C++', duration=80), 'Личная работа')
        return self.state.get(uid, 'work')


class AcademicRegressions(AcademicFixture):
    def test_accepting_stale_suggestion_preserves_newer_data_and_can_be_rejected(self):
        target = self.publish()
        fields = {'deadline': '2027-01-05'}
        self.state.propose(OWNER, 'review', fields, 'Письмо', target)
        current = self.publish('2027-01-04')
        with self.assertRaisesRegex(SourceError, 'изменилось'):
            self.state.decide(OWNER, 'review', 'accept', {})
        self.assertEqual(self.state.get(OWNER, target['id']), current)
        self.assertEqual(self.state.pending(OWNER)[0]['fields'], fields)
        self.assertIsNone(self.state.decide(OTHER, 'review', 'accept', {}))
        self.state.decide(OWNER, 'review', 'reject', {})
        self.assertEqual(self.state.decide(OWNER, 'review', 'accept', {})['decision'], 'reject')
        self.assertEqual(self.state.pending(OWNER), [])

    def test_source_disappearance_hides_proposals_and_disallows_confirmation(self):
        target = self.publish()
        self.state.propose(OWNER, 'review', {'title': 'Новое название'}, 'Письмо', target)
        self.db.save_assignments('wiki:cpp', [], 11)
        self.assertEqual(self.state.pending(OWNER), [])
        self.assertIsNone(self.state.decide(OWNER, 'review', 'accept', {}))
        self.assertIsNone(self.state.resolve_deadline(OWNER, target['id'], 'source', target['version']))
        self.assertEqual(self.state.items(OWNER), [])

    def test_proposal_replay_uses_first_payload_and_final_edits_once(self):
        fields = dict(title='Семинар', subject='C++')
        first = self.state.propose(OWNER, 'p', fields, 'Заметка', None)
        self.assertEqual(self.state.propose(OWNER, 'p', {'title': 'Иное'}, 'Другое', None), first)
        self.state.decide(OWNER, 'p', 'accept', {'title': 'Семинар 1'})
        self.state.decide(OWNER, 'p', 'accept', {'title': 'Семинар 2'})
        item, = self.state.items(OWNER)
        self.assertEqual((item['title'], item['evidence']), ('Семинар 1', 'Заметка'))
        self.assertEqual(len(self.state.changes(OWNER)), 1)
        self.assertEqual(self.state.items(OTHER), [])

    def test_equivalent_offsets_do_not_create_manual_deadline_or_change_event(self):
        target = self.publish('2027-01-02T00:30+03:00')
        with self.db.connection:
            self.state.apply(OWNER, 'edit', {'deadline': '2027-01-01T21:30Z'}, 'UTC', target)
        self.assertEqual(self.state.get(OWNER, target['id']), target)
        self.assertEqual(self.state.changes(OWNER), [])
        self.assertEqual(self.publish('2027-01-03')['deadline'], '2027-01-03')

    def test_resolving_deadline_preserves_other_overrides_and_invalidates_old_confirmation(self):
        initial = self.publish()
        with self.db.connection:
            self.state.apply(OWNER, 'edit', dict(deadline='2027-01-03', duration=85), 'Чат', initial)
        conflict = self.publish('2027-01-04')
        self.assertTrue(conflict['deadline_conflict'])
        with self.assertRaises(SourceError):
            self.state.resolve_deadline(OWNER, initial['id'], 'source', initial['version'])
        kept = self.state.resolve_deadline(OWNER, initial['id'], 'manual', conflict['version'])
        self.assertEqual((kept['deadline'], kept['duration'], kept['deadline_conflict']), ('2027-01-03', 85, False))
        changed = self.publish('2027-01-05')
        resolved = self.state.resolve_deadline(OWNER, initial['id'], 'source', changed['version'])
        self.assertEqual((resolved['deadline'], resolved['duration'], resolved['source_conflict']),
                         ('2027-01-05', 85, False))
        self.assertEqual(self.state.changes(OWNER, identity=initial['id'], limit=1)[0]['evidence'],
                         'Принят срок источника')
        self.assertEqual(self.publish('2027-01-06')['deadline'], '2027-01-06')

    def test_change_filters_are_owner_and_audience_scoped_with_exclusive_upper_bound(self):
        with self.db.connection, patch('autoparser.academic.stamp', return_value=NOW.isoformat()):
            for uid, scope, field, course in (
                (OWNER, '262', 'title', 'cpp'), (OWNER, '262-2', 'title', 'cpp'), (OWNER, 'manual', 'grade', 'cpp'),
                (OTHER, 'manual', 'title', 'cpp'), (OWNER, '*', 'title', 'english'),
            ):
                self.state.record(uid, scope, 's', 'task', course, field, 'a', 'b', course=course)
        rows = self.state.changes(OWNER, courses=['cpp'], include_grades=False, since=NOW)
        row, = rows
        self.assertEqual((row['title'], row['field']), ('cpp', 'title'))
        self.assertEqual(self.state.changes(OWNER, until=NOW), [])
        self.assertEqual(len(self.state.changes(OWNER, until=NOW + timedelta(seconds=1))), 3)
        self.assertEqual(len(self.state.changes(OWNER, field='grade', after=row['id'])), 1)
        self.assertEqual(len(self.state.changes(OWNER, field='title', after=row['id'])), 1)

    def test_material_search_prefers_subject_and_falls_back_to_title(self):
        args = ('C++', 'Заметки', 'Разбор стека и расчёт', 4, 'https://example.test/file')
        original = self.state.save_material(OWNER, *args)
        self.assertEqual(self.state.save_material(OWNER, *args), original)
        self.assertNotEqual(self.state.save_material(OTHER, *args), original)
        self.state.save_material(OWNER, 'Обзор', 'C++', 'Разбор', None, None)
        self.state.save_material(OWNER, 'C++', 'Математический анализ', 'Разбор и расчёт', None, None)
        found = self.state.materials(OWNER, terms=['разбор', 'расчет'], courses=['cpp'])
        self.assertEqual([row['title'] for row in found], ['C++', 'Обзор'])
        self.assertEqual(found[0]['id'], original)
        self.assertEqual(len(self.state.materials(OTHER)), 1)

    def test_review_streak_resets_on_mistake_and_does_not_cross_accounts(self):
        dates = [self.state.study_attempt(OWNER, 'C++', 'Стек', result, None)
                 for result in ('ready', 'ready', 'ready', 'retry', 'ready')]
        self.assertEqual(dates, ['2027-01-01', '2027-01-03', '2027-01-07', '2027-01-01', '2027-01-01'])
        self.assertEqual(self.state.study_attempt(OTHER, 'C++', 'Стек', 'ready', None), '2027-01-01')
        self.state.study_attempt(OWNER, 'Python', 'Стек', 'retry', 'Ошибка индекса')
        latest = {row['subject']: row for row in self.state.study_topics(OWNER)}
        self.assertEqual(set(latest), {'C++', 'Python'})
        self.assertEqual(latest['C++']['result'], 'ready')
        self.assertEqual(latest['Python']['mistake'], 'Ошибка индекса')


class CalendarRegressions(AcademicFixture):
    def week(self, uid=OWNER):
        return _week(self.db, uid, FIRST)

    def test_moscow_new_year_rollover_and_cross_midnight_guard(self):
        saved = event(1, start='2026-12-31T21:30Z', end='2026-12-31T22:15Z', title='  Лекция  ')
        _save_events(self.db, OWNER, dict(save=[saved]))
        result, = self.week()['events']
        self.assertEqual((result['start'], result['minutes'], result['title']), ('2027-01-01T00:30+03:00', 45, 'Лекция'))
        for start in ('2026-12-31T20:59Z', '2026-12-31T21:30', '2026-12-31T21:30:01Z', None, 'a' * 33):
            with self.subTest(start=start), self.assertRaises(SourceError):
                _save_events(self.db, OWNER, dict(save=[dict(saved, id=event(2)['id'], start=start)]))
        self.assertEqual(self.week()['events'], [result])

    def test_owner_scoping_even_when_event_ids_are_identical(self):
        for uid, title in ((OWNER, 'Прогулка'), (OTHER, 'Репетиция')):
            _save_events(self.db, uid, dict(save=[event(1, title=title)]))
            self.assertEqual(self.week(uid)['events'][0]['title'], title)
        deletion = dict(remove=[{'id': event(1)['id'], 'version': 1}])
        _save_events(self.db, OWNER, deletion)
        _save_events(self.db, OWNER, deletion)
        self.assertEqual(self.week()['events'], [])
        self.assertEqual(self.week(OTHER)['events'][0]['title'], 'Репетиция')

    def test_batch_limit_and_failed_removal_roll_back_prior_saves(self):
        events = [event(i) for i in range(64)]
        with self.assertRaises(SourceError):
            _save_events(self.db, OWNER, dict(save=events + [event(64)]))
        self.assertEqual(self.week()['events'], [])
        _save_events(self.db, OWNER, dict(save=events))
        self.assertEqual(len(self.week()['events']), 64)
        with self.assertRaises(web.HTTPConflict):
            _save_events(self.db, OWNER, dict(save=[event(65)], remove=[event(0, version=1), event(1, version=2)]))
        self.assertEqual({row['id'] for row in self.week()['events']}, {row['id'] for row in events})

    def test_invalid_batch_elements_do_not_leave_first_save(self):
        for payload in (
            dict(save=[event(1), None]), dict(save=[event(1)], remove=[event(1, version=1)]),
            dict(save=[event(1), event(2, version=True)]), dict(save=[event(1)], remove=[event(2)]),
            dict(save=[event(1), event(2, title='a\nb')]), dict(save=[event(1), event(2, title='x' * 161)]),
            dict(save=[event(1), event(2, title=' ')]), dict(save=[event(1)], plan_version='old'),
        ):
            with self.subTest(payload=payload), self.assertRaises(SourceError):
                _save_events(self.db, OWNER, payload)
            self.assertEqual(self.week()['events'], [])

    def test_ongoing_time_and_other_weeks_count_against_capacity(self):
        self.manual()
        _save_events(self.db, OWNER, dict(save=[
            event(1, item_id='work'), event(2, item_id='work', start='2027-01-11T09:00+03:00',
                                            end='2027-01-11T09:25+03:00'),
            event(3), event(4, item_id='work', start='2026-12-31T08:00+03:00', end='2026-12-31T09:00+03:00'),
        ]))
        snapshot = self.week()
        self.assertEqual(snapshot['allocated'], {'work': 55})
        self.assertEqual(len(snapshot['events']), 3)
        self.clock.return_value = NOW + timedelta(minutes=10)
        self.assertEqual(self.week()['allocated'], {'work': 45})
        self.assertEqual(self.week()['plan_version'], snapshot['plan_version'])
        self.assertEqual([b['minutes'] for b in study_blocks(self.db, OWNER, NOW.date(), NOW.date())], [60, 60])
        self.assertEqual(study_blocks(self.db, OTHER, NOW.date(), NOW.date()), [])

    def test_preference_change_invalidates_outstanding_preview_only_for_owner(self):
        self.manual()
        version = self.week()['plan_version']
        other = self.week(OTHER)['plan_version']
        _set_preferences(self.db.connection, OWNER, dict(start='08:30', end='18:00', commute=45, limit=120))
        # At 10:30 the default 10:00 event is already underway. Use a future
        # block so only the preference revision can invalidate the preview.
        slot = event(1, item_id='work', start='2026-12-31T11:00+03:00', end='2026-12-31T12:00+03:00')
        proposal = dict(week_start=FIRST, plan_version=version, save=[slot])
        with self.assertRaises(web.HTTPConflict):
            _save_events(self.db, OWNER, proposal)
        self.assertEqual(self.week()['events'], [])
        self.assertEqual(self.week(OTHER)['plan_version'], other)
        proposal['plan_version'] = self.week()['plan_version']
        with self.assertRaises(web.HTTPConflict):
            _save_events(self.db, OWNER, proposal | dict(save=[event(1, item_id='work')]))
        self.assertEqual(self.week()['events'], [])
        _save_events(self.db, OWNER, proposal)
        _save_events(self.db, OWNER, proposal)
        self.assertEqual(len(self.week()['events']), 1)

    def test_removed_source_cannot_be_read_or_repurposed_as_personal_event(self):
        item = self.publish()
        saved = event(1, item_id=item['id'])
        _save_events(self.db, OWNER, dict(save=[saved]))
        self.assertEqual(self.week()['events'][0]['title'], item['title'])
        self.db.save_assignments('wiki:cpp', [], 11)
        self.assertEqual(self.week()['events'], [])
        self.assertEqual(self.week()['allocated'], {})
        self.assertEqual(study_blocks(self.db, OWNER, NOW.date(), NOW.date()), [])
        for body in (dict(save=[event(1, version=1)]), dict(remove=[event(1, version=1)]), dict(save=[saved])):
            with self.subTest(body=body), self.assertRaises(web.HTTPNotFound):
                _save_events(self.db, OWNER, body)

    def test_missing_and_completed_tasks_abort_whole_batch(self):
        self.manual()
        self.state.set_done(OWNER, 'work', True)
        for key, error in (('missing', web.HTTPNotFound), ('work', web.HTTPConflict)):
            with self.subTest(key=key), self.assertRaises(error):
                _save_events(self.db, OWNER, dict(save=[event(1), event(2, item_id=key)]))
        self.assertEqual(self.week()['events'], [])


class FocusCalendarTests(AcademicFixture):
    def setUp(self):
        super().setUp()
        self.focus = Focus(self.db, OWNER)
        self.time = self.enterContext(patch('autoparser.focus.now_moscow', return_value=NOW))

    def advance(self, seconds):
        self.time.return_value += timedelta(seconds=seconds)
        self.clock.return_value = self.time.return_value

    def test_paused_clock_disallows_double_pause_and_discards_elapsed_pause_time(self):
        self.manual()
        active = self.focus.change(dict(action='start', item_id='work'))['active']
        self.advance(65)
        paused = self.focus.change(dict(active, action='pause'))['active']
        self.assertFalse(paused['running'])
        self.advance(1000)
        self.assertEqual(self.focus.status()['active']['seconds'], 65)
        with self.assertRaises(web.HTTPConflict):
            self.focus.change(dict(paused, action='pause'))
        with self.assertRaises(web.HTTPConflict):
            self.focus.change(dict(active, action='finish'))
        card, = _week(self.db, OWNER, FIRST)['items']
        self.assertEqual((card['focus_active'], card['focused_minutes']), (True, 0))
        resumed = self.focus.change(dict(paused, action='resume'))['active']
        self.advance(120)
        for invalid in (186, True, -1):
            with self.subTest(seconds=invalid), self.assertRaises(SourceError):
                self.focus.change(dict(resumed, action='finish', seconds=invalid))
        finished = self.focus.change(dict(resumed, action='finish', seconds=179))
        self.assertEqual((finished['active'], finished['seconds']), (None, 179))
        card, = _week(self.db, OWNER, FIRST)['items']
        self.assertEqual((card['focus_active'], card['focused_minutes']), (False, 2))

    def test_hidden_source_does_not_lock_timer_or_reveal_a_previous_assignment(self):
        linked = self.publish()
        self.manual()
        self.focus.change(dict(action='start', item_id=linked['id']))
        with self.assertRaises(web.HTTPConflict):
            self.focus.change(dict(action='start', item_id='work'))
        self.db.save_assignments('wiki:cpp', [], 11)
        self.assertIsNone(self.focus.status()['active'])
        with self.assertRaises(web.HTTPNotFound):
            self.focus.status(linked['id'])
        switched = self.focus.change(dict(action='start', item_id='work'))['active']
        self.assertEqual(switched['item_id'], 'work')
        self.assertEqual(self.focus.change(dict(switched, action='discard'))['history'], [])
        self.assertIsNone(self.focus.status()['active'])

    def test_multiple_sessions_per_assignment_are_combined_before_median(self):
        with self.db.connection:
            for key in ('one', 'two', 'three', 'tiny', 'future', 'essay'):
                title = 'Эссе' if key == 'essay' else 'Лабораторная ' + key
                self.state.apply(OWNER, key, dict(title=title, subject='C++'), 'План')
        for key, minutes in [('one', [10, 30]), ('two', [60]), ('three', [240]), ('tiny', [0.5])]:
            for length in minutes:
                active = self.focus.change(dict(action='start', item_id=key))['active']
                self.advance(length * 60)
                self.focus.change(dict(id=active['id'], version=active['version'], item_id=key, action='finish'))
            self.state.set_done(OWNER, key, True)
        cards = {item['id']: item for item in _week(self.db, OWNER, FIRST)['items']}
        self.assertEqual(cards['future']['estimate'], dict(minutes=60, count=3, similar=True))
        self.assertIsNone(cards['essay']['estimate'])
        self.assertEqual(self.focus.status('essay')['estimate'], dict(minutes=60, count=3, similar=False))
        self.assertIsNone(cards['future']['duration'])
        self.assertEqual(cards['one']['focused_minutes'], 40)

    def test_history_is_limited_but_totals_include_older_sessions(self):
        self.manual()
        for n in range(1, 23):
            active = self.focus.change(dict(action='start', item_id='work'))['active']
            self.advance(n)
            self.focus.change(dict(id=active['id'], version=active['version'], item_id='work', action='finish'))
        status = self.focus.status('work')
        self.assertEqual([row['seconds'] for row in status['history']], list(range(22, 2, -1)))
        self.assertEqual(status['seconds'], sum(range(1, 23)))
        self.assertEqual(_week(self.db, OWNER, FIRST)['items'][0]['focused_minutes'], 4)
