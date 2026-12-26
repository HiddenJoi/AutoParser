import io
import json
import unittest
import zipfile
from hashlib import sha256
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import Sources
from autoparser.documents import MAX_BYTES, SCAN_PREFIX, extract_document, readable
from autoparser.file_sources import download_target, fetch_file, index_link
from autoparser.hse_api import make_study_api
from autoparser.model import SourceError
from autoparser.store import Database
from autoparser.study_data import SMART

UID = 715
TOKEN = 'local-synthetic-key-' * 3
AUTH = {'Authorization': 'Bearer ' + TOKEN}
SHARE = 'https://www.dropbox.com/scl/fi/abc/notes.txt?rlkey=example&dl=0'


def archive(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as bundle:
        for name, value in files.items():
            bundle.writestr(name, value)
    return buffer.getvalue()


class FileSourceTests(unittest.IsolatedAsyncioTestCase):
    def test_scanned_material_matches_only_the_reviewed_pdf_digest_and_page_count(self):
        from pypdf import PdfWriter
        out = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=150)
        writer.write(out)
        data = out.getvalue()
        topic = 'Координаты вектора'
        with patch('autoparser.documents.page_topics', return_value={sha256(data).hexdigest(): [topic]}):
            self.assertEqual(extract_document(data, 'notes.pdf'), [('notes.pdf', 1, SCAN_PREFIX + topic)])
            with self.assertRaisesRegex(SourceError, 'текстового слоя'):
                extract_document(data + b'\n', 'notes.pdf')
        with patch('autoparser.documents.page_topics', return_value={sha256(data).hexdigest(): [topic, topic]}):
            with self.assertRaisesRegex(SourceError, 'текстового слоя'):
                extract_document(data, 'notes.pdf')

    def test_transient_update_error_disables_search_until_a_successful_refresh(self):
        db = Database(':memory:')
        self.addCleanup(db.close)
        key = db.study.register(UID, 'user', 'cpp', 'Lecture', SHARE)
        db.study.index(key, [('a.txt', 1, 'Old keyword')])
        db.study.file_error(key, 'Network unavailable')
        self.assertFalse(db.study.search(UID, ['keyword']))
        self.assertFalse(db.study.search(UID, (), identities=[key], page=1))
        self.assertEqual(db.study.status(UID)['documents'],
                         [dict(origin='user', total=1, indexed=0, failed=1, pages=0)])
        db.study.index(key, [('a.txt', 1, 'New keyword')])
        self.assertEqual(db.study.search(UID, ['keyword'])[0]['text'], 'New keyword')

    def test_normalize_share_links(self):
        for share in (SHARE, SHARE.replace('/fi/', '/fo/'), 'https://dropbox.com/sh/box/x?raw=1&dl=0&rlkey=example'):
            provider, target = download_target(share)
            self.assertEqual(provider, 'dropbox')
            self.assertEqual(parse_qs(urlsplit(target).query), dict(dl=['1'], rlkey=['example']))
        self.assertIn('drive.usercontent.google.com/download?id=myid123', download_target(
            'https://drive.google.com/file/d/myid123/view?usp=sharing')[1])
        self.assertTrue(download_target('https://docs.google.com/document/d/abcdefg/edit')[1].endswith('export?format=pdf'))
        self.assertIn('format=xlsx', download_target('https://docs.google.com/spreadsheets/d/abcdefg/edit')[1])
        for bad in (None, '', 'file:///path.txt', 'http://www.dropbox.com/s/key/a',
                    'https://@www.dropbox.com/s/key/a', 'https://www.dropbox.com:8080/s/x/y',
                    'https://www.dropbox.com.invalid/s/x/y', 'https://localhost/file.pdf',
                    'https://www.dropbox.com/login', 'https://www.hse.ru/secret.php'):
            with self.assertRaises(SourceError):
                download_target(bad)

    async def test_redirect_must_stay_on_file_provider(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(302, headers={'location': 'https://unrelated.invalid/file.pdf'})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            with self.assertRaisesRegex(SourceError, 'адрес'):
                await fetch_file(client, SHARE)
        self.assertEqual(len(calls), 1)
        self.assertNotIn('Authorization', calls[0].headers)

    async def test_yandex_download_and_size_check(self):
        def handler(request):
            if request.url.host == 'cloud-api.yandex.net':
                return httpx.Response(200, json={'href': 'https://downloader.disk.yandex.ru/download/code'})
            if request.url.host == 'downloader.disk.yandex.ru':
                return httpx.Response(200, content=b'notes', headers={'content-disposition': 'attachment; filename=notes.txt'})
            return httpx.Response(200, content=b'', headers={'content-length': str(MAX_BYTES + 1)})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            self.assertEqual(await fetch_file(client, 'https://disk.yandex.ru/d/myid123'), (b'notes', 'notes.txt'))
            with self.assertRaisesRegex(SourceError, '16'):
                await fetch_file(client, SHARE)

    def test_archive_members_and_office(self):
        docx = archive({'[Content_Types].xml': '', 'word/document.xml': '<body><p><t>Hello word</t></p></body>'})
        xlsx = archive({'[Content_Types].xml': '', 'xl/sharedStrings.xml': '<s><si>Text</si></s>',
                        'xl/worksheets/sheet1.xml': '<s><row><c t="s"><v>0</v></c><c><v>4</v></c></row></s>'})
        pptx = archive({'[Content_Types].xml': '', 'ppt/slides/slide2.xml': '<slide><p>Second slide</p></slide>'})
        notebook = json.dumps({'cells': [{'cell_type': 'code', 'source': ['print(2)'], 'outputs': ['secret output']}]})
        folder = archive({'folder/a.txt': 'Привет из папки', '../escape.md': 'unsafe', 'run.exe': 'unsafe',
                          'm.docx': docx, 's.xlsx': xlsx, 'p.pptx': pptx, 'lab.ipynb': notebook})
        self.assertEqual(extract_document(folder, 'shared.zip'), [
            ('folder/a.txt', 1, 'Привет из папки'), ('m.docx', 1, 'Hello word'), ('s.xlsx', 1, 'Text | 4'),
            ('p.pptx', 2, 'Second slide'), ('lab.ipynb', 1, 'print(2)')])
        self.assertEqual(extract_document(b'Notes\x04 demo', 'x.txt')[0][2], 'Notes demo')
        self.assertFalse(readable('a ^]b zz н б ' * 60))
        self.assertTrue(readable('What is a function?'))

    def test_unknown_binary_html_and_corrupt_archives(self):
        for name, raw in (('fake.txt', b'<!DOCTYPE html><body>login'), ('x.pdf', b'error'), ('x.txt', b'\0'),
                          ('bad.zip', b'PK\x03\x04'), ('empty.txt', b''), ('x.txt', b'a' * (MAX_BYTES + 1))):
            with self.assertRaises(SourceError):
                extract_document(raw, name)

    async def test_revocation_removes_index_and_embeddings(self):
        db = Database(':memory:')
        self.addCleanup(db.close)
        lib = db.study
        key = lib.register(UID, 'user', 'cpp', 'Test', SHARE)
        lib.index(key, [('notes.txt', 1, 'One unique passage')])
        with db.connection:
            db.connection.execute('INSERT INTO study_vector VALUES (?,?,?,?)', (key, 1, 'test', b'v'))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(403))) as client:
            self.assertFalse(await index_link(lib, lib.document(UID, key), client))
        self.assertFalse(lib.search(UID, ['unique']))
        self.assertEqual(db.connection.execute('SELECT COUNT(*) FROM study_vector').fetchone()[0], 0)


class StudyAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(UID, '262-1')
        self.library = self.db.study
        self.client = TestClient(TestServer(make_study_api(self.db, Sources(), UID, TOKEN)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        model = patch('autoparser.semantic.configured', return_value=False)
        model.start()
        self.addCleanup(model.stop)

    async def test_separate_bearer_and_no_private_fields(self):
        with self.assertRaises(SourceError):
            make_study_api(self.db, Sources(), UID, 'password')
        for headers in ({}, {'Authorization': 'tma ' + TOKEN}, AUTH | {'Origin': 'https://evil.invalid'}):
            res = await self.client.get('/api/hse/status', headers=headers)
            self.assertEqual(res.status, 401)
            self.assertEqual(res.headers['Cache-Control'], 'no-store')
        self.assertEqual((await self.client.get('/api/hse/events', headers=AUTH)).status, 503)
        self.library.save_lms(UID, 'private-identity', {'courses': [{'id': 42, 'title': 'Demo',
                               'activities': [{'title': 'Secret for list'}]}], 'events': []})
        res = await self.client.get('/api/hse/courses', headers=AUTH)
        self.assertEqual(res.status, 200)
        data = await res.json()
        self.assertNotIn('private-identity', str(data))
        self.assertNotIn('Secret for list', str(data))
        self.assertEqual(data['courses'][0]['activity_count'], 1)
        detail = await self.client.get('/api/hse/courses/42', headers=AUTH)
        self.assertIn('Secret for list', await detail.text())
        self.db.study.fail(SMART, 'No data', UID)
        events = await self.client.get('/api/hse/events', headers=AUTH)
        self.assertTrue((await events.json())['stale'])
        self.assertEqual((await self.client.get('/api/hse/courses/41', headers=AUTH)).status, 404)
        self.assertEqual((await self.client.get('/api/hse/timetable?group=262-3', headers=AUTH)).status, 422)

    async def upload(self, text):
        res = await self.client.post('/api/hse/upload?filename=lecture.txt&course=cpp',
                                     headers=AUTH, data=text.encode())
        self.assertEqual(res.status, 200, await res.text())
        return (await res.json())['id']

    async def test_archive_chooses_member_first_and_uses_same_member_on_followup(self):
        key = self.library.register(UID, 'user', 'cpp', 'Разборы.zip', '')
        self.library.index(key, [('folder/One.pdf', 2, 'Secret text of the other PDF'),
                                 ('folder/Two.pdf', 1, 'Selected first page contents'),
                                 ('folder/Two.pdf', 2, 'Selected second page contents')])
        endpoint = '/api/hse/documents/' + key
        files = await (await self.client.get(endpoint + '/files', headers=AUTH)).json()
        self.assertEqual(files['files'], [dict(filename='folder/One.pdf', pages=1),
                                          dict(filename='folder/Two.pdf', pages=2)])

        async def ask(q, token=None):
            body = {'question': q, 'document_id': key, 'conversation_id': token}
            return await (await self.client.post('/api/assistant', json=body, headers=AUTH)).json()

        pick = await ask('Что на второй странице?')
        self.assertEqual(pick['status'], 'insufficient')
        self.assertEqual(pick['choices'], ['folder/One.pdf', 'folder/Two.pdf'])
        result = await ask(pick['choices'][1], pick['conversation_id'])
        self.assertIn('Selected second page', result['answer'])
        self.assertNotIn('Secret text', result['answer'])
        source = result['sources'][0]
        self.assertEqual(source['filename'], 'folder/Two.pdf')
        self.assertEqual(source['page'], 2)
        params = dict(page=source['page'], filename=source['filename'])
        res = await self.client.get(endpoint, params=params, headers=AUTH)
        self.assertNotIn('Secret text', await res.text())
        self.assertIn('Selected second page', await res.text())
        follow = await ask('А на 1-й странице?', result['conversation_id'])
        self.assertIn('Selected first page', follow['answer'])
        exact = await ask('Покажи страницу 2 в folder/One.pdf')
        self.assertIn('Secret text', exact['answer'])
        for invalid in ('Покажи страницу 0', 'Покажи страницы 1 и 2', 'Что на странице 999?'):
            self.assertEqual((await ask(invalid))['status'], 'insufficient', invalid)

    async def test_cited_page_opens_in_requested_group_without_mutating_profile(self):
        key = self.library.register(0, 'wiki', 'cpp', 'Lab 1', SHARE, audiences='267')
        self.library.index(key, [('Lab.pdf', 1, 'Workshop first page example'),
                                 ('Lab.pdf', 2, 'Workshop follow-up page example')])
        endpoint = '/api/hse/documents/' + key
        self.assertEqual((await self.client.get(endpoint + '/files', headers=AUTH)).status, 404)
        result = await (await self.client.post('/api/assistant', headers=AUTH, json={
            'question': 'Что на странице 1 в PDF Lab 1 по C++ для 267-2?'})).json()
        source = result['sources'][0]
        self.assertEqual(source['group'], '267-2')
        self.assertEqual(source['filename'], 'Lab.pdf')
        params = {name: source[name] for name in ('page', 'filename', 'group')}
        res = await self.client.get(endpoint, params=params, headers=AUTH)
        self.assertIn('Workshop first page', await res.text())
        other = await (await self.client.post('/api/assistant', headers=AUTH, json={
            'question': 'А на второй странице?', 'conversation_id': result['conversation_id']})).json()
        self.assertIn('Workshop follow-up', other['answer'])

    async def test_upload_search_select_page_forget(self):
        content = 'The autonomous example uses pointers and dynamic memory. <script>alert(1)</script>'
        key = await self.upload(content)
        other = await self.upload('Other lecture on pointers.')
        self.assertNotEqual(key, other)
        self.assertEqual(await self.upload(content), key)
        self.assertEqual(len(self.library.documents(UID)), 2)
        page = '/api/hse/documents/' + key
        self.assertEqual((await self.client.get(page + '?page=0', headers=AUTH)).status, 422)
        self.assertEqual((await self.client.get(page + '?page=2', headers=AUTH)).status, 404)
        self.assertEqual((await (await self.client.get(page, headers=AUTH)).json())['passages'][0]['text'], content)
        search = await self.client.get('/api/hse/search', params={'q': 'указатели', 'course': 'cpp'}, headers=AUTH)
        self.assertEqual({r['id'] for r in (await search.json())['documents']}, {key, other})
        request = {'document_id': key, 'question': 'Где про указатели?'}
        response = await self.client.post('/api/assistant', json=request, headers=AUTH)
        payload = await response.json()
        self.assertEqual(payload['status'], 'answered')
        self.assertIn('autonomous', payload['answer'])
        self.assertNotIn('Other lecture', payload['answer'])
        self.assertNotIn('<script>', payload['answer_html'])
        self.assertEqual(payload['sources'][0]['document_id'], key)
        self.assertEqual(payload['cost_usd'], 0)
        self.assertEqual((await self.client.post(page + '/forget', headers=AUTH)).status, 200)
        self.assertFalse(self.library.search(UID, ['autonomous']))
        self.assertEqual((await self.client.post('/api/assistant', json=request, headers=AUTH)).status, 404)

    async def test_cross_owner_group_and_course_boundaries(self):
        hidden = self.library.register(UID + 1, 'user', 'cpp', 'Other user', '')
        shared = self.library.register(0, 'wiki', 'cpp', 'Group only', SHARE, audiences='261,267')
        for key in (hidden, shared):
            self.library.index(key, [('demo.txt', 1, 'Invisible keyword')])
            res = await self.client.get('/api/hse/documents/' + key, headers=AUTH)
            self.assertEqual(res.status, 404)
            res = await self.client.post('/api/hse/documents/' + key + '/forget', headers=AUTH)
            self.assertEqual(res.status, 404)
        self.assertEqual(self.library.search(UID, ['keyword'], group='262-1'), [])
        self.assertEqual(len(self.library.search(UID, ['keyword'], group='267-2')), 1)
        result = await self.client.post('/api/assistant', headers=AUTH,
                                        json={'document_id': hidden, 'question': 'Что написано?'})
        self.assertEqual(result.status, 404)
        self.assertEqual((await self.client.post('/api/hse/documents', headers=AUTH,
                          json={'course': 'cpp', 'url': 'https://other.invalid/file'})).status, 422)

    async def test_topic_needs_all_concepts_and_definition_beats_incidental_reference(self):
        key = self.library.register(UID, 'user', 'cpp', 'Handout', '')
        self.library.index(key, [('notes.txt', 1, 'Dynamic arrays, array creation, array modification.'),
                                 ('notes.txt', 2, 'Definition 1.1. Recursion is a method of solving problems.'),
                                 ('notes.txt', 3, 'Definition 1.2. A function calls itself indirectly in indirect recursion.')])
        for q, expected in (('Где в файле про динамическую память?', 'insufficient'),
                            ('Что такое рекурсия по C++?', 'answered')):
            result = await self.client.post('/api/assistant', json={'question': q}, headers=AUTH)
            data = await result.json()
            self.assertEqual(data['status'], expected)
            if expected == 'answered':
                self.assertEqual(data['sources'][0]['page'], 2)
                self.assertIn('Definition 1.1', data['answer'])
