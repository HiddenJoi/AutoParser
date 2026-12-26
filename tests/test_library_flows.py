"""Offline contract tests across Wiki, public file providers and the study sync loop."""
import asyncio
import io
import json
import os
import unittest
import zipfile
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from autoparser import documents, library_answers
from autoparser import drive_folders as drive
from autoparser import file_sources as files
from autoparser import study_sync as sync
from autoparser import wiki_reference as wiki
from autoparser.model import SourceError
from autoparser.store import Database
from autoparser.study_data import SMART


ROOT = 'https://drive.google.com/drive/folders/root-001'
WIKI = 'https://wiki.cs.hse.ru'
PDF = WIKI + '/lesson.pdf'


def entry(key, title, kind='PDF'):
    return (f'<div role="row" data-id="{key}">'
            f'<span data-id="{key}" data-tooltip="{title} {kind}">{title}</span></div>')


def offline(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)


class LibraryCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.lib = self.db.study

    def register(self, title='lesson', audience='*', origin='wiki', owner=0):
        return self.lib.register(owner, origin, 'cpp', title, WIKI + '/' + title + '.pdf', audiences=audience)


class DriveTests(LibraryCase):
    def test_listing_uses_visible_rows_and_supported_files(self):
        self.assertTrue(drive.is_folder(ROOT.replace('/folders/', '/u/2/folders/') + '?sharing=1'))
        for url in (None, 'https://[', ROOT + ' ', ROOT.replace('https:', 'http:'),
                    ROOT.replace('drive.google.com', 'other.invalid'), ROOT + '/second', ROOT + '\\'):
            self.assertFalse(drive.is_folder(url), url)
        with self.assertRaises(SourceError):
            drive.listing('<p>Нет доступа</p>')
        html = (entry('folder1', 'Семинары', 'Папка') + entry('doc-001', 'Лист.PDF') +
                entry('doc-002', '../bad.pdf') + entry('doc-003', 'grades.xlsx') +
                entry('doc-004', 'x' * 201 + '.pdf') + entry('!', 'x.pdf') +
                entry('doc-005', 'wrong.pdf').replace('doc-005', 'doc-006', 1))
        self.assertEqual(drive.listing(html), [
            dict(title='Семинары', folder=True, url=drive.DRIVE + '/drive/folders/folder1'),
            dict(title='Лист.PDF', folder=False, url=drive.DRIVE + '/file/d/doc-001/view')])
        for title, expected in [('Groups 262–264', '262,263,264'), ('группа 265', '265'),
                                ('Группы 264-261', '*'), ('Pilot', '*'), ('group 262-1', '*')]:
            self.assertEqual(drive.file_audience(title), expected)

    async def test_traversal_deduplicates_cycles_and_counts_failures(self):
        pages = {'root-001': entry('sub-001', 'Тема', 'Folder') + entry('bad-001', 'Закрыто', 'Folder')
                 + entry('doc-001', 'one.pdf') * 2,
                 'sub-001': entry('root-001', 'Назад', 'Folder') + entry('doc-002', 'two.pdf')}
        seen = []

        def handler(request):
            key = request.url.path.split('/')[-1]
            seen.append(key)
            return httpx.Response(200, text=pages[key]) if key in pages else httpx.Response(403)

        self.enterContext(patch.object(drive.asyncio, 'sleep', new=AsyncMock()))
        async with offline(handler) as client:
            for roots in ([], [ROOT, 'https://other.invalid']):
                with self.assertRaises(SourceError):
                    await drive.folder_files(client, roots)
            found, skipped = await drive.folder_files(client, [ROOT, ROOT + '?dup=1'])
            self.assertEqual(seen, ['root-001', 'sub-001', 'bad-001'])
            self.assertEqual([x['title'] for x in found], ['one.pdf', 'Тема / two.pdf'])
            self.assertEqual(found[1]['parent'], ROOT.replace('root-', 'sub-'))
            self.assertEqual(skipped, 1)
            short, skipped = await drive.folder_files(client, [ROOT], depth=0)
            self.assertEqual((len(short), skipped), (1, 2))
            limited, skipped = await drive.folder_files(client, [ROOT], limit=1)
            self.assertEqual(len(limited), 1)
            self.assertGreaterEqual(skipped, 2)

    async def test_refresh_reconciles_revoked_files_and_preserves_stale_directory(self):
        self.lib.save('directory:cpp', {'folders': [ROOT]})
        html = entry('doc-001', 'Group 262.pdf')
        async with offline(lambda req: httpx.Response(200, text=html)) as client:
            wiki_row = dict(course='cpp', stale=False)
            with patch.object(self.db, 'wiki_references', return_value=[wiki_row]):
                await drive.refresh_folders(self.lib, client)
                self.assertEqual(self.lib.snapshot('drive:cpp')['body'], {'files': 1})
                doc, = self.lib.documents(0)
                self.assertEqual(doc['audiences'], '262')
                self.lib.index(doc['id'], [('a.pdf', 1, 'курс')])
                wiki_row['stale'] = True
                html = '<p>Закрытая папка</p>'
                await drive.refresh_folders(self.lib, client)
                self.assertTrue(self.lib.document(0, doc['id']))
                wiki_row['stale'] = False
                await drive.refresh_folders(self.lib, client)
                self.assertEqual(self.lib.documents(0), [])
                self.assertTrue(self.lib.snapshot('drive:cpp')['error'])
                self.lib.save('directory:cpp', {'folders': []})
                await drive.refresh_folders(self.lib, client)
                self.assertEqual(self.lib.snapshot('drive:cpp')['body'], {'files': 0})


