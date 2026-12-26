import asyncio
import unittest
from unittest.mock import patch

import httpx

from autoparser.assistant_chat import StudyAssistant
from autoparser.catalog import wiki_url
from autoparser.config import Sources
from autoparser.course_directory import for_group, parse_directory
from autoparser.drive_folders import file_audience, folder_files, is_folder, listing
from autoparser.library_answers import numbered_work
from autoparser.store import Database

TABLES = '''<div id="mw-content-text"><table>
<tr><th>Group</th><th colspan="2">261/262</th><th>263 (M+)</th></tr>
<tr><td>Lecturer</td><td colspan="3">Main Lecturer</td></tr>
<tr><td>Seminar Instructor</td><td>261-1, 262-1: First teacher</td><td>261-2, 262-2: Second teacher</td>
<td>263-1: Third teacher<br>263-2: Fourth teacher</td></tr>
<tr><td>Teaching Assistant</td><td>First assistant</td><td>Second assistant</td><td>Last assistant</td></tr>
</table><table><tr><th>Links</th>
<td><a href="https://classroom.google.com/c/abc">Group 262</a></td>
<td><a href="https://other.invalid/c/abc">Group 263</a></td></tr></table></div>'''


def drive_row(identity, name, kind='PDF'):
    return (f'<div role="row" data-id="{identity}"><div data-id="{identity}" '
            f'data-tooltip="{name} {kind}">{name}</div></div>')


class CourseDirectory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(12, '262-1')
        self.reader = StudyAssistant(self.db, Sources(), 12, 12, None, asyncio.Lock())
        self.state = {}
        self.db.study.save('directory:cpp', parse_directory(TABLES, wiki_url('cpp')))

    async def ask(self, query):
        return await self.reader.answer({'question': query}, self.state)

    async def test_group_followup_keeps_the_course_but_never_changes_profile(self):
        first = await self.ask('Кто ведёт семинары по плюсам?')
        self.assertIn('First teacher', first['answer'])
        self.assertNotIn('Second teacher', first['answer'])
        for group, teacher in (('262-2', 'Second teacher'), ('263-1', 'Third teacher'), ('263-2', 'Fourth teacher')):
            value = await self.ask('А для ' + group + '?')
            self.assertIn(teacher, value['answer'])
            self.assertNotIn('First teacher', value['answer'])
        self.assertEqual(self.db.user(12)['audience'], '262-1')
        self.assertEqual((await self.ask('Кто ассистент по плюсам у 262?'))['status'], 'insufficient')

    async def test_classroom_and_expired_directory(self):
        result = await self.ask('Дай ссылку на Classroom по плюсам')
        self.assertEqual(result['sources'][1]['url'], 'https://classroom.google.com/c/abc')
        self.assertEqual((await self.ask('А для 263?'))['status'], 'insufficient')
        self.db.study.fail('directory:cpp', 'Error')
        self.assertEqual((await self.ask('Кто читает лекции по плюсам?'))['status'], 'insufficient')

    def test_transposed_subgroups(self):
        data = parse_directory('<div id="mw-content-text"><table><tr><th>Teachers</th><td>A</td><td>B</td></tr>'
                               '<tr><th>Groups</th><td>261-1, 262-1</td><td>262-2</td></tr></table></div>', wiki_url('english'))
        self.assertEqual([r['text'] for r in for_group(data, '262-2')], ['B'])
        self.assertEqual([r['text'] for r in for_group(data, '262')], ['A', 'B'])
        self.assertFalse(for_group(data, '264'))

    async def test_file_name_date_does_not_override_a_contradictory_date_inside(self):
        name = 'Lectures / 03 Lecture 21-09-2026.pdf'
        self.assertEqual(numbered_work(name), ('lecture', '3'))
        key = self.db.study.register(0, 'wiki-drive', 'calculus', name, 'https://drive.google.com/file/d/example/view')
        self.db.study.index(key, [(name, 1, 'Lecture 3 (20.09.2026) Sequences')])
        result = await self.ask('Когда была лекция 3 по матану в PDF?')
        self.assertEqual(result['status'], 'insufficient')
        self.assertIn('20.09.2026', result['answer'])
        self.assertIn('21.09.2026', result['answer'])
        self.assertEqual(result['sources'][0]['page'], 1)

    async def test_visible_drive_listing_blocks_cycles_private_tables_and_disallowed_hosts(self):
        root = 'https://drive.google.com/drive/folders/parent123'
        self.assertTrue(is_folder(root + '?usp=sharing'))
        self.assertFalse(is_folder(root.replace('google.com', 'google.com.other.invalid')))
        self.assertFalse(is_folder('https://user@drive.google.com/drive/folders/parent123'))
        content = drive_row('child1234', 'Lectures', 'Shared folder') + drive_row('table1234', 'Grades.xlsx')
        self.assertEqual(len(listing(content)), 1)
        requests = []
        def handler(req):
            requests.append(req.url)
            if req.url.path.endswith('parent123'):
                return httpx.Response(200, text=content)
            return httpx.Response(200, text=drive_row('parent123', 'Parent', 'Folder') +
                                  drive_row('notes1234', 'Lecture 2.pdf') + drive_row('other1234', 'Tool.exe'))
        with patch('autoparser.drive_folders.asyncio.sleep'):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                docs, skipped = await folder_files(client, [root])
        self.assertEqual(len(requests), 2)
        self.assertEqual(skipped, 0)
        self.assertEqual([d['title'] for d in docs], ['Lectures / Lecture 2.pdf'])
        self.assertEqual(file_audience('Notes Groups261-263.pdf'), '261,262,263')
        self.assertEqual(file_audience('Groups 267.pdf'), '267')
        self.assertEqual(file_audience('Pilot 7.pdf'), '*')
