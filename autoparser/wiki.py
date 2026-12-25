import re
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .catalog import GROUPS
from .model import Assignment, SourceError, https_url, normalize, parse_deadline


def cell_text(cell: Tag | None) -> str:
    return normalize(cell.get_text(' ', strip=True)) if cell is not None else ''


def reference(element: Tag, base: str) -> str:
    candidate = urljoin(base, str(element.get('href', '')))
    return candidate if https_url(candidate) else base


def table_rows(table: Tag) -> list[dict[int, Tag]]:
    rows = []
    carried: dict[tuple[int, int], Tag] = {}
    for row_number, row in enumerate(table.find_all('tr')):
        if row.find_parent('table') != table:
            continue
        cells = {column: cell for (number, column), cell in carried.items() if number == row_number}
        column = 0
        for cell in row.find_all(['th', 'td'], recursive=False):
            while column in cells:
                column += 1
            width, height = (int(str(cell.get(span, 1))) for span in ('colspan', 'rowspan'))
            if not 1 <= width <= 30 or not 1 <= height <= 100:
                raise SourceError('Некорректная структура таблицы Wiki')
            for target in range(column, column + width):
                if target in cells:
                    raise SourceError('Ячейки таблицы Wiki пересекаются')
                cells[target] = cell
                for offset in range(1, height):
                    carried[row_number + offset, target] = cell
            column += width
        rows.append(cells)
    return rows


def rows_for(soup: BeautifulSoup, section: str) -> list[dict[int, Tag]]:
    for heading in soup.find_all(re.compile(r'^h[2-6]$')):
        if cell_text(heading).removesuffix(' [править]') != section:
            anchor = heading.find(id=section.replace(' ', '_'))
            if heading.get('id') != section.replace(' ', '_') and anchor is None:
                continue
        for tag in heading.next_elements:
            if not isinstance(tag, Tag):
                continue
            if re.fullmatch(r'h[1-6]', tag.name) and tag.name <= heading.name:
                break
            if tag.name == 'table' and (rows := table_rows(tag)):
                return rows
    raise SourceError(f'Нет таблицы Wiki в разделе {section}')


def groups_header(rows: list[dict[int, Tag]]) -> tuple[int, dict[str, int]]:
    for index, row in enumerate(rows[:4]):
        cols = {cell_text(cell): column for column, cell in row.items() if cell_text(cell) in GROUPS}
        if set(cols) == set(GROUPS):
            if list(cols) != list(GROUPS):
                raise SourceError('Порядок колонок групп Wiki изменился')
            return index, cols
    raise SourceError('Не найдены колонки всех групп ПАД в таблице Wiki')


def discrete(soup: BeautifulSoup, base: str) -> list[Assignment]:
    rows = rows_for(soup, 'Assignment deadlines')
    header, columns = groups_header(rows)
    if min(columns.values()) == 0:
        columns = {group: column + 1 for group, column in columns.items()}
    assignments = []
    for row in rows[header + 1:]:
        label = cell_text(row.get(0))
        if not label:
            continue
        match = re.fullmatch(r'HW\s*(\d+[a-z]?)', label, re.I)
        if match is None:
            raise SourceError('Неизвестная строка заданий по дискретной математике')
        link = row[0].find('a', href=True)
        for group, column in columns.items():
            deadline = parse_deadline(cell_text(row.get(column)))
            assignments.append(Assignment('discrete', f'hw{match[1].lower()}', group, label, deadline,
                                          reference(link, base) if link else base))
    return assignments


def linear(soup: BeautifulSoup, base: str) -> list[Assignment]:
    rows = rows_for(soup, 'Homework')
    header, columns = groups_header(rows)
    assignments = []
    for row in rows[header + 1:]:
        week = []
        observed = False
        for group, column in columns.items():
            cell = row.get(column)
            label = cell_text(cell)
            if not label:
                continue
            match = re.match(r'^\[?\s*HW[ _]*(\d+)\s*\]?\s*(?:\(([^)]*)\))?', label, re.I)
            if match is None:
                raise SourceError('Неизвестная строка заданий по линейной алгебре')
            link = next((a for a in cell.find_all('a', href=True)
                         if re.fullmatch(r'HW[ _]*\d+', cell_text(a), re.I)), None)
            deadline = parse_deadline(match[2] or '')
            # The published table contains an old-year date. A valid date belongs to this academic year.
            if deadline and not '2026-09-01' <= deadline[:10] < '2027-09-01':
                deadline = None
            observed |= link is not None or deadline is not None
            week.append(Assignment('linear', f'hw{match[1]}', group, f'HW {match[1]}', deadline,
                                   reference(link, base) if link else base))
        if observed:
            assignments.extend(week)
    return assignments


def cpp(soup: BeautifulSoup, base: str) -> list[Assignment]:
    assignments = []
    for section, kind in (('Contests', 'Contest'), ('Labs', 'Lab')):
        header, *rows = rows_for(soup, section)
        if [cell_text(header.get(i)) for i in (0, 1)] != [kind, 'Deadline']:
            raise SourceError('Заголовки таблицы C++ изменились')
        for row in rows:
            label = cell_text(row.get(0)).strip('[] ')
            deadline = parse_deadline(cell_text(row.get(1)))
            match = re.fullmatch(rf'{kind}\s+(\d+)', label, re.I)
            link = row[0].find('a', href=True) if 0 in row else None
            if not label or (deadline is None and (match is None or match[1] == '666')):
                continue
            if match is None:
                raise SourceError('Неизвестная строка заданий по C++')
            assignments.append(Assignment('cpp', f'{kind.lower()}{match[1]}', '*', label, deadline,
                                          reference(link, base) if link else f'{base}#{section}'))
    return assignments


def parse_wiki(course: str, html: str, base: str) -> tuple[list[Assignment], int | None]:
    soup = BeautifulSoup(html, 'html.parser')
    parser = {'discrete': discrete, 'linear': linear, 'cpp': cpp}[course]
    assignments = parser(soup, base)
    if not assignments:
        raise SourceError('Таблица Wiki вернула пустой список заданий')
    revision = None
    permalink = soup.select_one('#t-permalink a[href]')
    if permalink:
        oldid = parse_qs(urlsplit(str(permalink['href'])).query).get('oldid', [''])[0]
        if oldid.isdecimal():
            revision = int(oldid)
    return assignments, revision
