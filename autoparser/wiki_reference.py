import asyncio
import re
from itertools import groupby
from urllib.parse import quote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .catalog import CATALOG, WIKI_ORIGIN, wiki_url
from .course_directory import parse_directory
from .file_sources import register_wiki_files, wiki_files
from .grade_questions import PERIOD, period
from .model import SourceError, normalize

ALIASES = {
    'calculus': ('матан', 'матану', 'матана', 'матане', 'матанализ', 'матанализу', 'математический анализ', 'математическому анализу',
                 'математического анализа', 'по анализу', 'calculus'),
    'cpp': ('c++', 'с++', 'cpp', 'си плюс плюс', 'плюсы', 'плюсам', 'плюсах', 'плюсов'),
    'english': ('английский', 'английскому', 'английского', 'английском', 'английскому языку', 'english', 'англ'),
    'linear': ('лин алг', 'линал', 'линалу', 'линала', 'линале', 'линейная алгебра', 'линейной алгебре',
               'линейной алгебры', 'linear algebra', 'лаг', 'la ag', 'laag'),
    'discrete': ('дискра', 'дискре', 'дискры', 'дискретка', 'дискретке', 'дискретки', 'дискретная математика',
                 'дискретной математике', 'дискретной математики', 'discrete'),
    'history': ('история', 'истории', 'history'),
    'economics': ('экономика', 'экономике', 'экономику', 'экономики', 'эконом', 'economics'),
    'statehood': ('огр', 'государственность', 'государственности', 'statehood'),
    'python': ('python', 'питон', 'пайтон', 'питону', 'пайтону', 'питона'),
    'algebra': ('алгебра', 'алгебре', 'algebra'),
    'algorithms': ('алгоритмы и структуры данных', 'алгоритмам и структурам данных', 'аисд', 'асд', 'algorithms'),
    'software': ('ипр', 'программная инженерия', 'software engineering'),
}

TOPICS = {
    'rules': r'grading|assessment|оцениван|формул|балл|оценк|итог|порог|pass mark|grade',
    'exam': r'экзамен|\bexam',
    'test': r'контрольн|коллоквиум|мидтерм|\bcw[12]?\b|control work|colloc|midterm|test',
    'deadline': r'дедлайн|срок|сдач|deadline|submission',
    'materials': r'материал|конспект|лекци|семинар|material|notes|lecture|seminar',
    'syllabus': r'программ[аеуы]|\bтем[аыуе]\b|syllabus|course content|topics',
}


def mentioned_courses(question: str) -> list[str]:
    found = []
    for course, (title, _, _) in CATALOG.items():
        for name in (*ALIASES[course], title, course):
            for match in re.finditer(r'(?<!\w)' + re.escape(name.casefold()) + r'(?!\w)', question.casefold()):
                if course == 'history' and re.search(
                        r'истори[июя]\s+(?:оцен|прав|попыт|измен|перен[ое]|срок|дедлайн|моих|моей)|'
                        r'прежн\w*\s+дат|по истории\s+(?:дат|сдач|обновл)', question, re.I):
                    if not re.search(r'по истории (?:россии|рф)|российск\w* истори|russian history', question, re.I):
                        continue
                found.append((match.start(), match.end(), course))
    return list(dict.fromkeys(course for start, end, course in found
                              if not any(left <= start and end <= right and (left, right) != (start, end)
                                         for left, right, _ in found)))


def wiki_topics(text: str) -> set[str]:
    return {topic for topic, pattern in TOPICS.items() if re.search(pattern, text, re.I)}


