import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .catalog import AUDIENCES, CATALOG, WIKI_MIRROR, WIKI_ORIGIN
from .model import SourceError, https_url

ASSIGNMENT_COLUMNS = {
    'key': 'ID задания', 'course': 'Предмет', 'audience': 'Группа',
    'title': 'Название', 'deadline': 'Дедлайн', 'url': 'Ссылка',
}


@dataclass(frozen=True)
class Sheet:
    id: str
    spreadsheet: str
    range: str
    header_row: int = 1

    @property
    def url(self) -> str:
        return f'https://docs.google.com/spreadsheets/d/{self.spreadsheet}/edit'


@dataclass(frozen=True)
class AssignmentSheet(Sheet):
    course: str | None = None
    audience: str | None = None
    columns: dict[str, str] = field(default_factory=lambda: ASSIGNMENT_COLUMNS.copy())


@dataclass(frozen=True)
class Metric:
    id: str
    title: str
    column: str | None = None
    max_column: str | None = None
    maximum: str | None = None
    status_column: str | None = None
    max_cell: str | None = None
    course_final: bool = False


@dataclass(frozen=True)
class MetricBand:
    id: str
    from_column: str
    heading_row: int
    heading_pattern: str
    details_row: int | None = None
    maximum_row: int | None = None
    as_status: bool = False


@dataclass(frozen=True)
class GradeSheet(Sheet):
    course: str = ''
    audience: str = '*'
    student_column: str = ''
    group_column: str | None = None
    metrics: tuple[Metric, ...] = ()
    bands: tuple[MetricBand, ...] = ()
    anchors: dict[str, str] = field(default_factory=dict)
    section: str | None = None
    profile: str | None = None
    email_column: str | None = None
    student_full_name: bool = False
    student_name_variants: tuple[str, ...] = ()
    group_block_column: str | None = None


@dataclass(frozen=True)
class RosterEntry:
    email: str
    fio: str
    audience: str


@dataclass(frozen=True)
class Sources:
    wiki_bases: tuple[str, ...] = (WIKI_ORIGIN, WIKI_MIRROR)
    assignment_sheets: tuple[AssignmentSheet, ...] = ()
    grade_sheets: tuple[GradeSheet, ...] = ()
    roster: tuple[RosterEntry, ...] = ()


def grade_sections(entry: dict) -> list[GradeSheet]:
    if entry.get('enabled', True) is False:
        return []
    workbook = {key: value for key, value in entry.items() if key not in ('enabled', 'sections')}
    if 'sections' not in entry:
        blocks = [workbook]
    else:
        parent_id = workbook['id']
        blocks = [{**workbook, **{key: value for key, value in section.items() if key != 'enabled'},
                   'profile': parent_id, 'id': f'{parent_id}--{section["id"]}'}
                  for section in entry['sections'] if section.get('enabled', True)]
    return [GradeSheet(**{**block,
                          'metrics': tuple(Metric(**metric) for metric in block.get('metrics', [])),
                          'bands': tuple(MetricBand(**band) for band in block.get('bands', []))}) for block in blocks]


def _bind_workbooks(entries, directory):
    """Resolve the public layouts against the operator's private workbook IDs."""
    location = directory / 'pad-books.local.json'
    books = json.loads(location.read_text(encoding='utf-8-sig')) if location.exists() else {}
    if not isinstance(books, dict) or any(
            not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]*', value)
            for value in books.values()):
        raise SourceError('Проверь идентификаторы ведомостей в pad-books.local.json')
    for entry in entries:
        key = entry['spreadsheet'].removeprefix('LOCAL_PAD_BOOK_')
        if books.get(key):
            entry['spreadsheet'] = books[key]


