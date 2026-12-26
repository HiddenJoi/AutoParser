"""Recognise requested grade operations separately from the numbers used as inputs."""
import re

from .grade_questions import PERIOD, work_match
from .model import SourceError
from .student_grades import decimal


NUMBER = r'\d+(?:[.,]\d+)?'
MARK = rf'(?<![\w-])(?:-?{NUMBER}(?:\s*(?:/|из)\s*{NUMBER})?|максимум|(?<=на )минимум)(?!\w)'
WORD_SCORES = (
    ('0', r'нол[ья]|нуль'), ('1', r'один|единиц[ауы]'), ('2', r'два|две|двойк[ауы]'),
    ('3', r'три|тройк[ауы]'), ('4', r'четыре|четверк[ауы]'), ('5', r'пять|пятерк[ауы]'),
    ('6', r'шесть|шестерк[ауы]'), ('7', r'семь|семерк[ауы]'), ('8', r'восемь|восьмерк[ауы]'),
    ('9', r'девять|девятк[ауы]'), ('10', r'десять|десятк[ауы]'),
)
SCORE_WORD = re.compile(r'\b(?:' + '|'.join('(' + pattern + ')' for _, pattern in WORD_SCORES) + r')\b')
PROBABILITY = re.compile(r'шанс|вероятност')
HYPOTHESIS = re.compile(r'\bесли\b|допусти|предполож|допустим|представ|пример[яьи]|при\b|получится|'
                        r'сценари|смоделир|улучш|повыс|вместо|сдам|сдать|сдаче|получу|будет|вышло бы')
PROJECTION = re.compile(r'прогноз|рассчита|посчита|смоделир|моделир|достижим|дости(чь|г)|дотян|вытян|итог|за курс')
DIFFERENCE = re.compile(r'на сколько|насколько|разниц|сравн|измен|выраст|упад|сниз|увелич|против|вместо')
GOAL_PREFIX = (r'итог(?:ов\w*)?(?:\s+(?:балл|оценк\w*|результат|будет|был))?|цель(?:\s+в)?|целюсь на|для(?:\s+итог\w*)?|'
               r'хотя бы|не ниже|не меньше|ровно|набрать|выйти на|(?:вы|до)тян\w*(?:\s+\w+){0,2}?\s+(?:до|на)')


def normalized(text):
    text = text.casefold().replace('ё', 'е')
    # Keep the period unit for phrases like «8 за семестр», but never read its number as a mark.
    text = PERIOD.sub(lambda m: m['unit'] or m['first_unit'], text)
    return SCORE_WORD.sub(lambda match: WORD_SCORES[match.lastindex - 1][0], text)


def target_span(text):
    for pattern in (rf'\b(?:{GOAL_PREFIX})\s*[:=—-]?\s+({NUMBER})\b',
                    rf'\b({NUMBER})(?:\s*(?:/|из)\s*10)?(?:\s+балл\w*)?\s+(?:в итоге|за курс|достижим|за семестр|за модуль)'):
        if found := re.search(pattern, text):
            return found
    if found := re.search(rf'\bполучить\s+({NUMBER})\b', text):
        if re.search(r'\bчтобы\s*$', text[:found.start()]) or re.search(r'\bесли\b', text[found.end():]):
            return found
    if PROBABILITY.search(text) or not HYPOTHESIS.search(text):
        return (re.search(rf'\b(?:получить|на)\s+({NUMBER})\b', text) or
                re.search(rf'\b({NUMBER})\s*(?:/|из)\s*10\b', text))
    return None


def goal_of(text):
    found = target_span(normalized(text))
    return found[1].replace(',', '.') if found else None


def pair_of(text):
    """Return the earlier and later assumptions, even when the newer one is mentioned first."""
    m = re.search(rf'({MARK})\s+(вместо|против|или|до|→|на)\s+({MARK})', text)
    if not m:
        m = re.search(rf'({MARK})\s+и\s+({MARK})', text) if DIFFERENCE.search(text) else None
        if m:
            return m[1], m[2]
        return None
    return (m[3], m[1]) if m[2] == 'вместо' else (m[1], m[3])


def components_for(text, parts):
    """Resolve component IDs/names and the existing subject-specific work vocabulary."""
    named = [p for p in parts if any(re.search(r'(?<!\w)' + re.escape(label.casefold()) + r'(?!\w)', text)
                                     for label in (p['name'], p['id']))]
    if named:
        return named
    pattern, number = work_match(text)
    if not pattern:
        return []
    matches = [p for p in parts if re.search(pattern, p['name'], re.I) or re.search(pattern, p['id'], re.I)]
    numbered = [p for p in matches if number and re.search(r'(?<!\d)' + number + r'(?!\d)', p['name']+' '+p['id'])]
    return numbered or matches


def assumption_text(text, target):
    if target:
        # The target and its scale are not a hypothetical component mark.
        start, end = target.span(1)
        text = text[:start] + ' ' + re.sub(rf'^\s*(?:/|из)\s*{NUMBER}\b', '', text[end:])
    return text


def value_for(token, part):
    if token == 'максимум':
        if 'maximum' not in part:
            raise SourceError('Шкала этого компонента не подтверждена. Укажи предполагаемый балл числом.')
        return part['maximum']
    if token == 'минимум':
        return '0'
    values = re.split(r'\s*(?:/|из)\s*', token)
    if len(values) > 1 and ('maximum' not in part or decimal(values[1]) != decimal(part['maximum'])):
        raise SourceError('Указанная шкала не совпадает со шкалой компонента ' + part['name'])
    return values[0].replace(',', '.')
