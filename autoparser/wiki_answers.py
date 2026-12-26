"""Extractive answers to recurring course questions. Every quotation comes from the current Wiki snapshot."""
import re
from urllib.parse import urlsplit

from .assistant_lookup import wiki_citations
from .catalog import CATALOG, GROUPS, WIKI_ORIGIN
from .course_directory import for_group
from .grade_questions import period
from .hse_answers import cite, evidence, group_for, insufficient
from .study_data import recent
from .wiki_reference import _wiki_excerpt


# Map intents to section headings, never store answers, dates or course weights here.
HEADINGS = (
    (r'плагиат|списыв|нейросет|чатгпт|chatgpt|(?:\bии\b|\bai\b).*|искусственн\w* интеллект', r'plag|плагиат'),
    (r'округл|rounding', r'rounding|округл'),
    (r'нормализ|нормиров', r'normalization|нормализ'),
    (r'факультатив|грамматик|grammar', r'grammar|грамматик'),
    (r'куда .*сда|как (?:сдавать|отправ|сдать).*домаш|classroom|формат.*(?:дз|домаш)|'
     r'latex|латех|печатн|от руки|рукописн|ворд|в word', r'submission|сдача работ'),
    (r'запи[сш].*экран|\bobs\b|наушник|видео.*контрольн', r'control works?'),
    (r'вес|вклад|сколько процент|сколько да[её]т|дол[яю]|коэффициент|влияет на итог', r'grading|оцениван'),
    (r'пересдач|пересдат|retak', r'retak|пересдач'),
    (r'бонус|дополнительн\w* балл', r'bonus|бонус'),
    (r'что (?:нужно )?знать до|пререквизит|требовани\w* к знаниям', r'prerequisite'),
    (r'к кому обраща|кому писать|куда писать', r'contact and escalation|whom should i'),
    (r'литератур|учебник|список книг', r'bibliography|recommended reading'),
    (r'программа курса|какие темы|содержание курса|темы курс', r'course contents|course description|syllabus'),
    (r'колло[кв]|колоквиум|коллок|коллоквиум|colloq|colloc', r'colloq|colloc|коллоквиум'),
    (r'экзамен|\bexam\b', r'(?:^|/ |december )exam(?:\s*\d)?$|экзамен'),
    (r'контрольн|\bcw\b|мидтерм', r'control works?|midterm|контрольн'),
)
GRADE_LINE = (
    (r'контрольн|мидтерм|\bcw', r'control work|midterm|CW\d?'),
    (r'семинар', r'seminar'), (r'квиз', r'quiz'), (r'колло[кв]', r'colloq'),
    (r'экзамен', r'exam'), (r'лаб', r'lab'), (r'домаш|\bдз\b', r'homework|\bhw'),
    (r'контест', r'contest'),
)
TRIGGER = re.compile(r'как|когда|како|сколько|чем|в чем|можно|расскажи|разреш|будет|кто|правил|во сколько|'
                     r'услов|нужн|длится|дат[ауы]|запрещ|где|использ|к кому|сдава|обязател|вес|вики|wiki')
OWN = re.compile(r'у меня|мои\b|мой\b|мо[её]м\b|моя\b|поставил|набрал|набр[ао]|мне выстав|получил|сдал ли')
TENTATIVE = re.compile(r'\b(?:TBD|TBA|to be announced|tentative|предварительн\w*|уточняется)\b', re.I)

ROLE_NAMES = {'teacher': 'Преподаватель', 'assistant': 'Ассистент', 'lecturer': 'Лектор',
              'lecturer_assistant': 'Ассистент лектора',
              'head': 'Старший ассистент', 'consultations': 'Консультации', 'classroom': 'Google Classroom'}


