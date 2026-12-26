"""Read-only Mini App grade scenarios. Official results and what-ifs never share storage."""

from decimal import Decimal as D
from os import getenv

from aiohttp import web

from . import course_rules as rules
from .catalog import CATALOG
from .model import SourceError, https_url
from .performance_analytics import active_sections, course_finals, student_analytics
from .student_grades import calculate, decimal


def _personal_policy(rows):
    if rows is None:
        rows = [{'name': 'Текущая работа', 'weight': 60}, {'name': 'Экзамен', 'weight': 40}]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
        raise SourceError('Добавь от 1 до 12 работ')
    names = set()
    parts = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or row.keys() != {'name', 'weight'} or not isinstance(row['name'], str):
            raise SourceError('Для работы нужны название и вес в процентах')
        name = ' '.join(row['name'].split())
        weight = decimal(row['weight'])
        if not 1 <= len(name) <= 60 or name.casefold() in names:
            raise SourceError('У работ должны быть разные названия длиной до 60 символов')
        if not 0 < weight <= 100:
            raise SourceError('Вес работы должен быть больше нуля и не больше 100%')
        names.add(name.casefold())
        parts.append({'id': f'work{index + 1}', 'name': name, 'weight': weight / 100, 'maximum': D(10),
                      'step': D('.01'), 'minimum': D(0)})
    if sum(p['weight'] for p in parts) != 1:
        raise SourceError('Сумма весов должна составлять 100%')
    return {'components': parts, 'scale': D(10), 'rounding': 'none', 'blocked_cap': D(0)}


def _personal_forecast(policy, scores):
    if scores.keys() - {p['id'] for p in policy['components']}:
        raise SourceError('Неизвестный компонент сценария')
    controls = []
    for part in policy['components']:
        score = scores.get(part['id'])
        if score is not None:
            value = decimal(score)
            if not 0 <= value <= part['maximum'] or value % part['step']:
                raise SourceError('Укажи оценку от 0 до 10 с шагом 0,01')
            score = rules._fmt(value)
        controls.append({'id': part['id'], 'name': part['name'], 'maximum': '10', 'observed': None,
                         'value': score, 'weight': rules._fmt(part['weight'] * 100)})
    return {'status': 'ok', 'freshness': 'personal', 'scale': '10', 'components': controls,
            'rules': ['Личная модель использует взвешенную сумму без округления и блокировок. '
                      'Можно изменить названия и веса работ. Все баллы вводятся вручную.']}


def _bounds(total, parts, values):
    low, high = rules._bounds(total, parts, values)
    return {'minimum': rules._fmt(low), 'maximum': rules._fmt(high)}


def _target(total, parts, values, goal, variable):
    fixed = {key: value for key, value in values.items() if key != variable}
    missing = [part for part in parts if part['id'] not in fixed]
    low, high = rules._bounds(total, parts, fixed)
    status = 'unreachable' if goal > high else 'guaranteed' if goal <= low else 'possible'
    answer = {'target': rules._fmt(goal), 'status': status, 'variable': variable}
    if status == 'possible':
        if len(missing) == 1:
            part = missing[0]
            key = 'required' if 'step' in part else 'sufficient'
            score = rules._first_score(total, part, fixed, goal)
            answer[key] = {'component': part['id'], 'score': rules._fmt(score)}
        else:
            answer['examples'] = rules._examples(total, fixed, missing, goal, False)
    return answer


def _average(finals, course, bounds):
    def mean(values):
        return rules._fmt(sum(values) / len(values)) if values else None
    answer = {'count': len(finals), 'value': mean(list(finals.values()))}
    if bounds:
        others = [value for key, value in finals.items() if key != course]
        answer['scenario'] = {key: mean([*others, D(value)]) for key, value in bounds.items()}
        answer['scenario']['count'] = len(others) + 1
    return answer


def _evaluate(answer, parts, total, target, variable):
    values = {p['id']: D(p['value']) for p in answer['components'] if p['value'] is not None}
    observed = {p['id']: D(p['observed']) for p in answer['components'] if p['observed'] is not None}
    if variable is not None and variable not in {part['id'] for part in parts}:
        raise SourceError('Выбери работу из формулы')
    scale = D(answer['scale'])
    goal = decimal(target) if target is not None else scale * D('.8')
    if not 0 <= goal <= scale:
        raise SourceError('Цель выходит за пределы шкалы')
    # Compare each possible improvement with identical assumptions about all other marks.
    floor = {p['id']: values.get(p['id'], D(0)) for p in parts}
    baseline = total(floor)
    for part, control in zip(parts, answer['components'], strict=True):
        key = part['id']
        control['step'] = rules._fmt(part.get('step', D('.01')))
        control['minimum'] = rules._fmt(part.get('minimum', D(0)))
        if 'weight' in part:
            control['weight'] = rules._fmt(part['weight'] * 100)
        control['gain'] = rules._fmt(total({**floor, key: part['maximum']}) - baseline)
    if answer['status'] != 'missing_inputs':
        answer.update(**_bounds(total, parts, values), baseline=_bounds(total, parts, observed),
                      goal=_target(total, parts, values, goal, variable))


