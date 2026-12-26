from datetime import datetime, timedelta
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import Sources
from autoparser.learning import Learning
from autoparser.miniapp import make_miniapp
from autoparser.model import Assignment, MOSCOW
from autoparser.store import Database
from test_miniapp import OWNER, OTHER, ORIGIN, TOKEN, signed_data


class WorkspaceTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.database = Database(':memory:')
        self.addCleanup(self.database.close)
        self.db = self.database.connection
        self.database.set_group(OWNER, '262-1')
        self.database.set_group(OTHER, '263-2')
        self.clock = datetime(2026, 12, 26, 19, 0, tzinfo=MOSCOW)
        self.enterContext(patch('autoparser.focus.now_moscow', side_effect=lambda: self.clock))
        app = make_miniapp(self.database, Sources(), TOKEN, OWNER, ORIGIN, OWNER)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.headers = {'Authorization': 'tma ' + signed_data()}
        with self.db:
            for n in ('a', 'b', 'c'):
                self.database.academic.apply(OWNER, n, dict(title='Лабораторная ' + n, subject='C++',
                                                              requirements='Проверить инициализацию объекта.'), '')
            self.database.academic.apply(OTHER, 'secret', dict(title='Чужое задание', subject='C++'), '')
        self.material = self.database.academic.save_material(OWNER, 'Указатели', 'C++', 'Разыменование', 2, None)
        self.private = self.database.academic.save_material(OTHER, 'Чужой', 'C++', 'Приватный фрагмент', 1, None)
        self.document = self.database.study.register(0, 'wiki', 'cpp', 'Лекция', 'https://example.test/1', audiences='262')
        self.database.study.index(self.document, [('name', i, 'Ссылка на страницу ' + str(i)) for i in range(1, 21)])
        self.learning = Learning(self.database, OWNER)

    async def request(self, path='', body=None, status=200):
        args = dict(headers=self.headers)
        if body is not None:
            args['json'] = body
        response = await self.client.request('POST' if body is not None else 'GET', '/api/workspace' + path, **args)
        text = await response.text()
        self.assertEqual(response.status, status, text[:400])
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        return await response.json()

    async def test_access_control_and_input_types(self):
        for path in ('/api/graph-ai', '/api/workspace', '/api/workspace/focus', '/api/workspace/changes'):
            self.assertEqual((await self.client.get(path)).status, 401)
            self.assertEqual((await self.client.get(path, headers={'Authorization': 'tma ' + signed_data(OTHER)})).status, 403)
        index = await self.request()
        self.assertNotIn(self.private, repr(index))
        self.assertNotIn('secret', repr(index))
        await self.request('/read/material/' + self.private, status=404)
        await self.request('/read/document/' + self.document + '?offset=1.5', status=422)
        for override in (dict(links='[]'), dict(links=[None]), dict(links=[dict(kind=[], target_id='')]),
                         dict(pinned=1), dict(course=[]), dict(title='  '), dict(body='x'*32001)):
            await self.request('/notes', dict(title='Проверка', body='') | override, 422)
        await self.request('/notes', dict(title='Проверка', body='ж'*32000))
        await self.request('/notes', dict(title='Большой запрос', body='ж'*90000), 413)
        self.assertEqual((await self.client.post('/api/tutor', json=dict(body='ж'*32000), headers=self.headers)).status, 413)

    async def test_note_versions_hidden_targets_wiki_links_and_deletion(self):
        note = await self.request('/notes', dict(title='Задачи', body='Смотри [[ Указатели ]] и [[Лекция]]',
                                                  pinned=True, course='cpp', links=[dict(kind='item', target_id='a')]))
        identity = note['id']
        self.assertTrue(note['pinned'])
        self.assertEqual({x['kind'] for x in note['links']}, {'item', 'document', 'material'})
        self.assertEqual({x['kind'] for x in note['links'] if x['from_text']}, {'document', 'material'})
        incoming = (await self.request('/read/material/' + self.material))['backlinks']
        self.assertEqual(incoming[0]['title'], 'Задачи')
        next_body = dict(id=identity, version=1, title='Новое название', body='Текст', links=[])
        await self.request('/notes', dict(next_body, links=[dict(kind='material', target_id=self.private)]), 422)
        await self.request('/notes', dict(next_body, links=[dict(kind='note', target_id=identity)]), 422)
        self.assertEqual((await self.request('/notes', next_body))['version'], 2)
        await self.request('/notes', next_body, 409)
        self.assertEqual((await self.request('/read/material/' + self.material))['backlinks'], [])
        linked = await self.request('/notes', dict(title='Другая', body='[[Новое название]]'))
        self.assertEqual(linked['links'][0]['title'], 'Новое название')
        await self.request('/notes', dict(id=identity, version=2, delete=True))
        await self.request('/read/note/' + identity, status=404)
        self.assertEqual((await self.request('/read/note/' + linked['id']))['links'], [])

    async def test_ambiguous_titles_unlinked_and_refuse_unknown_pins(self):
        await self.request('/notes', dict(title='Указатели', body='Память'))
        other = await self.request('/notes', dict(title='Тема', body='[[Указатели]]'))
        self.assertEqual(other['links'], [])
        await self.request('/pin', dict(kind='material', id=self.private, pinned=True), 404)
        await self.request('/pin', dict(kind='item', id='a', pinned=True), 422)
        await self.request('/pin', dict(kind='material', id=self.material, pinned=True))
        self.assertTrue((await self.request('/read/material/' + self.material))['pinned'])
        await self.request('/pin', dict(kind='material', id=self.material, pinned=False))
        self.assertFalse((await self.request('/read/material/' + self.material)).get('pinned'))

    async def test_removing_inline_reference_preserves_manual_link_to_same_target(self):
        manual = [dict(kind='material', target_id=self.material)]
        note = await self.request('/notes', dict(title='Тезисы', body='[[Лекция]] и [[Указатели]]', links=manual))
        self.assertEqual([x['kind'] for x in note['links'] if x['from_text']], ['document'])
        updated = await self.request('/notes', dict(id=note['id'], version=note['version'], title=note['title'],
                                                   body='Без ссылок в тексте', links=manual))
        self.assertEqual([x['id'] for x in updated['links']], [self.material])
        self.assertFalse((await self.request('/read/document/' + self.document))['backlinks'])

    async def test_fulltext_pagination_and_scope_changes(self):
        await self.request('/notes', dict(title='Заметка', body='Проверка гипотезы'))
        for term, kind in (('гипотезы', 'note'), ('разыменование', 'material'), ('страницу', 'document'),
                           ('инициализацию', 'item')):
            results = await self.request('?q=' + term)
            self.assertIn(kind, [r['kind'] for r in results['resources']])
        self.assertNotIn('Приватный', repr(await self.request('?q=приватный')))
        first = await self.request('/read/document/' + self.document)
        self.assertEqual(first['next'], 12)
        last = await self.request('/read/document/' + self.document + '?page=18')
        self.assertEqual(last['previous'], 0)
        self.assertIsNone(last['next'])
        self.assertEqual([x['page'] for x in first['passages'] + last['passages']], list(range(1, 21)))
        link = dict(from_kind='document', from_id=self.document, kind='material', target_id=self.material, linked=True)
        await self.request('/link', dict(link, target_id=self.private), 404)
        await self.request('/link', link)
        await self.request('/link', link)
        self.assertEqual(len((await self.request('/read/material/' + self.material))['backlinks']), 1)
        self.assertTrue(self.learning.overview()['links'][0]['readonly'])
        self.database.set_group(OWNER, '263-2')
        self.assertEqual((await self.request('/read/material/' + self.material))['backlinks'], [])
        self.assertNotIn(self.document, repr(await self.request('?q=страницу')))
        await self.request('/read/document/' + self.document, status=404)
        self.database.set_group(OWNER, '262-1')
        self.database.study.file_error(self.document, 'Доступ закрыт')
        await self.request('/read/document/' + self.document, status=404)
        self.assertEqual(self.database.study.search(OWNER, ['страниц'], group='262'), [])
        status = self.database.study.status(OWNER)['documents'][0]
        self.assertEqual((status['indexed'], status['failed'], status['pages']), (0, 1, 0))
        self.database.study.index(self.document, [('name', 1, 'Новая страница')])
        self.assertEqual((await self.request('?q=страница'))['resources'][0]['id'], self.document)

    async def test_exact_search_passage_in_multipage_archive_after_reindex(self):
        pages = [('Первая часть.pdf', n, 'Введение') for n in range(1, 16)]
        pages += [('Вторая часть.pdf', 1, 'Основные определения'), ('Вторая часть.pdf', 1, 'Кватернионы')]
        self.database.study.index(self.document, pages)
        result, = (await self.request('?q=кватернионы'))['resources']
        path = '/read/document/' + self.document + '?page=' + str(result['page']) + '&anchor=' + result['anchor']
        selected = await self.request(path)
        self.assertEqual(selected['offset'], 12)
        self.assertEqual(selected['passages'][selected['match']]['text'], 'Кватернионы')
        self.assertEqual(result['filename'], 'Вторая часть.pdf')
        self.assertNotIn(result['filename'], path)
        self.database.study.index(self.document, list(reversed(pages)))
        moved = await self.request(path)
        self.assertEqual(moved['passages'][moved['match']]['text'], 'Кватернионы')
        self.database.study.index(self.document, pages[:-1])
        await self.request(path, status=409)
        self.database.set_group(OWNER, '263-2')
        await self.request(path, status=404)

    async def test_review_only_finished_attempts_with_real_excerpts(self):
        def write(action, **data):
            return self.learning.change(dict(action=action, **data))
        exam = write('exam', title='C++', course='cpp', deadline='2027-01-21')['id']
        ticket = write('ticket', exam_id=exam, title='Указатели', prompt='Ссылка на страницу', reference='')['id']
        identity = write('start', exam_id=exam, mode='ticket', ticket_id=ticket)['id']
        check = '/review/' + identity + '/' + ticket
        await self.request(check, status=409)
        write('answer', id=identity, ticket_id=ticket, revision=0, answer='Мой ответ')
        write('seal', id=identity)
        write('grade', id=identity, ticket_id=ticket, result='ready')
        review = await self.request(check)
        self.assertEqual(review['answer'], 'Мой ответ')
        self.assertFalse(review['ai_enabled'])
        self.assertIn(self.document, repr(review['excerpts']))
        citation = next(part for part in review['excerpts'] if part['kind'] == 'document')
        opened = await self.request('/read/document/' + self.document + '?page=' + str(citation['page'])
                                    + '&anchor=' + citation['anchor'])
        self.assertEqual(opened['passages'][opened['match']]['text'], citation['text'])
        self.database.study.file_error(self.document, 'Закрыто', revoked=True)
        self.assertNotIn(self.document, repr(await self.request(check)))

    async def timer(self, action, item='a', active=None, expected=200, **extra):
        previous = {k: active[k] for k in ('id', 'version')} if active else {}
        return await self.request('/focus', dict(action=action, item_id=item, **previous, **extra), expected)

    async def test_concurrent_timer_pause_resume_finish_and_estimates(self):
        start = (await self.timer('start'))['active']
        self.assertEqual((await self.timer('start'))['active'], start)
        await self.timer('start', 'b', expected=409)
        await self.timer('start', 'secret', expected=404)
        self.clock += timedelta(minutes=8)
        paused = (await self.timer('pause', active=start))['active']
        self.assertEqual(paused['seconds'], 480)
        self.clock += timedelta(hours=1)
        self.assertEqual((await self.request('/focus'))['active'], paused)
        agenda = await self.client.get('/api/agenda', headers=self.headers)
        self.assertEqual((await agenda.json())['active'], paused)
        await self.timer('finish', active=start, expected=409)
        resumed = (await self.timer('resume', active=paused))['active']
        self.clock += timedelta(minutes=22)
        await self.timer('finish', active=resumed, seconds=99999, expected=422)
        finished = await self.timer('finish', active=resumed)
        self.assertEqual(finished['seconds'], 1800)
        self.assertIsNone(finished['active'])
        await self.timer('finish', active=resumed, expected=409)
        self.assertIsNone((await self.request('/focus?item_id=b'))['estimate'])
        self.database.academic.set_done(OWNER, 'a', True)
        self.assertEqual((await self.request('/focus?item_id=b'))['estimate'], dict(count=1, minutes=30, similar=True))
        next_start = (await self.timer('start', 'b'))['active']
        result = await self.timer('discard', 'b', active=next_start)
        self.assertFalse(result['history'])
        self.assertIsNone(result['active'])

    async def test_revoked_timer_does_not_lock_other_tasks(self):
        self.database.save_assignments('wiki', [Assignment('cpp', 'q', '262', 'Практика', None, 'https://example.test')])
        item = next(x for x in self.database.academic.items(OWNER) if x['source'] == 'wiki')
        await self.timer('start', item['id'])
        self.database.set_group(OWNER, '263')
        self.assertIsNone((await self.request('/focus'))['active'])
        agenda = await self.client.get('/api/agenda', headers=self.headers)
        self.assertIsNone((await agenda.json())['active'])
        self.assertEqual((await self.timer('start'))['active']['item_id'], 'a')
        self.assertNotIn('Практика', repr(await self.request()))

    async def test_planner_receives_completed_work_medians_and_preserves_input(self):
        for item, minutes in (('a', 10), ('a', 15), ('b', 35)):
            active = (await self.timer('start', item))['active']
            self.clock += timedelta(minutes=minutes)
            await self.timer('finish', item, active)
        for identity in ('a', 'b'):
            self.database.academic.set_done(OWNER, identity, True)
        with self.db:
            self.database.academic.apply(OWNER, 'manual', dict(title='Лабораторная 4', subject='C++', duration=55), '')
        response = await self.client.get('/api/schedule', headers=self.headers)
        tasks = {x['id']: x for x in (await response.json())['items']}
        self.assertEqual(tasks['c']['estimate'], dict(count=2, minutes=30, similar=True))
        self.assertEqual(tasks['manual']['duration'], 55)
        self.assertIsNone(tasks['manual']['estimate'])
