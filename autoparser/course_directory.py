"""Read the actual group and subgroup labels in DSBA Wiki tables, including merged cells."""
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from .catalog import AUDIENCES, GROUPS
from .drive_folders import is_folder
from .model import SourceError, normalize
from .wiki import table_rows

GROUP = re.compile(r'(?<!\d)26[1-7](?:-[12])?(?![-\d])')
SCOPED_NAME = re.compile(r'(?<!\d)(26[1-7]-[12](?:\s*[,/]\s*26[1-7]-[12])*)\s*:')
ROLES = (
    (r'lecturer[’\x27]s assistant', 'lecturer_assistant'),
    (r'head assistant|head ta', 'head'),
    (r'lecturers?', 'lecturer'),
    (r'(?:(?:workshop|seminar) instructors?|teachers?)', 'teacher'),
    (r'(?:teaching )?assistants?', 'assistant'),
    (r'consultations?', 'consultations'),
)


def cell(tag):
    return normalize(tag.get_text(' ', strip=True)) if tag else ''


def _groups(raw):
    return set(GROUP.findall(raw))


def _narrow(text, groups):
    matches = list(SCOPED_NAME.finditer(text))
    if not matches:
        yield groups, text
        return
    for i, match in enumerate(matches):
        labels = _groups(match[1])
        valid = {g for g in labels if g in groups or g.split('-')[0] in groups}
        value = text[match.end():matches[i + 1].start() if i + 1 < len(matches) else None].strip()
        if valid and value:
            yield valid, value


def parse_directory(html, url):
    soup = BeautifulSoup(html, 'html.parser')
    content = soup.select_one('#mw-content-text .mw-parser-output, #mw-content-text')
    if not content:
        raise SourceError('Нет разделов Wiki')
    entries = []
    for table in content.select('table'):
        try:
            rows = table_rows(table)
        except (ValueError, TypeError):
            continue
        header = next((r for r in rows[:4] if cell(r.get(0)).casefold() in ('group', 'groups')), None)
        if header is not None:
            for row in rows:
                role = next((v for pattern, v in ROLES if re.fullmatch(pattern, cell(row.get(0)), re.I)), None)
                if not role:
                    continue
                for index, tag in row.items():
                    if not index:
                        continue
                    groups = _groups(cell(header.get(index)))
                    if not groups:
                        continue
                    for scope, text in _narrow(cell(tag), groups):
                        if not text or text.casefold() in ('tba', 'tbd', '-', '—', '?'):
                            continue
                        entry = dict(role=role, groups=sorted(scope), text=text[:600])
                        if entry not in entries:
                            entries.append(entry)
        for anchor in table.select('a[href]'):
            link = anchor['href']
            try:
                parsed = urlsplit(link)
            except ValueError:
                continue
            if (parsed.scheme != 'https' or parsed.netloc != 'classroom.google.com' or len(link) > 1024
                    or not parsed.path.startswith(('/c/', '/u/'))):
                continue
            match = re.fullmatch(r'(?:Group\s+)?(26[1-7])', cell(anchor), re.I)
            if match:
                entries.append(dict(role='classroom', groups=[match[1]], text='Google Classroom', url=link))
    folders = list(dict.fromkeys(a['href'] for a in content.select('a[href]') if is_folder(a['href'])))
    return {'url': url, 'entries': entries, 'folders': folders}


def for_group(data, group):
    if group not in AUDIENCES[1:]:
        return []
    accepted = {group, group.split('-')[0]}
    if group in GROUPS:
        accepted.update((group + '-1', group + '-2'))
    return [entry for entry in data['entries'] if accepted.intersection(entry['groups'])]
