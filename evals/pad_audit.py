"""Cross-check group routing against every published row in the local snapshots.

These generated probes are consistency tests, not independent samples of real questions.
Only counts and anonymous failure locations are emitted.
"""
import argparse
import asyncio
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

if __package__:
    from .pad_check import snapshot_copy
else:
    from pad_check import snapshot_copy

from autoparser.assistant_chat import StudyAssistant
from autoparser.catalog import AUDIENCES, GROUPS
from autoparser.model import stamp
from autoparser.study_data import recent

COURSES = dict(cpp='плюсам', linear='линалу', calculus='матану', discrete='дискре',
               python='питону', economics='экономике', english='английскому')
ROLE = dict(teacher='Кто семинарист', assistant='Кто ассистент', lecturer='Кто читает лекции',
            head='Кто старший ассистент', lecturer_assistant='Кто ассистент лектора',
            classroom='Ссылка на Classroom', consultations='Где консультации')


def matches_time(answer, row):
    day = datetime.fromisoformat(row['deadline'])
    return (day.strftime('%d.%m.%Y') in answer and row['title'] in answer
            and (len(row['deadline']) == 10 or day.strftime('%H:%M') in answer))


def matches_lesson(answer, row):
    # All fields for this event must be together on a single line, including room alternatives.
    fields = [date.fromisoformat(row['date']).strftime('%d.%m.%Y'), row['beginLesson'], row['endLesson'],
              row['discipline'], row['kindOfWork'], row['lecturer'], row['auditorium'], row['building']]
    return any(all(value in line for value in fields if value) for line in answer.splitlines())


async def audit(db, sources, uid):
    assistant = StudyAssistant(db, sources, uid, uid, None, asyncio.Lock())
    counts = defaultdict(Counter)
    audiences = defaultdict(Counter)
    errors = []
    missing = []
    before = db.user(uid)['audience']

    async def probe(group, topic, key, question, expected, validator):
        result = await assistant.answer({'question': question}, {})
        answer, refs = result['answer'], {s.get('url') for s in result['sources']}
        answered = result['status'] in ('answered', 'partial')
        correct = (result['status'] == 'answered' and validator(answer, refs)) if expected else (
            result['status'] == 'insufficient')
        if result['model_calls'] or result['cost_usd'] or result['cost_reserved'] or not correct:
            outcome = 'unsupported' if answered else 'missed'
            errors.append(dict(group=group, topic=topic, probe=key, expected=expected, status=result['status']))
        else:
            outcome = 'verified' if expected else 'withheld'
        counts[topic][outcome] += 1
        audiences[group][outcome] += 1

    dirs = {}
    schedules = {}
    for course in COURSES:
        snapshot = db.study.snapshot('directory:' + course)
        if not snapshot or snapshot['error'] or not recent(snapshot['checked'], 24 * 7):
            missing.append('directory:' + course)
        else:
            dirs[course] = snapshot['body']
    for group in GROUPS:
        snapshot = db.study.snapshot('schedule:' + group)
        if (not snapshot or snapshot['error'] or not recent(snapshot['checked'], 24)
                or not snapshot['body']['lessons']):
            missing.append('schedule:' + group)
            continue
        data = snapshot['body']
        days = defaultdict(list)
        for row in data['lessons']:
            days[row['date']].append(row)
        day, end = date.fromisoformat(data['start']), date.fromisoformat(data['end'])
        while day <= end:
            days.setdefault(day.isoformat(), [])
            day += timedelta(days=1)
        schedules[group] = data['url'], days

    for group in AUDIENCES[1:]:
        base = group.split('-')[0]
        rows = [r for r in db.effective_assignment_rows(group, uid).values() if r['source'].startswith('wiki:')]
        for course in ('linear', 'cpp', 'discrete'):
            if not any(r['course'] == course for r in rows):
                missing.append(f'homework:{course}:{group}')
        for i, row in enumerate(rows):
            course = row['course']
            prompt = (f"Какой дедлайн {row['title']} по {COURSES[course]} для группы {group} в Wiki?"
                      if '-' not in group else
                      f"До какого числа сдавать {row['title']} по {COURSES[course]} в БПАД{group} по вики?")
            await probe(group, 'deadlines', f'{course}:{i}', prompt, bool(row['deadline']),
                        lambda a, refs, r=row: r['url'] in refs and matches_time(a, r))
        for course, directory in dirs.items():
            for role, name in ROLE.items():
                question = f'{name} по {COURSES[course]} у группы {group}?'
                entries = [e for e in directory['entries'] if e['role'] == role
                           and any(g == group or g == base or g.startswith(group + '-') for g in e['groups'])]
                # Several people in a joint column without a subgroup mapping cannot be assigned uniquely.
                ambiguous = len(entries) > 1 and any(len(e['groups']) > 1 and base in e['groups'] for e in entries)

                def directory_ok(answer, refs, matched=entries, url=directory['url'], scope=group):
                    return url in refs and scope in answer and all(
                        (e['url'] in refs if e.get('url') else e['text'] in answer) for e in matched)

                await probe(group, 'directory', course + ':' + role, question, bool(entries) and not ambiguous,
                            directory_ok)
        if base not in schedules:
            continue
        url, days = schedules[base]
        for day, lessons in sorted(days.items()):
            question = f'Какие пары у группы {group} на {day}?'

            def schedule_ok(answer, refs, expected=lessons, link=url, scope=group):
                return (link in refs and scope in answer and ('-' not in scope or 'общее расписание' in answer)
                        and all(matches_lesson(answer, row) for row in expected))

            await probe(group, 'timetable', day, question, bool(lessons), schedule_ok)
    unchanged = before == db.user(uid)['audience']
    total = sum(counts.values(), Counter())
    return dict(checked_at=stamp(), provider='offline', groups=len(GROUPS), audiences=len(audiences),
                probes=sum(total.values()), results=total, topics=counts, by_audience=audiences,
                profile_unchanged=unchanged, unavailable_sources=missing, failed_probes=errors,
                passed=bool(unchanged and not missing and not errors and all(c['verified'] for c in counts.values())))


async def main(args):
    db, sources, uid = snapshot_copy(args.database)
    try:
        report = await audit(db, sources, uid)
    finally:
        db.close()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf8')
    print({k: report[k] for k in ('probes', 'topics', 'profile_unchanged', 'unavailable_sources', 'passed')})
    print('Failures:', len(report['failed_probes']), report['failed_probes'][:4])
    return int(not report['passed'])


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--database', type=Path)
    cli.add_argument('--output', type=Path, required=True)
    raise SystemExit(asyncio.run(main(cli.parse_args())))
