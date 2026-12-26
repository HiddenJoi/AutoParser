import asyncio
import importlib.util
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from aiohttp.test_utils import TestClient, TestServer

from autoparser.anki_export import anki_package
from autoparser.config import Sources
from autoparser.learning import COURSES
from autoparser.miniapp import make_miniapp
from autoparser.store import Database
from test_miniapp import ORIGIN, OTHER, OWNER, TOKEN, signed_data


EXPORT = '/api/study-digest/anki'
ALL = {'course': '', 'source': ''}
STACK = 'Стек — структура данных, в которой последним добавленный элемент извлекается первым.'


def example(course='cpp'):
    return dict(title='Тема & <img src=x> [sound:hidden.mp3]', course=course, cards=[
        dict(id=course + '-1', front='Сравните $x<y$ и ' + r'\(a>b\)', back='Ответ\n$$x+\ny$$', page=5),
        dict(id=course + '-2', front='Понятие', back='<script>bad()</script>\x1f[latex]test[/latex]'),
    ])


def unpack(data):
    with ZipFile(io.BytesIO(data)) as archive, closing(sqlite3.connect(':memory:')) as db:
        assert sorted(archive.namelist()) == ['collection.anki2', 'media']
        assert json.loads(archive.read('media')) == {}
        db.deserialize(archive.read('collection.anki2'))
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        decks = json.loads(db.execute('SELECT decks FROM col').fetchone()[0])
        models = db.execute('SELECT models FROM col').fetchone()[0]
        assert len(json.loads(models, object_pairs_hook=list)) == 1
        assert db.execute('SELECT DISTINCT typeof(mid) FROM notes').fetchall() == [('integer',)]
        assert not db.execute('SELECT 1 FROM revlog').fetchall()
        return [(decks[str(did)]['name'], guid, fields.split('\x1f'), queue, interval)
                for did, guid, fields, queue, interval in db.execute(
                    'SELECT c.did,n.guid,n.flds,c.queue,c.ivl FROM cards c JOIN notes n ON c.nid=n.id ORDER BY c.id')]


class PackageTests(unittest.TestCase):
    def test_math_plain_text_and_stable_card_identity(self):
        note = example()
        rows = unpack(anki_package([note, note, example('linear')]))
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row[1] for row in rows}), 4)
        self.assertEqual(rows[:2], unpack(anki_package([note])))
        self.assertEqual(rows[0][2], [r'Сравните \(x&lt;y\) и \(a&gt;b\)', r'Ответ<br>\[x+ y\]',
                                      'Тема &amp; &lt;img src=x&gt; &#91;sound:hidden.mp3] · стр. 5'])
        self.assertEqual(len(rows[1][2]), 3)
        self.assertNotIn('стр.', rows[1][2][2])
        self.assertNotIn('[latex]', rows[1][2][1])
        self.assertNotIn('<script>', rows[1][2][1])

    @unittest.skipUnless(importlib.util.find_spec('anki'), 'Install the optional Anki engine for import tests')
    def test_anki_import_and_reimport_filtered_deck(self):
        from anki.collection import Collection, ImportAnkiPackageOptions, ImportAnkiPackageRequest

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'AutoParser.apkg'
            with closing(Collection(str(Path(tmp) / 'test.anki2'))) as collection:
                for notes, size in [([example()], 2), ([example('linear'), example()], 4), ([example()], 4)]:
                    path.write_bytes(anki_package(notes))
                    request = ImportAnkiPackageRequest(package_path=str(path), options=ImportAnkiPackageOptions())
                    collection.import_anki_package(request)
                    self.assertEqual(collection.card_count(), size)
                    self.assertEqual(collection.note_count(), size)
                cards = [collection.get_card(cid) for cid in collection.find_cards('deck:AutoParser')]
                self.assertEqual(len(cards), 4)
                self.assertEqual({collection.decks.name(card.did) for card in cards},
                                 {'AutoParser::' + COURSES[c] for c in ('cpp', 'linear')})
                self.assertTrue(any('стр. 5' in card.answer() and r'\[x+ y\]' in card.answer() for card in cards))


class ExportRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch('autoparser.semantic.configured', return_value=False))
        self.enterContext(patch('autoparser.study_digest.RESPONSE_SECONDS', 5))
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(OWNER, '262-1')
        self.db.set_group(OTHER, '261')
        self.material = self.db.academic.save_material(OWNER, 'Конспект', 'C++', STACK, 2, None)
        self.foreign = self.db.academic.save_material(OTHER, 'Чужой', 'C++', STACK, 1, None)
        self.document = self.document_for('cpp', 'Лекция', '262')
        self.document_for('linear', 'Семинар', '*')
        self.document_for('linear', 'Соседняя группа', '261')
        app = make_miniapp(self.db, Sources(), TOKEN, OWNER, ORIGIN, OWNER)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.headers = {'Origin': ORIGIN, 'Authorization': 'tma ' + signed_data()}

    def document_for(self, course, title, audience):
        doc = self.db.study.register(0, 'wiki', course, title, 'test-' + title, audiences=audience)
        self.db.study.index(doc, [('test.pdf', 7, STACK)])
        return doc

    async def export(self, **filters):
        response = await self.client.post(EXPORT, json=ALL | filters, headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, 'application/octet-stream')
        self.assertEqual(response.content_disposition.filename, 'AutoParser.apkg')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        return unpack(await response.read())

    async def test_only_visible_sources_all_filters_and_already_reviewed(self):
        payload = await (await self.client.get('/api/study-digest', headers=self.headers)).json()
        note = next(n for n in payload['notes'] if n['source_id'] == self.material)
        grade = dict(id=note['cards'][0]['id'], version=0, rating=4)
        response = await self.client.post('/api/study-digest/review', headers=self.headers, json=grade)
        self.assertEqual(response.status, 200)
        all_rows = await self.export()
        self.assertCountEqual([row[2][2] for row in all_rows],
                              ['Конспект · стр. 2', 'Лекция · стр. 7', 'Семинар · стр. 7'])
        self.assertTrue(all(row[3:] == (0, 0) for row in all_rows))
        cpp = await self.export(course='cpp')
        self.assertEqual(len(cpp), 2)
        material, = await self.export(source='material:' + self.material)
        document, = await self.export(course='cpp', source='document:' + self.document)
        self.assertCountEqual(cpp, [material, document])
        self.assertEqual(material[2][:2], [note['cards'][0]['front'], note['cards'][0]['back']])
        self.assertEqual(self.db.connection.execute('SELECT version FROM learning_reviews').fetchall()[0][0], 1)

    async def test_authorization_and_invalid_or_empty_selections(self):
        other = {'Authorization': 'tma ' + signed_data(OTHER)}
        self.assertEqual((await self.client.post(EXPORT, json=ALL)).status, 401)
        self.assertEqual((await self.client.post(EXPORT, json=ALL, headers=other)).status, 403)
        self.assertEqual((await self.client.get(EXPORT, headers=self.headers)).status, 405)
        for data in [{}, dict(ALL, source=[]), dict(ALL, course=0), dict(ALL, user_id=OTHER),
                     dict(ALL, source='material:' + self.foreign), dict(ALL, course='missing'),
                     dict(course='linear', source='document:' + self.document)]:
            response = await self.client.post(EXPORT, json=data, headers=self.headers)
            self.assertEqual(response.status, 422)
            self.assertEqual(response.content_type, 'application/json')

    async def test_no_partial_exports_or_revocation_during_packaging(self):
        with patch('autoparser.study_digest.Digest.payload', return_value=dict(pending=True, notes=[example()])):
            response = await self.client.post(EXPORT, headers=self.headers, json=ALL)
            self.assertEqual(response.status, 409)
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        def delayed(notes):
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return anki_package(notes)

        with patch('autoparser.flashcards.anki_package', side_effect=delayed):
            task = asyncio.create_task(self.client.post(EXPORT, headers=self.headers, json=ALL))
            try:
                await asyncio.wait_for(started.wait(), 4)
                self.db.study.file_error(self.document, 'Доступ отозван', revoked=True)
            finally:
                release.set()
            response = await task
            self.assertEqual(response.status, 409)
            self.assertEqual(response.content_type, 'application/json')
        self.assertEqual(len(await self.export()), 2)
