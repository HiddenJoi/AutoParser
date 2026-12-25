"""Local, versioned DSBA grading rules and owner-scoped grade scenarios."""
import json
import os
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from .catalog import CATALOG, WIKI_MIRROR, WIKI_ORIGIN, wiki_url
from .config import load_sources
from .grade_questions import grade_sections_for, period
from .model import SourceError, now_moscow
from .sheets import numeric_score
from .student_grades import calculate, decimal, load_policy


D = Decimal
REVISIONS = json.loads(Path(__file__).with_name('grading_revisions.json').read_text(encoding='utf-8'))
FINAL = 'За курс'
SEM1, SEM2 = 'Семестр 1', 'Семестр 2'
MOD1, MOD3 = 'Модуль 1', 'Модуль 3'
M1, M2 = 'M1 до бонусов', 'M2 с бонусами'
TERMS = {
    'cpp': (FINAL,), 'linear': (SEM1, SEM2, FINAL), 'english': (SEM1, SEM2, FINAL),
    'calculus': (SEM1, SEM2), 'discrete': (MOD1, MOD3, FINAL), 'economics': (FINAL, M1, M2),
}
DESCRIPTIONS = {
    'cpp': 'Веса экзамена, контестов, CW1, CW2, лабораторных и коллоквиума составляют 30%, 10%, 10%, 10%, 25% и 15%. Правило округления и способ объединить отдельные лабораторные и контесты в этом разделе не указаны. Сценарий даёт взвешенный балл до округления.',
    'calculus': 'В первом семестре G1 зависит от мидтерма, коллоквиума, среднего лучших 70% квизов, ДЗ, экзамена и бонуса до 1. Первый итог округляется и ограничивается 10. За курс округляется 0,4 × G1 + 0,6 × G2 по неокруглённым оценкам. В формуле G2 множителем для HW2 указан Q1. Предел годового балла и шкалу Bonus2 в этой редакции нужно уточнить.',
    'discrete': 'Первый промежуточный итог — поровну HW_A и Exam1. Во втором веса HW_B, HW_Test_B, коллоквиума, бонуса и Exam2 составляют 8,5%, 21%, 29,5%, 6% и 35%. За курс округляется сумма 30% первого и 70% второго неокруглённых результатов.',
    'linear': 'Накопленная оценка равна (5 × устная + 4 × письменная + 4 × квизы + 3 × ДЗ) / 16. Экзамен весит 30%, накопленная — 70%. Дробная часть от 0,2 до 0,7 включительно округляется вверх при посещаемости от 66%. За год первый и второй семестровые итоги весят 25% и 75%, округление использует годовую посещаемость.',
    'english': 'В каждом семестре 60% составляет накопленная оценка и 40% экзамен. Накопленная состоит из 40% посещаемости и работы, 30% ДЗ и 30% тестов. Ниже 7 семестровый балл округляется вниз, от 7 — арифметически. За год применяется арифметическое округление среднего двух семестровых оценок. Балл экзамена вводится после экзаменационного округления.',
    'economics': 'M1 — результат из 100 до бонусов. Веса квизов и семинаров — по 10%, коллоквиумов — по 15%, контрольной и экзамена — по 25%. M2 = M1 + бонус до 5. Границы итоговых оценок устанавливаются после результатов потока. Точного перевода M2 в оценку из 10 пока нет.',
}


def _public_source(course, page):
    record = REVISIONS[course]
    url = wiki_url(course, WIKI_ORIGIN)
    if page:
        titles = {section['title'] for section in record['sections']}
        rows = [(s['title'], s['text']) for s in page['sections'] if s['title'] in titles]
        digest = sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()
        location = urlsplit(page['url'])
        same_page = (location.scheme == 'https' and location.hostname in
                     (urlsplit(WIKI_ORIGIN).hostname, urlsplit(WIKI_MIRROR).hostname) and
                     location.path.rstrip('/') == urlsplit(url).path)
        old = page['stale'] or not _fresh(page['checked']) or page['copied'] and not _fresh(page['copied'])
        current = 'changed' if digest != record['digest'] or not same_page else 'stale' if old else 'matched'
    else:
        current = 'archived'
    links = [{'title': section['title'], 'url': url + '?oldid=' + str(record['revision']) + '#' + section['anchor']}
             for section in record['sections']]
    return {'sources': links, 'revision': record['revision'], 'freshness': current, 'academic_year': '2026/27',
            'checked': page['checked'] if page else None, 'copied': page['copied'] if page else None}