def directory_answer(reader, q):
    if reader.focus or re.search(r'оценк|балл|пересдач|расписани|поменя|замен|отмен|ваканс|оплат', q):
        return None
    requested = next((role for rule, role in (
        (r'\bclassroom|классрум|куда .*сда.*(?:дз|домаш)', 'classroom'),
        (r'ассистент лектора', 'lecturer_assistant'),
        (r'главн\w* ассистент|старш\w* ассистент|head ta', 'head'),
        (r'ассистент|помощник преподавателя|teaching assistant', 'assistant'),
        (r'консультаци', 'consultations'),
        (r'лектор|читает лекц|вед[её]т лекц', 'lecturer'),
        (r'семинарист|кто .*вед[её]т|кто .*препода[её]т|преподавател|учител|семинарск\w* занятия|'
         r'у кого (?:практик[аиу]|семинар)', 'teacher')
    ) if re.search(rule, q)), None)
    if not requested:
        return None
    if requested == 'classroom' and not re.search(r'\bclassroom|классрум', q) and reader.courses != ['calculus']:
        return None
    if len(reader.courses) != 1:
        return {**insufficient('Уточни предмет для поиска в таблице групп Wiki.'),
                'choices': [CATALOG[k][0] for k in reader.courses or CATALOG]}
    course = reader.courses[0]
    audience = group_for(reader.db, reader.uid, q)
    if not audience:
        return {**insufficient('Для какой группы посмотреть Wiki?'), 'choices': list(GROUPS)}
    snap = reader.db.study.snapshot('directory:' + course)
    if not snap or not snap['body']:
        return None
    data = snap['body']
    title = CATALOG[course][0] + ' · ' + audience
    page = next((r for r in reader.db.wiki_references() if r['course'] == course), None)
    ref = cite(title + ' · Wiki', data['url'], snap)
    if (snap['error'] or not recent(snap['checked'], 24 * 7) or (page and page['stale'])):
        return insufficient('Нет свежей версии таблицы групп Wiki.', [ref])
    entries = [e for e in for_group(data, audience) if e['role'] == requested]
    if not entries:
        if requested == 'classroom' and not re.search(r'ссылк|классрум|classroom', q):
            return None
        return insufficient('В Wiki не удалось подтвердить данные для этого предмета и группы.', [ref])
    if requested == 'classroom':
        if len(entries) != 1:
            return insufficient('Для группы опубликовано несколько разных ссылок. Сверь их в Wiki.', [ref])
        link = cite(title + ' · Google Classroom', entries[0]['url'])
        return evidence('Домашние задания · ' + title + '\nGoogle Classroom группы — в источниках.', [ref, link])
    scoped = []
    for entry in entries:
        label = list(dict.fromkeys(g for g in entry['groups'] if g.split('-')[0] == audience.split('-')[0]))
        line = f"{ROLE_NAMES[requested]} · {', '.join(label)} · {entry['text']}"
        if line not in scoped:
            scoped.append(line)
    if len(scoped) > 1 and any(len(e['groups']) > 1 and '-' not in e['groups'][0] for e in entries):
        return insufficient('В Wiki общая колонка для нескольких групп. Однозначного соответствия нет.', [ref])
    return evidence('\n'.join([title, *scoped]), [ref])


def _supported_summary(text):
    """Small bilingual vocabulary for recurring instructions. Qualifiers stay next to the quote."""
    message = []
    if 'Google Classroom of your group' in text and 'should be submitted' in text:
        message.append('Сдавать через Google Classroom своей группы. Ссылки по группам есть в разделе Wiki.')
    if 'Handwritten solutions only.' in text:
        message.append('Принимаются только рукописные решения. Ниже указано, к каким заданиям относится правило.')
    if 'Students may not consult any sources during the exam.' in text:
        message.append('Во время экзамена пользоваться источниками нельзя.')
    if 'using AI is not generally authorized' in text:
        message.append('По общему правилу использование ИИ не разрешено.')
    if 'normalization can move grades either up or down' in text:
        message.append('Нормализация зависит от результатов потока. Оценка может измениться в обе стороны.')
    if 'If plagiarism or AI is detected' in text and 'score of “0”' in text:
        message.append('При выявлении плагиата или ИИ за работу ставят 0.')
    return '\n'.join(message)


def _focused_text(text, q):
    # Select complete sentences or rows. Do not cut a condition off a grading formula.
    if len(text) < 740:
        return text
    lines = text.splitlines()
    filter_ = next((r for r in ('obs', 'headphone', 'latex', 'telegram', 'classroom') if r in q), None)
    if 'наушник' in q:
        filter_ = 'headphone'
    if filter_:
        selected = [line for line in lines if filter_ in line.casefold()]
        if selected:
            return '\n'.join(dict.fromkeys([lines[0], *selected]))
    if len(text) <= 1300:
        return text
    end = max(text.rfind('. ', 600, 1300) + 1, text.rfind('\n', 600, 1300))
    return text[:end] if end > 0 else text