class ReferenceTests(LibraryCase):
    def test_wiki_nested_sections_and_file_labels(self):
        html = ('<div id="mw-content-text"><h2><span class="mw-headline" id="part">Тема</span>'
                '<span class="mw-editsection">ред.</span></h2><nav><p>меню</p></nav>'
                '<table><tr><td>А</td><td>Б</td></tr></table><h3>Лекция</h3>'
                '<p><a href="/lesson.pdf">here</a></p><a href="/lesson.pdf">копия</a>'
                '<a href="https://docs.google.com/spreadsheets/d/table-01/edit">лист</a>'
                '<a href="https://other.invalid/foo.pdf">чужой адрес</a>'
                '<pre>' + 'код ' * 850 + '</pre></div>Время получения этой копии: 2026-01-02T03:04:05Z.')
        sections, stamp = wiki.reference_sections(html, WIKI)
        self.assertEqual(stamp, '2026-01-02T03:04:05Z')
        self.assertEqual(sections[0], dict(title='Тема', text='А | Б', url=WIKI + '#part'))
        self.assertEqual(sections[1]['title'], 'Тема / Лекция')
        self.assertEqual(sections[-1]['url'], WIKI + '#part')
        self.assertTrue(all(len(s['text']) <= 1800 for s in sections))
        self.assertEqual(sum(s['text'].count('код') for s in sections), 850)
        self.assertEqual(files.wiki_files('cpp', html, WIKI), [
            dict(url=PDF, title='Лекция', audiences='*')])
        for bad in ('', '<div id="mw-content-text"><p>нет заголовка</p></div>',
                    html + '<div class="permissionserrors"></div>'):
            with self.assertRaises(SourceError):
                wiki.reference_sections(bad, WIKI)

    async def test_wiki_redirect_limits_and_stream_size(self):
        hosts = {'wiki.cs.hse.ru'}
        requested = []

        def handler(request):
            requested.append(str(request.url))
            if request.url.path == '/big':
                return httpx.Response(200, content=b'a' * 2_000_001)
            return httpx.Response(302, headers={'location': location})

        async with offline(handler) as client:
            for location in ('https://host.invalid', 'http://wiki.cs.hse.ru', WIKI + ':9000/',
                             'https://name@wiki.cs.hse.ru'):
                requested.clear()
                with self.assertRaises(SourceError):
                    await wiki.fetch_reference(client, WIKI, hosts)
                self.assertEqual(len(requested), 1)
            location = '/loop'
            requested.clear()
            with self.assertRaisesRegex(SourceError, 'перенаправлений'):
                await wiki.fetch_reference(client, WIKI, hosts)
            self.assertEqual(len(requested), 4)
            with self.assertRaisesRegex(SourceError, 'большая'):
                await wiki.fetch_reference(client, WIKI + '/big', hosts)

    async def test_refresh_fallback_and_stale_copy(self):
        html = '<div id="mw-content-text"><h2>Лекция</h2><p><a href="' + PDF + '">Урок</a></p></div>'
        sources = SimpleNamespace(wiki_bases=['https://mirror.invalid'])
        live = True

        def handler(request):
            if live and request.url.host == 'mirror.invalid':
                return httpx.Response(200, text=html)
            return httpx.Response(503)

        async with offline(handler) as client:
            with patch.object(wiki, 'CATALOG', ['cpp']), patch.object(wiki, 'parse_directory', side_effect=ValueError):
                await wiki.refresh_references(self.db, sources, client)
                self.assertTrue(self.lib.snapshot('directory:cpp')['error'])
                self.assertEqual(self.lib.documents(0)[0]['title'], 'Урок')
                self.assertFalse(self.db.wiki_references()[0]['stale'])
                live = False
                await wiki.refresh_references(self.db, sources, client)
                self.assertTrue(self.db.wiki_references()[0]['stale'])
                self.assertEqual(len(self.lib.documents(0)), 1)


