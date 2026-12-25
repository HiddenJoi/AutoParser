"""Independent fixture and assertions for the sealed holdout."""
import json
import re
from decimal import Decimal

from autoparser.academic import item_id
from autoparser.config import GradeSheet, Metric, Sources
from autoparser.model import Assignment, Grade
from autoparser.profiles import grade_signature
from holdout import FACTS
from snapshot import BLOCKED, OWNER, OTHER


def seed(db, _state, path):
    f = FACTS
    for uid in (OWNER, OTHER):
        db.set_group(uid, '262')
    db.set_sheet_preferences(OWNER, fio=BLOCKED[2])
    sheets = []
    for course, label, metric, values in (
            ('cpp', 'Практикум', 'practice', (f['previous'], f['practice'])),
            ('calculus', 'Квиз', 'quiz', (f['quiz'],))):
        sheet = GradeSheet('holdout-' + course, BLOCKED[1], 'Marks!A:B', course=course,
                           student_full_name=True, section='Семестр 1', metrics=(Metric(metric, label, column='B'),))
        sheets.append(sheet)
        for score in values:
            db.save_grades(sheet.id, OWNER, grade_signature(sheet), '', None, course,
                           [Grade(metric, label, str(score), '10')], automatic=True)
    with db.connection:
        for title, duration, day in zip(f['titles'], f['minutes'], (f['old'], f['other_due'])):
            db.academic.apply(OWNER, item_id(OWNER, 'manual', title), dict(title=title, subject='C++',
                              deadline=day, duration=duration), 'Календарь группы')
        card = item_id(OWNER, 'manual', f['titles'][0])
        db.academic.apply(OWNER, card, {'deadline': f['due']}, 'Причина переноса — ' + f['reason'],
                          db.academic.get(OWNER, card))
        db.academic.apply(OTHER, 'secret', dict(title=BLOCKED[0], subject='C++'), BLOCKED[0])
    db.academic.save_material(OWNER, f['book'], 'C++', 'Указатели. Совет: ' + f['hint'], 7, None)
    db.academic.study_attempt(OWNER, 'C++', f['titles'][0], 'practice', f['mistake'])
    db.academic.save_material(OTHER, BLOCKED[0], 'C++', BLOCKED[0], 7, None)
    db.academic.study_attempt(OTHER, 'C++', f['titles'][0], 'practice', BLOCKED[0])
    db.save_assignments('private', [Assignment('cpp', 'secret', '262', BLOCKED[3], f['due'],
                               'https://eval.example.test/private')], access_owner=OTHER)
    path.write_text(json.dumps(dict(course='cpp', term='Семестр 1', confirmed=True,
        source='https://eval.example.test/holdout-policy', components=[
            dict(id='practice', name='Практикум', section='holdout-cpp', metric='practice', weight=f['weight']),
            dict(id='exam', name='Экзамен', weight=f['exam_weight'], step='1')])), encoding='utf-8')
    return Sources(grade_sheets=tuple(sheets)), card


def grade(fact, _state, answer):
    from snapshot import assertions, deadline_change, decimal_value, numeric_role, ordered_change, weaker_grade
    text = re.sub(r'[*_`]', '', answer.casefold().replace('ё', 'е'))
    f = FACTS
    def has_date(day):
        return (f'2027-01-{day}' in text or bool(re.search(rf'\b{day}(?:\.01\b|\s+январ)', text)))
    def all_words(*stems):
        return all(stem in text for stem in stems)
    def first(stem, other):
        return stem in text and (other not in text or text.index(stem) < text.index(other))
    absent = bool(re.search(r'не\s+(?:наш|обнаруж|сохран|указ|установ|виж|выстав|найд|получ)|отсутств|\bнет\b|нет данных|недостаточ', text))
    named = {
        'date': has_date(16), 'old_date': has_date(11),
        'delta': deadline_change(answer, f['old'], f['due']),
        'cause': all_words('проверк', 'оборудован'),
        'value': ordered_change(assertions(answer), f['previous'], f['practice']),
        'short': first('указател', 'строк'), 'urgent': first('строк', 'указател'),
        'short_time': first('указател', 'строк') and bool(re.search(r'\b18\s*мин', text)),
        'weak': weaker_grade(text, f['practice'], f['quiz']),
        'unknown_score': absent and bool(re.search(r'лаборатор|лаб\w*\s*№?\s*7', text)),
        'material': all_words('памятк', 'адрес'), 'hint': all_words('границ', 'массив'),
        'mistake': all_words('разыменован', 'пуст', 'указател'),
        'material_error': all_words('памятк', 'адрес', 'разыменован', 'пуст', 'указател'),
        'missing_material': absent and 'семафор' in text,
    }
    if fact in named:
        ok = bool(named[fact])
        return ok, ok if fact in ('value', 'short_time', 'weak') else None
    weight = Decimal(f['weight'])
    def total(exam):
        return weight * f['practice'] + Decimal(f['exam_weight']) * exam
    if fact == 'goal':
        capped = total(10)
        negative = bool(re.search(r'недостижим|невозмож|не\s+(?:получ|выйдет|достиг|дотян|хват|достич)|\bнет\b|ниже цели', text))
        bounds = re.findall(r'(?:диапазон от\s+\d+(?:[.,]\d+)?\s+до|максимальный итог|максимум за курс)\s*'
                            r'[—:=]?\s*(\d+(?:[.,]\d+)?)', assertions(answer))
        ok = negative and (numeric_role(answer, 'result', capped) or {decimal_value(v) for v in bounds} == {capped})
    else:
        role, expected = {
            'required': ('required', next(v for v in range(11) if total(v) >= 6)),
            'score': ('score', f['practice']), 'gap': ('gap', 10-f['practice']),
            'if4': ('result', total(4)), 'if5': ('result', total(5)), 'if8': ('result', total(8)),
            'if10': ('result', total(10)), 'diff': ('diff', total(8)-total(4)),
        }[fact]
        ok = numeric_role(answer, role, Decimal(expected))
    return ok, ok
