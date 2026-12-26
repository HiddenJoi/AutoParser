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
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp.test_utils import TestClient, TestServer
from dotenv import dotenv_values

if __package__:
    from .provider import MODEL, EvaluationError, Meter, evaluation_ai
else:
    from provider import MODEL, EvaluationError, Meter, evaluation_ai

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from autoparser.catalog import GROUPS
from autoparser.config import configured_path, database_path, load_sources
from autoparser.hse_api import make_study_api
from autoparser.documents import clean_text
from autoparser.model import MOSCOW, normalize, now_moscow, stamp
from autoparser.store import Database
from autoparser.study_data import SMART, recent

QUESTIONS = HERE / 'pad_questions.json'


def check_private_snapshot(db, uid, question, payload):
    """Compare personal records in memory. Never serialize the records or their links."""
    snapshot = db.study.snapshot(SMART, uid)
    if not snapshot or snapshot['error'] or not recent(snapshot['checked'], 24):
        return False
    courses = snapshot['body']['courses']
    answer, links = payload['answer'], {r.get('url') for r in payload['sources']}
    if 'записан' in question:
        return (bool(courses) and f'({len(courses)})' in answer
                and Counter(answer.splitlines()[1:]) == Counter(c['title'] for c in courses))
    if 'дедлайн' in question:
        events = [e for e in snapshot['body']['events']
                  if e['due'] and datetime.fromisoformat(e['time']) >= now_moscow()]
        events.sort(key=lambda e: datetime.fromisoformat(e['time']))
        expected = events[:15]
        return (bool(events) and len(answer.splitlines()) == len(expected)
                and links == {e['url'] for e in expected}
                and all(e['title'] in line and e['subject'] in line
                        and datetime.fromisoformat(e['time']).astimezone(MOSCOW).strftime('%d.%m.%Y, %H:%M') in line
                        for e, line in zip(expected, answer.splitlines())))
    kinds = {'quiz'} if 'тесты' in question else {'book', 'page', 'url', 'resource', 'folder'}
    items = [(c, a) for c in courses if not c.get('stale') for a in c['activities'] if a['kind'] in kinds]
    if len(items) > 20:
        counts = Counter(c['id'] for c, _ in items)
        return (links == {c['url'] for c, _ in items} and str(len(items)) in answer
                and all(f"{c['title']} · {counts[c['id']]}" in answer for c, _ in items))
    return (bool(items) and links == {a['url'] for _, a in items}
            and all(a['title'] in answer and c['title'] in answer for c, a in items))


def check_file_pages(db, uid, payload):
    """Look up every cited file and check that each quoted passage occurs on its cited page."""
    for ref in payload['sources']:
        if not (identity := ref.get('document_id')):
            continue
        doc = db.study.document(uid, identity)
        if not doc or doc['error'] or doc['url'] != ref.get('url'):
            return False
        if not (page := ref.get('page')):
            continue
        marker = f"{doc['title']} · стр. {page}"
        if marker in payload['answer']:
            excerpt = payload['answer'].split(marker, 1)[1].partition('\n')[2].split('\n\n', 1)[0]
        elif quote := re.search(rf'стр\. {page} [^«\n]+«([^»\n]+)»', payload['answer']):
            excerpt = quote[1]
        else:
            return False
        text = normalize(excerpt).rstrip('…')
        passages = db.study.search(uid, (), identities=[identity], page=page, group=ref.get('group') or '262',
                                   filename=ref.get('filename'), limit=100)
        if not text or not any(text in normalize(clean_text(r['text'])) for r in passages):
            return False
    return True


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


def evaluate(case, payload, verified=True):
    topic, question, patterns, origin = case
    answered = payload['status'] in ('answered', 'partial')
    matches = all(re.search(pattern, payload['answer'], re.I) for pattern in patterns)
    link = any(re.search(origin, ref.get('url') or '', re.I) for ref in payload['sources'])
    acceptable = bool(patterns and matches and link and answered and verified)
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
                model_calls=sum(row['calls'] for row in rows),
                reserved=sum(bool(row['reserved']) for row in rows),
                max_usd=max(row['cost_usd'] for row in rows),
                total_usd=round(sum(row['cost_usd'] for row in rows), 6))