def simulator(database, sources, owner_id, personal_owner_id, data):
    if data.keys() - {'course', 'term', 'mode', 'scores', 'target', 'variable', 'weights'}:
        raise SourceError('Неизвестный параметр сценария')
    user = database.user(owner_id)
    course = data.get('course', 'cpp')
    mode = data.get('mode', 'official')
    scores = data.get('scores', {})
    courses = {key: row[0] for key, row in CATALOG.items()}
    policy_path = getenv('STUDENT_GRADING_POLICY', '').strip()
    configured = rules.load_policy(policy_path) if policy_path else None
    if configured:
        courses.setdefault(configured['course'], configured['course'])
    if not isinstance(course, str) or course not in courses or mode not in ('official', 'personal'):
        raise SourceError('Выбери предмет и режим расчёта')
    if not isinstance(scores, dict) or len(scores) > 30 or mode != 'personal' and 'weights' in data:
        raise SourceError('Проверь параметры сценария')
    variable = data.get('variable')
    if variable is not None and not isinstance(variable, str):
        raise SourceError('Выбери работу из формулы')
    terms = list(rules.TERMS.get(course, ()))
    if configured and configured['course'] == course and configured['term'] not in terms:
        terms.insert(0, configured['term'])
    if not terms:
        terms.append(rules.FINAL)
    term = data.get('term', terms[0])
    if term not in terms:
        raise SourceError('Выбери доступный период')
    answer = {
        'courses': [{'id': key, 'name': name} for key, name in courses.items()],
        'course': course, 'mode': mode, 'terms': terms, 'term': term,
    }
    finals = course_finals(active_sections(database, sources, user, personal_owner_id))
    if mode == 'personal':
        policy = _personal_policy(data.get('weights'))
        answer.update(_personal_forecast(policy, scores))
    else:
        policy = rules._override_policy(course, term, None)
        result = rules.forecast(database, sources, user, personal_owner_id, course, term,
                                scores=scores, include_components=True)
        for key in ('status', 'freshness', 'revision', 'rules', 'scale', 'components', 'blocked_by'):
            if key in result:
                answer[key] = result[key]
        answer['sources'] = [s for s in result['sources'] if https_url(s['url'])]
        if result.get('published'):
            answer['published'] = result['published']['value']
        if result['status'] != 'ok':
            answer['note'] = result['answer_ru']
            if result['status'] != 'missing_inputs':
                return {**answer, 'average': _average(finals, course, None)}
        elif not policy:
            if course == 'cpp':
                answer['note'] = 'Взвешенный балл до округления. Итоги лабораторных и контестов укажи отдельно.'
            elif course == 'economics' and term == rules.M1:
                answer['note'] = 'Сумма до округления M1. Перевод в оценку из 10 пока не опубликован.'
            elif course == 'calculus' and term == rules.SEM2:
                answer['note'] = 'Годовая формула с бонусом. Верхняя граница итоговой шкалы требует уточнения.'
    if policy:
        parts = policy['components']
        def total(values):
            return D(calculate(policy, values)['result'])
    else:
        parts, total, scale = rules._formula(course, term)
        if answer['status'] == 'missing_inputs':
            # Calculus needs two explicit raw inputs before its annual formula is meaningful.
            if scores.keys() - {'g1', 'g2'}:
                raise SourceError('Укажи только G1 и G2')
            answer['scale'] = str(scale)
            for part, control in zip(parts, answer['components'], strict=True):
                value = scores.get(part['id'])
                if value is not None and not 0 <= decimal(value) <= part['maximum']:
                    raise SourceError('Проверь шкалу G1 и G2')
                control.update(maximum=str(part['maximum']), value=None if value is None else rules._fmt(decimal(value)))
    _evaluate(answer, parts, total, data.get('target'), variable)
    bounds = None
    if term.casefold() in ('за курс', 'за год', 'год', 'годовой') and D(answer['scale']) == 10 and 'minimum' in answer:
        bounds = {key: answer[key] for key in ('minimum', 'maximum')}
    answer['average'] = _average(finals, course, bounds)
    return answer


def add_performance_routes(app, database, sources, owner_id, personal_owner_id, json_object):
    async def get_simulator(request):
        if set(request.query) - {'course', 'term', 'mode'}:
            raise SourceError('Неизвестный параметр сценария')
        return web.json_response(simulator(database, sources, owner_id, personal_owner_id, dict(request.query)))

    async def simulate(request):
        body = await json_object(request)
        return web.json_response(simulator(database, sources, owner_id, personal_owner_id, body))

    async def analytics(request):
        if set(request.query) - {'period', 'start', 'end'}:
            raise SourceError('Неизвестный параметр периода')
        return web.json_response(student_analytics(database, sources, owner_id, personal_owner_id, request.query))

    app.router.add_get('/api/performance/simulator', get_simulator, allow_head=False)
    app.router.add_post('/api/performance/simulate', simulate)
    app.router.add_get('/api/performance/analytics', analytics, allow_head=False)
