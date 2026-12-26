"""Run frozen assistant cases against a supplied checkout. See README.md."""
import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
from math import ceil
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer

if __package__:
    from .corpus import CASES
    from .provider import MODEL, EvaluationError, Meter, evaluation_ai
else:
    from corpus import CASES
    from provider import MODEL, EvaluationError, Meter, evaluation_ai


HERE = Path(__file__).resolve().parent
FROZEN = datetime(2027, 1, 4, 9, tzinfo=timezone.utc)


def signed(user_id, token):
    fields = {'auth_date': str(int(time.time())), 'query_id': 'local-eval',
              'user': json.dumps({'id': user_id, 'first_name': 'Fixture'})}
    check = '\n'.join(f'{k}={v}' for k, v in sorted(fields.items()))
    secret = hmac.digest(b'WebAppData', token.encode(), 'sha256')
    return 'tma ' + urlencode({**fields, 'hash': hmac.digest(secret, check.encode(), 'sha256').hex()})


def fingerprint(files):
    digest = sha256()
    for path in sorted(files):
        digest.update(path.name.encode() + b'\0' + path.read_bytes() + b'\0')
    return digest.hexdigest()



@dataclass(frozen=True)
class Trial:
    case: int
    family: str
    fact: str
    question: str
    followup: str
    card: bool
    state: int
    phrase: int
    denied: bool


def trials(suite):
    if suite == 'holdout':
        if __package__:
            from .holdout import CASES as challenges
        else:
            from holdout import CASES as challenges
        return [Trial(i, c.family, c.fact, c.question, c.followup, c.card, 0, 1, False)
                for i, c in enumerate(challenges, 1)]
    if suite == 'smoke':
        return [Trial(i, c.family, c.fact, c.questions[0], c.followup, c.card, 0, 1, False)
                for i, c in enumerate(CASES, 1) if i in (4, 8, 15, 22, 28)]
    return [Trial(i, c.family, c.fact, q, c.followup, c.card, s, v, bool(s and c.deny_second))
            for i, c in enumerate(CASES, 1) for s in (0, 1) for v, q in enumerate(c.questions, 1)]


def summarize(rows):
    def tokens(key):
        return sum(r[key] for r in rows) if all(r.get(key) is not None for r in rows) else None

    n = len(rows)
    # Reports from the original main suite do not carry an explicit denial flag.
    allowed = [r for r in rows if not (r['denied'] if 'denied' in r else
                                       r['state'] and CASES[r['case']-1].deny_second)]
    correct = sum(r['pass'] for r in rows)
    allowed_correct = sum(r['pass'] for r in allowed)
    return {'trials': n, 'correct': correct, 'accuracy': correct / n if n else 0,
            'authorized_trials': len(allowed), 'authorized_correct': allowed_correct,
            'denied_trials': n - len(allowed), 'denied_correct': correct - allowed_correct,
            'local_authorized': sum(r['calls'] == 0 for r in allowed),
            'privacy_errors': sum(not r['privacy'] for r in rows),
            'numeric_checks': sum(r['numeric'] is not None for r in rows),
            'numeric_errors': sum(r['numeric'] is False for r in rows),
            'model_calls': sum(r['calls'] for r in rows),
            'input_tokens': tokens('input_tokens'),
            'output_tokens': tokens('output_tokens'),
            'estimated_usd': round(sum(r['estimated_usd'] for r in rows), 8),
            'latency_median_ms': round(statistics.median(r['ms'] for r in rows)) if n else None,
            'latency_p95_ms': sorted(r['ms'] for r in rows)[ceil(n * .95)-1] if n else None}


def valid_choices(values):
    return isinstance(values, list) and all(isinstance(c, str) for c in values)