async def check(db, sources, uid, ai, show=False, questions=QUESTIONS, *, meter=None):
    if not db.user(uid) or db.user(uid)['audience'] != '262-1':
        raise SystemExit('This fixed evaluation requires the 262-1 fixture or owner snapshot.')
    raw = questions.read_bytes()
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
            before = meter.calls if meter else 0
            result = await client.post('/api/assistant', headers=headers, json={'question': question})
            if result.status != 200:
                raise RuntimeError(f'Assistant HTTP {result.status}')
            payload = await result.json()
            if meter:
                meter.verify_reply(payload, before)
            return payload

        for i, case in enumerate(cases, 1):
            result = await ask(case[1])
            private = case[0] == 'SmartLMS'
            verified = not private or check_private_snapshot(db, uid, case[1], result)
            documents = [r for r in result['sources'] if r.get('document_id')]
            if documents and result['status'] in ('answered', 'partial'):
                verified &= check_file_pages(db, uid, result)
            expected = (case[0], case[1], reference_patterns(db, case), case[3])
            rows.append({'id': i, **evaluate(expected, result, verified)})
            public = not private and not isinstance(case[2], dict) and all(
                (urlsplit(r.get('url') or '').hostname or '') not in ('edu.hse.ru', 'saml.hse.ru')
                for r in result['sources']) and all(
                    (db.study.document(uid, ref['document_id']) or {}).get('owner') == 0 for ref in documents)
            if show and public and questions.resolve() in (QUESTIONS.resolve(), (HERE / 'pad_extended.json').resolve()):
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
    return dict(checked_at=stamp(), provider='local' if ai else 'offline', model=MODEL if ai else None,
                questions=questions.name,
                questions_sha256=hashlib.sha256(raw).hexdigest(),
                total=total, topics=topics, groups=groups, unauthorized_http=denied.status,
                meets_automated_checks=(total['coverage_pct'] > 85 and not total['unsupported']
                                         and total['max_usd'] == 0 and not total['reserved']
                                         and (ai is not None or not total['model_calls'])
                                         and all(g['passed'] for g in groups.values())),
                rows=rows)


def snapshot_copy(path=None):
    """Keep evaluation traffic and conversation state out of the owner's database."""
    config = dotenv_values(HERE.parent / '.env', interpolate=False)
    for key in ('AUTOPARSER_DB', 'AUTOPARSER_SOURCES', 'TELEGRAM_OWNER_ID', 'HSE_SEMANTIC',
                'HSE_MODEL_DIR', 'STUDENT_GRADING_POLICY'):
        if config.get(key) is not None:
            os.environ.setdefault(key, config[key])
    path = (path or database_path()).resolve()
    if not path.is_file():
        raise SystemExit('Run study-sync first.')
    db = Database(':memory:')
    raw = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        raw.backup(db.connection)
    finally:
        raw.close()
    return db, load_sources(configured_path(), include_pad=True), int(os.environ['TELEGRAM_OWNER_ID'])


async def main(args):
    db, sources, uid = snapshot_copy(args.database)
    try:
        meter = Meter('local' if args.live else 'offline')
        async with evaluation_ai(meter) as ai:
            report = await check(db, sources, uid, ai, args.show_public, args.questions, meter=meter)
    except EvaluationError as exc:
        raise SystemExit(str(exc)) from None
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
    cli.add_argument('--questions', type=Path, default=QUESTIONS)
    cli.add_argument('--show-public', action='store_true')
    cli.add_argument('--live', action='store_true', help='Use local Qwen3 4B Instruct on the read-only snapshot')
    raise SystemExit(asyncio.run(main(cli.parse_args())))
