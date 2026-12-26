import hmac
import io
import json
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer
from aiogram import Bot, Dispatcher

from autoparser.bot import make_router
from autoparser.config import GradeSheet, Sources
from autoparser.google import CALLBACK_PATH
from autoparser.miniapp import make_miniapp
from autoparser.model import MOSCOW, Assignment, Grade, PersonalTask
from autoparser.profiles import grade_signature
from autoparser.store import Database
from autoparser.views import grade_section_token
from test_pilot import message_update

OWNER = 101
OTHER = 102
TOKEN = '123456:local-test'
ORIGIN = 'https://app.example.test'
SOURCE = 'https://example.test/assignment'


def signed_data(user_id=OWNER, age=0):
    fields = {'auth_date': str(int(time.time()) - age), 'query_id': 'demo', 'signature': 'telegram-third-party-signature',
              'user': json.dumps({'id': user_id, 'first_name': 'Тест'}, ensure_ascii=False)}
    check = '\n'.join(f'{key}={value}' for key, value in sorted(fields.items()))
    secret = hmac.digest(b'WebAppData', TOKEN.encode(), 'sha256')
    return urlencode({**fields, 'hash': hmac.digest(secret, check.encode(), 'sha256').hex()})


class MiniAppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(Path(':memory:'))
        self.addCleanup(self.db.close)
        self.enterContext(patch('autoparser.store.now_moscow', return_value=datetime(2026, 11, 24, tzinfo=MOSCOW)))
        self.sheet = GradeSheet('scores', 'test', 'Grades!A:D', course='cpp', audience='262', section='ДЗ',
                                student_full_name=True)
        self.foreign = GradeSheet('foreign', 'test', 'Foreign!A:D', course='cpp', audience='261', section='Экзамен',
                                   student_full_name=True)
        self.sources = Sources(grade_sheets=(self.sheet, self.foreign))
        self.db.set_group(OWNER, '262-1')
        self.db.set_group(OTHER, '261')
        app = make_miniapp(self.db, self.sources, TOKEN, OWNER, ORIGIN + '/index.html', OWNER)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()

    async def get(self, path, data=None, origin=ORIGIN):
        headers = {'Origin': origin}
        if data is not None:
            headers['Authorization'] = f'tma {data}'
        return await self.client.get(path, headers=headers)

    async def test_signed_study_requests_stream_upload_and_enforce_one_owner(self):
        auth = {'Origin': ORIGIN, 'Authorization': 'tma ' + signed_data()}
        outside = {'Origin': ORIGIN, 'Authorization': 'tma ' + signed_data(OTHER)}
        url = '/api/hse/upload?filename=lecture.txt&course=cpp'
        denied = await self.client.post(url, headers=outside, data=b'Foreign content')
        self.assertEqual(denied.status, 403)
        # A binary upload uses the streaming limit (16 MiB), separately from the JSON body limit.
        data = b'The definition of a pointer appears here.' + b' ' * (1024 * 1024)
        with patch('autoparser.semantic.configured', return_value=False):
            saved = await self.client.post(url, headers=auth, data=io.BytesIO(data))
        self.assertEqual(saved.status, 200, await saved.text())
        key = (await saved.json())['id']
        path = '/api/hse/documents/' + key
        reply = await self.client.post('/api/assistant', headers=auth,
                                       json={'question': 'На какой странице указатели?', 'document_id': key})
        self.assertEqual(reply.status, 200)
        payload = await reply.json()
        self.assertEqual(payload['sources'][0]['page'], 1)
        self.assertIn('definition of a pointer', payload['answer'])
        self.assertEqual(payload['cost_usd'], 0)
        for endpoint in (path, path + '/files', '/api/hse/status', '/api/hse/courses', '/api/hse/search?q=pointer'):
            self.assertEqual((await self.get(endpoint, signed_data(OTHER))).status, 403)
            self.assertEqual((await self.get(endpoint, 'invalid')).status, 401)
        self.assertEqual((await self.client.post(path + '/forget', headers=outside)).status, 403)
        self.assertEqual((await self.client.post(path + '/forget', headers=auth)).status, 200)
        self.assertEqual((await self.get(path, signed_data())).status, 404)

    async def test_static_font_and_policy(self):
        static = Path(__file__).resolve().parents[1] / 'miniapp' / 'public'
        app = make_miniapp(self.db, self.sources, TOKEN, OWNER, ORIGIN, OWNER, static=static)
        async with TestClient(TestServer(app)) as client:
            page = await client.get('/')
            self.assertIn("font-src 'self'", page.headers['Content-Security-Policy'])
            font = await client.get('/SourceSans3.woff2')
            self.assertEqual(font.status, 200)
            self.assertEqual((await font.read())[:4], b'wOF2')
            self.assertEqual((await client.get('/api/agenda')).status, 401)

    async def test_signed_owner_and_origin(self):
        valid = signed_data()
        invalid = [None, valid.replace('demo', 'tampered'), signed_data(age=3601), signed_data(age=-120),
                   valid + '&auth_date=1']
        for data in invalid:
            with self.subTest(data=data):
                response = await self.get('/api/homework', data)
                self.assertEqual(response.status, 401)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertEqual(response.headers['Access-Control-Allow-Origin'], ORIGIN)
        foreign = await self.get('/api/homework', signed_data(OTHER))
        self.assertEqual(foreign.status, 403)
        disallowed_origin = await self.get('/api/homework', valid, 'https://other.example.test')
        self.assertEqual(disallowed_origin.status, 403)
        self.assertNotIn('Access-Control-Allow-Origin', disallowed_origin.headers)
        preflight = await self.client.options('/api/homework', headers={
            'Origin': ORIGIN, 'Access-Control-Request-Method': 'GET', 'Access-Control-Request-Headers': 'authorization',
        })
        self.assertEqual(preflight.status, 204)
        self.assertEqual(preflight.headers['Access-Control-Allow-Headers'], 'Authorization')
        self.assertEqual(preflight.headers['Access-Control-Allow-Origin'], ORIGIN)
        callback = await self.get(CALLBACK_PATH, valid)
        self.assertEqual(callback.status, 404)

    async def test_homework_group_and_moscow_dates(self):
        self.db.save_assignments('wiki:cpp', [
            Assignment('cpp', 'public', '262', 'Дата без времени', '2026-11-24', SOURCE),
            Assignment('cpp', 'foreign', '261', 'Чужая группа', None, SOURCE),
            Assignment('cpp', 'unknown', '262', 'Срок уточняется', None, SOURCE),
        ])
        due = '2026-11-25T01:00+03:00'
        for user_id in (OWNER, OTHER):
            self.db.set_credential(user_id, b'test', 'account')
            self.db.set_sheet_preferences(user_id, mode='manual')
            self.db.add_manual_sheet(user_id, 'user-tasks', 'assignments', {})
            tasks = [PersonalTask('private', f'Работа {user_id}', due, SOURCE)]
            self.db.save_personal_tasks(self.db.user(user_id), 'user-tasks', 'Матанализ · Таблица', tasks)
        response = await self.get('/api/homework', signed_data())
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        data = await response.json()
        self.assertEqual(data['group'], '262-1')
        self.assertEqual([item['title'] for item in data['items']], ['Дата без времени', 'Работа 101', 'Срок уточняется'])
        self.assertEqual([item['deadline_label'] for item in data['items']],
                         ['24.11.2026', '25.11.2026, 01:00 МСК', 'срок уточняется'])

    async def test_grade_section_checks_profile_and_identity(self):
        section = grade_section_token(self.sheet)
        path = f'/api/grades/{section}'
        response = await self.get('/api/grades', signed_data())
        data = await response.json()
        self.assertEqual(data['subjects'][0]['sections'], [{'id': section, 'title': 'ДЗ'}])
        denied = await self.get(path, signed_data())
        self.assertIn('/name', (await denied.json())['hint'])
        denied = await self.get(f'/api/grades/{grade_section_token(self.foreign)}', signed_data())
        self.assertEqual(denied.status, 404)

        self.db.set_sheet_preferences(OWNER, fio='Тестовый Студент')
        for user_id, value in ((OWNER, '0'), (OTHER, '5')):
            self.db.save_grades(self.sheet.id, user_id, grade_signature(self.sheet), 'test', None, self.sheet.course,
                                [Grade('lab', 'Лабораторная', value, '10', 'Сдано')], automatic=True)
        self.db.source_error(self.sheet.id, 'Ошибка тестового источника', OWNER)
        response = await self.get(path, signed_data())
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(data['grades'], [{'title': 'Лабораторная', 'value': '0', 'maximum': '10', 'status': 'Сдано'}])
        self.assertTrue(data['last_success'])
        self.assertTrue(data['update_failed'])
        self.db.set_group(OWNER, '267')
        response = await self.get(path, signed_data())
        self.assertEqual(response.status, 404)

    async def test_app_command_uses_an_owner_only_webapp_button(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router(self.db, self.sources, None, OWNER, True, lambda: None, miniapp_url=ORIGIN))
        async with Bot(TOKEN) as bot:
            with patch.object(Bot, '__call__', new_callable=AsyncMock) as send:
                await dispatcher.feed_update(bot, message_update(OTHER, '/app'))
                send.assert_not_awaited()
                await dispatcher.feed_update(bot, message_update(OWNER, '/app'))
                reply = send.await_args.args[0]
                self.assertEqual(reply.reply_markup.inline_keyboard[0][0].web_app.url, ORIGIN)
