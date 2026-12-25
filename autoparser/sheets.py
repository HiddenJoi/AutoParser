import re
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from urllib.parse import quote

import httpx

from .catalog import AUDIENCES, CATALOG, applies
from .config import AssignmentSheet, GradeSheet, Sheet
from .model import Assignment, Grade, SourceError, https_url, normalize, parse_deadline
from .ranking import CourseFinals

SHEET_ERRORS = {'#N/A', '#ERROR!', '#REF!', '#DIV/0!', '#VALUE!', '#NAME?', '#NUM!', '#NULL!'}


def normalize_key(value: object) -> str:
    return normalize(value).casefold()


def identity_key(value: object) -> str:
    return sha256(normalize_key(value).encode()).hexdigest()


async def read_sheet(client: httpx.AsyncClient, sheet: Sheet, access_token: str | None = None, *,
                     api_key: str | None = None) -> list[list[str]]:
    headers = {'Authorization': f'Bearer {access_token}'} if access_token else {'X-Goog-Api-Key': api_key}
    response = await client.get(
        f'https://sheets.googleapis.com/v4/spreadsheets/{quote(sheet.spreadsheet)}/values:batchGet',
        params={'ranges': sheet.range, 'valueRenderOption': 'FORMATTED_VALUE', 'majorDimension': 'ROWS'},
        headers=headers,
    )
    response.raise_for_status()
    payload = response.json()
    ranges = payload.get('valueRanges') if isinstance(payload, dict) else None
    if not isinstance(ranges, list) or len(ranges) != 1 or not isinstance(ranges[0], dict):
        raise SourceError('Sheets не вернул строки указанного диапазона')
    rows = ranges[0].get('values', [])
    if not isinstance(rows, list) or any(not isinstance(row, list) for row in rows):
        raise SourceError('Sheets вернул данные в неизвестном формате')
    return rows


async def read_tabs(client: httpx.AsyncClient, sheet: Sheet, access_token: str | None = None, *,
                    api_key: str | None = None) -> list[str]:
    headers = {'Authorization': f'Bearer {access_token}'} if access_token else {'X-Goog-Api-Key': api_key}
    response = await client.get(f'https://sheets.googleapis.com/v4/spreadsheets/{quote(sheet.spreadsheet)}',
                                params={'fields': 'sheets(properties(title,hidden))'}, headers=headers)
    response.raise_for_status()
    payload = response.json()
    sheets = payload.get('sheets') if isinstance(payload, dict) else None
    if not isinstance(sheets, list):
        raise SourceError('Sheets не вернул список вкладок')
    return [tab['title'] for item in sheets if isinstance(item, dict) and isinstance(tab := item.get('properties'), dict)
            and not tab.get('hidden') and isinstance(tab.get('title'), str)]


def cell(row: list[str], column: int) -> str:
    return normalize(row[column]) if column < len(row) else ''


def column_indexes(rows: list[list[str]], header_row: int, names: set[str]) -> dict[str, int]:
    header = rows[header_row - 1] if len(rows) >= header_row else []
    normalized = [normalize_key(value) for value in header]
    indexes = {}
    for name in names:
        key = normalize_key(name)
        if normalized.count(key) != 1:
            raise SourceError(f'Колонка отсутствует или повторяется: {name}')
        indexes[name] = normalized.index(key)
    return indexes


def assignment_key(value: str) -> str:
    return re.sub(r'[^\w-]+', '', normalize_key(value)).replace('_', '')


def parse_assignments(rows: list[list[str]], sheet: AssignmentSheet) -> list[Assignment]:
    columns = dict(sheet.columns)
    if sheet.course:
        columns.pop('course', None)
    if sheet.audience:
        columns.pop('audience', None)
    indexes = column_indexes(rows, sheet.header_row, set(columns.values()))
    assignments = []
    keys = set()
    for row in rows[sheet.header_row:]:
        values = {field: cell(row, indexes[name]) for field, name in columns.items()}
        if not any(values.values()):
            continue
        if SHEET_ERRORS.intersection(values.values()):
            raise SourceError('Ошибка формулы в таблице заданий')
        key = assignment_key(values['key'])
        course = sheet.course or normalize_key(values['course'])
        audience = sheet.audience or values['audience'] or '*'
        title = values['title']
        url = values.get('url') or sheet.url
        if not key or course not in CATALOG or audience not in AUDIENCES or not title or not https_url(url):
            raise SourceError('Некорректная строка задания в Google Sheets')
        identity = (course, key, audience)
        if identity in keys:
            raise SourceError('Повторяется ID задания для предмета и группы')
        keys.add(identity)
        assignments.append(Assignment(course, key, audience, title, parse_deadline(values['deadline']), url))
    return assignments


class StudentRowError(SourceError):
    pass


def numeric_score(value: str) -> tuple[Decimal, str] | None:
    match = re.fullmatch(r'([+-]?\d{1,12}(?:[.,]\d{1,12})?)\s*(%?)', value)
    if match:
        return Decimal(match[1].replace(',', '.')), match[2]
    return None