def reference_sections(html: str, url: str) -> tuple[list[dict], str | None]:
    soup = BeautifulSoup(html, 'html.parser')
    content = soup.select_one('#mw-content-text .mw-parser-output, #mw-content-text')
    if content is None or soup.select_one('.noarticletext, .permissionserrors'):
        raise SourceError('Статья Wiki недоступна')
    copy = re.search(r'Время получения этой копии:\s*(\d{4}-\d\d-\d\dT[0-9:+.Z-]+)',
                     soup.get_text(' ', strip=True))
    for node in content.select('.mw-editsection, .toc, script, style, noscript, form, nav'):
        node.decompose()
    sections = []
    headings = []
    lines = []

    def flush():
        text = '\n'.join(lines)
        if text and headings:
            title = ' / '.join(label for _, label, _ in headings)
            anchor = headings[-1][2] or next((anchor for _, _, anchor in reversed(headings) if anchor), '')
            link = f'{url}#{quote(anchor)}' if anchor else url
            while text:
                end = len(text) if len(text) <= 1800 else max(text.rfind('\n', 900, 1800), 0)
                if not end:
                    end = max(text.rfind(' ', 900, 1800), 0) or 1800
                sections.append({'title': title, 'text': text[:end], 'url': link})
                text = text[end:].lstrip()
        lines.clear()

    for node in content.find_all(re.compile(r'^(h[1-6]|p|li|pre|tr|dd|dt)$')):
        if node.find_parent(['pre', 'tr', 'p', 'dd', 'dt']) or (node.name != 'li' and node.find_parent('li')):
            continue
        if re.fullmatch(r'h[1-6]', node.name):
            flush()
            level = int(node.name[1])
            headings = [entry for entry in headings if entry[0] < level]
            span = node.select_one('.mw-headline[id]')
            wrapper = node.parent if any(name.startswith('mw-heading') for name in node.parent.get('class', [])) else None
            anchor = node.get('id') or (span.get('id') if span else None) or (wrapper.get('id') if wrapper else None)
            headings.append((level, node.get_text(' ', strip=True), anchor))
            continue
        if node.name == 'tr':
            text = ' | '.join(normalize(cell.get_text(' ', strip=True))
                              for cell in node.find_all(['th', 'td'], recursive=False))
        elif node.name == 'pre':
            text = node.get_text().strip()
        else:
            text = normalize(node.get_text(' ', strip=True))
        if text:
            lines.append(text)
    flush()
    if not sections:
        raise SourceError('На странице Wiki нет разделов')
    return sections, copy[1].rstrip('.') if copy else None


async def fetch_reference(client, url, allowed_hosts):
    for _ in range(4):
        target = urlsplit(url)
        if (target.scheme != 'https' or target.hostname not in allowed_hosts or target.username
                or target.password or target.port not in (None, 443)):
            raise SourceError('Страница Wiki перенаправила на неизвестный адрес')
        async with client.stream('GET', url, follow_redirects=False) as response:
            if response.is_redirect and 'Location' in response.headers:
                url = urljoin(url, response.headers['Location'])
                continue
            response.raise_for_status()
            body = bytearray()
            async for block in response.aiter_bytes():
                body.extend(block)
                if len(body) > 2_000_000:
                    raise SourceError('Страница Wiki слишком большая')
            return url, body.decode(response.encoding or 'utf-8', errors='replace')
    raise SourceError('Слишком много перенаправлений Wiki')


async def refresh_references(database, sources, client):
    if not sources.wiki_bases:
        return
    bases = tuple(dict.fromkeys((WIKI_ORIGIN, *sources.wiki_bases)))
    allowed = {urlsplit(base).hostname for base in bases}
    limit = asyncio.Semaphore(3)

    async def refresh(course):
        async with limit:
            for base in bases:
                try:
                    url, html = await fetch_reference(client, wiki_url(course, base), allowed)
                    sections, copied = await asyncio.to_thread(reference_sections, html, url)
                    database.save_wiki_reference(course, sections, url, copied)
                    try:
                        directory = await asyncio.to_thread(parse_directory, html, url)
                        database.study.save('directory:' + course, directory)
                    except (TypeError, ValueError, LookupError):
                        database.study.fail('directory:' + course, 'Изменилась таблица групп Wiki')
                    try:
                        links = await asyncio.to_thread(wiki_files, course, html, url)
                    except ValueError:
                        # The article and the group table may change independently.
                        return
                    register_wiki_files(database.study, course, url, links)
                    return
                except (httpx.HTTPError, ValueError, LookupError):
                    continue
            database.fail_wiki_reference(course)

    await asyncio.gather(*(refresh(course) for course in CATALOG))


def _period_matches(text, requested):
    unit, wanted = requested
    matches = set()
    for match in PERIOD.finditer(text.casefold().replace('ё', 'е')):
        kind, values = period(match[0])
        if kind == unit and values and all(len(n) <= 2 for n in values):
            # A range such as "semesters 1–2" is one rule applicable to both.
            matches.add(int(values[0]) <= int(wanted[-1]) and int(wanted[0]) <= int(values[-1]))
    return matches


