from collections import Counter
from hashlib import blake2s

from .catalog import CATALOG
from .config import GradeSheet, Sources
from .model import deadline_label
from .profiles import grade_identity, grade_profiles, grade_signature
from .store import Database


def homework_items(database: Database, user_id: int, audience: str | None) -> list[dict]:
    items = [dict(subject=CATALOG[task.course][0], label=CATALOG[task.course][0], title=task.title, deadline=task.deadline,
                  deadline_label=deadline_label(task.deadline), url=task.url)
             for task in database.homework(audience, user_id)] if audience else []
    for task in database.personal_homework(user_id):
        deadline = task['deadline']
        label = task['label']
        subject = label.removesuffix(' · Таблица')
        items.append(dict(subject=subject, label=label, title=task['title'], deadline=deadline,
                          deadline_label=deadline_label(deadline) if deadline else 'срок не указан', url=task['url']))
    return sorted(items, key=lambda item: (item['deadline'] is None, item['deadline'] or ''))


def compact_text(value: str, limit: int) -> str:
    value = ' '.join(value.split())
    return value if len(value) <= limit else value[:limit - 1] + '…'


def grade_section_token(sheet: GradeSheet) -> str:
    return blake2s(sheet.id.encode(), digest_size=8).hexdigest()


def section_labels(sheets: list[GradeSheet]) -> list[str]:
    names = [compact_text(sheet.section or sheet.id, 60) for sheet in sheets]
    duplicates = Counter(names)
    labels = [name if duplicates[name] == 1 else f'{compact_text(name, 30)} · {compact_text(sheet.range, 27)}'
              for sheet, name in zip(sheets, names)]
    duplicates = Counter(labels)
    return [label if duplicates[label] == 1 else f'{compact_text(label, 54)} · {number}'
            for number, label in enumerate(labels, 1)]


def grade_subjects(database: Database, sources: Sources, user) -> dict[str, list[GradeSheet]]:
    courses: dict[str, list[GradeSheet]] = {}
    for sheet in grade_profiles(database, sources, user):
        courses.setdefault(sheet.course, []).append(sheet)
    return courses


def grade_setup_hint(user, personal_owner_id: int | None) -> str | None:
    if not user or not user['audience']:
        return 'Укажи группу через /group и режим таблиц через /setup.'
    if not user['credential'] and user['id'] != personal_owner_id:
        return 'Подключи Google через /google identity и введи ФИО через /name.'
    return None


def grade_section_hint(database: Database, sources: Sources, sheet: GradeSheet, user,
                       personal_owner_id: int | None) -> str | None:
    if grade_identity(database, sources, sheet, user, personal_owner_id=personal_owner_id) is None:
        return 'Для этой ведомости нужна одноразовая привязка.' if user['fio'] else 'Укажи ФИО через /name.'
    return None


def grade_section_data(database: Database, sources: Sources, sheet: GradeSheet, user,
                       personal_owner_id: int | None):
    hint = grade_section_hint(database, sources, sheet, user, personal_owner_id)
    status = None if hint else database.source_status(sheet.id, user['id'])
    if status and status['signature'] != grade_signature(sheet):
        return hint, status if not status['last_success'] else None, []
    grades = database.read_grades(sheet.id, user['id']) if status and status['last_success'] else []
    return hint, status, grades


def overall_ranking(database: Database, sources: Sources, user, personal_owner_id: int | None) -> dict:
    if grade_setup_hint(user, personal_owner_id):
        return {}
    saved = database.read_overall_ranking(user['id'])
    if not saved:
        return {}
    available = set()
    for sheet in grade_profiles(database, sources, user):
        if not any(metric.course_final for metric in sheet.metrics):
            continue
        status = database.source_status(sheet.id, user['id'])
        if (status and status['access_kind'] != 'unknown' and status['last_success'] and not status['error']
                and status['signature'] == grade_signature(sheet)
                and not grade_section_hint(database, sources, sheet, user, personal_owner_id)):
            available.add(sheet.id)
    return {scope: {**{key: value for key, value in rank.items() if key not in ('courses', 'sources')},
                    'subjects': [CATALOG[course][0] for course in rank['courses']]}
            for scope, rank in saved.items() if available.issuperset(rank['sources'])}


def overall_rank_text(ranking: dict) -> str:
    if not ranking:
        return 'Для общего рейтинга нужны сопоставимые итоги минимум по двум предметам.'
    lines = []
    for scope, label in (('group', 'Группа'), ('cohort', 'Поток')):
        if not (rank := ranking.get(scope)):
            lines.append(f'{label}\nМало данных для сравнения.')
            continue
        label += f" {rank['audience']}" if scope == 'group' else f" · групп в выборке: {rank['groups']}"
        lines.append(f"{label}\n{rank['place']} из {rank['count']} · средний балл {rank['average'].replace('.', ',')} из 10\n"
                     + ', '.join(rank['subjects']))
    return '\n\n'.join(lines)
