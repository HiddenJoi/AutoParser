"""Loopback test fixture. It never opens the configured project database or a real bot."""
import asyncio
import json
import os
from pathlib import Path
import sys

from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autoparser import semantic
from autoparser.config import Sources
from autoparser.learning import Learning
from autoparser.miniapp import make_miniapp
from autoparser.model import now_moscow
from autoparser.store import Database
from autoparser.student_ai import StudentAI
from test_miniapp import OWNER, ORIGIN, TOKEN, signed_data


async def run():
    db = Database(':memory:')
    ai = None
    try:
        if '--live-chat' in sys.argv:
            os.environ['STUDENT_AI_BACKGROUND'] = '0'
            ai = StudentAI.configured()
            if not ai:
                raise RuntimeError('Configure local Qwen for the live chat test')
        db.set_group(OWNER, '262-1')
        if '--agenda' in sys.argv:
            from datetime import timedelta
            from autoparser.model import Assignment
            day = (now_moscow().date() + timedelta(days=1)).isoformat()
            title = 'Лабораторная № 3'
            db.save_assignments('wiki:cpp', [Assignment('cpp', 'lab3', '262', title, day, 'https://example.test/3')])
            db.study.save_lms(OWNER, 'fixture', dict(events=[
                dict(id=134, subject='C++', title=title, time=day, due=True, url='https://example.test/lms')]))
        with db.connection:
            db.academic.apply(OWNER, 'limits', dict(title='Предел последовательности',
                subject='Calculus 1', deadline=now_moscow().date().isoformat(),
                requirements=r'Доказать сходимость $a_n = \frac{1}{n}$ по определению предела.'), '')
            db.academic.apply(OWNER, 'cpp', dict(title='Стек и очередь', subject='C++', duration=40), '')
        doc = db.study.register(0, 'wiki', 'calculus', 'Сходимость', 'https://example.test/limits', audiences='262')
        db.study.index(doc, [('notes.pdf', i, 'Предел последовательности. Определение по Коши. Глава ' + str(i))
                             for i in range(1, 16)])
        archive = db.study.register(0, 'wiki', 'linear', 'Практикум', 'https://example.test/exercises', audiences='262')
        db.study.index(archive, [('Первая часть.pdf', i, 'Введение') for i in range(1, 16)]
                       + [('Вторая часть.pdf', 1, 'Базис'), ('Вторая часть.pdf', 1, 'Кватернионы')])
        private = db.study.register(0, 'wiki', 'calculus', 'Соседняя группа', 'example', audiences='264')
        db.study.index(private, [('hidden.pdf', 1, 'Невидимая запись')])
        db.academic.save_material(OWNER, 'Структуры данных', 'C++', 'Стек, очередь и дек', 2, None)
        db.academic.save_material(OWNER, 'Критерий обратимости', 'Линейная алгебра',
                                  r'Матрица $A$ обратима, если $\det A \ne 0$.', 12, None)
        lab = Learning(db, OWNER)
        lab.change(dict(action='topic', title='Пределы', course='calculus', mastery='practice'))
        exam = lab.change(dict(action='exam', course='calculus', title='Итоговый экзамен', deadline='2030-01-02'))['id']
        ticket = lab.change(dict(action='ticket', exam_id=exam, title='Предел последовательности',
                                 prompt='Определение по Коши', reference='Определение предела'))['id']
        current = lab.change(dict(action='start', mode='ticket', exam_id=exam, ticket_id=ticket))['id']
        lab.change(dict(action='answer', id=current, ticket_id=ticket, revision=0, answer='Для любого эпсилон…'))
        lab.change(dict(action='seal', id=current))
        lab.change(dict(action='grade', id=current, ticket_id=ticket, result='practice'))
        app = make_miniapp(db, Sources(), TOKEN, OWNER, ORIGIN, OWNER, ai, static=Path('miniapp/public').resolve())
        # Windows can hold the CRT input lock while the Node harness blocks on stdin.
        # Import native dependencies before opening that pipe. Model loading is still lazy.
        if not ai and semantic.configured() and sys.platform == 'win32':
            import numpy, onnxruntime, tokenizers  # noqa: F401
        async with TestServer(app, host='127.0.0.1') as server:
            print(json.dumps(dict(server=str(server.make_url('/')), origin=ORIGIN, fixture=signed_data(),
                                  neural=semantic.configured())), flush=True)
            await asyncio.to_thread(sys.stdin.readline)
    finally:
        if ai:
            await ai.aclose()
        db.close()


async def local():
    import subprocess
    from miniapp.local_preview import preview

    if semantic.local_encoder() is None:
        raise RuntimeError('No local model')
    page = subprocess.check_output(['node', 'miniapp/preview.cjs', '--local-e5'])
    async with preview(page) as url:
        print(json.dumps(dict(server=url)), flush=True)
        await asyncio.to_thread(sys.stdin.readline)


if __name__ == '__main__':
    asyncio.run(local() if '--preview' in sys.argv else run())