def grade_ranking(peers: list[tuple[str, list[str]]], owner: list[str], audience: str,
                  column: int, maximum_column: int | None = None) -> dict | None:
    score = numeric_score(cell(owner, column))
    if score is None:
        return None
    maximum = numeric_score(cell(owner, maximum_column)) if maximum_column is not None else None
    if maximum_column is not None and (maximum is None or maximum[0] <= 0):
        return None
    group_count = group_higher = count = higher = 0
    represented = set()
    owner_group = audience.split('-')[0]
    owner_present = False
    for group, row in peers:
        value = numeric_score(cell(row, column))
        if value is None or value[1] != score[1]:
            continue
        if maximum_column is not None and numeric_score(cell(row, maximum_column)) != maximum:
            continue
        base = group.split('-')[0]
        represented.add(base)
        count += 1
        higher += value[0] > score[0]
        if base == owner_group:
            group_count += 1
            group_higher += value[0] > score[0]
        if row is owner:
            owner_present = True
    if not owner_present:
        return None
    group_rank = dict(place=group_higher + 1, count=group_count, audience=audience) if group_count > 1 else None
    cohort_rank = dict(place=higher + 1, count=count, groups=len(represented)) if len(represented) > 1 else None
    return {'group': group_rank, 'cohort': cohort_rank} if group_rank or cohort_rank else None


def final_scores(sheet, candidates, owner, column, maximum, maximum_column):
    def comparable_score(row):
        score = numeric_score(cell(row, column))
        scale = numeric_score(cell(row, maximum_column)) if maximum_column is not None else maximum
        if score is None:
            return None
        if maximum_column is None and maximum is None:
            scale = (100, '%') if score[1] else (10, '')
        if not scale or scale[0] <= 0 or not 0 <= score[0] <= scale[0]:
            return None
        if score[1] != scale[1] and not (score[1] == '%' and scale == (100, '')):
            return None
        return Fraction(score[0]) * 10 / Fraction(scale[0])

    if not sheet.student_full_name:
        return None
    peers = {}
    owner_row = None
    for (group, student), candidate in candidates.items():
        # Match only complete first/last names, allowing reversed names across sheets.
        words = tuple(student.replace('ё', 'е').split())
        if len(words) < 2 or any(len(word) < 2 or not word.replace('-', '').isalpha() for word in words):
            continue
        base = group.split('-')[0]
        key = (base, *sorted(words[:2]))
        if key in peers or candidate is None:
            peers[key] = None
            continue
        _, row = candidate
        score = comparable_score(row)
        peers[key] = (tuple(sorted(words)), score) if score is not None else None
        if row is owner and score is not None:
            owner_row = (key, score)
    if owner_row is None or peers[owner_row[0]] is None:
        return None
    key, score = owner_row
    del peers[key]
    return CourseFinals(sheet.id, key[0], score, peers)


