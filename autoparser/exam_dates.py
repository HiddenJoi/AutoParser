import re

from .academic import item_course
from .answer_format import answer_payload
from .assistant_lookup import refs, wiki_citations
from .catalog import CATALOG
from .grade_questions import period
from .model import deadline_label
from .wiki_reference import ALIASES, mentioned_courses, search_references


EXAM = r'\b(?:экзамен[а-яё]*|exam(?:ination)?s?)\b'
WHEN = r'\b(?:когда|дат[ауые]|числ[ао]|во сколько|when|date)\b'
SCORE = r'оценк|балл|результат|выставил|поставил|\b(?:grade|score|mark)s?\b'
MONTH = (r'(?:январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)[а-я]*|'
         r'(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*')
DATE = (rf'(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[./]\d{{1,2}}[./]\d{{2,4}}|\d{{1,2}}\.\d{{2}}|'
        rf'\d{{1,2}}\s+(?:{MONTH})(?:\s+\d{{4}})?|(?:{MONTH})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?)')
EXAM_DATE = re.compile(rf'{EXAM}(?:\s+(?:date|is|will|be|held|on|scheduled|for|the|состоится|будет|'
                       rf'пройд[её]т|назначен|перенес[её]н|на|по|предмету))*\s*[:—–|-]?\s*{DATE}\b|'
                       rf'{DATE}\b\s*[:—–|-]?\s*(?:(?:состоится|будет|пройд[её]т)\s+)?{EXAM}', re.I)
UNCONFIRMED = re.compile(r'отмен|предварительн|предположительн|под вопросом|не подтвержд|'
                         r'cancel|tentative|unconfirmed|provisional|to be confirmed', re.I)


def exam_date_answer(reader, question, state, prev, target):
    selected = prev.get('exam_options', {}).get(question.casefold())
    state.pop('exam_options', None)
    course_reply = prev.get('awaiting') == 'exam_course' and len(question.split()) <= 6 and mentioned_courses(question)
    if not selected and not course_reply:
        if not (re.search(WHEN, question, re.I) and not re.search(SCORE, question, re.I)
                and re.search(EXAM, question + ' ' + (target['title'] if target else ''), re.I)):
            return None
        if not target and not re.search(r'\b(?:у меня|мо[йяи]|моего|моему|мо[её]м|мне|my)\b', question, re.I):
            return None
    state.update(intent='exam_date', focus=None)
    for key in ('scores', 'goal', 'exact', 'component', 'scenario_question'):
        state.pop(key, None)
    if selected:
        target = reader.db.academic.get(reader.uid, selected)
        if not target:
            return answer_payload('Выбранная карточка экзамена больше недоступна.')
    if re.search(r'\b(?:wiki|вики)\b', question, re.I):
        cards = []
    else:
        cards = [target] if target and re.search(EXAM, target['title'], re.I) else reader.items(None)
    requested = period(reader.term or '')
    cards = [card for card in cards if re.search(EXAM, card['title'], re.I)
             and not re.search(r'подготов|к экзамену|регистрац|registration|preparation|practice exam', card['title'], re.I)
             and (target or not card['completed_at'])
             and (not requested or period(card['title']) in (None, requested))]
    if len(cards) > 1:
        options = {f"{n}. {card['subject']} · {card['title']}": card['id'] for n, card in enumerate(cards, 1)}
        state['exam_options'] = {label.casefold(): identity for label, identity in options.items()}
        return {**answer_payload('Какую карточку экзамена посмотреть?'), 'choices': list(options)}
    lines, sources = [], []
    courses = reader.courses
    if cards:
        card, = cards
        state['focus'] = card['id']
        if course := item_course(card):
            courses = [course]
            state['course'] = course
        if card['deadline']:
            lines.append(f"Срок в карточке «{card['title']}» — {card['deadline_label']}.")
            if card.get('deadline_conflict'):
                lines.append(f"В исходной записи другой срок — {deadline_label(card['source_deadline'])}.")
            if card['update_failed']:
                lines.append('Последнее обновление карточки не удалось.')
            sources.extend(refs(cards))
    dated_sections = []
    if len(courses) == 1:
        course, = courses
        course_names = '|'.join(re.escape(name) for name in (CATALOG[course][0], *ALIASES[course]))
        sections = search_references(reader.db, question, courses, {'exam', 'deadline'}, term=reader.term)
        for section in sections:
            for line in section['text'].splitlines():
                if UNCONFIRMED.search(line):
                    continue
                event_text = re.sub(rf'\s+(?:по|in|for)\s+(?:{course_names})(?!\w)', '', line, flags=re.I)
                heading_date = (re.fullmatch(rf'{DATE}[.]?', line.strip(), re.I)
                                and re.fullmatch(rf'{EXAM}(?: date)?', section['title'].rsplit(' / ', 1)[-1], re.I))
                if EXAM_DATE.search(event_text) or heading_date:
                    lines.append('В Wiki курса: ' + line.strip())
                    dated_sections.append(section)
                    break
    if not courses and not cards:
        choices = [entry[0] for entry in CATALOG.values()]
        state['awaiting'] = 'exam_course'
        return {**answer_payload('По какому предмету проверить дату экзамена?'), 'choices': choices}
    if not dated_sections:
        lines.append('Подтверждённая дата экзамена не найдена.')
    sources.extend(wiki_citations(dated_sections))
    return answer_payload('\n'.join(lines), sources)