def _term(course, value):
    if value is None or not str(value).strip():
        return TERMS[course][0] if len(TERMS[course]) == 1 else None
    text = str(value).casefold().strip()
    for option in TERMS[course]:
        if text == option.casefold() or (period(option) and period(text) == period(option)):
            return option
    if text in ('год', 'итог', 'курс', 'годовой', 'final', 'course', 'за год'):
        return SEM2 if course == 'calculus' else FINAL
    if course == 'calculus' and text == FINAL.casefold():
        return SEM2
    if course == 'economics' and text in ('m1', 'm2'):
        return M1 if text == 'm1' else M2
    return None


def _override_policy(course, term, path):
    path = path if path is not None else os.getenv('STUDENT_GRADING_POLICY', '').strip()
    if path:
        policy = load_policy(path)
        annual = {'за курс', 'за год', 'год', 'годовой'}
        if policy['course'] == course and (not term or term.casefold() == policy['term'].casefold() or
                                          term.casefold() in annual and policy['term'].casefold() in annual or
                                          period(term) and period(term) == period(policy['term'])):
            return policy
    return None


def rules(database, course, term=None, *, policy_path=None):
    if not isinstance(course, str) or term is not None and not isinstance(term, str):
        raise SourceError('Укажи предмет и период текстом')
    policy = _override_policy(course, term, policy_path)
    if policy:
        description = ' · '.join(f"{p.get('name', p['id'])}: {p['weight'] * 100:g}%" for p in policy['components'])
        return {'status': 'ok', 'course': course, 'term': policy['term'], 'rules': [description],
                'sources': [{'title': 'Подтверждённая формула', 'url': policy['source']}],
                'freshness': 'operator_confirmed', 'answer_ru': description}
    if course not in TERMS:
        return {'status': 'unavailable', 'course': course, 'term': term, 'choices': list(TERMS),
                'sources': [], 'rules': [], 'answer_ru': 'Для этого курса нет проверенной формулы.'}
    page = next((r for r in database.wiki_references() if r['course'] == course), None)
    result = _public_source(course, page)
    chosen = _term(course, term)
    result.update(course=course, term=chosen, choices=list(TERMS[course]), rules=[DESCRIPTIONS[course]],
                  status='ok' if chosen else 'choose_term', answer_ru=DESCRIPTIONS[course])
    if result['freshness'] == 'changed':
        result.update(status='rule_changed', answer_ru='Раздел правил Wiki изменился. Для расчёта нужно проверить новую версию.')
        result['rules'] = [s['text'] for s in page['sections'] if s['title'] in {e['title'] for e in REVISIONS[course]['sections']}][:8]
        result['sources'] = [{'title': 'Текущая страница курса', 'url': page['url']}]
    elif not chosen:
        result['answer_ru'] += ' Уточни период: ' + ', '.join(TERMS[course]) + '.'
    return result


def _part(key, name, binding=None, maximum=10, *, percent=False):
    return {'id': key, 'name': name, 'binding': binding, 'maximum': D(maximum), 'percent': percent}


def _weighted(values, weights):
    return sum(values[key] * D(weight) for key, weight in weights.items())


def _rounded(value):
    return value.quantize(D(1), rounding=ROUND_HALF_UP)


def _attendance_round(value, attendance):
    floor = value.to_integral_value(rounding=ROUND_FLOOR)
    fraction = value - floor
    return floor + int(fraction > D('.7') or fraction >= D('.2') and attendance >= 66)