def _period_table(lines, requested):
    rows = [line.split(' | ') for line in lines]
    header, *body = rows
    # Wiki tables put periods in a column ("Semester | Weight") or across the header.
    for i, cell in enumerate(header):
        if PERIOD.fullmatch(cell.strip()) and period(cell) == (requested[0], ()):
            # A bare row label gets its unit from the column heading.
            picked = [row for row in body if i < len(row) and (
                _period_matches(row[i], requested) or _period_matches(requested[0] + ' ' + row[i], requested)
            ) == {True}]
            return [' | '.join(row) for row in [header, *picked]] if picked else []
    labels = [_period_matches(cell, requested) for cell in header]
    if sum(bool(label) for label in labels) > 1:
        columns = [i for i, label in enumerate(labels) if not label or label == {True}]
        data = [row for row in body if len(row) == len(header)]
        if {True} in labels and data:
            return [' | '.join(row[i] for i in columns) for row in [header, *data]]
        return []
    return None


def _wiki_excerpt(section, requested):
    """Filter dated headings, paragraphs and Wiki table rows before ranking snippets."""
    if not requested or not requested[1]:
        return 0, section['text']
    heading = _period_matches(section['title'], requested)
    if heading == {False}:
        return None
    specific = heading == {True}
    keep = True
    lines = []
    for table, block in groupby(section['text'].splitlines(), key=lambda line: ' | ' in line):
        block = list(block)
        selected = _period_table(block, requested) if table else None
        if selected is not None:
            lines.extend(selected)
            specific |= bool(selected)
            continue
        for sentence in re.split(r'(?<=[;.!?])\s+|\n+', '\n'.join(block)):
            labels = _period_matches(sentence, requested)
            # A paragraph can give two semester-specific rules in adjacent clauses.
            clauses = sentence.split(',') if len(labels) > 1 else [sentence]
            for clause in clauses:
                scoped = _period_matches(clause, requested) if len(clauses) > 1 else labels
                if scoped:
                    keep = scoped == {True}
                    specific |= keep
                if keep and clause.strip():
                    lines.append(clause.strip())
    if not lines:
        return None
    text = '\n'.join(lines)
    if specific:
        return 1, text
    return 0, 'Общая справка. Применимость к запрошенному периоду в этом фрагменте не подтверждена.\n' + text


def search_references(database, question, courses, topics, *, term=None):
    requested = period(term or question)
    query = PERIOD.sub(' ', question.casefold()) if requested else question.casefold()
    terms = set(re.findall(r'[a-zа-яё0-9]{4,}', query))
    terms.difference_update({'wiki', 'вики', 'найди', 'покажи', 'раздел', 'какие', 'правила', 'есть', 'где', 'какой',
                             'найти', 'where', 'show', 'find', 'section'})
    for course in courses:
        for name in (*ALIASES[course], course, CATALOG[course][0]):
            terms.difference_update(re.findall(r'[a-zа-яё0-9]{4,}', name.casefold()))
    matches = []
    for page in database.wiki_references():
        if courses and page['course'] not in courses:
            continue
        for section in page['sections']:
            title = section['title']
            labels = wiki_topics(title)
            if re.search(r'teachers|staff|контакты|преподавател', title, re.I):
                continue
            scoped = _wiki_excerpt(section, requested)
            if scoped is None:
                continue
            specificity, excerpt = scoped
            priority = sum(10 if topic != 'rules' else 6 for topic in labels & topics)
            if 'test' in topics and re.search(r'коллоквиум|colloc', question, re.I):
                priority += 10 * bool(re.search(r'коллоквиум|colloc', title, re.I))
            text = f'{title} {excerpt}'.casefold()
            score = sum(1 for term in terms if term in text)
            exact = re.search(r'(?<!\w)' + re.escape(title.rsplit(' / ', 1)[-1].casefold()) + r'(?!\w)', question.casefold())
            if exact:
                priority += 30
            elif not priority and not (wiki_topics(excerpt) & topics) and not score:
                continue
            matches.append(((specificity, priority + min(score, 5)), {
                **section, 'text': excerpt, 'course': page['course'], 'checked': page['checked'],
                'copied': page['copied'], 'stale': page['stale'],
                'mirror': urlsplit(page['url']).hostname != urlsplit(WIKI_ORIGIN).hostname,
            }))
    matches.sort(key=lambda match: match[0], reverse=True)
    return [match for _, match in matches[:4]]
