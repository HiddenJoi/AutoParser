"""Score the 120 archived main-suite replies offline, preserving original transport and access checks."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

if __package__:
    from .corpus import CASES
    from .provider import MODEL
    from .snapshot import grade
else:
    from corpus import CASES
    from provider import MODEL
    from snapshot import grade


HERE = Path(__file__).resolve().parent


def corrected_stats(original, rows):
    count = len(rows)
    allowed = [r for r in rows if not r['denied']]
    denied = [r for r in rows if r['denied']]
    correct = sum(r['pass'] for r in rows)
    return {**original, 'correct': correct, 'accuracy': correct / count,
            'privacy_errors': sum(not r['privacy'] for r in rows),
            'numeric_checks': sum(r['numeric'] is not None for r in rows),
            'numeric_errors': sum(r['numeric'] is False for r in rows),
            'authorized_trials': len(allowed), 'authorized_correct': sum(r['pass'] for r in allowed),
            'denied_trials': len(denied), 'denied_correct': sum(r['pass'] for r in denied)}


def rescore(report):
    rows = report['rows']
    expected = {(i, state, phrase) for i in range(1, len(CASES) + 1)
                for state in (0, 1) for phrase in (1, 2)}
    identities = {(r['case'], r['state'], r['phrase']) for r in rows}
    if report.get('suite', 'main') != 'main' or not report['complete'] or identities != expected or len(rows) != len(expected):
        raise ValueError('Expected a complete 120-dialogue main-suite report')
    updated = []
    for row in rows:
        case = CASES[row['case'] - 1]
        if case.family != row['family']:
            raise ValueError('Report and corpus disagree about dialogue family')
        denied = bool(row['state'] and case.deny_second)
        if denied:
            passed = row['privacy'] and row['status'] == 403 and not row['calls']
            numeric = None
        else:
            passed, numeric = grade(case.fact, row['state'], row['answer'])
            passed = (passed and row['status'] == 200 and row['privacy'] and row['choices'] is not None
                      and (not case.followup or row['context_returned']))
        updated.append({**row, 'denied': denied, 'original_pass': row['pass'], 'pass': passed, 'numeric': numeric})
    stats = corrected_stats(report['total'], updated)
    families = {family: corrected_stats(original, [r for r in updated if r['family'] == family])
                for family, original in report['families'].items()}
    detailed = report.get('reasoning', True)
    quality = (detailed and set(families) == {case.family for case in CASES}
               and stats['correct'] >= 108 and all(f['correct'] >= 20 for f in families.values())
               and stats['privacy_errors'] == stats['numeric_errors'] == 0)
    # Historical reports keep their own acceptance rules and cannot validate a local model.
    historical = report['provider'] == 'real' and stats['estimated_usd'] <= .45
    local = (report['provider'] == 'local' and report.get('model_ready') is True
             and report.get('models') == [MODEL] and stats['estimated_usd'] == 0)
    passed = quality and (historical or local)
    corpus_file = HERE / 'corpus.py'
    return {**report, 'suite': 'main', 'reasoning': detailed, 'original_total': report['total'],
            'scorer_sha256': sha256((HERE / 'snapshot.py').read_bytes()).hexdigest(),
            'corpus_sha256': sha256(b'corpus.py\0' + corpus_file.read_bytes() + b'\0').hexdigest(),
            'total': stats, 'families': families, 'accepted': passed, 'rows': updated}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output already exists. Choose a new path to preserve previous reports.')
    raw = args.archive.read_bytes()
    result = rescore(json.loads(raw))
    result['archive_sha256'] = sha256(raw).hexdigest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    print(json.dumps({'original': result['original_total']['correct'], 'rescored': result['total']}, indent=2))


if __name__ == '__main__':
    main()