def parse_grades(rows: list[list[str]], sheet: GradeSheet, wanted_key: str | frozenset[str], audience: str,
                 verified_email: str | None = None, *, finals: list[CourseFinals] | None = None) -> list[Grade]:
    names = {sheet.student_column}
    names.update(column for column in (sheet.group_column, sheet.group_block_column) if column)
    if verified_email and sheet.email_column:
        names.add(sheet.email_column)
    for metric in sheet.metrics:
        names.update(name for name in (metric.column, metric.max_column, metric.status_column) if name)
    indexes = column_indexes(rows, sheet.header_row, {name for name in names if not name.startswith('@')})
    start_column, start_row = range_origin(sheet.range)
    for name in names - indexes.keys():
        indexes[name] = column_number(name[1:]) - start_column
        if indexes[name] < 0:
            raise SourceError('Колонка ведомости выходит за пределы диапазона')

    def at_cell(address: str) -> str:
        match = re.fullmatch(r'([A-Z]{1,3})([1-9]\d*)', address)
        if match is None:
            raise SourceError('Некорректный адрес ячейки ведомости')
        col, row = column_number(match[1]) - start_column, int(match[2]) - start_row
        if col < 0 or row < 0:
            raise SourceError('Ячейка ведомости находится вне диапазона')
        return cell(rows[row], col) if row < len(rows) else ''

    for address, heading in sheet.anchors.items():
        if normalize_key(at_cell(address)) != normalize_key(heading):
            raise SourceError(f'Заголовок в ячейке {address} изменился')

    keys = {wanted_key} if isinstance(wanted_key, str) else wanted_key
    matches = []
    candidates = {}
    block_group = ''
    for row in rows[sheet.header_row:]:
        if sheet.group_block_column:
            marker = cell(row, indexes[sheet.group_block_column])
            if marker or not any(row):
                block_group = marker
        student = cell(row, indexes[sheet.student_column])
        if not student:
            continue
        row_group = cell(row, indexes[sheet.group_column]) if sheet.group_column else ''
        marked_group = (row_group or block_group) if sheet.group_column or sheet.group_block_column else sheet.audience
        group = normalized_group(marked_group)
        if group and (applies(sheet.audience, group) or group == sheet.audience.split('-')[0]):
            # On tabs without group markers, title and total rows can have numbers in the score columns.
            named_student = not sheet.student_full_name or len(student.split()) >= 2
            summary = re.match(r'^(?:средн(?:ее|ий)|итого|максимум|average|total|maximum)\b', student, re.I)
            if not summary and (named_student or row_group):
                identity = (group, normalize_key(student))
                candidates[identity] = None if identity in candidates else (group, row)
        if identity_key(student) not in keys:
            continue
        if (sheet.group_column or sheet.group_block_column) and not group_matches(row_group or block_group, audience):
            continue
        if verified_email and (not sheet.email_column
                               or normalize_key(cell(row, indexes[sheet.email_column])) != verified_email):
            continue
        matches.append(row)
    if len(matches) != 1:
        raise StudentRowError('Строка студента отсутствует или неоднозначна')
    peers = [peer for peer in candidates.values() if peer is not None]
    ranking_audience = sheet.audience if '-' in sheet.audience else audience.split('-')[0]

    def value(name: str | None) -> str | None:
        result = cell(matches[0], indexes[name]) if name else ''
        if result in SHEET_ERRORS:
            raise SourceError('Ошибка формулы в подтверждённой строке студента')
        return result or None

    grades = []
    single_final = finals is not None and sum(metric.course_final for metric in sheet.metrics) == 1
    for metric in sheet.metrics:
        score, status = value(metric.column), value(metric.status_column)
        if score is not None or status is not None:
            maximum = str(metric.maximum) if metric.maximum is not None else value(metric.max_column)
            if metric.max_cell:
                maximum = at_cell(metric.max_cell) or None
            ranking = grade_ranking(peers, matches[0], ranking_audience, indexes[metric.column],
                                    indexes.get(metric.max_column)) if score is not None else None
            grades.append(Grade(metric.id, metric.title, score, maximum, status, ranking))
            if single_final and metric.course_final and score is not None:
                scale = numeric_score(maximum or '')
                if (metric.max_cell or metric.maximum is not None) and scale is None:
                    continue
                final = final_scores(sheet, candidates, matches[0], indexes[metric.column], scale,
                                     indexes.get(metric.max_column))
                if final is not None:
                    finals.append(final)

    for band in sheet.bands:
        heading_index = band.heading_row - start_row
        if not 0 <= heading_index < len(rows):
            raise SourceError('Не найдена строка дат или названий ведомости')
        first = column_number(band.from_column) - start_column
        if first < 0:
            raise SourceError('Группа колонок находится вне диапазона')
        heading = rows[heading_index]
        columns = [(column, cell(heading, column)) for column in range(first, len(heading))]
        columns = [(column, label) for column, label in columns if re.fullmatch(band.heading_pattern, label)]
        if not columns:
            raise SourceError('В строке заголовков нет ожидаемых колонок')
        for column, label in columns:
            score = cell(matches[0], column)
            if not score:
                continue
            letter = column_letters(start_column + column)
            detail = at_cell(f'{letter}{band.details_row}') if band.details_row else ''
            maximum = at_cell(f'{letter}{band.maximum_row}') if band.maximum_row else ''
            if SHEET_ERRORS.intersection((score, detail, maximum)):
                raise SourceError('Ошибка формулы в подтверждённой строке или заголовке ведомости')
            title = f'{label} · {detail}' if detail else label
            if band.as_status:
                grades.append(Grade(f'{band.id}-{letter}-{label}', title, None, status=score))
            else:
                ranking = grade_ranking(peers, matches[0], ranking_audience, column)
                grades.append(Grade(f'{band.id}-{letter}-{label}', title, score, maximum or None, ranking=ranking))
    return grades


def range_origin(a1_range: str) -> tuple[int, int]:
    start = a1_range.rsplit('!', 1)[-1].split(':', 1)[0].replace('$', '')
    match = re.fullmatch(r'([A-Z]{1,3})?([1-9]\d*)?', start)
    if match is None or not any(match.groups()):
        return 1, 1
    return column_number(match[1] or 'A'), int(match[2] or 1)


def column_number(letters: str) -> int:
    if not re.fullmatch(r'[A-Z]{1,3}', letters):
        raise SourceError('Некорректная колонка ведомости')
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - ord('A') + 1
    return number


def column_letters(number: int) -> str:
    letters = ''
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(ord('A') + remainder) + letters
    return letters


def normalized_group(group: str) -> str | None:
    match = re.fullmatch(r'(?:[a-zа-я]+[ -]*)?(26[1-7])(?:[ .-]+([12]))?', group, re.I)
    if not match:
        return None
    return f'{match[1]}-{match[2]}' if match[2] else match[1]


def group_matches(group: str, audience: str) -> bool:
    normalized = normalized_group(group)
    return normalized is not None and (applies(normalized, audience) or audience == normalized.split('-')[0])