def load_sources(path: Path, *, include_pad: bool = False, _books_dir: Path | None = None) -> Sources:
    data = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    if not isinstance(data, dict) or data.keys() - {'wiki_bases', 'assignment_sheets', 'grade_sheets', 'grade_layouts', 'roster'}:
        raise SourceError('Неизвестный параметр файла источников')
    catalog = Path(__file__).with_name('pad_sources.json')
    if path.resolve() == catalog.resolve():
        _bind_workbooks(data['grade_sheets'], _books_dir or configured_path().parent)
    bases = tuple(data.get('wiki_bases', Sources().wiki_bases))
    for base in bases:
        parts = urlsplit(base)
        if not https_url(base) or parts.path not in ('', '/') or parts.query or parts.fragment:
            raise SourceError('Укажи HTTPS-адрес Wiki без пути')
    assignment_sheets = tuple(AssignmentSheet(**{
        **entry, 'columns': {**ASSIGNMENT_COLUMNS, **entry.get('columns', {})},
    }) for entry in data.get('assignment_sheets', []))
    layouts = data.get('grade_layouts', {})
    grade_sheets = tuple(sheet for entry in data.get('grade_sheets', []) for sheet in grade_sections({
        **(layouts[entry['layout']] if 'layout' in entry else {}),
        **{key: value for key, value in entry.items() if key != 'layout'},
    }))
    if include_pad:
        pad = load_sources(catalog, _books_dir=path.parent)
        custom_ids = {sheet.id for sheet in grade_sheets}
        grade_sheets += tuple(sheet for sheet in pad.grade_sheets if sheet.id not in custom_ids)
    used_ids = {'wiki:discrete', 'wiki:linear', 'wiki:cpp'}
    for sheet in (*assignment_sheets, *grade_sheets):
        if not re.fullmatch(r'[a-z0-9_-]{1,50}', sheet.id) or sheet.id in used_ids:
            raise SourceError(f'Некорректный или повторяющийся ID источника {sheet.id}')
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', sheet.spreadsheet) or not sheet.range or sheet.header_row < 1:
            raise SourceError(f'Проверь ID документа, диапазон и строку заголовков источника {sheet.id}')
        if sheet.course is not None and sheet.course not in CATALOG:
            raise SourceError(f'Неизвестный предмет источника {sheet.id}')
        if sheet.audience is not None and sheet.audience not in AUDIENCES:
            raise SourceError(f'Неизвестная группа источника {sheet.id}')
        used_ids.add(sheet.id)
    for sheet in assignment_sheets:
        if sheet.columns.keys() - ASSIGNMENT_COLUMNS.keys() or not all(sheet.columns.values()):
            raise SourceError(f'Некорректные колонки источника {sheet.id}')
    for sheet in grade_sheets:
        if not sheet.course or not sheet.student_column or not (sheet.metrics or sheet.bands):
            raise SourceError(f'Укажи предмет, колонку студента и оценки источника {sheet.id}')
        if set(sheet.student_name_variants) - {'surname_given', 'given_surname'}:
            raise SourceError(f'Неизвестный формат имени в {sheet.id}')
        item_ids = {item.id for item in (*sheet.metrics, *sheet.bands)}
        if len(item_ids) != len(sheet.metrics) + len(sheet.bands) or any(
            not metric.id or not metric.title or not (metric.column or metric.status_column)
            or type(metric.course_final) is not bool or (metric.course_final and not metric.column)
            or sum(value is not None for value in (metric.max_column, metric.maximum, metric.max_cell)) > 1
            for metric in sheet.metrics
        ):
            raise SourceError(f'Некорректные настройки оценок источника {sheet.id}')
        for band in sheet.bands:
            if (not band.id or not re.fullmatch(r'[A-Z]{1,3}', band.from_column)
                    or any(row is not None and row < 1 for row in (band.heading_row, band.details_row, band.maximum_row))):
                raise SourceError(f'Некорректные колонки в разделе {sheet.id}')
            re.compile(band.heading_pattern)
    roster = tuple(RosterEntry(**entry) for entry in data.get('roster', []))
    if any(entry.audience not in AUDIENCES[1:] or '@' not in entry.email or not entry.fio.strip() for entry in roster):
        raise SourceError('Проверь email, ФИО и группу в доверенном списке студентов')
    if len({entry.email.strip().casefold() for entry in roster}) != len(roster):
        raise SourceError('Email студента повторяется в доверенном списке')
    return Sources(tuple(base.rstrip('/') for base in bases), assignment_sheets, grade_sheets, roster)


def configured_path() -> Path:
    return Path(os.getenv('AUTOPARSER_SOURCES', 'config/sources.json'))


def database_path() -> Path:
    return Path(os.getenv('AUTOPARSER_DB', 'data/autoparser-v2.sqlite3'))