def _formula(course, term):
    if course == 'cpp':
        weights = {'exam': '.3', 'contest': '.1', 'cw1': '.1', 'cw2': '.1', 'lab': '.25', 'colloc': '.15'}
        parts = [_part(k, name, ('general', col) if col else None) for k, name, col in (
            ('exam', 'Экзамен', 't'), ('contest', 'Итог контестов', None), ('cw1', 'CW1', 'q'),
            ('cw2', 'CW2', 'r'), ('lab', 'Итог лабораторных', None), ('colloc', 'Коллоквиум', 's'))]
        return parts, lambda v: _weighted(v, weights), 10
    if course == 'discrete':
        entries = [('hw_a', 'HW_A', 'd'), ('exam1', 'Exam1', 'e'), ('hw_b', 'HW_B', 'k'),
                   ('test_b', 'HW_Test_B', 'l'), ('colloq', 'Коллоквиум', 'm'), ('bonus', 'Бонус', 'n'),
                   ('exam2', 'Exam2', 'o')]
        first = {'hw_a': '.5', 'exam1': '.5'}
        second = {'hw_b': '.085', 'test_b': '.21', 'colloq': '.295', 'bonus': '.06', 'exam2': '.35'}
        weights = (first if term == MOD1 else second if term == MOD3 else
                   {**{k: D(w)*D('.3') for k, w in first.items()}, **{k: D(w)*D('.7') for k, w in second.items()}})
        parts = [_part(k, name, ('final', col)) for k, name, col in entries if k in weights]
        return parts, lambda v: _rounded(_weighted(v, weights)), 10
    if course == 'linear':
        if term == FINAL:
            parts = [_part('sem1', SEM1, ('summary', 'l')), _part('sem2', SEM2, ('summary', 'v')),
                     _part('attendance', 'Посещаемость за год, %', ('summary', 'y'), 100, percent=True)]
            return parts, lambda v: _attendance_round((v['sem1'] + 3*v['sem2'])/4, v['attendance']), 10
        cols = 'gfedi' if term == SEM1 else 'qpons'
        parts = [_part(k, name, ('summary', col)) for (k, name), col in zip((
            ('oral', 'Устная работа'), ('written', 'Письменная работа'), ('quiz', 'Среднее квизов'),
            ('hw', 'Среднее ДЗ'), ('exam', 'Экзамен')), cols)]
        parts.append(_part('attendance', 'Доля посещений, %', ('attendance', 's' if term == SEM1 else 'ap'), 100, percent=True))
        def total(v):
            cumulative = (5*v['oral'] + 4*v['written'] + 4*v['quiz'] + 3*v['hw'])/16
            return _attendance_round(D('.3')*v['exam'] + D('.7')*cumulative, v['attendance'])
        return parts, total, 10
    if course == 'english':
        if term == FINAL:
            return ([_part('sem1', SEM1, ('summary', 'x')), _part('sem2', SEM2, ('summary', 'ao'))],
                    lambda v: _rounded((v['sem1'] + v['sem2'])/2), 10)
        first = term == SEM1
        parts = [_part(k, name, (section, metric) if first and section else None) for k, name, section, metric in (
            ('classwork', 'Посещаемость и работа', 'attendance', 'i'), ('hw', 'Оценка за ДЗ', 'homework', 'i'),
            ('tests', 'Оценка за тесты', 'tests', 'i'), ('exam', 'Итог экзамена', None, None))]
        def total(v):
            grade = _weighted(v, {'classwork': '.24', 'hw': '.18', 'tests': '.18', 'exam': '.4'})
            return _rounded(grade) if grade >= 7 else grade.to_integral_value(rounding=ROUND_FLOOR)
        return parts, total, 10
    if course == 'calculus':
        if term == SEM2:
            return ([_part('g1', 'Неокруглённый G1 с бонусом', maximum=11),
                     _part('g2', 'Неокруглённый G2 с бонусом', maximum=11)],
                    lambda v: _rounded(D('.4')*v['g1'] + D('.6')*v['g2']), 11)
        parts = [_part('mid', 'Мидтерм', ('semester-1', 'd')), _part('colloq', 'Коллоквиум', ('semester-1', 'e')),
                 _part('quiz', 'Среднее лучших 70% квизов'), _part('hw', 'Оценка за ДЗ'),
                 _part('exam', 'Экзамен', ('semester-1', 'f')), _part('bonus', 'Доля бонуса', maximum=1)]
        def total(v):
            q = v['quiz']/10
            raw = D('.2')*(v['mid']+v['colloq']) + D('.15')*(v['quiz']*(2-q)+v['hw']*q) + D('.3')*v['exam']+v['bonus']
            return min(D(10), _rounded(raw))
        return parts, total, 10
    if term == M2:
        return ([_part('m1', 'Опубликованный M1', maximum=100), _part('bonus', 'Сумма бонусов', ('final', 'total-bonus'), 5)],
                lambda v: v['m1']+v['bonus'], 105)
    weights = {'quiz': '.1', 'seminar': '.1', 'colloq2': '.15', 'cw2': '.25', 'colloq3': '.15', 'exam': '.25'}
    parts = [_part(k, name, maximum=100) for k, name in zip(weights,
             ('Итог квизов', 'Активность на семинарах', 'Коллоквиум модуля 2', 'Контрольная модуля 2',
              'Коллоквиум модуля 3', 'Экзамен модуля 3'))]
    return parts, lambda v: _weighted(v, weights), 100


