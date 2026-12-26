"""Manage one private, offline llama.cpp process for the application."""
import asyncio
import logging
import os
import secrets
import socket
import subprocess
from pathlib import Path

import httpx

from .model import SourceError

LOG = logging.getLogger(__name__)
MODEL = 'qwen3:4b-instruct'
IDLE_SECONDS = 180
REQUEST_SECONDS = 240
# A cold start from a slow drive can take minutes before the first prompt
# reaches the server. Keep that time separate from the generation deadline.
STARTUP_SECONDS = 360
MAX_PENDING = 3


def _environment(key):
    # Never pass the application's Telegram, LMS or Google credentials to the model.
    allowed = {'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'PATH', 'USERPROFILE', 'LOCALAPPDATA',
               'APPDATA', 'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS', 'HOME', 'LANG'}
    return {k: v for k, v in os.environ.items() if k.upper() in allowed} | {
        'LLAMA_API_KEY': key, 'HF_HUB_OFFLINE': '1',
    }


class QwenRuntime:
    def __init__(self, server, weights, threads=4):
        self.server = Path(server).resolve()
        self.weights = Path(weights).resolve()
        self.threads = threads
        self._lock = asyncio.Lock()
        self._pending = 0
        self._process = None
        self._client = None
        self._idle = None
        self._closed = False

    @classmethod
    def configured(cls):
        if os.getenv('STUDENT_AI_ENABLED', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
            return None
        server = Path(os.getenv('STUDENT_AI_SERVER') or 'data/llama/llama-server' + ('.exe' if os.name == 'nt' else ''))
        weights = Path(os.getenv('STUDENT_AI_GGUF') or 'data/qwen3-4b-instruct.gguf')
        if not (server.is_file() and weights.is_file()):
            if os.getenv('STUDENT_AI_SERVER') or os.getenv('STUDENT_AI_GGUF'):
                LOG.warning('Нет файла llama-server или Qwen3 4B Instruct. Доступен поиск без генерации.')
            return None
        raw = os.getenv('STUDENT_AI_THREADS', '4').strip()
        if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= 32:
            raise SourceError('STUDENT_AI_THREADS должен быть целым числом от 1 до 32')
        return cls(server, weights, int(raw))

    async def _start(self):
        if self._process and self._process.poll() is None:
            return
        await self._stop()
        with self.weights.open('rb') as stream:
            header = stream.read(65536)
        if not header.startswith(b'GGUF') or b'Qwen3 4B Instruct' not in header:
            raise SourceError('Проверь GGUF. Нужна модель Qwen3 4B Instruct.')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        key = secrets.token_urlsafe(32)
        args = [str(self.server), '-m', str(self.weights), '--alias', MODEL, '--offline',
                '--host', '127.0.0.1', '--port', str(port), '--no-webui', '--no-slots', '--no-mmproj',
                '-ngl', '0', '-np', '1', '-t', str(self.threads), '-tb', str(self.threads),
                '-c', '4096', '--cache-ram', '128', '--jinja', '--reasoning', 'off']
        if os.name == 'nt':
            # Avoid allocating a second, repacked set of weights at cold start
            # on Windows laptops with little spare memory.
            args.append('--no-repack')
        environment = _environment(key)
        if os.name == 'posix':
            environment['LD_LIBRARY_PATH'] = str(self.server.parent)
        self._process = subprocess.Popen(
            args, cwd=self.server.parent, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self._client = httpx.AsyncClient(
            base_url=f'http://127.0.0.1:{port}', headers={'Authorization': 'Bearer ' + key},
            trust_env=False, follow_redirects=False, timeout=httpx.Timeout(REQUEST_SECONDS, connect=3))
        async with asyncio.timeout(STARTUP_SECONDS):
            while self._process.poll() is None:
                try:
                    if (await self._client.get('/health', timeout=2)).status_code == 200:
                        # Verify that this is our authenticated instance, not another local server.
                        res = await self._client.get('/v1/models', timeout=5)
                        res.raise_for_status()
                        if any(row['id'] == MODEL for row in res.json()['data']):
                            return
                        raise SourceError('Не удалось подтвердить модель Qwen3 4B Instruct.')
                except (httpx.ConnectError, httpx.TimeoutException):
                    pass
                await asyncio.sleep(.2)
        raise SourceError('Не удалось запустить локальную модель. Проверь llama-server и свободную память.')

    async def _stop(self):
        proc, client = self._process, self._client
        self._process = self._client = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    await asyncio.to_thread(proc.wait, timeout=5)
            except ProcessLookupError:
                pass
        if client:
            await client.aclose()

    async def _unload(self):
        await asyncio.sleep(IDLE_SECONDS)
        async with self._lock:
            self._idle = None
            await self._stop()

    def _cancel_idle(self):
        if self._idle:
            self._idle.cancel()
            self._idle = None

    async def aclose(self):
        self._closed = True
        self._cancel_idle()
        async with self._lock:
            await self._stop()

    async def complete(self, payload, *, background=False):
        if self._pending >= MAX_PENDING or (background and self._pending):
            raise SourceError('Локальная модель занята. Повтори запрос позже.')
        self._pending += 1
        try:
            async with self._lock:
                if self._closed:
                    raise SourceError('Локальная модель отключена.')
                self._cancel_idle()
                try:
                    try:
                        await self._start()
                    except (TimeoutError, httpx.TimeoutException) as exc:
                        raise SourceError('Qwen3 не успела загрузиться. Проверь свободную память и нагрузку '
                                          'на компьютер с ботом.') from exc
                    async with asyncio.timeout(REQUEST_SECONDS):
                        response = await self._client.post('/v1/chat/completions', json=payload)
                    if response.status_code in {400, 413}:
                        raise SourceError('Не удалось обработать запрос. Сократи текст или уточни вопрос.')
                    response.raise_for_status()
                    result = response.json()
                    if not isinstance(result, dict):
                        raise SourceError('Неизвестный формат ответа локальной модели.')
                    return result
                except asyncio.CancelledError:
                    await self._stop()
                    raise
                except (TimeoutError, httpx.TimeoutException) as exc:
                    await self._stop()
                    raise SourceError('Qwen3 не успела ответить. Попробуй более короткий запрос.') from exc
                except (httpx.HTTPError, OSError, TypeError, ValueError, KeyError) as exc:
                    await self._stop()
                    if isinstance(exc, SourceError):
                        raise
                    raise SourceError('Локальная Qwen3 недоступна. Проверь файлы модели и память.') from exc
                finally:
                    if self._process and not self._closed:
                        self._idle = asyncio.create_task(self._unload())
        finally:
            self._pending -= 1