class FileTests(LibraryCase):
    async def test_fetch_refuses_bad_metadata_html_oversize_or_loop(self):
        for link, kwargs in [
            ('https://disk.yandex.ru/d/folder', dict(json={})),
            (PDF, dict(text='no', headers={'content-type': 'text/html'})),
            (PDF, dict(content=b'x' * 11)),
            (PDF, dict(content=b'x' * 11, headers={'content-length': '2'})),
            (PDF, dict(status_code=302, headers={'location': '/next.pdf'}))
        ]:
            with self.subTest(link=link, headers=kwargs.get('headers')), patch.object(files, 'MAX_BYTES', 10):
                async with offline(lambda req: httpx.Response(**({'status_code': 200} | kwargs))) as client:
                    with self.assertRaises(SourceError):
                        await files.fetch_file(client, link)
        self.assertEqual(files.file_name(PDF, {'content-disposition': 'attachment; filename="../x.pdf"'}), 'x.pdf')
        self.assertEqual(files.file_name(WIKI + '/export?format=xlsx', {}), 'export.xlsx')

    async def test_worker_protocol_environment_and_timeout_cleanup(self):
        proc = Mock(returncode=0, communicate=AsyncMock(), wait=AsyncMock())
        proc.communicate.return_value = (b'{"passages":[["x",1,"A"]]}', None)
        with patch.dict(os.environ, {'UNRELATED_PRIVATE_SETTING': 'fixture'}), patch.object(
                files.asyncio, 'create_subprocess_exec', return_value=proc) as start:
            self.assertEqual(await files.extract_isolated(b'raw', 'тест.pdf'), [['x', 1, 'A']])
            self.assertNotIn('UNRELATED_PRIVATE_SETTING', start.call_args.kwargs['env'])
            header, raw = proc.communicate.call_args.args[0].split(b'\n', 1)
            self.assertEqual((json.loads(header), raw), ('тест.pdf', b'raw'))
            for result in (b'{"error":"broken"}', b''):
                proc.communicate.return_value = (result, None)
                with self.assertRaises(SourceError):
                    await files.extract_isolated(b'data', 'x')
            proc.returncode = None
            proc.communicate.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                await files.extract_isolated(b'data', 'x')
            proc.kill.assert_called_once()
            proc.wait.assert_awaited_once()
            with patch.object(files, 'MAX_BYTES', 1), self.assertRaises(SourceError):
                await files.extract_isolated(b'ab', 'x')

    async def test_index_retries_transient_error_but_revocation_purges(self):
        doc = self.lib.document(0, self.register())
        status = 200
        async with offline(lambda req: httpx.Response(status, content=b'abc')) as client:
            with patch.object(files, 'extract_isolated', return_value=[('x.pdf', 1, 'Текст страницы')]):
                self.assertTrue(await files.index_link(self.lib, doc, client))
            for status, pages in [(503, 1), (403, 0)]:
                self.assertFalse(await files.index_link(self.lib, doc, client))
                current = self.lib.document(0, doc['id'])
                self.assertIn(str(status), current['error'])
                self.assertEqual(current['pages'], pages)
            status = 200
            for error in (SourceError('нет текста'), TimeoutError()):
                with patch.object(files, 'extract_isolated', side_effect=error):
                    self.assertFalse(await files.index_link(self.lib, doc, client))
                    self.assertTrue(self.lib.document(0, doc['id'])['error'])

    async def test_queue_filters_audience_origin_and_recent_files(self):
        self.register('personal', origin='user', owner=1)
        self.register('others', audience='263')
        self.register('shared')
        expected = self.register('local', audience='261,262', origin='wiki-drive')
        self.lib.index(self.register('fresh'), [('file', 1, 'Урок')])
        with patch.object(files, 'index_link', return_value=True) as worker, patch.object(
                files.asyncio, 'sleep', new=AsyncMock()):
            result = await files.refresh_files(self.lib, None, group='262-1', count=1)
            self.assertEqual(result, dict(indexed=1, failed=0, pending=1))
            self.assertEqual(worker.call_args.args[1]['id'], expected)
            worker.return_value = False
            result = await files.refresh_files(self.lib, None, group='262-1', force=True)
            self.assertEqual(result, dict(indexed=0, failed=3, pending=0))


