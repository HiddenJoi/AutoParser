"""Reproduce the local DSBA acceptance checks on one consistent SQLite snapshot."""
import argparse
import asyncio
import json
from pathlib import Path

if __package__:
    from .pad_audit import audit
    from .pad_check import HERE, QUESTIONS, check, snapshot_copy, stats
    from .provider import MODEL, EvaluationError, Meter, evaluation_ai
else:
    from pad_audit import audit
    from pad_check import HERE, QUESTIONS, check, snapshot_copy, stats
    from provider import MODEL, EvaluationError, Meter, evaluation_ai

from autoparser.catalog import GROUPS
from autoparser.model import stamp
from autoparser.semantic import INDEX_VERSION
from autoparser.study_data import SMART


def aggregate_sources(db, uid):
    """Report public index counts only. Avoid private filenames, document URLs and cohort identifiers."""
    status = db.study.status(0)
    snapshot = db.study.snapshot(SMART, uid)
    schedule = [db.study.snapshot('schedule:' + group) for group in GROUPS]
    intervals = sorted({(s['body']['start'], s['body']['end']) for s in schedule if s and s['body']})
    vectors = db.connection.execute(
        'SELECT COUNT(*) FROM study_vector v JOIN study_document d ON d.id=v.document '
        'WHERE d.owner=0 AND d.error IS NULL AND v.version=?', (INDEX_VERSION,)).fetchone()[0]
    return dict(public_documents=status['documents'], public_vectors=vectors,
                programme_pages=sum(s['source'].startswith('pad:') and bool(s['checked']) and not s['error']
                                    for s in status['sources']),
                wiki_pages=sum(not s['stale'] for s in status['wiki']), timetable_windows=intervals,
                lms_available=bool(snapshot and snapshot['checked'] and not snapshot['error']))


def save(directory, filename, report):
    (directory / filename).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf8')


async def main(args):
    live = args.live
    suffix = 'qwen' if live else 'local'
    db, sources, uid = snapshot_copy(args.database)
    try:
        meter = Meter('local' if live else 'offline')
        async with evaluation_ai(meter) as ai:
            reports = {filename: await check(db, sources, uid, ai, questions=path, meter=meter)
                       for filename, path in ((f'pad-{suffix}.json', QUESTIONS),
                                              (f'pad-extended-{suffix}.json', HERE / 'pad_extended.json'))}
        groups = await audit(db, sources, uid)
        meta = aggregate_sources(db, uid)
    except EvaluationError as exc:
        raise SystemExit(str(exc)) from None
    finally:
        db.close()
    all_rows = [r for result in reports.values() for r in result['rows']]
    if len({r['question'].strip().casefold() for r in all_rows}) != len(all_rows):
        raise SystemExit('Repeated question in the two fixed lists')
    total = stats(all_rows)
    accepted = bool(groups['passed'] and total['coverage_pct'] > 85 and total['unsupported'] == 0
                    and total['max_usd'] == 0 and not total['reserved'] and all(r['passed'] for r in all_rows)
                    and all(report['meets_automated_checks'] for report in reports.values()))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for filename, report in reports.items():
        save(args.output_dir, filename, report)
    save(args.output_dir, 'pad-groups.json', groups)
    summary = dict(checked_at=stamp(), provider='local' if live else 'offline', model=MODEL if live else None,
                   total=total,
                   checks_by_group_passed=groups['passed'], group_probes=groups['probes'],
                   sources=meta, question_reports=list(reports), meets_automated_checks=accepted)
    save(args.output_dir, 'pad-summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not accepted:
        print('Missed:', [(r['questions'], [row['id'] for row in r['rows'] if not row['passed']])
                          for r in reports.values()])
    return int(not accepted)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--database', type=Path)
    cli.add_argument('--live', action='store_true', help='Use local Qwen3 4B Instruct for both question sets')
    cli.add_argument('--output-dir', type=Path, default=HERE.parent / '.test-data' / 'pad-results')
    raise SystemExit(asyncio.run(main(cli.parse_args())))
