"""Public DSBA programme information and group timetable from www.hse.ru."""
import asyncio
import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from .catalog import GROUPS
from .model import SourceError, normalize
from .wiki_reference import fetch_reference

BASE = 'https://www.hse.ru/ba/data/'
TIMETABLE = BASE + 'timetable'
LESSONS = 'https://www.hse.ru/n/api/timetable2/lessons'
PAGES = {
    'office': 'studyoffice', 'calendar': 'academiccalendar', 'freshmen': '1year',
    'programme': '', 'about': 'about', 'faq': 'faq', 'practice': 'internships', 'transfer': 'transfer',
    'retakes': 'retake', 'pass': '/aup/security/propusk',
    'lmshelp': '/studyspravka/lms', 'start': '/studyspravka/start',
    'student_links': 'students/', 'forms': 'requests', 'services': 'onlineservices',
    'pilot': 'pilot', 'mobility': 'mobility', 'online': 'moocs', 'tuition': 'paymentdsba',
    'track_business': 'educationaltrack_business', 'track_finance': 'educationaltrack_finance',
    'track_research': 'educationaltrack_appliedresearch',
}
STUDENT_LINKS = frozenset(('timetabledsba1', 'timetable', 'academiccalendar', 'courses', 'documents',
                           'tutors', 'requests', 'onlineservices', 'tests', 'paymentdsba', 'mobility',
                           'moocs', 'ratings', 'vkr', 'diplomas', 'assessment', 'discounts', 'internships',
                           'studyoffice', 'transfer', '1year', 'pilot', 'graduationinternship', 'students'))


def student_links(soup, url, title):
    """Keep only links to named public sections. Ignore news, inline feeds and student lists."""
    links = {}
    for anchor in soup.select('a[href]'):
        full = urljoin(url, anchor['href'])
        if not full.startswith(BASE):
            continue
        path = full[len(BASE):].strip('/')
        text = normalize(anchor.get_text(' ', strip=True))
        if path in STUDENT_LINKS and 3 < len(text) <= 100:
            links.setdefault(path, dict(title=path, text=text, links=[dict(title=text, url=full)]))
    if not {'courses', 'requests', 'timetable'} <= links.keys():
        raise SourceError('Список студенческих сервисов изменился')
    return dict(title=title, url=url, sections=list(links.values()))


def tuition(root, add):
    for table in root.select('table'):
        rows = [[normalize(c.get_text(' ', strip=True)) for c in r.find_all(['td', 'th'], recursive=False)]
                for r in table.select('tr')]
        if not rows or len(rows[0]) != 5 or not re.fullmatch(r'2026\s*[/–-]\s*(?:20)?27 учебный год', rows[0][0]):
            continue
        if rows[0][1:] != [f'{n} курс' for n in range(1, 5)]:
            raise SourceError('Изменились столбцы стоимости обучения')
        rates = {}
        for row in rows[1:]:
            period = re.fullmatch(r'Стоимость обучения за (год|семестр), руб\.?', row[0], re.I) if row else None
            if not period or len(row) != 5 or not all(re.fullmatch(r'\d[\d ]{2,11}', c) for c in row[1:]):
                continue
            if period[1] in rates:
                raise SourceError('Неоднозначная стоимость обучения')
            rates[period[1]] = row
        if set(rates) != {'год', 'семестр'}:
            raise SourceError('Не найдены оба периода оплаты')
        for i, label in enumerate(rows[0][1:], 1):
            add(label, f'{label} · за год {rates["год"][i]} руб. · за семестр {rates["семестр"][i]} руб.')
        break
    else:
        raise SourceError('Нет таблицы стоимости обучения на 2026/27')
    text = normalize(root.get_text(' ', strip=True))
    for found in re.finditer(r'Срок оплаты за (первый|второй) семестр 2026/2027 учебного года\s*[—–-]?\s*'
                             r'до \d{1,2} [а-яё]+ 202[67]\b', text, re.I):
        add(found[1] + ' семестр', found[0])


def track_sections(root, add):
    for title in root.select('h3,h4'):
        label = normalize(title.get_text(' ', strip=True))
        if label == 'Дисциплины специализации':
            area = title.find_next_sibling(class_='course_program__group')
            if area:
                add(label, area.get_text(' · ', strip=True), area)
            continue
        blocks = []
        for sibling in title.next_siblings:
            if not isinstance(sibling, Tag):
                continue
            if sibling.name in ('h3', 'h4') or sibling.select_one('h3,h4'):
                break
            blocks.append(sibling.get_text(' ', strip=True))
        if blocks:
            add(label, ' '.join(blocks))


