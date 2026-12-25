"""Transport for evaluation. Never read the project .env or log request headers."""
import argparse
import json
import os
import sqlite3
from contextlib import closing
from decimal import Decimal

import httpx


def api_key():
    key = os.getenv('EVAL_OPENAI_API_KEY')
    if not key:
        raise SystemExit('Set EVAL_OPENAI_API_KEY explicitly for real-model evaluation.')
    return key


class Meter:
    def __init__(self, mode, rates, budget, ledger=None):
        self.mode = mode
        self.rates = rates
        self.budget = budget
        self.total = Decimal(0)
        self.requests = []
        self.billed_tokens = [0, 0]
        self.failure = None
        self.ledger = ledger if mode == 'real' else None
        if self.ledger:
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.ledger)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY CHECK(id=1), '
                           'limit_nanos INTEGER NOT NULL, used_nanos INTEGER NOT NULL)')
                limit = int(self.budget * 1_000_000_000)
                db.execute('INSERT OR IGNORE INTO budget VALUES (1,?,0)', (limit,))
                if db.execute('SELECT limit_nanos FROM budget').fetchone()[0] != limit:
                    raise ValueError('Use the original cap for this shared budget')
        self.transport = httpx.AsyncHTTPTransport(retries=0) if mode == 'real' else None

    def account(self, amount):
        if self.ledger:
            units = int(amount * 1_000_000_000)
            with closing(sqlite3.connect(self.ledger)) as db, db:
                allowed = db.execute('UPDATE budget SET used_nanos=used_nanos+? '
                                     'WHERE id=1 AND used_nanos+? <= limit_nanos', (units, units))
                if not allowed.rowcount:
                    return False
        elif self.total + amount > self.budget:
            return False
        self.total += amount
        return True

    def stop(self, reason):
        self.failure = reason
        raise httpx.TransportError(reason)

    async def send(self, request):
        if self.failure:
            self.stop(self.failure)
        if request.url != httpx.URL('https://api.openai.com/v1/responses'):
            raise RuntimeError('Unexpected provider endpoint')
        data = json.loads(request.content)
        if self.mode == 'stub':
            self.requests.append(data)
            # This double measures wiring only. It has no access to the oracle or fixtures.
            forced = data.get('tool_choice')
            output = ([dict(type='function_call', name=forced['name'], arguments='{}', call_id='stub')]
                      if isinstance(forced, dict) and forced.get('name') else
                      [dict(type='message', content=[dict(type='output_text', text='[fixture transport]')])])
            return httpx.Response(200, json=dict(status='completed', output=output,
                                                 usage=dict(input_tokens=0, output_tokens=0)))
        inbound, outbound = map(Decimal, self.rates[data['model']])
        reserve = (inbound * (len(request.content) + 512) + outbound * data['max_output_tokens']) / 1_000_000
        if not self.account(reserve):
            self.stop('Evaluation USD cap reached before request')
        self.requests.append(data)
        try:
            response = await self.transport.handle_async_request(request)
            try:
                raw = await response.aread()
            finally:
                await response.aclose()
        except httpx.RequestError as exc:
            self.stop('Transport error: ' + type(exc).__name__)
        if response.status_code != 200:
            if response.status_code in (400, 401, 403, 404, 429):
                self.account(-reserve)
            self.stop(f'Provider HTTP {response.status_code}')
        try:
            usage = json.loads(raw)['usage']
            inp, out = usage['input_tokens'], usage['output_tokens']
            if type(inp) is not int or type(out) is not int or min(inp, out) < 0:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            self.stop('Provider returned incomplete usage; reservation retained')
        self.billed_tokens[0] += inp
        self.billed_tokens[1] += out
        if not self.account((inbound * inp + outbound * out) / 1_000_000 - reserve):
            self.stop('Provider usage exceeded its reservation')
        return httpx.Response(200, content=raw)


def preflight():
    parser = argparse.ArgumentParser(description='Check one Responses API model using a tiny paid request.')
    parser.add_argument('--model', required=True)
    model = parser.parse_args().model
    try:
        response = httpx.post('https://api.openai.com/v1/responses', timeout=30,
                              headers={'Authorization': 'Bearer ' + api_key()},
                              json={'model': model, 'input': 'Reply OK.', 'max_output_tokens': 32, 'store': False})
        response.raise_for_status()
        data = response.json()
        print(json.dumps({'model': model, 'status': data.get('status'), 'usage': data.get('usage') or {}}))
        return int(data.get('status') not in ('completed', 'incomplete'))
    except httpx.HTTPStatusError as exc:
        print(f'Provider returned HTTP {exc.response.status_code}')
    except httpx.RequestError as exc:
        print(f'Provider transport failed ({type(exc).__name__})')
    return 1


if __name__ == '__main__':
    raise SystemExit(preflight())
