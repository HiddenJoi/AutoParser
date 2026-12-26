import asyncio
import importlib.util
import json
import os
import threading
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from autoparser import semantic, study_digest
from autoparser.flashcards import add_flashcard_routes
from autoparser.store import Database
from autoparser.study_digest import Extractor, RULES, Source, add_digest_routes, source_version


DEFINITION = 'Стек — структура данных, в которой последним добавленный элемент извлекается первым.'
EQUATION = r"$$f'(x) = \lim_{h\to 0}\frac{f(x+h)-f(x)}{h}$$"
HAS_NUMPY = importlib.util.find_spec('numpy') is not None
MODEL = 'qwen3:4b-instruct'
FOCUS = '{"focus":[{"fragment":1,"phrase":"Стек"}]}'


def local_ai():
    return SimpleNamespace(local=True, extraction_model=MODEL, generate=AsyncMock(return_value=FOCUS))


def source(text, owner=1, key='paper', page=5, heading='Структуры данных'):
    return Source(owner, 'document', key, heading, 'cpp', (('lecture.pdf', page, text),))


def extract(record, model=False):
    return Extractor(model).digest(record, record.version)


class DigestTextTests(TestCase):
    def test_focus_must_be_one_complete_source_phrase_outside_math(self):
        examples = {1: DEFINITION, 2: 'Оценка имеет вид $O(\\log n)$ для поиска в дереве.'}
        self.assertEqual(study_digest._selection(examples, FOCUS), [[1, 0, 4]])
        for index, phrase in [(1, 'Стековый'), (1, 'Сте'), (1, 'стек'), (1, 'Стек**'), (True, 'Стек'),
                              (1, ['Стек']), (2, 'Стек'), (2, 'log'), (3, 'Стек'), (1, DEFINITION)]:
            with self.subTest(index=index, phrase=phrase):
                raw = json.dumps(dict(focus=[dict(fragment=index, phrase=phrase)]))
                self.assertEqual(study_digest._selection(examples, raw), [])
        for raw in (None, '', '{', '{}', '[]', '{"focus":{}}', FOCUS * 100,
                    '{"focus":[1,2,3]}', '{"focus":[],"extra":"x"}'):
            self.assertEqual(study_digest._selection(examples, raw), [])
        facts = study_digest._candidates(source(DEFINITION))
        for raw in ('bad', '[true]', '[[1,-1,4]]', '[[true,0,4]]', '[[1,0,2]]', '[[1,0,800]]'):
            self.assertEqual(study_digest._restore(facts, raw), {})

    def test_definitions_and_math_are_exact_excerpts_with_pages(self):
        record = Source(1, 'document', 'paper', 'Лекция', 'calculus', (
            ('definitions.pdf', 2, DEFINITION + '\n' + DEFINITION),
            ('formulas.pdf', 17, 'Производная функции определяется формулой:\n' + EQUATION),
        ))
        note, method = extract(record)
        self.assertEqual(method, RULES)
        self.assertEqual(note['page'], 2)
        self.assertEqual(note['course'], 'calculus')
        self.assertIn('## Определения', note['body'])
        self.assertIn('## Формулы', note['body'])
        self.assertIn('definitions.pdf, стр. 2', note['body'])
        self.assertIn('formulas.pdf, стр. 17', note['body'])
        self.assertIn(EQUATION, note['body'])
        self.assertEqual(note['body'].count(DEFINITION), 1)
        self.assertEqual(len(note['cards']), 2)
        first, second = note['cards']
        self.assertIn('Стек', first['front'])
        self.assertEqual(first['back'], DEFINITION.partition(' — ')[2])
        self.assertEqual(first['page'], 2)
        self.assertEqual(second['back'], EQUATION)
        self.assertNotIn(EQUATION, second['front'])
        self.assertIn('[…]', second['front'])
        self.assertEqual(second['page'], 17)

    def test_math_delimiters_and_cloze_preserve_source(self):
        for tex in (r'$\pi r^2$', r'\(a^2+b^2=c^2\)', '\\[\nx^2+y^2=1\n\\]', EQUATION):
            with self.subTest(tex=tex):
                note, _ = extract(source('Искомая формула имеет вид ' + tex + '.'))
                self.assertEqual(note['cards'][0]['back'], tex)
                self.assertIn(tex, note['body'])
        equation = r'$$\sum_{n=1}^{\infty}\frac{1}{n^2} = \frac{\pi^2}{6}$$'
        note, _ = extract(source(equation))
        self.assertEqual(note['cards'][0]['back'], equation)
        self.assertIn(r'\sum_{n=1}', note['cards'][0]['front'])
        self.assertNotIn(r'\pi^2', note['cards'][0]['front'])
        note, _ = extract(source('Стек работает по принципу LIFO.'))
        self.assertEqual(note['cards'][0]['back'], 'LIFO')
        self.assertEqual(note['cards'][0]['front'], 'Стек работает по принципу […].')

    def test_wrapped_pdf_definitions_and_math_cross_storage_rows(self):
        record = Source(1, 'document', 'paper', 'Лекция', 'cpp', (
            ('lecture.pdf', 5, '**Стек** — структура дан-\nных, в которой последним добавленный'),
            ('lecture.pdf', 5, 'элемент извлекается первым.\nСумма членов ряда:\n$$S = \\sum_{i=1}'),
            ('lecture.pdf', 5, '^n a_i$$'),
        ))
        note, _ = extract(record)
        self.assertIn(DEFINITION, note['body'])
        self.assertTrue(any(card['back'] == '$$S = \\sum_{i=1}\n^n a_i$$' for card in note['cards']))
        self.assertEqual({card['page'] for card in note['cards']}, {5})

    def test_encoder_shortlist_considers_late_pages_of_large_documents(self):
        pages = tuple(('lecture.pdf', page, f'Понятие {page} — определение из раздела с номером {page}.')
                      for page in range(1, 601))
        record = Source(1, 'document', 'paper', 'Лекция', 'cpp', pages)
        candidates = study_digest._candidates(record)
        self.assertLessEqual(len(candidates), study_digest.CANDIDATES)
        self.assertIn(600, {fact.page for fact in candidates})

    def test_noise_and_broken_formulas_do_not_produce_spurious_answers(self):
        noise = [
            'Глава 4', 'Лекция 03\n42 13 58 22', 'x z a b d\n0000000',
            'Текст надписи для перехода по ссылке https://example.invalid/x',
            'Площадь круга определяется формулой $\\pi r^2',
            'Как будет работать стек в этом случае?', 'password=1234567',
        ]
        for text in noise:
            with self.subTest(text=text):
                self.assertIsNone(extract(source(text))[0])
        note, _ = extract(source('\n'.join(noise) + '\n' + DEFINITION))
        self.assertEqual(len(note['cards']), 1)
        self.assertNotIn('example.invalid', note['body'])
        self.assertNotIn('1234567', note['body'])

    def test_stable_note_and_content_addressed_card_ids(self):
        base, _ = extract(source(DEFINITION))
        self.assertEqual(base, extract(source(DEFINITION))[0])
        self.assertRegex(base['id'], '^[a-f0-9]{64}$')
        self.assertRegex(base['cards'][0]['id'], '^[a-f0-9]{64}$')
        for other in (source(DEFINITION, owner=2), source(DEFINITION, key='other'),
                      Source(1, 'material', 'paper', 'Лекция', 'cpp', (('', 5, DEFINITION),))):
            note, _ = extract(other)
            self.assertNotEqual(base['id'], note['id'])
            self.assertNotEqual(base['cards'][0]['id'], note['cards'][0]['id'])
        moved, _ = extract(source(DEFINITION, page=8))
        self.assertEqual(base['id'], moved['id'])
        self.assertEqual(base['cards'][0]['id'], moved['cards'][0]['id'])
        self.assertNotEqual(base['source_version'], moved['source_version'])
        changed, _ = extract(source('Стек — структура данных с доступом только к вершине.'))
        self.assertEqual(base['id'], changed['id'])
        self.assertNotEqual(base['cards'][0]['id'], changed['cards'][0]['id'])

    @skipUnless(HAS_NUMPY, 'Optional neural dependencies')
    def test_semantics_affect_which_facts_are_selected(self):
        class Encoder:
            def encode(self, texts, *, query=False):
                if query:
                    return [[1., 0.]]
                return [[1., 0.] if text == DEFINITION else [0., 1.] for text in texts]

        text = '\n'.join([
            'Граф — множество вершин с набором соединяющих их рёбер.',
            'Матрица — таблица чисел, записанных по строкам и столбцам.',
            'Вектор — элемент заданного линейного пространства.',
            'Массив — структура фиксированного размера с доступом по индексу.',
            DEFINITION,
        ])
        record = source(text, heading='Конспект')
        baseline, _ = extract(record)
        self.assertNotIn(DEFINITION, baseline['body'])
        with patch.object(semantic, 'local_encoder', return_value=Encoder()):
            selected, method = extract(record, model=True)
        self.assertEqual(method, semantic.MODEL)
        self.assertEqual(len(selected['cards']), 4)
        self.assertIn(DEFINITION, selected['body'])
        self.assertIn('Стек', selected['cards'][0]['front'])

    @skipUnless(semantic.configured() and HAS_NUMPY and importlib.util.find_spec('onnxruntime')
                and importlib.util.find_spec('tokenizers'), 'Optional local E5 model')
    def test_real_model_selects_bilingual_material_locally(self):
        record = source('\n'.join([
            'Предел функции — число, к которому стремятся значения функции.',
            'Множество — совокупность объектов, называемых элементами.',
            'Матрица — прямоугольная таблица чисел, упорядоченных по строкам.',
            'Комбинаторика — раздел математики о подсчёте конфигураций.',
            DEFINITION,
        ]), heading='Stack data structure, last in first out')
        with patch.object(semantic, 'install') as install:
            note, method = extract(record, model=True)
            install.assert_not_called()
        self.assertEqual(method, semantic.MODEL)
        self.assertIn(DEFINITION, note['body'])
        self.assertEqual(len(note['cards']), 4)


class DigestRouteTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.database = Database(':memory:')
        self.addCleanup(self.database.close)
        self.database.set_group(1, '262-1')
        self.database.set_group(2, '263-2')
        configured = patch.object(semantic, 'configured', return_value=False)
        self.configured = configured.start()
        self.addCleanup(configured.stop)

    def material(self, owner=1, title='Конспект', text=DEFINITION, page=9):
        return self.database.academic.save_material(owner, title, 'cpp', text, page, None)

    def document(self, owner=0, title='Лекция', audience='*', page=3, indexed=True):
        key = self.database.study.register(owner, 'wiki', 'cpp', title, 'test-' + title, audiences=audience)
        if indexed:
            self.database.study.index(key, [('lecture.pdf', page, DEFINITION)])
        return key

    async def api(self, owner=1, decorate=None):
        app = web.Application()
        add_digest_routes(app, self.database, owner, None, decorate)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def request(self, client):
        response = await client.get('/api/study-digest?user_id=2')
        self.assertIn(response.status, (200, 202))
        payload = await response.json()
        self.assertEqual(payload['pending'], response.status == 202)
        self.assertIn(payload['progress'], range(101))
        return payload

    async def completed(self, client):
        async with asyncio.timeout(30):
            while (reply := await self.request(client))['pending']:
                await asyncio.sleep(.005)
        self.assertEqual(reply['progress'], 100)
        return reply

    async def test_access_scope_and_live_revocation(self):
        own = self.material()
        foreign_material = self.material(owner=2, title='Чужой материал')
        public = self.document(title='Общая')
        group = self.document(title='Группа 262', audience='262,264')
        other_group = self.document(title='Группа 263', audience='263')
        personal = self.document(owner=1, title='Свой документ')
        foreign = self.document(owner=2, title='Чужой документ')
        self.document(title='Ожидает загрузки', indexed=False)
        broken = self.document(title='Ошибка источника')
        self.database.study.file_error(broken, 'Доступ потерян')
        with self.database.connection as db:
            db.execute("INSERT INTO workspace_notes VALUES(1,'id','Личное','Чужая задача','cpp',0,'',1)")
            self.database.academic.apply(1, 'card', dict(subject='cpp', title='Практикум'), '')
        client = await self.api()
        with patch.object(semantic, 'install') as install, patch.object(semantic, 'local_encoder') as encoder:
            payload = await self.completed(client)
            encoder.assert_not_called()
            install.assert_not_called()
        self.assertEqual(payload['model'], RULES)
        self.assertEqual({n['source_id'] for n in payload['notes']}, {own, public, group, personal})
        self.assertEqual(len({n['cards'][0]['id'] for n in payload['notes']}), 4)
        for note in payload['notes']:
            self.assertEqual(note['source_version'], source_version(
                self.database, 1, note['source_kind'], note['source_id']))
        self.assertIsNone(source_version(self.database, 1, 'document', foreign))
        self.assertIsNone(source_version(self.database, 1, 'material', foreign_material))
        self.assertIsNone(source_version(self.database, 1, 'document', other_group))
        self.assertIsNone(source_version(self.database, 1, 'item', 'card'))
        self.database.set_group(1, '263-2')
        self.database.study.file_error(public, 'Доступ отозван', revoked=True)
        result = await self.completed(client)
        self.assertEqual({n['source_id'] for n in result['notes']}, {own, personal, other_group})
        self.assertIsNone(source_version(self.database, 1, 'document', group))
        self.assertIsNone(source_version(self.database, 1, 'document', public))
        other = await self.completed(await self.api(owner=2))
        self.assertEqual({n['source_id'] for n in other['notes']}, {foreign_material, foreign, other_group})
        self.assertEqual((await client.post('/api/study-digest')).status, 405)

    async def test_cache_decoration_and_same_second_reindex(self):
        event_thread = threading.get_ident()
        callbacks = []

        def decorate(payload):
            callbacks.append(threading.get_ident())
            for note in payload['notes']:
                card = note['cards'][0]
                card['visits'] = card.get('visits', 0) + 1
            return dict(payload, decorated=True)

        client = await self.api(decorate=decorate)
        with patch('autoparser.study_data.stamp', return_value='2027-01-19T13:00:00+00:00'):
            key = self.document()
            first = await self.completed(client)
            note = first['notes'][0]
            self.assertTrue(first['decorated'])
            self.assertEqual(note['cards'][0]['visits'], 1)
            with patch.object(study_digest, '_candidates', side_effect=AssertionError('Cache miss')):
                self.assertEqual(first, await self.completed(client))
                self.database.set_group(2, '264-1')
                self.assertEqual(first, await self.completed(client))
            self.database.study.index(key, [('lecture.pdf', 3, 'Стек — структура с быстрым доступом к вершине.')])
            self.assertNotEqual(note['source_version'], source_version(self.database, 1, 'document', key))
            updated = (await self.completed(client))['notes'][0]
            self.assertEqual(note['id'], updated['id'])
            self.assertNotEqual(note['cards'][0]['id'], updated['cards'][0]['id'])
            self.assertNotEqual(note['source_version'], updated['source_version'])
            self.assertNotIn(DEFINITION, updated['body'])
        self.assertEqual(set(callbacks), {event_thread})

    async def test_unavailable_or_broken_model_uses_local_rules(self):
        self.configured.return_value = True
        key = self.material()
        for result in (None, RuntimeError('private text')):
            with patch.object(semantic, 'local_encoder', side_effect=result if result else None, return_value=None):
                payload = await self.completed(await self.api())
                self.assertEqual(payload['model'], RULES)
                self.assertEqual(payload['notes'][0]['source_id'], key)
                self.assertNotIn('private text', repr(payload))

    async def test_slow_build_is_shared_and_never_republishes_revoked_sources(self):
        own = self.material()
        doc = self.document(audience='262')
        gate = threading.Event()
        started = asyncio.Event()
        event_loop = asyncio.get_running_loop()
        calls, progress = [], []
        original = Extractor.digest

        def delayed(extractor, source, version):
            calls.append(source.id)
            if source.id == doc:
                event_loop.call_soon_threadsafe(started.set)
                gate.wait(5)
            return original(extractor, source, version)

        def decorate(payload):
            progress.append(payload['progress'])
            return payload

        client = await self.api(decorate=decorate)
        with patch.object(Extractor, 'digest', delayed):
            try:
                first = await self.request(client)
                self.assertTrue(first['pending'])
                await asyncio.wait_for(started.wait(), 3)
                interim = await asyncio.gather(self.request(client), self.request(client))
                for payload in interim:
                    self.assertTrue(payload['pending'])
                    self.assertEqual(payload['progress'], 50)
                    self.assertEqual([n['source_id'] for n in payload['notes']], [own])
                self.database.set_group(1, '263-2')
                with self.database.connection as db:
                    db.execute('DELETE FROM academic_materials WHERE user_id=1 AND id=?', (own,))
                revoked = await self.request(client)
                self.assertEqual(revoked['notes'], [])
            finally:
                gate.set()
            result = await self.completed(client)
        self.assertEqual(result['notes'], [])
        self.assertEqual(calls, [own, doc])
        self.assertIn(50, progress)
        self.assertEqual(progress[-1], 100)

    async def test_many_sources_are_all_included_with_bounded_summaries(self):
        rows = [self.material(title=f'Занятие {i}') for i in range(655)]
        client = await self.api()
        reply = await self.completed(client)
        self.assertEqual({n['source_id'] for n in reply['notes']}, set(rows))
        self.assertTrue(all(0 < len(n['cards']) <= 4 for n in reply['notes']))
        self.assertEqual(len({n['id'] for n in reply['notes']}), len(rows))
        self.assertEqual(len({n['cards'][0]['id'] for n in reply['notes']}), len(rows))

    async def test_concurrent_failed_polls_can_retry_without_exposing_source_text(self):
        self.material()
        digest = study_digest.Digest(self.database, 1)
        self.addAsyncCleanup(digest.close, None)
        with patch.object(Extractor, 'batch', side_effect=ValueError('private text')), \
                patch.object(study_digest, 'RESPONSE_SECONDS', 5):
            errors = await asyncio.gather(digest.payload(), digest.payload(), return_exceptions=True)
            for error in errors:
                self.assertIsInstance(error, web.HTTPServiceUnavailable)
                self.assertNotIn('private text', str(error))
        with patch.object(study_digest, 'RESPONSE_SECONDS', 5):
            result = await digest.payload()
        self.assertFalse(result['pending'])
        self.assertEqual(len(result['notes']), 1)

    def digest(self, ai, owner=1):
        digest = study_digest.Digest(self.database, owner, ai)
        self.addAsyncCleanup(digest.close, None)
        return digest

    async def test_background_http_is_ready_before_model_and_preserves_review(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def generate(system, prompt, **options):
            started.set()
            await release.wait()
            return FOCUS

        self.material()
        ai = local_ai()
        ai.generate.side_effect = generate
        app = web.Application()
        add_flashcard_routes(app, self.database, 1, lambda request: request.json(), ai=ai)
        client = TestClient(TestServer(app))
        self.addAsyncCleanup(client.close)
        with patch.dict(os.environ, STUDENT_AI_BACKGROUND='1'), patch.object(study_digest, 'BACKGROUND_DELAY', 0):
            await client.start_server()
            await asyncio.wait_for(started.wait(), 4)
            try:
                first = await asyncio.wait_for(self.completed(client), 4)
                self.assertEqual(first['model'], RULES)
                old, = first['notes'][0]['cards']
                grade = await client.post('/api/study-digest/review', json=dict(id=old['id'], rating=3, version=0))
                self.assertEqual(grade.status, 200)
                due = (await grade.json())['due']
            finally:
                release.set()
            async with asyncio.timeout(4):
                while not self.database.connection.execute('SELECT 1 FROM learning_digest_cache').fetchone():
                    await asyncio.sleep(.005)
            latest = await self.completed(client)
        self.assertIn(MODEL, latest['model'])
        note, = latest['notes']
        self.assertIn('## Ключевые тезисы', note['body'])
        self.assertIn('**Стек**', note['body'])
        self.assertIn('стр. 9', note['body'])
        kept, new = note['cards']
        self.assertEqual((kept['id'], kept['version'], kept['due']), (old['id'], 1, due))
        self.assertEqual((new['page'], new['back']), (9, 'Стек'))
        self.assertEqual(new['front'].replace('[…]', new['back']), DEFINITION)
        self.assertEqual(new['version'], 0)
        self.assertEqual((await client.post('/api/study-digest/review',
                                            json=dict(id=new['id'], rating=4, version=0))).status, 200)
        ai.generate.assert_awaited_once()
        self.assertTrue(ai.generate.call_args.kwargs['background'])
        self.assertEqual(ai.generate.call_args.kwargs['schema'], study_digest.FOCUS_SCHEMA)

    async def test_background_offsets_survive_restart_and_invalidate_on_same_second_replacement(self):
        ai = local_ai()
        digest = self.digest(ai)
        with patch('autoparser.study_data.stamp', return_value='2027-01-19T13:00:00+00:00'), \
                patch.object(study_digest, 'RESPONSE_SECONDS', 5):
            key = self.document()
            await digest.background.step()
            cached = digest.background.selections()['document', key]
            self.assertEqual(json.loads(cached[1]), [[1, 0, 4]])
            restarted = self.digest(ai)
            await restarted.background.step()
            ai.generate.assert_awaited_once()
            first = (await restarted.payload())['notes'][0]
            self.assertEqual(first['model'], MODEL)
            self.assertEqual(first['cards'][-1]['page'], 3)
            self.database.study.index(key, [('lecture.pdf', 3, DEFINITION.replace('Стек', 'Куча'))])
            changed = (await restarted.payload())['notes'][0]
            self.assertNotEqual(first['source_version'], changed['source_version'])
            self.assertNotIn('Стек', repr(changed))
            self.assertNotIn('model', changed)
            self.database.study.reconcile(0, 'wiki', 'cpp', [])
            self.assertEqual(restarted.background.selections(), {})

    async def test_background_scope_is_private_and_revocation_during_generation_discards_output(self):
        ai = local_ai()
        self.material(owner=2, text=DEFINITION.replace('Стек', 'Чужой текст'))
        key = self.document(audience='262')
        self.document(title='Другая группа', audience='264')
        my, other = self.digest(ai), self.digest(ai, owner=2)
        await my.background.step()
        original = my.background.selections()
        self.assertEqual(set(original), {('document', key)})
        self.assertEqual(other.background.selections(), {})
        self.assertNotIn('Чужой текст', ai.generate.call_args.args[1])
        self.assertIn(DEFINITION, ai.generate.call_args.args[1])
        self.assertFalse(my.background.pending)

        async def revoke(*args, **kwargs):
            self.database.set_group(1, '263-1')
            return FOCUS

        ai.generate.side_effect = revoke
        self.database.study.index(key, [('lecture.pdf', 3, DEFINITION + ' Стек поддерживает быстрые вставки.')])
        retry = self.digest(ai)
        await retry.background.step()
        self.assertEqual(ai.generate.await_count, 2)
        self.assertIsNone(source_version(self.database, 1, 'document', key))
        self.assertEqual((await retry.payload())['notes'], [])
        self.assertEqual(retry.background.selections(), original)

    async def test_background_skips_noise_limits_backlog_and_prioritizes_new_imports(self):
        ai = local_ai()
        worker = self.digest(ai).background
        for i in range(60):
            self.material(title='Источник ' + str(i))
        worker.scan()
        self.assertEqual(len(worker.pending), study_digest.BACKGROUND_LIMIT)
        await worker.step()
        await worker.step()
        ai.generate.assert_awaited_once()
        short = self.material(title='Шум', text='Страница 7')
        await worker.step()
        self.assertEqual(worker.selections()['material', short][1], '[]')
        ai.generate.assert_awaited_once()
        while worker.pending:
            await worker.step()
        self.assertEqual(len(worker.selections()), study_digest.BACKGROUND_LIMIT + 1)
        self.database.set_group(2, '261-1')
        worker.scan()
        self.assertEqual(worker.pending, [])
        with self.database.connection as db:
            db.execute('DELETE FROM academic_materials WHERE user_id=1')
        self.assertEqual(worker.selections(), {})

    async def test_disabled_or_nonlocal_model_is_never_called(self):
        self.material()
        ai = local_ai()
        with patch.dict(os.environ, STUDENT_AI_BACKGROUND='0'):
            digest = self.digest(ai)
            await digest.start(None)
            self.assertIsNone(digest.worker)
        ai.local = False
        remote = self.digest(ai)
        await remote.start(None)
        self.assertIsNone(remote.background)
        self.assertIsNone(remote.worker)
        ai.generate.assert_not_awaited()

    async def test_cancel_pending_generation_does_not_save_or_delay_shutdown(self):
        self.material()
        ai = local_ai()
        started = asyncio.Event()

        async def wait(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        ai.generate.side_effect = wait
        digest = self.digest(ai)
        with patch.dict(os.environ, STUDENT_AI_BACKGROUND='1'), patch.object(study_digest, 'BACKGROUND_DELAY', 0):
            await digest.start(None)
            await asyncio.wait_for(started.wait(), 4)
            await asyncio.wait_for(digest.close(None), 2)
        self.assertTrue(digest.worker.cancelled())
        self.assertEqual(digest.background.selections(), {})

    async def test_busy_runtime_retries_once_and_does_not_log_private_data(self):
        self.material()
        ai = local_ai()
        failed = asyncio.Event()

        async def busy(*args, **kwargs):
            if ai.generate.await_count == 2:
                failed.set()
            raise RuntimeError('private excerpt')

        ai.generate.side_effect = busy
        digest = self.digest(ai)
        with patch.dict(os.environ, STUDENT_AI_BACKGROUND='1'), patch.object(study_digest, 'BACKGROUND_DELAY', 0), \
                patch.object(study_digest, 'BACKGROUND_INTERVAL', .01), self.assertLogs(study_digest.LOG) as logs:
            await digest.start(None)
            await asyncio.wait_for(failed.wait(), 4)
            self.assertEqual(digest.background.pending, [])
            self.assertEqual(digest.background.retries, {})
            self.assertEqual(digest.background.selections(), {})
            await digest.close(None)
        self.assertNotIn('private excerpt', str(logs.output))
        self.assertEqual(ai.generate.await_count, 2)

    async def test_malformed_selection_is_not_published_or_replayed_on_every_poll(self):
        self.material()
        ai = local_ai()
        ai.generate.return_value = '{"focus":[{"fragment":1,"phrase":"Выдуманный ответ"}]}'
        digest = self.digest(ai)
        await digest.background.step()
        with patch.object(study_digest, 'RESPONSE_SECONDS', 5):
            for _ in range(2):
                result = await digest.payload()
                self.assertEqual(result['model'], RULES)
                self.assertNotIn('Выдуманный ответ', str(result))
                self.assertEqual(len(result['notes'][0]['cards']), 1)
        restarted = self.digest(ai)
        await restarted.background.step()
        ai.generate.assert_awaited_once()
        ai.extraction_model = 'changed-local-model'
        updated = self.digest(ai)
        self.assertEqual(updated.background.selections(), {})
        ai.generate.return_value = FOCUS
        await updated.background.step()
        self.assertEqual(ai.generate.await_count, 2)
        with patch.object(study_digest, 'RESPONSE_SECONDS', 5):
            self.assertIn('changed-local-model', (await updated.payload())['model'])
