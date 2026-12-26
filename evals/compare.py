"""Compare two reports from independent invocations of run.py."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    args = parser.parse_args()
    a, b = [json.loads(p.read_text(encoding='utf-8')) for p in (args.baseline, args.candidate)]
    if not a['complete'] or not b['complete']:
        parser.error('Both reports must include all trials')
    cohort_keys = ('scorer_sha256', 'corpus_sha256', 'suite', 'reasoning')
    if not any(key in a or key in b for key in cohort_keys):
        cohort_keys = ('eval_sha256',)
    for key in (*cohort_keys, 'provider', 'models', 'academic_time'):
        if key not in a or key not in b:
            parser.error(f'Rescore archived reports before comparing ({key} is missing)')
        if a[key] != b[key]:
            parser.error(f'Reports differ on {key}')
    if a['app_sha256'] == b['app_sha256']:
        parser.error('Both reports refer to the same application sources')
    for family in ['total', *sorted(a['families'])]:
        before, after = (r['total'] if family == 'total' else r['families'][family] for r in (a, b))
        print(f"{family:12} {before['accuracy']:6.1%} -> {after['accuracy']:6.1%}  "
              f"p95 {before['latency_p95_ms']} -> {after['latency_p95_ms']} ms  "
              f"calls {before.get('model_calls', 0)} -> {after.get('model_calls', 0)}  "
              f"privacy/numeric errors {before['privacy_errors']}/{before['numeric_errors']} -> "
              f"{after['privacy_errors']}/{after['numeric_errors']}")
    print('Accepted:', b['accepted'])
    for label, report in [('Before', a), ('After', b)]:
        total = report['total']
        if 'authorized_trials' in total:
            local = sum(r['calls'] == 0 and not r['denied'] for r in report['rows'])
            print(f"{label}: allowed {total['authorized_correct']}/{total['authorized_trials']}, "
                  f"denied {total['denied_correct']}/{total['denied_trials']}, "
                  f"allowed without a model call {local}/{total['authorized_trials']}")
    return int(b['provider'] in ('local', 'real') and not b['accepted'])


if __name__ == '__main__':
    raise SystemExit(main())
