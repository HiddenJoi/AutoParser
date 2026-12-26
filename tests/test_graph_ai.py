import asyncio
import importlib.util
import threading
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from autoparser import graph_ai, semantic
from autoparser.graph_ai import Node, Vectors, key_for, snapshot, suggestions
from autoparser.learning import Learning
from autoparser.miniapp import json_object
from autoparser.store import Database


class GraphRoutes(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.database = Database(':memory:')
        self.addCleanup(self.database.close)
        self.database.set_group(1, '262-1')
        self.database.set_group(2, '263-1')
        self.material = self.database.academic.save_material(1, 'Пределы', 'Calculus 1', 'Анализ', 1, None)
        self.private = self.database.academic.save_material(2, 'Чужой', 'Calculus 1', 'Не читать', 1, None)
        self.topic = Learning(self.database, 1).change(
            dict(action='topic', title='Пределы', course='calculus', mastery='new'))['id']
        self.doc = self.add_doc(0, '262', 'Лекция')
        self.other_group = self.add_doc(0, '263', 'Закрытый курс')
        self.other_owner = self.add_doc(2, '*', 'Чужая библиотека')
        app = web.Application()
        graph_ai.add_graph_routes(app, self.database, 1, json_object)
        self.api = TestClient(TestServer(app))
        await self.api.start_server()
        self.addAsyncCleanup(self.api.close)
        installed = patch.object(semantic, 'configured', return_value=True)
        self.config = installed.start()
        self.addCleanup(installed.stop)

    def add_doc(self, owner, group, title):
        identity = self.database.study.register(owner, 'wiki', 'calculus', title, title, audiences=group)
        self.database.study.index(identity, [('lecture.pdf', 2, 'Материал ' + title)])
        return identity

    async def test_unavailable_never_installs_or_sends(self):
        self.config.return_value = False
        with patch.object(semantic, 'install') as install, patch.object(semantic, 'local_encoder') as encoder:
            response = await (await self.api.get('/api/graph-ai')).json()
            self.assertFalse(response['available'])
            self.assertEqual(response['edges'], [])
            self.assertTrue(response['reason'])
            install.assert_not_called()
            encoder.assert_not_called()

    async def test_large_library_includes_old_notes_and_samples_each_document(self):
        self.database.study.index(self.doc, [
            ('a.pdf', i, 'Фрагмент ' + str(i) + ' ' + 'текст ' * 140) for i in range(1, 6)])
        self.database.connection.executemany(
            "INSERT INTO workspace_notes VALUES (1,?,?,'','calculus',0,?,1)",
            ((str(i), 'Заметка ' + str(i), str(i).zfill(5)) for i in range(620)))
        nodes, _, total = snapshot(self.database, 1)
        self.assertEqual(total, 623)
        self.assertEqual(len(nodes), total)
        self.assertEqual({n.id for n in nodes if n.kind == 'note'}, {str(i) for i in range(620)})
        doc, = [n for n in nodes if n.kind == 'document']
        self.assertEqual(doc.id, self.doc)
        for i in (1, 3, 5):
            self.assertIn('Фрагмент ' + str(i), doc.text)
        self.assertNotIn('Фрагмент 2', doc.text)
        self.assertLessEqual(len(doc.text), 640)

    async def test_polling_shares_worker_and_caches_complete_result(self):
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        def delayed(nodes, manual, embed):
            embed.progress = .5
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return [], []

        with patch.object(graph_ai, 'suggestions', side_effect=delayed) as inference:
            with patch.object(graph_ai, 'RESPONSE_SECONDS', .01):
                try:
                    self.assertEqual((await self.api.get('/api/graph-ai')).status, 202)
                    await asyncio.wait_for(started.wait(), 4)
                    progress = await self.api.get('/api/graph-ai')
                    self.assertEqual(progress.status, 202)
                    self.assertEqual(await progress.json(), dict(pending=True, progress=50))
                finally:
                    release.set()
            for _ in range(2):
                result = await self.api.get('/api/graph-ai')
                self.assertEqual(result.status, 200)
                self.assertEqual((await result.json())['indexed'], 3)
            inference.assert_called_once()

    async def test_live_visibility_and_stable_dismissals(self):
        nodes, _, total = snapshot(self.database, 1)
        self.assertEqual({n.id for n in nodes}, {self.topic, self.doc, self.material})
        self.assertEqual(total, 3)
        self.assertIn('Материал Лекция', next(n.body for n in nodes if n.kind == 'document'))
        tag = dict(kind='topic', id=self.topic, tag='пределы', key=key_for('tag', self.topic))
        edge = dict(from_kind='topic', from_id=self.topic, to_kind='material',
                    to_id=self.material, key=key_for('edge', self.topic, self.material), score=.9)
        with patch.object(graph_ai, 'suggestions', return_value=([tag], [edge])):
            self.assertEqual((await (await self.api.get('/api/graph-ai')).json())['tags'], [tag])
            query = '/api/graph-ai?kind=material&id='
            detail = await (await self.api.get(query + self.material)).json()
            self.assertEqual(detail['edges'], [edge])
            self.assertFalse(detail['tags'])
            self.assertEqual((await self.api.get(query + self.private)).status, 404)
            self.assertEqual((await self.api.get('/api/graph-ai?kind=topic')).status, 400)
            for row in (tag, edge, edge):
                result = await self.api.post('/api/graph-ai', json=dict(key=row['key'], reject=True))
                self.assertEqual(result.status, 200)
            result = await (await self.api.get('/api/graph-ai')).json()
            self.assertEqual(result['rejected'], [tag, edge])
            detail = await (await self.api.get(query + self.material)).json()
            self.assertFalse(detail['edges'] or detail['rejected'])
            self.assertFalse(result['tags'] or result['edges'])
            self.assertEqual(0, self.database.connection.execute(
                'SELECT COUNT(*) FROM graph_dismissals WHERE user_id=2').fetchone()[0])
            self.assertEqual((await self.api.post('/api/graph-ai', json=dict(key='1'*32, reject=True))).status, 409)
            self.assertEqual((await self.api.post('/api/graph-ai', json=dict(key='1'*32, reject='yes'))).status, 400)
            await self.api.post('/api/graph-ai', json=dict(key=edge['key'], reject=False))
            self.assertEqual((await (await self.api.get('/api/graph-ai')).json())['edges'], [edge])
            self.database.set_group(1, '263-2')
            after = {n.id for n in snapshot(self.database, 1)[0]}
            self.assertIn(self.other_group, after)
            self.assertNotIn(self.doc, after)
            self.assertNotIn(self.other_owner, after)

    async def test_revoke_while_model_runs(self):
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        def during(*args):
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return [], []

        with patch.object(graph_ai, 'suggestions', side_effect=during):
            task = asyncio.ensure_future(self.api.get('/api/graph-ai'))
            await asyncio.wait_for(started.wait(), 4)
            self.database.study.file_error(self.doc, 'revoked', revoked=True)
            release.set()
            self.assertEqual((await task).status, 409)

    async def test_corrupt_model_keeps_manual_graph(self):
        with patch.object(graph_ai, 'suggestions', side_effect=RuntimeError('sensitive input')):
            response = await (await self.api.get('/api/graph-ai')).json()
            self.assertFalse(response['available'])
            self.assertNotIn('sensitive', response['reason'])
            self.assertEqual(response['total'], 3)


class Tagging(TestCase):
    @skipUnless(semantic.configured() and importlib.util.find_spec('onnxruntime'), 'optional local E5 model')
    def test_custom_topics_match_translated_headings_without_merging_similar_names(self):
        nodes = [
            Node('topic', 'ohm', 'Закон Ома', '', 'other'),
            Node('topic', 'hooke', 'Закон Гука', '', 'other'),
            Node('topic', 'bayes', 'Теорема Байеса', '', 'other'),
            Node('topic', 'triangle', 'Теорема Пифагора', '', 'other'),
            Node('document', 'circuit', 'Ohm’s law',
                 'Electric current, voltage and resistance in electric circuits. I = U/R.', 'other'),
            Node('note', 'geometry', 'Pythagorean theorem',
                 'A right triangle with sides a,b and hypotenuse c satisfies a²+b²=c².', 'other'),
            Node('item', 'misc', 'Lecture 3', 'Homework assignment', 'other'),
            Node('document', 'inference', "Bayes' theorem",
                 'Conditioning on evidence, priors and Bayesian inference.', 'other'),
        ]
        embed = Vectors()
        tags, edges = suggestions(nodes, set(), embed)
        pairs = {'закон ома': ('circuit', 'ohm'), 'теорема пифагора': ('geometry', 'triangle'),
                 'теорема байеса': ('inference', 'bayes')}
        self.assertEqual({(t['id'], t['tag']) for t in tags},
                         {(node_id, tag) for tag, ids in pairs.items() for node_id in ids})
        targets = set(pairs.values())
        self.assertEqual({(e['from_id'], e['to_id']) for e in edges}, targets)
        manual = {frozenset((nodes[0].ref, nodes[4].ref))}
        with patch.object(semantic.local_encoder(), 'encode', side_effect=AssertionError('unexpected inference')):
            tags_again, rest = suggestions(nodes, manual, embed)
            alone, _ = suggestions(nodes[:4], set(), embed)
        # A repeated heading introduces new candidate phrases. Even with one
        # neighbour per node it must not crowd out the matching user topic.
        duplicate = Node('document', 'copy', nodes[4].title, nodes[4].body, 'other')
        with patch.object(graph_ai, 'NEIGHBOURS', 1):
            _, crowded = suggestions([*nodes, duplicate], set(), embed)
        self.assertEqual(tags, tags_again)
        self.assertEqual({(e['from_id'], e['to_id']) for e in rest}, targets - {('circuit', 'ohm')})
        self.assertTrue({('circuit', 'ohm'), ('copy', 'ohm')} <=
                        {(e['from_id'], e['to_id']) for e in crowded})
        self.assertEqual(alone, [])

    def test_strip_noise(self):
        self.assertEqual(graph_ai.words('Домашняя работа № 4'), [])
        self.assertEqual(Node('note', '1', 'Лекция', 'https://private.example/a?p=secret user@example.com', '').text,
                         'Лекция')

    @skipUnless(semantic.configured() and importlib.util.find_spec('onnxruntime'), 'optional local E5 model')
    def test_generic_titles_and_stems_do_not_connect_unrelated_courses(self):
        nodes = [
            Node('item', 'en', 'Тест по лексике', '', 'english'),
            Node('item', 'derivatives', 'Тест по производным', '', 'calculus'),
            Node('material', 'matrices', 'Определители и обратные матрицы', 'Определитель матрицы второго порядка', 'linear'),
            Node('note', 'limits', 'Как доказать предел', 'Определение предела последовательности', 'calculus'),
            Node('note', 'proof', 'Предел последовательности',
                 'Найти номер N. Проверить оценку для всех n больше N.', 'calculus'),
            Node('note', 'stack', 'Очередь на двух стеках',
                 'Проверить пустую очередь. Переложить элементы из одного стека в другой.', 'cpp'),
            Node('item', 'stl', 'Векторы и итераторы', '', 'cpp'),
            Node('item', 'space', 'Векторы и линейные пространства', 'Базис и скалярное произведение', 'linear'),
        ]
        tags, edges = suggestions(nodes, set(), Vectors())
        forbidden = [{'en', 'derivatives'}, {'matrices', 'limits'}, {'stack', 'proof'}, {'stl', 'space'}]
        self.assertFalse(any({edge['from_id'], edge['to_id']} in forbidden for edge in edges))
        self.assertIn('контейнеры STL', {t['tag'] for t in tags if t['id'] == 'stl'})
        self.assertNotIn('векторы', {t['tag'] for t in tags if t['id'] == 'stl'})
        self.assertIn('векторы', {t['tag'] for t in tags if t['id'] == 'space'})

    @skipUnless(semantic.configured() and importlib.util.find_spec('onnxruntime'), 'optional local E5 model')
    def test_real_bilingual_tagging_and_cross_course_edges(self):
        nodes = [
            Node('document', 'ru', 'Дискретная математика. Кратчайшие пути: алгоритм Дейкстры '
                 'для графа с неотрицательными весами рёбер.', '', 'discrete'),
            Node('note', 'en', 'Dijkstra shortest paths and graphs: edge relaxation, priority queue, distance array.',
                 '', 'algorithms'),
            Node('topic', 'matrix', 'Матрицы', '', 'linear'),
            Node('item', 'empty', 'Домашняя работа № 4', '', 'other'),
            Node('material', 'calculus', 'Интегралы по частям', '', 'calculus'),
        ]
        embed = Vectors()
        tags, edges = suggestions(nodes, set(), embed)
        self.assertTrue(all(any(t['tag'] == 'кратчайшие пути' and t['id'] == key for t in tags) for key in ('ru', 'en')))
        self.assertFalse(any(t['id'] == 'empty' for t in tags))
        self.assertTrue(any(t['tag'] == 'матрицы' and t['id'] == 'matrix' for t in tags))
        self.assertEqual([{e['from_id'], e['to_id']} for e in edges], [{'ru', 'en'}])
        with patch.object(semantic.local_encoder(), 'encode', side_effect=AssertionError('unexpected inference')):
            _, suppressed = suggestions(nodes, {frozenset((nodes[0].ref, nodes[1].ref))}, embed)
            self.assertEqual(suppressed, [])
            self.assertEqual(suggestions(list(reversed(nodes)), set(), embed)[1][0]['key'], edges[0]['key'])

    @skipUnless(semantic.configured() and importlib.util.find_spec('onnxruntime'), 'optional local E5 model')
    def test_domain_labels_bridge_languages_across_subjects(self):
        examples = [
            ('Свойства матриц. Ранг и определители', 'How to find a determinant of an inverse matrix?'),
            ('Время работы алгоритма сортировки массива. Быстрая сортировка', 'Sorting algorithms: Quicksort.'),
            ('Введение в машинное обучение', 'Deep learning, neural networks and model training'),
        ]
        nodes = [Node('document', str(i) + language, title, '', language)
                 for i, pair in enumerate(examples) for language, title in zip(('ru', 'en'), pair, strict=True)]
        _, edges = suggestions(nodes, set(), Vectors())
        self.assertEqual({frozenset((e['from_id'], e['to_id'])) for e in edges},
                         {frozenset((str(i) + 'ru', str(i) + 'en')) for i in range(len(examples))})