def parse_programme(key, html, url):
    soup = BeautifulSoup(html, 'html.parser')
    main = soup.select_one('.main') or soup
    root = main.select_one('.post__text')
    heading = main.select_one('h1')
    title = normalize(heading.get_text(' ', strip=True)) if heading else 'Прикладной анализ данных'
    if key == 'student_links':
        return student_links(soup, url, title)
    if key == 'programme':
        root = main.select_one('.builder-section')
    if root is None:
        raise SourceError('Страница программы изменилась')
    for tag in root.select('script, style, form, nav, noscript, iframe, .share'):
        tag.decompose()
    sections = []

    def add(label, text, block=None):
        text = normalize(text)
        if not text:
            return
        links = []
        for anchor in block.select('a[href]') if isinstance(block, Tag) else []:
            link = urljoin(url, anchor['href'])
            parsed = urlsplit(link)
            if (parsed.scheme == 'https' and (parsed.hostname or '').endswith('.hse.ru') and not parsed.username
                    and not parsed.password and len(link) < 400 and anchor.get_text(strip=True)):
                links.append({'title': normalize(anchor.get_text(' ', strip=True))[:100], 'url': link})
        while text:
            end = len(text) if len(text) <= 1650 else max(text.rfind('. ', 650, 1649) + 1, 0) or 1650
            sections.append(dict(title=label or title, text=text[:end], links=links[:8]))
            text = text[end:].strip()

    if key == 'calendar':
        if not re.search(r'2026\s*[/–-]\s*(?:20)?27', title):
            raise SourceError('На странице другой учебный год')
        table = root.select_one('table')
        if not table:
            raise SourceError('Не найдена таблица учебного года')
        for row in table.select('tr'):
            cells = [normalize(c.get_text(' ', strip=True)) for c in row.find_all(['td', 'th'], recursive=False)]
            if len(cells) >= 2 and not re.search(r'модули\s*/', cells[0], re.I):
                add(cells[0], ' | '.join(cells))
        if not all(any(re.search(fr'\b{number}[-–\s].*модул', s['title'], re.I) for s in sections)
                   for number in range(1, 5)):
            raise SourceError('Проверь модули в графике учебного года')
        head = root.find(re.compile('^h[2-5]$'), string=re.compile('пересдач', re.I))
        if not head:
            head = next((h for h in root.select('h2,h3,h4') if 'пересдач' in h.get_text().casefold()), None)
        if head:
            add('График пересдач', ' '.join(n.get_text(' ', strip=True) if isinstance(n, Tag) else str(n)
                                            for n in head.next_siblings))
    elif key == 'tuition':
        tuition(root, add)
    elif key.startswith('track_'):
        track_sections(root, add)
    elif key == 'forms':
        for anchor in root.select('a[href]'):
            name = normalize(anchor.get_text(' ', strip=True))
            link = urljoin(url, anchor['href'])
            if name and link.startswith('https://www.hse.ru/') and len(link) < 400:
                sections.append(dict(title=name, text=name, links=[dict(title=name, url=link)]))
    elif key == 'online':
        for row in root.select('table tr'):
            cells = [normalize(c.get_text(' ', strip=True)) for c in row.find_all(['td', 'th'], recursive=False)]
            if len(cells) >= 3 and re.search(r'[1-4]\s*курс', cells[2]):
                add(cells[2], ' · '.join(cells))
    elif key == 'office':
        for card in root.select('.builder-section, .fa-person__item'):
            if card.find_parent(class_='builder-section'):
                continue
            heading = card.select_one('h3,h4')
            label = normalize(heading.get_text(' ', strip=True)) if heading else 'Сотрудники учебного офиса'
            add(label, card.get_text(' ', strip=True), card)
    elif key == 'freshmen':
        for item in root.select('.course_program__item'):
            head = item.select_one('.course_program__header')
            add(head.get_text(' ', strip=True) if head else title, item.get_text(' ', strip=True), item)
    elif key == 'programme':
        add(title, root.get_text(' ', strip=True))
    elif key in ('pass', 'lmshelp', 'start'):
        label = title
        for node in root.select('h2, h3, p, li'):
            if node.find_parent(['li', 'p']):
                continue
            text = normalize(node.get_text(' ', strip=True))
            if node.name in ('h2', 'h3'):
                label = text or label
            elif text and not text.startswith('Обновление информации'):
                add(label, text, node)
    else:
        label = title
        for child in root.children:
            if isinstance(child, Tag) and child.name in ('h2', 'h3', 'h4'):
                label = normalize(child.get_text(' ', strip=True))
                continue
            text = child.get_text(' ', strip=True) if isinstance(child, Tag) else str(child)
            if isinstance(child, Tag) and 'faq' in child.get('class', ()):
                label = text.partition('?')[0] + '?'
            add(label, text, child)
    if not sections:
        raise SourceError('На странице программы нет материалов')
    return dict(title=title, url=url, sections=sections)


