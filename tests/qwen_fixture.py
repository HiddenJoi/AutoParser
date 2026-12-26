"""Feed controlled Chat Completions through the same parser as llama.cpp."""
from autoparser.local_qwen import QwenRuntime
from autoparser.student_ai import StudentAI


def model(client):
    runtime = QwenRuntime('.', '.')
    async def connect():
        runtime._client = client
        client.base_url = 'http://127.0.0.1:8089'
    async def disconnect():
        # The fixture owns the shared mock client across simulated server restarts.
        runtime._client = None
    runtime._start = connect
    runtime._stop = disconnect
    return StudentAI(runtime)


def message(text):
    return {'role': 'assistant', 'content': text}


def call(name='read', args='{}', key='one'):
    return {'type': 'function', 'function': {'name': name, 'arguments': args}, 'id': key}


def completion(*items):
    if items and isinstance(items[0], dict) and items[0].get('type') == 'function':
        content = {'role': 'assistant', 'content': None, 'tool_calls': list(items)}
        reason = 'tool_calls'
    else:
        content, = items
        reason = 'stop'
    return {'choices': [{'message': content, 'finish_reason': reason}]}