@lru_cache(maxsize=1)
def _catalog_sheets():
    return {s.id: s for s in load_sources(Path(__file__).with_name('pad_sources.json')).grade_sheets}


def _fresh(timestamp):
    try:
        age = now_moscow() - datetime.fromisoformat(timestamp)
        return timedelta(0) <= age <= timedelta(days=1)
    except (TypeError, ValueError):
        return False


def _observed_value(grade, part):
    parsed = numeric_score(grade.value or '')
    maximum = numeric_score(grade.maximum or '') if grade.maximum else None
    if not parsed or grade.maximum and not maximum:
        return None
    number, unit = parsed
    if part.get('percent'):
        if unit != '%':
            if maximum and maximum[0] in (1, 100):
                number = number * 100 / maximum[0]
            elif grade.title.startswith('Доля посещений') and 0 <= number <= 1:
                number *= 100
            else:
                return None
    elif unit == '%':
        if not 0 <= number <= 100 or maximum and maximum[0] != 100:
            return None
        number = number * part['maximum'] / 100
    elif maximum and (maximum[1] or maximum[0] != part['maximum']):
        return None
    return number if 0 <= number <= part['maximum'] else None


def _observations(database, sources, user, personal_owner_id, course, parts, builtin):
    observed, details, comparisons = {}, {}, []
    duplicates = set()
    for sheet, hint, status, grades in grade_sections_for(database, sources, user, personal_owner_id, [course]):
        if hint or not status or not status['last_success'] or status['error'] or not _fresh(status['last_success']):
            continue
        if builtin and _catalog_sheets().get(sheet.id) != sheet:
            continue
        section = sheet.id.rsplit('--', 1)[-1] if builtin else sheet.id
        by_key = {g.key: g for g in grades}
        for part in parts:
            binding = part.get('binding')
            if not binding or binding[0] != section:
                continue
            # Some English subgroups publish a different tests tab but still label the aggregate explicitly.
            key = 'grade' if course == 'english' and builtin and section == 'tests' and 'grade' in by_key else binding[1]
            grade = by_key.get(key)
            if not grade or (value := _observed_value(grade, part)) is None:
                continue
            name = part['id']
            if name in observed:
                duplicates.add(name)
            observed[name] = value
            details[name] = {'work': grade.title, 'section': sheet.section, 'checked': status['last_success']}
        # These are distinct published assessments of the same kind on the same scale.
        if builtin and course == 'cpp' and section == 'general':
            for category, keys in (('CW', ('q', 'r')), ('Lab', tuple('klmnop')), ('Contest', tuple('efghij'))):
                results = []
                for key in keys:
                    grade = by_key.get(key)
                    if grade and (value := _observed_value(grade, {'maximum': D(10)})) is not None:
                        results.append({'work': grade.title, 'score': str(value)})
                if results:
                    comparisons.append({'kind': category, 'count': len(results), 'scale': '10', 'observations': results})
    for key in duplicates:
        observed.pop(key)
        details.pop(key)
    return observed, details, comparisons


