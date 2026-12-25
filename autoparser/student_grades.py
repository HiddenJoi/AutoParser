import json
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP
from pathlib import Path

from .model import SourceError, https_url


def decimal(value):
    try:
        if isinstance(value, bool) or len(str(value)) > 30:
            raise InvalidOperation
        number = Decimal(str(value).strip().replace(',', '.'))
        if not number.is_finite() or number.adjusted() > 8 or number.as_tuple().exponent < -8:
            raise InvalidOperation
        return number
    except (InvalidOperation, ValueError) as exc:
        raise SourceError('Формула или ведомость содержит некорректное число') from exc


def load_policy(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        return validate_policy(data)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise SourceError('Проверь подтверждённую политику оценивания') from exc


def validate_policy(data):
    if (not isinstance(data, dict) or data.get('confirmed') is not True or
            not isinstance(data.get('source'), str) or not https_url(data['source']) or
            not all(isinstance(data.get(field), str) and data[field] for field in ('course', 'term'))):
        raise SourceError('Нужны предмет, семестр и подтверждённый источник формулы')
    components = data['components']
    if not isinstance(components, list) or not 1 <= len(components) <= 30:
        raise SourceError('Формула должна содержать от 1 до 30 компонентов')
    names = set()
    for component in components:
        name = component['id']
        if not isinstance(name, str) or not name or name in names:
            raise SourceError('Компоненты должны иметь уникальные ID')
        names.add(name)
        component['weight'] = decimal(component['weight'])
        component['maximum'] = decimal(component.get('maximum', 10))
        component['step'] = decimal(component.get('step', 1))
        component['minimum'] = decimal(component.get('minimum', 0))
        if (not 0 < component['weight'] <= 1 or not 0 <= component['minimum'] <= component['maximum'] or
                component['step'] <= 0 or not 1 <= component['maximum'] / component['step'] <= 1000 or
                component['maximum'] % component['step']):
            raise SourceError('Некорректные вес, шкала или шаг компонента')
        binding = (component.get('section'), component.get('metric'))
        if not (binding == (None, None) or all(isinstance(key, str) and key for key in binding)):
            raise SourceError('Привязка должна содержать секцию и показатель ведомости')
    if sum(component['weight'] for component in components) != 1:
        raise SourceError('Сумма весов должна быть равна единице')
    bindings = [(part['section'], part['metric']) for part in components if part.get('section')]
    if len(set(bindings)) != len(bindings):
        raise SourceError('Один показатель ведомости входит в формулу дважды')
    scale = decimal(data.get('scale', 10))
    cap = decimal(data.get('blocked_cap', 0))
    if scale <= 0 or not 0 <= cap <= scale or data.get('rounding', 'none') not in ('none', 'half_up', 'floor'):
        raise SourceError('Проверь шкалу, округление и итог при блокировке')
    return {**data, 'scale': scale, 'blocked_cap': cap, 'rounding': data.get('rounding', 'none')}


def calculate(policy, values):
    parts = policy['components']
    missing = [part['id'] for part in parts if values.get(part['id']) is None]
    if missing:
        return {'result': None, 'missing': missing, 'blocked_by': []}
    raw = sum(values[part['id']] / part['maximum'] * part['weight'] for part in parts) * policy['scale']
    mode = policy['rounding']
    if mode != 'none':
        raw = raw.quantize(Decimal(1), rounding=ROUND_HALF_UP if mode == 'half_up' else ROUND_FLOOR)
    blocked = [part['id'] for part in parts if values[part['id']] < part['minimum']]
    result = min(raw, policy['blocked_cap']) if blocked else raw
    return {'result': format(result.normalize(), 'f'), 'missing': [], 'blocked_by': blocked}


def simulate(policy, observed, overrides, target=None, variable=None):
    values = dict(observed)
    parts = {part['id']: part for part in policy['components']}
    if not isinstance(overrides, dict) or overrides.keys() - parts.keys():
        raise SourceError('Неизвестный компонент сценария')
    for key, value in overrides.items():
        number = decimal(value) if value is not None else None
        if number is not None and not 0 <= number <= parts[key]['maximum']:
            raise SourceError('Балл выходит за пределы шкалы')
        values[key] = number
    answer = calculate(policy, values)
    if target is None:
        return answer
    goal = decimal(target)
    if not 0 <= goal <= policy['scale'] or not isinstance(variable, str) or variable not in parts:
        raise SourceError('Укажи допустимый целевой балл и компонент')
    if any(values.get(key) is None for key in parts if key != variable):
        return {**answer, 'target_status': 'missing', 'required': None}
    part = parts[variable]
    for step in range(int(part['maximum'] / part['step']) + 1):
        score = step * part['step']
        candidate = calculate(policy, {**values, variable: score})
        if Decimal(candidate['result']) >= goal:
            return {**answer, 'target_status': 'possible', 'required': str(score)}
    return {**answer, 'target_status': 'unreachable', 'required': None}
