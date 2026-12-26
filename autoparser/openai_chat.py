"""Stateless, tool-free OpenAI Responses requests for the Mini App's private chats."""
import asyncio

import httpx

from .chat_context import FILE_PREFIX
from .model import SourceError

# Standard text, USD per million tokens, short context. See docs/QUESTIONS.md.
# Input, cached input, 30 min cache write, output (including reasoning).
PRICES = {'gpt-6-luna': (.10, .01, .125, .50), 'gpt-5.6-luna': (.20, .02, .25, 1.20)}
MODELS = tuple(PRICES)
HOST = 'api.openai.com'
TIMEOUT = 120


def _usage(data):
    if not isinstance(data, dict):
        return {}
    usage = {k: data[k] for k in ('input_tokens', 'output_tokens', 'total_tokens')
             if type(data.get(k)) is int and 0 <= data[k] <= 2_000_000}
    details = data.get('input_tokens_details')
    if isinstance(details, dict):
        for field in ('cached_tokens', 'cache_write_tokens'):
            value = details.get(field)
            if type(value) is int and 0 <= value <= usage.get('input_tokens', 0):
                usage[field] = value
    return usage


def estimate_usd(model, usage):
    if 'input_tokens' not in usage or 'output_tokens' not in usage:
        return None
    cached = usage.get('cached_tokens', 0)
    written = usage.get('cache_write_tokens', 0)
    ordinary = usage['input_tokens'] - cached - written
    if ordinary < 0:
        return None
    input_rate, read_rate, write_rate, output_rate = PRICES[model]
    return round((ordinary * input_rate + cached * read_rate + written * write_rate
                  + usage['output_tokens'] * output_rate) / 1_000_000, 9)


def _cached_input(messages):
    # Plain turns recur verbatim. Excerpts are injected for a single question
    # and absent from the stored turn; never pay a cache-write premium for them.
    if not messages[-1]['content'].startswith(FILE_PREFIX):
        return messages, {'mode': 'implicit', 'ttl': '30m'}
    items = list(messages)
    remaining = 4
    for i in range(len(messages) - 2, 0, -1):
        msg = messages[i]
        if msg['role'] == 'user':
            items[i] = dict(role='user', content=[dict(type='input_text', text=msg['content'],
                                                      prompt_cache_breakpoint={'mode': 'explicit'})])
            remaining -= 1
            if not remaining:
                break
    return items, {'mode': 'explicit', 'ttl': '30m'}


def _answer(data):
    if not isinstance(data, dict):
        raise ValueError
    if data.get('status') == 'incomplete':
        raise SourceError('OpenAI не завершил ответ. Попробуй сузить вопрос или разбить его на части.')
    if data.get('status') != 'completed' or not isinstance(data.get('output'), list):
        raise ValueError
    texts = []
    for item in data['output']:
        if not isinstance(item, dict):
            raise ValueError
        if item.get('type') == 'reasoning':
            continue
        if (item.get('type') != 'message' or item.get('role') != 'assistant'
                or item.get('status', 'completed') != 'completed' or not isinstance(item.get('content'), list)):
            raise ValueError
        if item.get('phase') == 'commentary':
            continue
        for part in item['content']:
            if not isinstance(part, dict):
                raise ValueError
            kind = part.get('type')
            if kind not in ('output_text', 'refusal'):
                raise ValueError
            text = part.get('text' if kind == 'output_text' else 'refusal')
            if not isinstance(text, str):
                raise ValueError
            texts.append(text)
    answer = '\n'.join(texts).strip()
    if not answer or len(answer) > 40000 or any('\ud800' <= c <= '\udfff' for c in answer):
        raise ValueError
    return answer


class OpenAIChat:
    """One user-initiated turn. Do not retry a possibly billed request automatically."""

    def __init__(self, key, model, detailed):
        self._key = key
        self.model = model
        self.effort = 'medium' if detailed else 'low'
        self.usage = {}

    async def chat(self, messages, *, max_tokens):
        items, cache = _cached_input(messages)
        payload = dict(model=self.model, input=items, store=False, prompt_cache_options=cache,
                       max_output_tokens=max_tokens, reasoning={'effort': self.effort})
        try:
            async with asyncio.timeout(TIMEOUT), httpx.AsyncClient(
                    timeout=httpx.Timeout(TIMEOUT, connect=10), trust_env=False, follow_redirects=False) as client:
                response = await client.post(f'https://{HOST}/v1/responses', json=payload,
                                             headers={'Authorization': 'Bearer ' + self._key})
        except (TimeoutError, httpx.TimeoutException):
            raise SourceError('Время ожидания OpenAI истекло. Запрос мог быть оплачен. '
                              'Повторная отправка может стоить денег.') from None
        except httpx.HTTPError:
            raise SourceError('Нет ответа от OpenAI. Проверь соединение. Запрос мог быть оплачен.') from None
        if response.status_code in (401, 403):
            raise SourceError('OpenAI отклонил запрос. Проверь ключ на сервере и доступ к модели.')
        if response.status_code == 429:
            raise SourceError('Достигнут лимит OpenAI. Проверь баланс и ограничения проекта.')
        if response.status_code in (400, 404):
            raise SourceError('OpenAI не принял запрос. Проверь доступ к модели или выбери другую.')
        if response.status_code != 200:
            raise SourceError('OpenAI сейчас недоступен. Попробуй позже.')
        try:
            data = response.json()
            answer = _answer(data)
        except (ValueError, RecursionError):
            raise SourceError('Не удалось прочитать ответ OpenAI. Запрос мог быть оплачен.') from None
        self.usage = _usage(data.get('usage'))
        return answer