def _published(database, sources, user, personal_owner_id, course, term):
    """A published result answers a specific period directly, including normalized economics grades."""
    bindings = {
        'cpp': {FINAL: ('general', 'u')}, 'discrete': {MOD1: ('final', 'g'), MOD3: ('final', 'q'), FINAL: ('final', 'r')},
        'calculus': {SEM1: ('semester-1', 'h')}, 'economics': {FINAL: ('final', 'course-grade')},
        'english': {SEM1: ('summary', 'x'), SEM2: ('summary', 'ao')},
        'linear': {SEM1: ('summary', 'l'), SEM2: ('summary', 'v'), FINAL: ('summary', 'z')},
    }
    if not (binding := bindings.get(course, {}).get(term)):
        return None
    parts = [_part('published', 'Опубликованная оценка', binding)]
    observed, details, _ = _observations(database, sources, user, personal_owner_id, course, parts, True)
    if 'published' in observed:
        return {'value': _fmt(observed['published']), **details['published']}
    return None


def _fmt(value):
    return format(value.normalize(), 'f')


def _bounds(total, parts, values):
    low = total({p['id']: values.get(p['id'], D(0)) for p in parts})
    high = total({p['id']: values.get(p['id'], p['maximum']) for p in parts})
    return low, high


def _first_score(total, part, values, goal):
    # All approved formulas are monotone in each input on its published domain.
    step = part.get('step', D('.01'))
    low, high = 0, int(part['maximum'] / step)
    while low < high:
        mid = (low + high) // 2
        if total({**values, part['id']: mid * step}) >= goal:
            high = mid
        else:
            low = mid + 1
    return low * step


def _examples(total, known, missing, goal, exact):
    examples = []
    for order in (missing, reversed(missing)):
        values = {**known, **{p['id']: p['maximum'] for p in missing}}
        for part in order:
            values[part['id']] = _first_score(total, part, values, goal)
        result = total(values)
        if result < goal or (exact and result != goal):
            continue
        example = {'scores': {p['id']: _fmt(values[p['id']]) for p in missing}, 'result': _fmt(result)}
        if example not in examples:
            examples.append(example)
    return examples