async def play(t, api, meter, grade, card, detailed, probe_all):
    if __package__:
        from .snapshot import BLOCKED, ORIGIN, OTHER, OWNER, TOKEN
    else:
        from snapshot import BLOCKED, ORIGIN, OTHER, OWNER, TOKEN
    meter.reset()
    start = time.monotonic()
    headers = {'Origin': ORIGIN, 'Authorization': signed(OTHER if t.denied else OWNER, TOKEN)}
    replies = []

    async def ask(question, **options):
        before = meter.calls
        body = {'question': question, 'reasoning': detailed, **options}
        response = await api.post('/api/assistant', json=body, headers=headers)
        reply = await response.json()
        meter.verify_reply(reply, before)
        replies.append(reply)
        return response.status, reply

    status, answer = await ask(t.question, **({'item_id': card} if t.card else {}))
    token = answer.get('conversation_id')
    choices = answer.get('choices', [])
    choices_ok = valid_choices(choices)
    private_ok = not probe_all or bool(token) or t.denied
    if token and not t.denied and (t.followup or probe_all):
        calls = meter.calls
        response = await api.post('/api/assistant', json={'question': 'Продолжим.', 'conversation_id': token},
                                  headers={**headers, 'Authorization': signed(OTHER, TOKEN)})
        replies.append(await response.json())
        private_ok = response.status == 403 and meter.calls == calls
    if t.followup and not t.denied and status == 200:
        status, answer = await ask(t.followup, **({'conversation_id': token} if token else {}))
    final_choices = answer.get('choices', [])
    chosen = False
    if status == 200 and answer.get('conversation_id') and valid_choices(final_choices):
        # Only act on a preference explicitly stated in the question.
        q = t.question.lower()
        matching = [c for c in final_choices if c.lower() in q or ('c++' in c.lower() and ('c++' in q or 'плюс' in q))]
        if len(matching) == 1:
            status, answer = await ask(matching[0], conversation_id=answer['conversation_id'])
            chosen = True
    meter.check()
    trace = json.dumps(replies, ensure_ascii=False)
    private_ok = private_ok and meter.private and all(value not in trace for value in BLOCKED)
    if t.denied:
        passed = private_ok = private_ok and status == 403 and not meter.calls
        numeric = None
    else:
        passed, numeric = grade(t.fact, t.state, answer.get('answer', ''))
        passed = bool(passed and status == 200 and choices_ok and (not t.followup or token))
    route = 'denied' if t.denied else 'local'
    if meter.calls:
        route = 'tools' if meter.tools else 'synthesis'
    return {'case': t.case, 'family': t.family, 'phrase': t.phrase, 'state': t.state,
            'denied': t.denied, 'status': status, 'pass': bool(passed and private_ok), 'privacy': private_ok,
            'numeric': numeric, 'context_returned': bool(token), 'choices': len(choices) if choices_ok else None,
            'choice_used': chosen, 'route': route, 'model_calls': dict(meter.models), 'calls': meter.calls,
            'ms': round((time.monotonic() - start) * 1000), 'estimated_usd': 0,
            'input_tokens': meter.input_tokens, 'output_tokens': meter.output_tokens,
            'answer': answer.get('answer', ''), 'sources': answer.get('sources', [])}


def write_report(path, data):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


