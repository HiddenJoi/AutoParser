"""Local-only assistant evaluation. No model downloads or external grading services."""

import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from dotenv import dotenv_values


MODEL = 'qwen3:4b-instruct'
ROOT = Path(__file__).resolve().parents[1]
MODEL_ENV = ('STUDENT_AI_ENABLED', 'STUDENT_AI_SERVER', 'STUDENT_AI_GGUF', 'STUDENT_AI_THREADS')


class EvaluationError(RuntimeError):
    """Only non-sensitive diagnostics may be written to a report."""


class FixtureRuntime:
    """Exercise the real assistant protocol without access to the corpus or an inference service."""

    async def complete(self, payload, *, background=False):
        forced = payload.get('tool_choice')
        name = forced.get('function', {}).get('name') if isinstance(forced, dict) else None
        message = dict(role='assistant', content='[fixture runtime]')
        if name:
            message.update(content=None, tool_calls=[dict(id='fixture', type='function',
                                                         function=dict(name=name, arguments='{}'))])
        return dict(choices=[dict(message=message, finish_reason='tool_calls' if name else 'stop')],
                    usage=dict(prompt_tokens=0, completion_tokens=0))

    async def aclose(self):
        pass


class Meter:
    """Inspect one dialogue at the local runtime boundary, never retain prompts or model outputs."""

    def __init__(self, mode, blocked=()):
        if mode not in ('local', 'stub', 'offline'):
            raise EvaluationError('Expected local, offline or stub evaluation')
        self.mode = mode
        self.blocked = blocked
        self.reset()

    def reset(self):
        self.models = Counter()
        self.input_tokens = self.output_tokens = 0
        self.private = True
        self.tools = False
        self.failure = None

    @property
    def calls(self):
        return self.models.total()

    def check(self):
        if self.failure:
            raise EvaluationError(self.failure)

    def verify_reply(self, payload, before):
        self.check()
        if payload.get('cost_usd') or payload.get('cost_reserved'):
            raise EvaluationError('Unexpected charge in local evaluation')
        claimed = payload.get('model_calls', 0)
        if type(claimed) is not int or claimed != self.calls - before:
            raise EvaluationError('Assistant and local runtime disagree about model calls')

    def observe(self, complete):
        async def measured(payload, *, background=False):
            self.check()
            if payload.get('model') != MODEL:
                self.failure = 'Unexpected local model'
                self.check()
            self.models['fixture' if self.mode == 'stub' else MODEL] += 1
            if self.blocked:
                trace = json.dumps(payload, ensure_ascii=False)
                self.private &= not any(value in trace for value in self.blocked)
            self.tools |= bool(payload.get('tools'))
            try:
                reply = await complete(payload, background=background)
            except Exception as exc:
                self.failure = 'Local runtime failed: ' + type(exc).__name__
                raise
            usage = reply.get('usage') if isinstance(reply, dict) else None
            if isinstance(usage, dict) and all(type(usage.get(key)) is int and usage[key] >= 0
                                               for key in ('prompt_tokens', 'completion_tokens')):
                if self.input_tokens is not None:
                    self.input_tokens += usage['prompt_tokens']
                    self.output_tokens += usage['completion_tokens']
            else:
                self.input_tokens = self.output_tokens = None
            return reply
        return measured


def local_settings(root):
    """Only opt-in live commands read model paths from the selected checkout."""
    values = dotenv_values(root / '.env', interpolate=False)
    return {key: values[key] for key in MODEL_ENV if key not in os.environ and values.get(key) is not None}


@asynccontextmanager
async def evaluation_ai(meter, root=ROOT):
    if meter.mode == 'offline':
        yield None
        return
    from autoparser.student_ai import StudentAI

    if getattr(StudentAI, 'local', False) is not True:
        raise EvaluationError('This checkout does not support local Qwen')
    if meter.mode == 'stub':
        ai = StudentAI(FixtureRuntime())
    else:
        try:
            with patch.dict(os.environ, local_settings(root)):
                ai = StudentAI.configured(None, None)
        except (OSError, ValueError) as exc:
            raise EvaluationError('Invalid local Qwen settings: ' + type(exc).__name__) from None
        if ai is None:
            raise EvaluationError('Enable STUDENT_AI_ENABLED and set STUDENT_AI_SERVER and STUDENT_AI_GGUF')
    try:
        if ai.local is not True or ai.extraction_model != MODEL or ai.reasoning_model != MODEL:
            raise EvaluationError('Only the local qwen3:4b-instruct model is supported')
        # One process per suite. The readiness probe has no student data and is excluded from trial metrics.
        with patch.object(ai.runtime, 'complete', meter.observe(ai.runtime.complete)):
            if meter.mode == 'local':
                try:
                    text = await ai.generate('Ответь одним словом.', 'Напиши ОК.', max_tokens=16)
                except Exception as exc:
                    raise EvaluationError(meter.failure or 'Local probe failed: ' + type(exc).__name__) from None
                if not meter.calls or not isinstance(text, str) or not text.strip():
                    raise EvaluationError('Local probe did not return a response')
                meter.reset()
            yield ai
            meter.check()
    finally:
        await ai.aclose()


async def preflight():
    sys.path.insert(0, str(ROOT))
    try:
        async with evaluation_ai(Meter('local')):
            print(json.dumps(dict(model=MODEL, status='ready')))
    except EvaluationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    argparse.ArgumentParser(description=__doc__).parse_args()
    raise SystemExit(asyncio.run(preflight()))