def forecast(database, sources, user, personal_owner_id, course, term=None, target=None, scores=None, *,
             policy_path=None, exact=False, detailed=False, variable=None, include_components=False):
    """Evaluate the requested period. Unknown marks span their full admissible domain."""
    answer = rules(database, course, term, policy_path=policy_path)
    if answer['status'] not in ('ok', 'rule_changed') or not answer.get('term'):
        return answer
    term = answer['term']
    policy = _override_policy(course, term, policy_path)
    published = _published(database, sources, user, personal_owner_id, course, term) if not policy else None
    if published:
        answer['published'] = published
        if not scores and not variable and not include_components:
            value = decimal(published['value'])
            answer.update(status='ok', minimum=_fmt(value), maximum=_fmt(value), scale='10', components=[], comparisons=[],
                          missing=[], required=None, answer_ru=f"Опубликованный итог «{term}» — {_fmt(value)} из 10.")
            if target is not None:
                goal = decimal(target)
                if not 0 <= goal <= 10:
                    raise SourceError('Цель выходит за пределы шкалы')
                reached = value == goal if exact else value >= goal
                answer.update(target=_fmt(goal), exact=exact, target_status='guaranteed' if reached else 'unreachable')
                answer['answer_ru'] += ' Цель достигнута.' if reached else ' Цель не достигнута.'
            return answer
    if answer['status'] == 'rule_changed':
        return answer
    if policy:
        parts = [{**p, 'name': p.get('name', p['id']), 'binding': (p['section'], p['metric']) if p.get('section') else None}
                 for p in policy['components']]
        def total(v):
            return D(calculate(policy, v)['result'])
        scale = policy['scale']
    elif course == 'economics' and term == FINAL:
        answer.update(status='unavailable', choices=[M1, M2], answer_ru=DESCRIPTIONS['economics'])
        return answer
    elif course == 'calculus' and term == SEM2 and (not isinstance(scores, dict) or
                                                    any(scores.get(k) is None for k in ('g1', 'g2'))):
        absent = [k for k in ('g1', 'g2') if not isinstance(scores, dict) or scores.get(k) is None]
        answer.update(status='missing_inputs', missing=absent, choices=absent,
                      components=[{'id': k, 'name': 'Неокруглённый ' + k.upper(), 'observed': None}
                                  for k in ('g1', 'g2')],
                      answer_ru='Для годовой формулы нужны два неокруглённых результата G1 и G2. '
                                'В этой редакции не указана полная шкала Bonus2. Укажи G1 и G2 для сценария.')
        return answer
    else:
        parts, total, scale = _formula(course, term)
    if scores is None:
        scores = {}
    if not isinstance(scores, dict) or scores.keys() - {p['id'] for p in parts}:
        raise SourceError('Неизвестный компонент сценария')
    if variable and variable not in {p['id'] for p in parts}:
        raise SourceError('Неизвестный компонент сценария')
    observed, details, comparisons = _observations(database, sources, user, personal_owner_id, course, parts, not policy)
    values = {}
    for p in parts:
        key = p['id']
        value = None if key == variable else scores.get(key, observed.get(key))
        if value is not None:
            value = decimal(value)
            if not 0 <= value <= p['maximum'] or ('step' in p and key in scores and value % p['step']):
                raise SourceError('Проверь шкалу и допустимый шаг балла ' + p['name'])
            values[key] = value
    missing = [p for p in parts if p['id'] not in values]
    low, high = _bounds(total, parts, values)
    blockers = [p['id'] for p in parts if p['id'] in values and values[p['id']] < p.get('minimum', 0)]
    answer.update(minimum=_fmt(low), maximum=_fmt(high), scale=str(scale), blocked_by=blockers,
                  components=[{'id': p['id'], 'name': p['name'], 'maximum': str(p['maximum']),
                               'observed': _fmt(observed[p['id']]) if p['id'] in observed else None,
                               'value': _fmt(values[p['id']]) if p['id'] in values else None,
                               'hypothetical': p['id'] in scores, **details.get(p['id'], {})} for p in parts],
                  comparisons=comparisons, missing=[p['id'] for p in missing], required=None)
    unit = 'взвешенный балл до округления' if course == 'cpp' and not policy else term
    if course == 'economics' and term == M1 and not policy:
        unit = 'взвешенная сумма до целочисленного M1, правило округления не указано'
    if course == 'calculus' and term == SEM2 and not policy:
        unit = 'результат опубликованной формулы, ограничение итоговой шкалы не подтверждено'
    answer['answer_ru'] = (f"{CATALOG.get(course, (course,))[0]} · {unit}. "
                           + (f"Результат — {_fmt(low)}." if low == high else f"Диапазон от {_fmt(low)} до {_fmt(high)}."))
    if target is not None:
        goal = decimal(target)
        if not 0 <= goal <= scale:
            raise SourceError('Цель выходит за пределы шкалы выбранного периода')
        outcome = ('unreachable' if goal > high or exact and goal < low else
                   'guaranteed' if (low == high == goal if exact else low >= goal) else
                   'undetermined' if exact and goal not in (low, high) else 'possible')
        if len(missing) == 1 and outcome != 'unreachable':
            part, = missing
            if part.get('step'):
                score = _first_score(total, part, values, goal)
                result = total({**values, part['id']: score})
                if result == goal or not exact and result >= goal:
                    answer['required'] = {'component': part['id'], 'score': _fmt(score)}
                    if outcome == 'undetermined':
                        outcome = 'possible'
                else:
                    outcome = 'unreachable'
            elif low < goal <= high and not exact:
                # Wiki does not specify a scoring step. Return a sufficient what-if, never a claimed exact threshold.
                enough = _first_score(total, part, values, goal)
                answer['sufficient'] = {'component': part['id'], 'score': _fmt(enough), 'scenario_step': '0.01'}
        if len(missing) > 1 and outcome in ('possible', 'undetermined'):
            answer['examples'] = _examples(total, values, missing, goal, exact)
            if answer['examples']:
                outcome = 'possible'
        answer.update(target=_fmt(goal), exact=exact, target_status=outcome)
        message = {'possible': 'цель достижима', 'guaranteed': 'цель обеспечена при заданных условиях',
                   'unreachable': 'цель недостижима', 'undetermined': 'точная достижимость внутри диапазона не установлена'}
        answer['answer_ru'] += f" Цель {'ровно' if exact else 'не ниже'} {_fmt(goal)}: {message[outcome]}."
        if req := answer.get('required') or answer.get('sufficient'):
            name = next(p['name'] for p in parts if p['id'] == req['component'])
            if answer['required']:
                answer['answer_ru'] += f" Для «{name}» нужно набрать минимум {req['score']}."
            else:
                answer['answer_ru'] += f" Для «{name}» достаточно {req['score']}."
        names = {p['id']: p['name'] for p in parts}
        for i, example in enumerate(answer.get('examples', []), 1):
            marks = ', '.join(f"{names[k]} — {v}" for k, v in example['scores'].items())
            answer['answer_ru'] += f"\nВариант {i}: {marks}. Результат — {example['result']}."
    if missing:
        answer['answer_ru'] += ' Неизвестны: ' + ', '.join(p['name'] for p in missing) + '.'
    if scores:
        base_low, base_high = _bounds(total, parts, observed)
        changes = [{'id': p['id'], 'name': p['name'],
                    'before': _fmt(observed[p['id']]) if p['id'] in observed else None,
                    'after': _fmt(values[p['id']]) if p['id'] in values else None}
                   for p in parts if p['id'] in scores and observed.get(p['id']) != values.get(p['id'])]
        answer.update(baseline={'minimum': _fmt(base_low), 'maximum': _fmt(base_high)}, changes=changes)
        if changes:
            answer['answer_ru'] += '\nВ сценарии: ' + ', '.join(
                f"{c['name']} {c['before'] or '?'} → {c['after'] or '?'}" for c in changes) + '.'
            answer['answer_ru'] += f" Диапазон без этих изменений: {_fmt(base_low)}–{_fmt(base_high)}."
    if blockers:
        answer['answer_ru'] += ' Блокирующие компоненты: ' + ', '.join(blockers) + '.'
    if comparisons:
        answer['answer_ru'] += ' Наблюдения по ведомости: ' + '; '.join(
            f"{group['kind']} ({group['count']}) — " + ', '.join(o['score'] for o in group['observations'])
            for group in comparisons) + '.'
    if answer['freshness'] in ('archived', 'stale'):
        answer['answer_ru'] += f" Расчёт по сохранённой редакции Wiki №{answer['revision']}."
    if detailed:
        observed_marks = [p['name'] + ' — ' + _fmt(values[p['id']]) for p in parts
                          if p['id'] in values and p['id'] not in scores]
        if observed_marks:
            answer['answer_ru'] += '\nПо ведомости: ' + ', '.join(observed_marks) + '.'
        answer['answer_ru'] += '\nПравила расчёта: ' + ' '.join(answer['rules'])
        if policy:
            sample = dict(values)
            if required := answer.get('required'):
                sample[required['component']] = D(required['score'])
            if all(p['id'] in sample for p in parts):
                terms = [f"{_fmt(sample[p['id']])}/{_fmt(p['maximum'])} × {_fmt(p['weight'])}" for p in parts]
                answer['answer_ru'] += f"\nПодстановка: {_fmt(scale)} × (" + ' + '.join(terms) + ').'
                answer['answer_ru'] += f" По правилам округления и блокировок итог {_fmt(total(sample))}."
    if variable:
        answer['answer_ru'] = 'Сценарий · ' + answer['answer_ru']
    return answer