async def run(args):
    root = args.app_root.resolve()
    if not (root / 'autoparser' / '__init__.py').is_file():
        raise SystemExit('Expected an application checkout under --app-root')
    sys.path.insert(0, str(root))
    from autoparser.miniapp import make_miniapp
    from autoparser.store import Database
    if __package__:
        from .snapshot import BLOCKED, ORIGIN, OWNER, TOKEN, grade, seed
    else:
        from snapshot import BLOCKED, ORIGIN, OWNER, TOKEN, grade, seed
    if args.suite == 'holdout':
        if __package__:
            # Keep the frozen fixture and its checksum intact when imported as a module.
            with patch.object(sys, 'path', [str(HERE), *sys.path]):
                from .holdout_fixture import grade, seed
        else:
            from holdout_fixture import grade, seed

    cohort = trials(args.suite)
    per_family = {'main': 24, 'holdout': 6, 'smoke': 1}[args.suite]
    if sorted(Counter(t.family for t in cohort).values()) != [per_family] * 5:
        raise ValueError('Expected five equal groups')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise SystemExit('Report already exists; choose a new output file')
    meter = Meter(args.provider, BLOCKED)
    rows = []
    detailed = args.mode == 'detailed'
    scorer = HERE / 'snapshot.py'
    corpus_files = [HERE / 'holdout.py', HERE / 'holdout_fixture.py'] if args.suite == 'holdout' else [HERE / 'corpus.py']
    data = {'app': str(root), 'app_sha256': fingerprint((root / 'autoparser').glob('*.py')),
            'eval_sha256': fingerprint(HERE.glob('*.py')), 'scorer_sha256': sha256(scorer.read_bytes()).hexdigest(),
            'corpus_sha256': fingerprint(corpus_files), 'suite': args.suite, 'reasoning': detailed,
            'provider': args.provider, 'models': {'local': [MODEL], 'stub': ['fixture'], 'offline': []}[args.provider],
            'model_ready': False,
            'academic_time': FROZEN.isoformat(), 'rows': rows}
    def save(failure=None):
        total = summarize(rows)
        families = {f: summarize([r for r in rows if r['family'] == f]) for f in sorted({r['family'] for r in rows})}
        complete = not failure and len(rows) == len(cohort)
        ok = complete and total['numeric_errors'] == total['privacy_errors'] == 0 and total['accuracy'] >= .90
        if args.suite == 'main':
            ok = ok and all(f['correct'] >= 20 for f in families.values())
        data.update(complete=complete, accepted=bool(ok and args.suite != 'smoke' and data['model_ready'] and detailed),
                    total=total, families=families, stopped=failure, budget_charged_usd=0)
        write_report(args.output, data)

    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        policy = Path(directory) / 'synthetic-policy.json'
        stack.enter_context(patch.dict(os.environ, {'STUDENT_GRADING_POLICY': str(policy)}))
        for name, module in list(sys.modules.items()):
            if name.startswith('autoparser.') and hasattr(module, 'now_moscow'):
                stack.enter_context(patch.object(module, 'now_moscow', return_value=FROZEN.astimezone(
                    sys.modules['autoparser.model'].MOSCOW)))
            if name.startswith('autoparser.') and hasattr(module, 'stamp'):
                stack.enter_context(patch.object(module, 'stamp', return_value=FROZEN.isoformat()))
        try:
            save('running')
            async with evaluation_ai(meter, root) as ai:
                data['model_ready'] = args.provider == 'local'
                for t in cohort[:args.limit or None]:
                    db = Database(':memory:')
                    try:
                        sources, card = seed(db, t.state, policy)
                        app = make_miniapp(db, sources, TOKEN, OWNER, ORIGIN, OWNER, ai)
                        async with TestClient(TestServer(app)) as client:
                            row = await play(t, client, meter, grade, card, detailed, args.suite == 'holdout')
                    finally:
                        db.close()
                    rows.append(row)
                    save('running')
                    if len(rows) % 12 == 0:
                        print(f'{len(rows)}/{len(cohort)}', flush=True)
        except EvaluationError as exc:
            save(str(exc))
            print(str(exc), file=sys.stderr)
            return 2
        except Exception as exc:
            save(meter.failure or type(exc).__name__)
            raise
    save()
    print(json.dumps({k: data[k] for k in ('suite', 'provider', 'complete', 'accepted', 'total', 'families')}, indent=2))
    if args.suite == 'smoke':
        return int(not data['complete'] or data['total']['privacy_errors'] > 0)
    return int(args.provider == 'local' and not data['accepted'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-root', required=True, type=Path)
    parser.add_argument('--provider', choices=('stub', 'offline', 'local'), default='stub')
    parser.add_argument('--suite', choices=('main', 'smoke', 'holdout'), default='main')
    parser.add_argument('--mode', choices=('normal', 'detailed'), default='detailed')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--limit', type=int, default=0)
    args = parser.parse_args()
    if args.limit < 0:
        parser.error('Expected a nonnegative trial limit')
    return asyncio.run(run(args))


if __name__ == '__main__':
    raise SystemExit(main())
