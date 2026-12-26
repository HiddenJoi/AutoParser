"""Replay fixed DSBA questions against a read-only copy of the current snapshots.

The public report deliberately omits answers, private URLs, credentials and student IDs.
"""
import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import httpx
from aiohttp.test_utils import TestClient, TestServer
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from autoparser.catalog import GROUPS
from autoparser.config import configured_path, database_path, load_sources
from autoparser.hse_api import make_study_api
from autoparser.model import stamp
from autoparser.store import Database
from autoparser.student_ai import StudentAI

QUESTIONS = HERE / 'pad_questions.json'


def reference_patterns(db, case):
    """Match staff against the local source without copying contact details into fixtures."""
    rule = case[2]
    if not isinstance(rule, dict):
        return rule
    source = 'pad:office' if 'office' in rule else 'directory:' + rule['course']
    snapshot = db.study.snapshot(source)
    if not snapshot or snapshot['error']:
        return [r'(?!)']
    data = snapshot['body']
    if 'office' in rule:
        roles = {'first_year': r'(?i)администратор', 'timetable': r'(?i)менеджер по расписанию'}
        expected = [s['text'] for s in data['sections']
                    if '@' in s['text'] and re.search(roles[rule['office']], s['text'])
                    and (rule['office'] != 'first_year'
                         or re.search(r'\b1\b', s['text'].casefold().partition('курс')[0]))]
    else:
        group = rule['group']
        expected = [row['text'] for row in data['entries'] if row['role'] == rule['role']
                    and any(g in (group, group.split('-')[0]) or g.startswith(group + '-')
                            for g in row['groups'])]
    if not expected or any(not text.strip() for text in expected):
        return [r'(?!)']
    if 'group' in rule:
        expected.append(rule['group'])
    return [r'\s+'.join(map(re.escape, text.split())) for text in expected]


def evaluate(case, payload):
    topic, question, patterns, origin = case
    answered = payload['status'] in ('answered', 'partial')
    matches = all(re.search(pattern, payload['answer'], re.I) for pattern in patterns)
    link = any(re.search(origin, ref.get('url') or '', re.I) for ref in payload['sources'])
    acceptable = bool(patterns and matches and link and answered)
    passed = acceptable if patterns else not answered
    return dict(topic=topic, question=question, answerable=bool(patterns), status=payload['status'],
                retrieval_model=payload.get('retrieval_model'),
                passed=passed, answered=answered, supported=acceptable, source_count=len(payload['sources']),
                cost_usd=payload['cost_usd'], calls=payload['model_calls'], reserved=payload['cost_reserved'])


def stats(rows):
    answered = sum(row['answered'] for row in rows)
    supported = sum(row['supported'] for row in rows)
    full = sum(row['supported'] and row['status'] == 'answered' for row in rows)
    return dict(total=len(rows), answered=answered, full_supported=full, supported=supported,
                unsupported=answered - supported, abstained=len(rows) - answered,
                neural_search=sum(bool(row['retrieval_model']) for row in rows),
                partial=sum(row['status'] == 'partial' for row in rows),
                passed=sum(row['passed'] for row in rows),
                coverage_pct=round(100 * full / len(rows), 2),
                including_partial_pct=round(100 * supported / len(rows), 2),
                unsupported_pct=round(100 * (answered - supported) / answered, 2) if answered else None,
                max_usd=max(row['cost_usd'] for row in rows),
                total_usd=round(sum(row['cost_usd'] for row in rows), 6))


async def check(db, sources, uid, ai, show=False):
    if not db.user(uid) or db.user(uid)['audience'] != '262-1':
        raise SystemExit('This fixed evaluation requires the 262-1 fixture or owner snapshot.')
    raw = QUESTIONS.read_bytes()
    cases = json.loads(raw)
    key = secrets.token_urlsafe(32)
    app = make_study_api(db, sources, uid, key, ai)
    headers = {'Authorization': 'Bearer ' + key}
    rows = []
    groups = {}
    async with TestClient(TestServer(app)) as client:
        denied = await client.get('/api/hse/courses')
        if denied.status != 401:
            raise RuntimeError('Expected unauthenticated request to be denied')

        async def ask(question):
            result = await client.post('/api/assistant', headers=headers, json={'question': question})
            if result.status != 200:
                raise RuntimeError(f'Assistant HTTP {result.status}')
            return await result.json()

        for i, case in enumerate(cases, 1):
            result = await ask(case[1])
            expected = (case[0], case[1], reference_patterns(db, case), case[3])
            rows.append({'id': i, **evaluate(expected, result)})
            if show and case[0] != 'SmartLMS':
                print(i, case[1], '\n', result['answer'], '\n')
        # Separate checks. Do not inflate question coverage with API and access tests.
        for group in GROUPS:
            res = await client.get('/api/hse/timetable?group=' + group, headers=headers)
            tt = await res.json()
            ok = res.status == 200 and tt['group'] == group and not tt['stale'] and bool(tt['lessons'])
            checks = []
            if ok:
                first = tt['lessons'][0]
                for suffix in ('', '-1', '-2'):
                    answer = await ask(f"Расписание группы {group}{suffix} на {first['date']}")
                    checks.append(group in answer['answer'] and first['beginLesson'] in answer['answer']
                                  and first['discipline'] in answer['answer'] and bool(answer['sources']))
            groups[group] = dict(lessons=len(tt.get('lessons', ())), passed=bool(ok and all(checks)))

    total = stats(rows)
    topics = {topic: stats([r for r in rows if r['topic'] == topic]) for topic in Counter(r['topic'] for r in rows)}
    return dict(checked_at=stamp(), provider='live' if ai else 'local', questions_sha256=hashlib.sha256(raw).hexdigest(),
                total=total, topics=topics, groups=groups, unauthorized_http=denied.status,
                meets_automated_checks=(total['coverage_pct'] > 85 and not total['unsupported']
                                         and total['max_usd'] <= .002 and all(g['passed'] for g in groups.values())),
                rows=rows)


async def main(args):
    load_dotenv(HERE.parent / '.env')
    path = (args.database or database_path()).resolve()
    if not path.is_file():
        raise SystemExit('Run study-sync first.')
    db = Database(':memory:')
    raw = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        raw.backup(db.connection)
    finally:
        raw.close()
    try:
        async with httpx.AsyncClient() as client:
            ai = StudentAI.configured(client, db.connection) if args.live else None
            if args.live and not ai:
                raise SystemExit('Missing STUDENT_AI_API_KEY')
            report = await check(db, load_sources(configured_path(), include_pad=True),
                                 int(os.environ['TELEGRAM_OWNER_ID']), ai, args.show_public)
    finally:
        db.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps({k: report[k] for k in ('provider', 'total', 'groups', 'meets_automated_checks')},
                     ensure_ascii=False, indent=2))
    print('Missed cases:', [r['id'] for r in report['rows'] if not r['passed']])
    return int(not report['meets_automated_checks'])


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--database', type=Path)
    cli.add_argument('--output', type=Path, required=True)
    cli.add_argument('--show-public', action='store_true')
    cli.add_argument('--live', action='store_true', help='Enable capped OpenAI requests on owner questions')
    raise SystemExit(asyncio.run(main(cli.parse_args())))