def course_answer(reader, q, *, select_sections=False):
    if len(reader.courses) != 1 or reader.focus or OWN.search(q):
        return None
    if re.search(r'сценар|а если|если (?:я|на)|прогноз|минимум|как (?:счита|рассчит)|формул|сколько (?:надо|нужно)'
                 r'|требуется (?:набрать|получить)|сколько за|оценили|выставлен|сколько .*балл\w* за', q):
        return None
    found = next(((pattern, head) for pattern, head in HEADINGS if re.search(pattern, q)), None)
    if not found:
        return None
    _, head = found
    if not TRIGGER.search(q) and head in (HEADINGS[-1][1], HEADINGS[-2][1], HEADINGS[-3][1]):
        return None
    course = reader.courses[0]
    page = next((r for r in reader.db.wiki_references() if r['course'] == course), None)
    if not page:
        return None
    sections = []
    requested = period(q)
    number = re.search(r'(?:перв\w*|втор\w*|\d+[-й]*)\s+экзамен|экзамен\w*\s*№?\s*\d+', q)
    exam = None
    if number:
        exam = ('1' if 'перв' in number[0] else '2' if 'втор' in number[0]
                else re.search(r'\d+', number[0])[0])
    for entry in page['sections']:
        if not re.search(head, entry['title'], re.I):
            continue
        if exam and re.search(r'\bexam\s*\d', entry['title'], re.I) and not re.search(
                rf'\bexam\s*{exam}\b', entry['title'], re.I):
            continue
        if 'grading' in head:
            if 'rounding' in entry['title'].casefold() or 'penalties' in entry['title'].casefold():
                continue
            match = next((value for key, value in GRADE_LINE if re.search(key, q)), None)
            if match and not re.search(match, entry['text'], re.I):
                continue
        if 'colloq' in head and 'grading' in entry['title'].casefold() and not re.search('оцен|балл', q):
            continue
        scoped = _wiki_excerpt(entry, requested)
        if not scoped:
            continue
        specificity, body = scoped
        if 'grading' in head and ' | ' in body and match:
            lines = [line for line in body.splitlines() if ' | ' in line and re.search(match, line, re.I)]
            if lines:
                body = '\n'.join(lines)
        sections.append(dict(entry, course=course, text=body, checked=page['checked'], stale=page['stale'],
                             mirror=urlsplit(page['url']).hostname != urlsplit(WIKI_ORIGIN).hostname,
                             copied=page['copied'], specific=specificity))
    if not sections:
        return None
    if requested and requested[1] and any(s['specific'] for s in sections):
        sections = [s for s in sections if s['specific']]
    if all(all(TENTATIVE.search(line) for line in s['text'].splitlines() if line.strip()) for s in sections):
        return insufficient('В этом разделе Wiki информация пока не подтверждена.', wiki_citations(sections[:2]))
    if re.search(r'допуск|недопу|допустят|допустили', q):
        rules = [s for s in sections if re.search(r'допуск|допущ|admi(?:t|ssion)|eligible|eligibility', s['text'], re.I)]
        if not rules:
            return insufficient('Условия допуска в найденных разделах не подтверждены.', wiki_citations(sections[:2]))
        sections = rules
    if re.search(r'когда|дат[ауы]|какого числа', q):
        dated = [s for s in sections if re.search(r'\b(?:\d{1,2}[./]\d{1,2}[./]\d{2,4}|'
                   r'(?:september|october|november|december|january|february|march|april|may|june)\s+\d+|'
                   r'(?:mon|tues|wednes|thurs|fri|satur|sun)day\s+\d{1,2}:\d{2}|'
                   r'(?:past|of|after|in)\s+module\s*\d+)', s['text'], re.I) and not TENTATIVE.search(s['text'])]
        if not dated:
            return insufficient('В разделе курса не нашёл подтверждённой даты.', wiki_citations(sections[:2]))
        sections = dated
        if select_sections and 'экзамен' in q and not re.search(r'wiki|вики', q):
            # The cloud selector can disambiguate public Wiki excerpts but may not write its own date.
            return None
    refs = wiki_citations(sections[:3])
    if page['stale'] or not recent(page['checked'], 7 * 24):
        return insufficient('Не удалось подтвердить актуальность раздела Wiki. Проверь его по ссылке.', refs)
    excerpts = []
    for s in sections[:3]:
        text = _focused_text(s['text'], q)
        summary = _supported_summary(text)
        excerpts.append((summary + '\n' if summary else '') + s['title'] + '\n' + text)
    return evidence('\n\n'.join(excerpts), refs, partial=len(sections) > 3)
