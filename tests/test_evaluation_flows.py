"""Regression checks for the local scoring pipeline. Only synthetic in-memory sources."""
import io
import json
import sys
import unittest
from argparse import Namespace
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from autoparser.config import Sources
from autoparser.store import Database
from autoparser.student_ai import StudentAI
from evals import compare, pad_audit, pad_check, rescore, run, run_pad
from evals.provider import MODEL, FixtureRuntime

ROOT = Path(__file__).resolve().parents[1]


class Evaluations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(91, '262-1')

    def test_staff_checks_require_the_matching_local_directory_entry(self):
        rule = {'course': 'cpp', 'group': '267-1', 'role': 'teacher'}
        case = ['Directory', 'Question', rule, 'example.test']
        record = {'groups': ['267-1'], 'role': 'teacher', 'text': 'A. Example'}
        fixture = {'error': None, 'body': {'entries': [record]}}
        with patch.object(self.db.study, 'snapshot', return_value=fixture):
            patterns = pad_check.reference_patterns(self.db, case)
            self.assertEqual(len(patterns), 2)
            self.assertRegex('A. Example', patterns[0])
            self.assertNotRegex('AX Example', patterns[0])
            rule['group'] = '266'
            self.assertNotRegex('A. Example', pad_check.reference_patterns(self.db, case)[0])

    def test_scoring_covers_source_precision_and_abstention(self):
        question = ['Тема', 'Вопрос', ['предел'], r'example\.org']
        payload = dict(status='answered', answer='Предел определён.', sources=[dict(url='https://example.org/1')],
                       cost_usd=0, model_calls=0, cost_reserved=False)
        good = pad_check.evaluate(question, payload)
        unverified = pad_check.evaluate(question, payload, verified=False)
        unclear = pad_check.evaluate(question, dict(payload, status='partial', retrieval_model='local'))
        withheld = pad_check.evaluate(['Тема', 'Пусто', [], ''], dict(payload, status='insufficient', sources=[]))
        summary = pad_check.stats([good, unverified, unclear, withheld])
        self.assertEqual((summary['passed'], summary['unsupported'], summary['abstained']), (3, 1, 1))
        self.assertEqual((summary['coverage_pct'], summary['including_partial_pct']), (25, 50))
        self.assertEqual(summary['neural_search'], 1)
        self.assertIsNone(pad_check.stats([withheld])['unsupported_pct'])
        self.assertFalse(pad_check.check_private_snapshot(self.db, 91, 'Курсы', payload))

    def test_file_citation_must_match_text_url_filename_and_page(self):
        url = 'https://example.org/book'
        doc = self.db.study.register(0, 'wiki', 'cpp', 'Архив', url)
        self.db.study.index(doc, [('Лекция.pdf', 2, 'Порядок извлечения элементов'),
                                  ('Задачи.pdf', 2, 'Другое предложение')])
        ref = dict(url=url, document_id=doc, filename='Лекция.pdf', page=2)
        def verify(text, **overrides):
            return pad_check.check_file_pages(self.db, 91, dict(sources=[ref | overrides], answer=text))
        reply = 'Архив · стр. 2\nПорядок извлечения…'
        self.assertTrue(verify(reply))
        self.assertTrue(verify('На стр. 2 сказано «извлечения элементов»'))
        self.assertFalse(verify(reply, filename='Задачи.pdf'))
        self.assertFalse(verify(reply, url=url + '2'))
        self.assertFalse(verify(reply, page=1))
        self.assertFalse(verify('Архив · стр. 2\nИной текст'))
        self.assertFalse(verify(reply, document_id='unknown'))

    async def test_empty_snapshot_reports_unavailable_sources_without_touching_profile(self):
        report = await pad_audit.audit(self.db, Sources(), 91)
        self.assertFalse(report['passed'])
        self.assertTrue(report['profile_unchanged'])
        self.assertTrue(report['unavailable_sources'])
        self.assertEqual(self.db.user(91)['audience'], '262-1')
        public = run_pad.aggregate_sources(self.db, 91)
        self.assertFalse(public['lms_available'])
        self.assertEqual(public['public_vectors'], 0)
        run_pad.save(self.directory, 'counts.json', public)
        self.assertEqual(json.loads((self.directory / 'counts.json').read_text(encoding='utf8')), public)

    def test_calendar_requires_all_fields_on_same_line(self):
        row = dict(date='2027-01-11', beginLesson='10:00', endLesson='11:20', discipline='Анализ',
                   kindOfWork='Лекция', lecturer='Преподаватель', auditorium='221', building='Б')
        line = '11.01.2027 10:00–11:20 Анализ Лекция Преподаватель 221 Б'
        self.assertTrue(pad_audit.matches_lesson(line, row))
        self.assertFalse(pad_audit.matches_lesson(line.replace(' 221', '\n221'), row))
        self.assertTrue(pad_audit.matches_time(line, dict(deadline='2027-01-11', title='Анализ')))
        self.assertFalse(pad_audit.matches_time(line, dict(deadline='2027-01-11T13:00', title='Анализ')))

    async def test_synthetic_runner_has_no_model_spending_and_does_not_overwrite_results(self):
        with patch.object(sys, 'path', sys.path.copy()), redirect_stdout(io.StringIO()):
            for suite in ['smoke', 'holdout']:
                args = Namespace(suite=suite, app_root=ROOT, provider='offline', output=self.directory / (suite + '.json'),
                                 mode='normal', limit=0 if suite == 'smoke' else 2)
                code = await run.run(args)
                result = json.loads(args.output.read_text(encoding='utf8'))
                self.assertEqual(code, 0)
                self.assertFalse(result['accepted'])
                self.assertEqual(result['complete'], suite == 'smoke')
                self.assertEqual(result['total']['privacy_errors'], 0)
                self.assertEqual(result['total']['model_calls'], 0)
                self.assertEqual(result['budget_charged_usd'], 0)
                self.assertEqual(result['models'], [])
                self.assertFalse(result['model_ready'])
                with self.assertRaisesRegex(SystemExit, 'already exists'):
                    await run.run(args)

    async def test_stub_and_simulated_local_runs_are_distinguishable(self):
        runtime = FixtureRuntime()
        runtime.aclose = AsyncMock()
        with patch.object(sys, 'path', sys.path.copy()), redirect_stdout(io.StringIO()), \
                patch('evals.provider.local_settings', return_value={}), \
                patch.object(StudentAI, 'configured', return_value=StudentAI(runtime)) as configured:
            for provider in ('stub', 'local'):
                path = self.directory / (provider + '.json')
                args = Namespace(suite='smoke', app_root=ROOT, provider=provider, output=path, mode='detailed', limit=0)
                self.assertEqual(await run.run(args), 0)
                result = json.loads(path.read_text(encoding='utf8'))
                self.assertEqual(result['models'], [MODEL] if provider == 'local' else ['fixture'])
                self.assertEqual(result['model_ready'], provider == 'local')
                self.assertFalse(result['accepted'])
                self.assertEqual(result['total']['trials'], 5)
                self.assertEqual(result['total']['estimated_usd'], 0)
                self.assertEqual(result['total']['privacy_errors'], 0)
                self.assertEqual(result['total']['model_calls'], sum(row['calls'] for row in result['rows']))
                self.assertNotIn('messages', result['rows'][0])
            configured.assert_called_once_with(None, None)
            runtime.aclose.assert_awaited_once()

    async def test_broken_probe_marks_report_incomplete_without_private_diagnostics(self):
        runtime = FixtureRuntime()
        runtime.aclose = AsyncMock()
        runtime.complete = AsyncMock(side_effect=RuntimeError('sensitive-marker'))
        path = self.directory / 'interrupted.json'
        args = Namespace(suite='smoke', app_root=ROOT, provider='local', output=path, mode='normal', limit=0)
        with patch.object(sys, 'path', sys.path.copy()), redirect_stderr(io.StringIO()) as stderr, \
                patch('evals.provider.local_settings', return_value={}), \
                patch.object(StudentAI, 'configured', return_value=StudentAI(runtime)):
            self.assertEqual(await run.run(args), 2)
        raw = path.read_text(encoding='utf8')
        result = json.loads(raw)
        self.assertNotIn('sensitive-marker', raw + stderr.getvalue())
        self.assertFalse(result['model_ready'])
        self.assertFalse(result['complete'])
        self.assertFalse(result['accepted'])
        self.assertEqual(result['rows'], [])
        runtime.complete.assert_awaited_once()
        runtime.aclose.assert_awaited_once()

    async def test_pad_uses_synthetic_copy_and_omits_private_content_in_local_mode(self):
        path = self.directory / 'fixture.json'
        path.write_text(json.dumps([['Тема', 'Объясни что такое вектор', [], '']]), encoding='utf8')
        args = Namespace(live=True, database=None, questions=path, output=self.directory / 'out.json', show_public=True)
        runtime = FixtureRuntime()
        runtime.aclose = AsyncMock()
        with patch.object(pad_check, 'snapshot_copy', return_value=(self.db, Sources(), 91)), \
                patch('evals.provider.local_settings', return_value={}), \
                patch.object(StudentAI, 'configured', return_value=StudentAI(runtime)), \
                redirect_stdout(io.StringIO()) as output:
            # The intentionally empty timetable prevents acceptance of the synthetic snapshot.
            self.assertEqual(await pad_check.main(args), 1)
        report = json.loads(args.output.read_text(encoding='utf8'))
        self.assertEqual((report['provider'], report['model'], report['unauthorized_http']), ('local', MODEL, 401))
        self.assertEqual(report['total']['total_usd'], 0)
        self.assertNotIn('answer', report['rows'][0])
        self.assertNotIn('[fixture runtime]', output.getvalue())
        runtime.aclose.assert_awaited_once()

    async def test_pad_summary_uses_one_runtime_but_no_generation_in_group_audit(self):
        first = self.directory / 'pad_questions.json'
        second = self.directory / 'pad_extended.json'
        for path, topic in ((first, 'вектор'), (second, 'массив')):
            path.write_text(json.dumps([['Тема', 'Объясни что такое ' + topic, [], '']]), encoding='utf8')
        args = Namespace(live=True, database=None, output_dir=self.directory / 'summaries')
        runtime = FixtureRuntime()
        runtime.aclose = AsyncMock()
        with patch.object(run_pad, 'snapshot_copy', return_value=(self.db, Sources(), 91)), \
                patch.object(run_pad, 'QUESTIONS', first), patch.object(run_pad, 'HERE', self.directory), \
                patch('evals.provider.local_settings', return_value={}), redirect_stdout(io.StringIO()), \
                patch.object(StudentAI, 'configured', return_value=StudentAI(runtime)) as configured:
            self.assertEqual(await run_pad.main(args), 1)
        configured.assert_called_once_with(None, None)
        runtime.aclose.assert_awaited_once()
        summary = json.loads((args.output_dir / 'pad-summary.json').read_text(encoding='utf8'))
        groups = json.loads((args.output_dir / 'pad-groups.json').read_text(encoding='utf8'))
        self.assertEqual(summary['question_reports'], ['pad-qwen.json', 'pad-extended-qwen.json'])
        self.assertEqual(summary['total']['total'], 2)
        self.assertEqual(summary['total']['model_calls'], 2)
        self.assertEqual(summary['total']['total_usd'], 0)
        self.assertEqual(groups['provider'], 'offline')

    def test_replay_preserves_denials_and_comparison_rejects_mismatched_corpora(self):
        rows = [{'case': t.case, 'family': t.family, 'state': t.state, 'phrase': t.phrase,
                 'answer': '', 'pass': False, 'status': 403 if t.denied else 200, 'privacy': True,
                 'calls': 0, 'numeric': None, 'context_returned': False, 'choices': [], 'input_tokens': 0,
                 'output_tokens': 0, 'estimated_usd': 0, 'ms': 1} for t in run.trials('main')]
        self.assertEqual(len(rows), 120)
        original = dict(rows=rows, complete=True, total=run.summarize(rows), provider='offline', models=['local'],
                        academic_time='fixture', app_sha256='a', families={})
        replay = rescore.rescore(original)
        self.assertFalse(replay['accepted'])
        self.assertEqual(replay['total']['denied_correct'], replay['total']['denied_trials'])
        self.assertGreater(replay['total']['denied_trials'], 0)
        for data in (dict(complete=False), dict(rows=rows[:-1]), dict(rows=[rows[1], *rows[1:]]),
                     dict(rows=[dict(rows[0], family='other'), *rows[1:]])):
            with self.assertRaises(ValueError):
                rescore.rescore(original | data)
        first, second = self.directory / 'a.json', self.directory / 'b.json'
        run.write_report(first, replay)
        with patch.object(sys, 'argv', ['compare.py', str(first), str(second)]), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run.write_report(second, dict(replay, app_sha256='b'))
            self.assertEqual(compare.main(), 0)
            for changes in (dict(app_sha256='a'), dict(complete=False), dict(provider='stub'), dict(corpus_sha256='x')):
                run.write_report(second, dict(replay, app_sha256='b') | changes)
                with self.assertRaises(SystemExit):
                    compare.main()