async def refresh_programme(library, client):
    async def refresh(key, path):
        async with limit:
            try:
                url, html = await fetch_reference(client, urljoin(BASE, path), {'www.hse.ru'})
                data = await asyncio.to_thread(parse_programme, key, html, url)
                library.save('pad:' + key, data)
            except (httpx.HTTPError, LookupError, ValueError, httpx.InvalidURL):
                library.fail('pad:' + key, 'Не удалось обновить страницу программы')
            await asyncio.sleep(.35)

    limit = asyncio.Semaphore(2)
    await asyncio.gather(*(refresh(k, p) for k, p in PAGES.items()))


def group_ids(html):
    soup = BeautifulSoup(html, 'html.parser')
    ids = {}
    for option in soup.select('select[role=timetable-courses] option[data-groups]'):
        for name, value in json.loads(option['data-groups']):
            match = re.fullmatch(r'БПАД(26[1-7])', normalize(name))
            if match and re.fullmatch(r'[1-9]\d{0,9}', str(value)):
                group = match[1]
                if group in ids and ids[group] != str(value):
                    raise SourceError('Неоднозначный идентификатор группы')
                ids[group] = str(value)
    if not ids:
        raise SourceError('Группы ПАД не найдены')
    return ids


def parse_lessons(data, start, end):
    if (not isinstance(data, dict) or not isinstance(data.get('Lessons'), list)
            or not isinstance(data.get('StatusCode'), dict) or data['StatusCode'].get('Code') != 0
            or data.get('Count') != len(data['Lessons'])):
        raise SourceError('Неполное расписание ВШЭ')
    fields = ('date', 'beginLesson', 'endLesson', 'discipline', 'kindOfWork', 'auditorium', 'building', 'lecturer')
    lessons = []
    seen = set()
    for r in data['Lessons']:
        if not isinstance(r, dict):
            raise SourceError('Неверный формат занятия')
        if r.get('deletion_mark') or r.get('isBan'):
            continue
        row = {name: normalize(r.get(name))[:250] for name in fields}
        day = date.fromisoformat(row['date'])
        begins = datetime.strptime(row['beginLesson'], '%H:%M')
        ends = datetime.strptime(row['endLesson'], '%H:%M')
        if not start <= day <= end or not row['discipline'] or ends <= begins:
            raise SourceError('Неверная дата или время занятия')
        record = tuple(row.values())
        if record not in seen:
            seen.add(record)
            lessons.append(row)
    return sorted(lessons, key=lambda r: (r['date'], r['beginLesson'], r['discipline'], r['auditorium']))


async def refresh_timetable(library, client, groups, today):
    groups = sorted(set(g.split('-')[0] for g in groups) & set(GROUPS))
    if not groups:
        return
    try:
        _, page = await fetch_reference(client, TIMETABLE, {'www.hse.ru'})
        ids = await asyncio.to_thread(group_ids, page)
    except (httpx.HTTPError, ValueError, LookupError, TypeError, httpx.InvalidURL):
        for group in groups:
            library.fail('schedule:' + group, 'Не удалось проверить список групп')
        return
    start, end = today - timedelta(days=7), today + timedelta(days=28)
    for group in groups:
        try:
            query = dict(groupoid=ids[group], receiverType=3,
                         fromdate=start.strftime('%Y.%m.%d'), todate=end.strftime('%Y.%m.%d'))
            url = LESSONS + '?' + urlencode(query)
            _, raw = await fetch_reference(client, url, {'www.hse.ru'})
            rows = parse_lessons(json.loads(raw), start, end)
            library.save('schedule:' + group, dict(group=group, start=start.isoformat(), end=end.isoformat(),
                                                   url=TIMETABLE + '?' + urlencode(query), lessons=rows))
        except (httpx.HTTPError, ValueError, LookupError, TypeError, httpx.InvalidURL):
            library.fail('schedule:' + group, 'Не удалось получить расписание группы')
        await asyncio.sleep(.35)
