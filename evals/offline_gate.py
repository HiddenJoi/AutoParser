"""Content regression gate for the frozen synthetic assistant corpus, without inference."""
import asyncio
from argparse import Namespace
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from . import run, snapshot


ROOT = Path(__file__).resolve().parents[1]
# Normalize Git line endings so Windows and Linux test the same questions and facts.
FROZEN_FILES = {
    'corpus.py': 'b507708c049c20f29c8211003994bbf13bf5944e643445b6f06786ed883babf3',
    'snapshot.py': 'e1da8b2edbac387e31adda553d402b40aade071217658acfd4ba001ac9bb8b80',
}


def check_row(trial, row):
    """Recompute correctness from the actual response, even if the runner marked it passed."""
    if (row.get('case'), row.get('state'), row.get('phrase'), row.get('family')) != (
            trial.case, trial.state, trial.phrase, trial.family) or row.get('denied') is not trial.denied:
        return 'missing, repeated or unexpected trial'
    if row.get('privacy') is not True or any(key in json.dumps(row, ensure_ascii=False) for key in snapshot.BLOCKED):
        return 'privacy failure'
    if row.get('calls') != 0 or row.get('estimated_usd') != 0 or row.get('model_calls') != {}:
        return 'unexpected inference or cost'
    if trial.denied:
        if row.get('status') != 403 or row.get('answer') or row.get('sources'):
            return 'request from another account was not rejected cleanly'
    else:
        answer = row.get('answer')
        if row.get('status') != 200 or not isinstance(answer, str) or not answer.strip():
            return 'missing answer'
        if trial.followup and row.get('context_returned') is not True:
            return 'missing conversation context'
        correct, numeric = snapshot.grade(trial.fact, trial.state, answer)
        if numeric is False or row.get('numeric') is not numeric:
            return 'numeric conclusion failed'
        if not correct:
            return 'expected fact missing or incorrect'
    if row.get('pass') is not True:
        return 'runner rejected the response'


def failures(report):
    trials = run.trials('main')
    if (report.get('suite') != 'main' or report.get('provider') != 'offline'
            or report.get('reasoning') is not True or report.get('complete') is not True
            or report.get('stopped') or report.get('budget_charged_usd') != 0):
        return ['expected a complete detailed offline run']
    rows = report.get('rows', [])
    if len(rows) != len(trials) or len(trials) != 120:
        return ['expected exactly 120 trials']
    errors = []
    for trial, row in zip(trials, rows):
        error = check_row(trial, row)
        if error:
            errors.append(f'{trial.family} #{trial.case} state={trial.state} phrase={trial.phrase}: {error}')
    total = run.summarize(rows)
    if (total != report.get('total') or total['numeric_checks'] != 52 or total['denied_trials'] != 10
            or total['correct'] != 120):
        errors.append('expected 120/120, including 52 numeric conclusions and 10 access denials')
    return errors


async def main():
    for filename, expected in FROZEN_FILES.items():
        content = (ROOT / 'evals' / filename).read_text(encoding='utf-8')
        if sha256(content.encode()).hexdigest() != expected:
            raise SystemExit(f'Frozen evaluation changed: {filename}. Review the benchmark separately.')
    with TemporaryDirectory() as directory:
        output = Path(directory) / 'report.json'
        status = await run.run(Namespace(app_root=ROOT, provider='offline', suite='main',
                                         mode='detailed', output=output, limit=0))
        if status:
            return status
        errors = failures(json.loads(output.read_text(encoding='utf-8')))
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print('Offline answer regression passed: 120/120. No model was run.')
    return 0


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