class SyncTests(LibraryCase):
    def test_disabled_and_invalid_config_never_open_credentials(self):
        args = SimpleNamespace(owner_id=1, database=self.db, sources=None, client=None)
        with patch.dict(os.environ, HSE_ENABLED=' 0 '), patch.object(sync.Credentials, 'configured') as login:
            self.assertIsNone(sync.StudySync.configured(args).credentials)
            os.environ['HSE_ENABLED'] = 'yes'
            with self.assertRaises(SourceError):
                sync.StudySync.configured(args)
            login.assert_not_called()

    async def test_snapshot_reuses_reader_purges_switched_account_and_recovers(self):
        reader = SimpleNamespace(snapshot=AsyncMock(side_effect=[
            dict(account_ref='before', events=[]), dict(account_ref='after', events=[]),
            OSError('internal detail'), dict(account_ref='again', events=[])]))
        events = []

        @asynccontextmanager
        async def open_fixture(credentials):
            events.append('open')
            try:
                yield reader
            finally:
                events.append('closed')

        service = sync.StudySync(self.db, None, 1, None, credentials=SimpleNamespace(account='fixture'),
                                 lms_factory=open_fixture)
        await service.refresh_lms()
        old_id = self.register('old', origin='lms', owner=1)
        await service.refresh_lms()
        self.assertEqual(events, ['open'])
        self.assertIsNone(self.lib.document(1, old_id))
        self.assertEqual(reader.snapshot.call_args.args[1]['account_ref'], 'before')
        with self.assertLogs(sync.LOG, 'WARNING') as logs:
            await service.refresh_lms()
        self.assertNotIn('internal detail', str(logs.output))
        self.assertTrue(self.lib.snapshot(SMART, 1)['error'])
        self.assertIsNone(service.lms)
        await service.refresh_lms()
        self.assertFalse(self.lib.snapshot(SMART, 1)['error'])
        await service.close()
        self.assertEqual(events, ['open', 'closed', 'open', 'closed'])

    async def test_public_sync_uses_separate_downloader_and_respects_disabled_files(self):
        service = sync.StudySync(self.db, None, 1, object())
        downloader = offline(lambda req: httpx.Response(500))
        with patch.object(sync.httpx, 'AsyncClient', return_value=downloader), patch.multiple(
                sync, refresh_references=AsyncMock(), refresh_programme=AsyncMock(),
                refresh_timetable=AsyncMock(), refresh_files=AsyncMock(return_value={'indexed': 2}),
                refresh_folders=AsyncMock(), index_missing=AsyncMock()):
            await service.once(groups=['262-1'], files=False)
            self.assertEqual(sync.refresh_timetable.call_args.args[2], ['262-1'])
            sync.refresh_files.assert_not_awaited()
            sync.index_missing.assert_not_awaited()
            self.assertEqual(await service.refresh_public(), {'indexed': 2})
            sync.refresh_folders.assert_awaited_once_with(self.lib, downloader)
            sync.refresh_files.assert_awaited_once_with(self.lib, downloader)
            sync.index_missing.assert_awaited_once_with(self.lib, 1)
            self.assertTrue(downloader.is_closed)

    async def test_sync_loop_isolates_failed_source_and_closes_on_cancellation(self):
        service = sync.StudySync(self.db, None, 1, None)
        started = asyncio.Event()

        async def failed():
            raise OSError('private URL')

        async def ready(files):
            self.assertFalse(files)
            started.set()

        service.refresh_lms = failed
        service.refresh_schedule = AsyncMock()
        service.refresh_public = ready
        service.close = AsyncMock()
        with patch.dict(os.environ, HSE_INDEX_FILES='0'), self.assertLogs(sync.LOG, 'WARNING') as logs:
            task = asyncio.create_task(service.run())
            try:
                await asyncio.wait_for(started.wait(), 2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertNotIn('private URL', str(logs.output))
        service.close.assert_awaited_once()


def archive(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as package:
        for name, body in entries.items():
            package.writestr(name, body)
    return buffer.getvalue()


class DocumentTests(unittest.TestCase):
    def test_archive_ignores_nested_packages_and_hidden_or_unsafe_paths(self):
        body = archive({'../bad.txt': 'bad', '/absolute.txt': 'bad', '__MACOSX/note.txt': 'bad',
                        'folder/.hidden.py': 'bad', '~$temp.txt': 'bad', 'bad.exe': 'bad',
                        'nested.txt': archive({'a.txt': 'bad'}), 'lectures/notes.md': 'Тема лекции'})
        self.assertEqual(documents.extract_document(body, 'a.zip'), [('lectures/notes.md', 1, 'Тема лекции')])
        with patch.object(documents, 'MAX_EXPANDED', 1), self.assertRaises(SourceError):
            documents.extract_document(body, 'a.zip')

    def test_office_slides_sorted_numerically_tables_resolve_cell_types(self):
        marker = {'[Content_Types].xml': '<Types/>'}
        slides = archive(marker | {'ppt/slides/slide10.xml': '<s><p>Десять</p></s>',
                                   'ppt/slides/slide2.xml': '<s><p>Два</p></s>'})
        self.assertEqual(documents.extract_document(slides, 'x.pptx'),
                         [('x.pptx', 2, 'Два'), ('x.pptx', 10, 'Десять')])
        sheet = archive(marker | {'xl/sharedStrings.xml': '<sst><si><t>Тема</t></si></sst>',
                                  'xl/worksheets/sheet1.xml': '<sheet><row><c t="s"><v>0</v></c>'
                                  '<c t="inlineStr"><t>Стек</t></c><c><v>5</v></c></row></sheet>'})
        self.assertEqual(documents.extract_document(sheet, 'x.xlsx'), [('x.xlsx', 1, 'Тема | Стек | 5')])
        word = archive(marker | {'word/document.xml': '<doc><p>Данные</p></doc>'})
        self.assertEqual(documents.extract_document(word, 'x.docx'), [('x.docx', 1, 'Данные')])
        unsafe = archive(marker | {'word/document.xml': '<!DOCTYPE x><doc/>'})
        with self.assertRaisesRegex(SourceError, 'XML'):
            documents.extract_document(unsafe, 'x.docx')

    def test_notebook_only_indexes_sources_preserves_cell_numbers_and_latex(self):
        cells = [{'cell_type': 'markdown', 'source': ['Формула ', r'$\alpha^2$']},
                 {'cell_type': 'raw', 'source': 'ignore'},
                 {'cell_type': 'code', 'source': 'x = 1', 'outputs': ['ignore']}]
        data = json.dumps({'cells': cells}).encode()
        self.assertEqual(documents.extract_document(data, 'x.ipynb'), [
            ('x.ipynb', 1, r'Формула $\alpha^2$'), ('x.ipynb', 3, 'x = 1')])
        with patch.object(documents, 'MAX_PAGES', 2), self.assertRaises(SourceError):
            documents.extract_document(data, 'x.ipynb')

    def test_legacy_text_chunks_and_rejected_payloads(self):
        parts = documents.extract_document(('конспект ' * 500).encode('cp1251'), 'a.txt')
        self.assertTrue(all(len(text) <= 1250 for _, _, text in parts))
        self.assertEqual(sum(text.count('конспект') for _, _, text in parts), 500)
        self.assertEqual(documents.clean_text('ﬁle\x07'), 'file')
        for data in (b'', b'PKbad', b'\x00', b'<html>login</html>', b'   '):
            with self.subTest(data=data), self.assertRaises(SourceError):
                documents.extract_document(data, 'a.txt')


class LibraryAnswerTests(LibraryCase):
    def test_work_and_page_disambiguation_and_bilingual_anchors(self):
        self.assertEqual(library_answers.numbered_work('03 Lecture 21-09-2026.pdf'), ('lecture', '3'))
        self.assertEqual(library_answers.numbered_work('вторая лабораторная'), ('lab', '2'))
        self.assertEqual(library_answers.requested_page('на четвёртом слайде'), 4)
        for text in ('стр. 1 и 2', 'страница 0', 'страницы 1–3', 'слайд 3 или слайд 5'):
            with self.assertRaises(ValueError):
                library_answers.requested_page(text)
        concepts = library_answers.file_concepts('указатель массив')
        self.assertTrue(library_answers.contains_concepts('Array of pointers', concepts))
        self.assertFalse(library_answers.contains_concepts('Pointer', concepts))
        self.assertNotIn('trace', library_answers.file_terms('следующий'))

    async def test_archive_member_and_page_scope_reach_citation(self):
        doc = self.register('archive', origin='user', owner=1)
        self.lib.index(doc, [('a.md', 1, 'Контейнер хранит несколько объектов в заданном порядке.'),
                             ('b.md', 1, 'Другая глава содержит теорию чисел и доказательства.')])
        reader = SimpleNamespace(uid=1, db=self.db, courses=['cpp'])

        async def answer(query, **options):
            return await library_answers.file_answer(reader, query, None, selected=doc, **options)

        menu = await answer('стр. 1')
        self.assertEqual(menu['choices'], ['a.md', 'b.md'])
        self.assertTrue(menu['member_options'])
        self.assertEqual((await answer('стр. 1', member='unknown'))['status'], 'insufficient')
        self.assertEqual((await answer('стр. 2', member='a.md'))['status'], 'insufficient')
        self.assertEqual((await answer('стр. 1 и 2', member='a.md'))['status'], 'insufficient')
        hit = await answer('стр. 1', member='a.md')
        self.assertEqual(hit['status'], 'answered')
        self.assertIn('Контейнер', str(hit))
        self.assertNotIn('Другая глава', str(hit))
        self.assertIn('a.md', str(hit))
        reader.uid = 2
        denied = await answer('стр. 1', member='a.md')
        self.assertEqual(denied['status'], 'insufficient')
        self.assertNotIn('Контейнер', str(denied))

    async def test_neural_only_similarity_cannot_confirm_an_unrelated_topic(self):
        doc = self.register('lecture')
        self.lib.index(doc, [('notes.md', 1, 'Материал про двоичные деревья и структуры данных.')])
        reader = SimpleNamespace(uid=1, db=self.db, courses=['cpp'])
        nearby = self.lib.search(1, [], identities=[doc])
        with patch.object(library_answers.semantic, 'search', return_value=nearby) as search:
            answer = await library_answers.file_answer(reader, 'найди указатель', None, selected=doc)
        self.assertEqual(answer['status'], 'insufficient')
        self.assertNotIn('двоичные деревья', str(answer))
        self.assertEqual(search.call_args.kwargs['identities'], [doc])

    def test_wiki_semester_rules_filter_rows_columns_and_exclude_contacts(self):
        sections = [dict(title='Оценивание', text='Semester | Weight\n1 | 15%\n2 | 40%', url=WIKI + '#a'),
                    dict(title='Баллы', text='Task | Semester 1 | Semester 2\nHW | 10% | 50%', url=WIKI + '#b'),
                    dict(title='Преподаватели', text='Оценивание 100%', url=WIKI + '#c')]
        self.db.save_wiki_reference('cpp', sections, WIKI, None)
        hits = wiki.search_references(self.db, 'оценивание', ['cpp'], {'rules'}, term='semester 2')
        self.assertCountEqual([row['text'] for row in hits], [
            'Semester | Weight\n2 | 40%', 'Task | Semester 2\nHW | 50%'])
        self.assertEqual(wiki.mentioned_courses('история оценок по линейной алгебре'), ['linear'])
