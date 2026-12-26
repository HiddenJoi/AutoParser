import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from aiohttp import web

from autoparser.assistant_chat import Conversations, StudyAssistant
from autoparser.assistant_lookup import available_minutes, mentions_title
from autoparser.config import GradeSheet, Metric, Sources
from autoparser.model import Grade, SourceError
from autoparser.profiles import grade_signature
from autoparser.store import Database
from autoparser.student_ai import ReadTool, StudentAI


class ConversationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(101, '262')
        self.db.set_sheet_preferences(101, fio='Тестовый Студент')
        self.sheets = [GradeSheet(k, 'fixture', 'Sheet!A:B', course=k, student_full_name=True,
                                   metrics=(Metric('cw', 'CW1', column='B'),)) for k in ('cpp', 'linear')]
        self.sources = Sources(grade_sheets=tuple(self.sheets))
        self.chat = StudyAssistant(self.db, self.sources, 101, 101, None, asyncio.Lock())
        self.conversations = Conversations()

    async def ask(self, query, token=None, **body):
        if token:
            body['conversation_id'] = token
        return await self.conversations.turn(101, {'question': query, **body}, self.chat.answer)

    async def test_course_choice_forecast_and_successive_what_ifs(self):
        first = await self.ask('А какой у меня шанс получить 6/10 в итоге?')
        self.assertEqual(len(first['choices']), 2)
        token = first['conversation_id']
        result = await self.ask('по плюсам', token)
        self.assertIn('6', result['answer'])
        self.assertTrue(result['sources'])
        await self.ask('А если экзамен на 7?', token)
        state = self.conversations.sessions[token]['state']
        self.assertEqual((state['goal'], state['scores']), ('6', {'exam': '7'}))
        result = await self.ask('А на восьмёрку?', token)
        state = self.conversations.sessions[token]['state']
        self.assertEqual((state['goal'], state['scores']), ('8', {'exam': '7'}))
        self.assertIn('8', result['answer'])
        await self.ask('А по линалу?', token)
        self.assertEqual(self.conversations.sessions[token]['state']['scores'], {})

    async def test_new_data_period_correction_and_expiration(self):
        sheet = self.sheets[0]
        def save(a, b):
            self.db.save_grades(sheet.id, 101, grade_signature(sheet), '', None, 'cpp', [
                Grade('s1', 'Итог · семестр 1', a), Grade('s2', 'Итог · семестр 2', b)], automatic=True)
        save('3', '4')
        first = await self.ask('Мой итог за семестр 1 по C++?')
        self.assertIn('семестр 1 · 3', first['answer'])
        token = first['conversation_id']
        save('8', '9')
        next_turn = await self.ask('Я имел в виду второй семестр', token)
        self.assertIn('семестр 2 · 9', next_turn['answer'])
        with self.assertRaises(web.HTTPGone):
            await self.conversations.turn(102, {'question': 'Что дальше?', 'conversation_id': token}, self.chat.answer)
        self.conversations.sessions[token]['at'] -= 7300
        with self.assertRaises(web.HTTPGone):
            await self.ask('А теперь?', token)

    async def test_lost_response_reuses_id_and_reads_updated_facts(self):
        rid = str(uuid4())
        body = dict(request_id=rid)
        first = await self.ask('Какие у меня задания?', **body)
        again = await self.ask('Какие у меня задания?', **body)
        self.assertEqual(first['conversation_id'], again['conversation_id'])
        with self.assertRaises(web.HTTPConflict):
            await self.ask('Мой итог?', **body)

    async def test_course_switch_from_card_survives_followup_and_retry(self):
        self.conversations = Conversations(self.db.connection)
        with self.db.connection:
            self.db.academic.apply(101, 'lab', dict(title='Лаба', subject='C++', deadline='2026-12-05'), 'Тест')
        for sheet, marks in zip(self.sheets, [('3', '4'), ('8', '9')]):
            self.db.save_grades(sheet.id, 101, grade_signature(sheet), '', None, sheet.course, [
                Grade('s1', 'Итог · семестр 1', marks[0]), Grade('s2', 'Итог · семестр 2', marks[1])], automatic=True)
        opening = dict(course='cpp', item_id='lab')
        for hints in ({}, opening):
            with self.subTest(hints=hints):
                rid = str(uuid4())
                first = await self.ask('Почему у задания такой срок?', request_id=rid, **opening)
                self.assertIn('2026-12-05', first['answer'])
                self.assertEqual(first, await self.ask('Почему у задания такой срок?', request_id=rid, **opening))
                token = first['conversation_id']
                switch = await self.ask('А мой итог за семестр 1 по линалу?', token, **hints)
                self.assertIn('семестр 1 · 8', switch['answer'])
                self.assertIsNone(self.conversations.sessions[token]['state']['focus'])
                rid = str(uuid4())
                question = 'Я имел в виду второй семестр'
                corrected = await self.ask(question, token, request_id=rid, **hints)
                self.assertIn('семестр 2 · 9', corrected['answer'])
                self.assertEqual(corrected, await self.ask(question, token, request_id=rid, **hints))

    async def test_reference_to_generated_example_replays_only_the_last_teaching_answer(self):
        messages = []
        problem = 'Объясни в два шага, как найти 2 × X при X = 7 через сложение'
        followup = 'Объясни второй шаг'
        next_topic = 'Объясни непрерывность функции'
        replies = iter(['Шаг 1. Запиши X + X. Шаг 2. Подставь значение X из условия.', '7 + 7 = 14.',
                        'Непрерывность функции.', 'Продолжение.', 'Длинный шаг. ' * 400])
        def provider(request):
            messages.append(json.loads(request.content))
            return httpx.Response(200, json={'status': 'completed', 'output': [
                {'type': 'message', 'content': [{'type': 'output_text', 'text': next(replies)}]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            self.chat.ai = StudentAI(client, self.db.connection, 'fixture')
            first = await self.ask(problem)
            token = first['conversation_id']
            await self.ask(followup, token)
            await self.ask(next_topic, token)
            await self.ask('А почему?', token)
            await self.ask('Докажи теорему о промежуточном значении', token)
            clarify = await self.ask(followup, token)
        self.assertEqual(messages[1]['input'], [{'role': 'user', 'content': problem},
                                                {'role': 'assistant', 'content': first['answer']},
                                                {'role': 'user', 'content': followup}])
        self.assertEqual(messages[2]['input'], [{'role': 'user', 'content': next_topic}])
        self.assertEqual(messages[3]['input'], [{'role': 'user', 'content': next_topic},
                                                {'role': 'assistant', 'content': 'Непрерывность функции.'},
                                                {'role': 'user', 'content': 'А почему?'}])
        self.assertNotIn('previous_user_question', messages[3]['instructions'])
        self.assertEqual(len(messages), 5)
        self.assertIn('Пришли нужный шаг', clarify['answer'])

    async def test_private_tool_answer_without_citations_cannot_be_replayed(self):
        self.db.academic.study_attempt(101, 'C++', 'Указатели', 'practice', 'Личная ошибка про указатель')
        requests = []
        def provider(request):
            data = json.loads(request.content)
            requests.append(data)
            if len(requests) == 1:
                output = [{'type': 'function_call', 'name': 'study_attempts', 'call_id': '1',
                           'arguments': json.dumps({'course': 'cpp', 'query': 'указатели'}, ensure_ascii=False)}]
            else:
                answer = 'Скрытая деталь прежнего ответа' if len(requests) == 2 else 'Уточни шаг.'
                output = [{'type': 'message', 'content': [{'type': 'output_text', 'text': answer}]}]
            return httpx.Response(200, json={'status': 'completed', 'output': output})
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            self.chat.ai = StudentAI(client, self.db.connection, 'fixture')
            first = await self.ask('Объясни типичные ошибки при работе с указателями C++')
            self.assertEqual(first['sources'], [])
            self.assertIn('Личная ошибка', requests[1]['input'][-1]['output'])
            await self.ask('Поясни второй шаг', first['conversation_id'])
        self.assertEqual(len(requests), 3)
        followup = json.dumps(requests[2], ensure_ascii=False)
        self.assertNotIn('Скрытая деталь', followup)
        self.assertNotIn('Личная ошибка', followup)

    async def test_parameterized_calls_compose_and_read_only_relevant_material(self):
        self.db.academic.study_attempt(101, 'C++', 'Указатели', 'practice', 'Время жизни объекта')
        self.db.academic.save_material(101, 'Конспект', 'C++', 'Объект существует до выхода из блока', 1, None)
        self.db.academic.save_material(102, 'Конспект', 'C++', 'Скрытая запись другого студента', 2, None)
        requests = []
        def respond(request):
            data = json.loads(request.content)
            requests.append(data)
            step = len(requests)
            if step <= 2:
                name, query = ('study_attempts', 'указатели') if step == 1 else ('find_materials', 'объект')
                output = [{'type': 'function_call', 'name': name, 'call_id': str(step),
                           'arguments': json.dumps(dict(query=query, course='cpp'))}]
            else:
                output = [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'Проверь время жизни объекта.'}]}]
            return httpx.Response(200, json={'status':'completed','output':output})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.chat.ai = StudentAI(client, self.db.connection, 'fixture')
            result = await self.ask('Помоги подготовиться к C++ с учётом моей ошибки')
        self.assertEqual(len(requests), 3)
        self.assertIn('Время жизни объекта', requests[1]['input'][-1]['output'])
        self.assertIn('выхода из блока', requests[2]['input'][-1]['output'])
        self.assertNotIn('Скрытая запись', json.dumps(requests, ensure_ascii=False))
        self.assertTrue(result['sources'][0]['material_id'])

    async def test_public_turn_excludes_old_score_and_private_tools(self):
        self.db.academic.save_material(101, 'Личный', 'C++', 'PrivateLine', None, None)
        self.db.save_wiki_reference('cpp', [dict(title='Grading system', text='Критерии курса',
                                               url='https://example.test/wiki#grading')], 'https://example.test/wiki', None)
        first = await self.ask('Мои оценки по C++?')
        observed = {}
        async def capture(question, tools, detailed, **kwargs):
            observed.update(question=question, tools=tools, detailed=detailed)
            self.assertNotIn('PrivateLine', str(kwargs))
            return 'Критерии курса'
        self.chat.ai = SimpleNamespace(answer=capture, extraction_model='model', reasoning_model='model')
        await self.ask('А как считается итог?', first['conversation_id'], reasoning=True)
        self.assertEqual(observed['tools'], {})
        self.assertFalse(observed['detailed'])
        self.assertIn('Критерии курса', observed['question'])
        self.assertNotIn('PrivateLine', observed['question'])

    async def test_repeat_tool_reads_once_per_turn_and_local_answer_ends_turn(self):
        reads, requests = [], []
        def read():
            reads.append(True)
            return {'score': 3}
        def provider(request):
            requests.append(request)
            if len(requests) != 3:
                output = [{'type': 'function_call', 'name': 'lookup', 'arguments': '{}', 'call_id': str(len(requests))}]
            else:
                output = [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'Готово.'}]}]
            return httpx.Response(200, json={'status': 'completed', 'output': output})
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            ai = StudentAI(client, self.db.connection, 'fixture')
            tools = {'lookup': ReadTool('Ведомость', {}, read)}
            self.assertEqual(await ai.answer('Мой балл?', tools), 'Готово.')
            self.assertEqual((len(requests), len(reads)), (3, 1))
            await ai.answer('А сейчас?', tools, local_complete=lambda: True)
            self.assertEqual((len(requests), len(reads)), (4, 2))

    async def test_budget_failure_returns_local_plan(self):
        self.chat.ai = SimpleNamespace(answer=AsyncMock(side_effect=SourceError('Достигнут месячный лимит AI')))
        with self.db.connection:
            self.db.academic.apply(101, 'r', dict(title='Задача на сегодня', subject='Курс', duration=20), 'Тест')
        result = await self.ask('С чего начать, если у меня есть 30 минут?')
        self.assertIn('Задача на сегодня', result['answer'])
        self.assertIn('20 мин', result['answer'])
        self.assertIsNone(result['model'])

    async def test_choosing_tasks_by_time_and_deadline_requires_feasible_durations(self):
        with self.db.connection:
            for name, duration, day in [('Короткая', 20, '25'), ('Длинная', 90, '23')]:
                self.db.academic.apply(101, name, dict(title=name, subject='C++', duration=duration,
                                                       deadline='2030-10-' + day), 'Тест')
        short = await self.ask('Что из заданий по C++ с ближайшим дедлайном сделать за 30 минут?')
        self.assertIn('Короткая', short['answer'])
        self.assertNotIn('Длинная', short['answer'])
        self.assertIn('20 мин', short['answer'])
        early = await self.ask('Какое задание по C++ выбрать по сроку сдачи?')
        self.assertIn('Длинная', early['answer'])
        self.assertNotIn('Короткая', early['answer'])

    def test_explicit_free_window_phrases(self):
        for text, expected in (('есть полчаса', 30), ('за полтора часа', 90), ('час с половиной', 90),
                               ('на 1 час 15 минут', 75), ('за два часа', 120), ('за час', 60),
                               ('сейчас', None), ('покажи расписание сейчас', None), ('за часами', None)):
            self.assertEqual(available_minutes(text), expected, text)

    def test_title_boundaries_and_declensions(self):
        phrase = 'Сравни Практикум и Тренировку по времени'
        self.assertTrue(mentions_title('Практикум', phrase))
        self.assertTrue(mentions_title('Тренировка', phrase))
        self.assertTrue(mentions_title('Презентация', 'Что сделать первым — проект или презентацию?'))
        self.assertFalse(mentions_title('HW 1', 'Когда сдавать HW 10?'))
        self.assertFalse(mentions_title('Lab', 'Labour economics'))
        self.assertFalse(mentions_title('', phrase))

    async def test_unlisted_personal_subjects_never_replace_a_requested_subject(self):
        with self.db.connection:
            for name, course in (('Пример', 'C++'), ('Слайды', 'Проектная работа')):
                self.db.academic.apply(101, name, dict(title=name, subject=course, deadline='2030-10-28'), 'Тест')
        cpp = await self.ask('Дедлайны по плюсам')
        self.assertIn('Пример', cpp['answer'])
        other = await self.ask('А дедлайны по проектной работе?', cpp['conversation_id'])
        self.assertIn('Слайды', other['answer'])
        self.assertNotIn('Пример', other['answer'])
        for q in ('А какие дедлайны по физике?', 'Какой ближайший срок сдачи по высшей математике?'):
            self.assertEqual((await self.ask(q, cpp['conversation_id']))['status'], 'insufficient', q)

    async def test_comparisons_follow_word_endings_and_exclusive_intervals(self):
        with self.db.connection:
            for name, duration in (('Презентация', 30), ('Практикум', 90), ('Тренировка', 20)):
                self.db.academic.apply(101, name, dict(title=name, subject='C++', duration=duration), 'Тест')
        short = await self.ask('Что успеть быстрее, Практикум или Тренировку?')
        self.assertIn('Тренировка', short['answer'])
        self.assertNotIn('Практикум', short['answer'])
        both = await self.ask('Сравни Практикум и Презентацию по времени')
        self.assertIn('Презентация', both['answer'])
        self.assertIn('Практикум', both['answer'])
        self.assertNotIn('Тренировка', both['answer'])
        strict = await self.ask('Какая задача займет меньше 20 минут?')
        self.assertEqual(strict['status'], 'insufficient')

    async def test_priority_uses_time_or_due_date_and_ignores_completed_items(self):
        with self.db.connection:
            for title, duration, day in [('Fast', 10, '2030-10-10'), ('Urgent', 25, '2030-10-01'),
                                         ('Long', 32, '2030-09-20'), ('Done', 5, '2030-09-19')]:
                self.db.academic.apply(101, title, dict(title=title, subject='C++', deadline=day,
                                                        duration=duration), 'Тест')
        self.db.academic.set_done(101, 'Done', True)
        first = await self.ask('За что взяться сначала, если у меня есть полчаса?')
        self.assertIn('Urgent', first['answer'])
        self.assertNotIn('Long', first['answer'])
        second = await self.ask('А какая работа самая быстрая?', first['conversation_id'])
        self.assertIn('Fast', second['answer'])
        self.assertNotIn('Done', second['answer'])
        self.assertNotIn('Urgent', second['answer'])

    async def test_offline_preparation_finds_a_note_for_the_recent_mistake(self):
        self.db.academic.save_material(101, 'Область видимости', 'C++', 'Время жизни объекта ограничено блоком', 9, None)
        self.db.academic.save_material(101, 'Лабораторная', 'C++', 'Задача про сортировку', 11, None)
        self.db.academic.study_attempt(101, 'C++', 'Указатели', 'practice', 'Перепутал время жизни объекта')
        self.db.academic.study_attempt(102, 'C++', 'Указатели', 'practice', 'Скрытая запись')
        result = await self.ask('Помоги подготовиться к C++ с учётом моей ошибки')
        self.assertIn('Перепутал время жизни', result['answer'])
        self.assertIn('Область видимости', result['answer'])
        self.assertNotIn('Лабораторная', result['answer'])
        self.assertNotIn('Скрытая запись', result['answer'])
        self.assertEqual(result['model_calls'], 0)
