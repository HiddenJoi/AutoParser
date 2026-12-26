// Run node miniapp/preview.cjs preview.html to build a standalone, offline mockup.
// This file stays outside public/. The sample data lives only in the open page.
const { readFileSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');
const asset = file => readFileSync(join(__dirname, 'public', file), 'utf8');

function demoApi() {
  const group = '262-1';
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Moscow' }).format(new Date());
  const day = offset => new Date(Date.parse(today) + offset * 86400000).toISOString().slice(0, 10);
  const items = [];
  const courses = {
    calculus: 'Математический анализ', cpp: 'Программирование на C++',
    linear: 'Линейная алгебра', english: 'Английский язык', discrete: 'Дискретная математика',
  };
  function save(fields) {
    const item = items.find(row => row.id === fields.id) || { id: String(items.length + 1) };
    if (!items.includes(item)) items.push(item);
    Object.assign(item, fields);
    const date = item.deadline?.slice(0, 10);
    item.bucket = item.completed_at ? 'done' : !date ? 'undated' :
      date < today ? 'overdue' : date === today ? 'today' : 'upcoming';
    const label = date === today ? 'Сегодня' : date === day(1) ? 'Завтра' : date?.split('-').reverse().join('.');
    item.deadline_label = date ? [label, item.deadline.slice(11, 16)].filter(Boolean).join(', ') : 'Без срока';
    item.label = item.subject;
    return item;
  }
  [
    ['calculus', 'Домашняя работа № 7. Пределы', 0, '18:00'],
    ['cpp', 'Лабораторная № 4. Стек и очередь', 0, '23:59'],
    ['english', 'Эссе о городах будущего', 1, '12:00'],
    ['linear', 'Подготовиться к коллоквиуму', 2, '10:30'],
    ['discrete', 'Задачи на графы', 2, '15:00'],
    ['cpp', 'Разбор задач с семинара', 2, '21:00'],
    ['calculus', 'Тест по производным', 4, '14:00'],
    ['english', 'Устный зачёт', 6, '17:00'],
    ['linear', 'Дополнительные задачи на матрицы'],
    ['cpp', 'Векторы и итераторы', -1], ['english', 'Тест по лексике', -2], ['discrete', 'Комбинаторика', -3],
  ].forEach(([course, title, offset, time]) => save({
    course, title, subject: courses[course], duration: 40,
    deadline: offset == null ? null : day(offset) + (time ? 'T' + time + ':00+03:00' : ''),
    completed_at: offset < 0 ? day(offset) : null,
  }));
  const subjects = Object.entries(courses).map(([course, title]) => ({
    title, course, sections: [{ id: course, title: 'Текущие оценки' }],
  }));
  const rank = { average: 8.5, subjects: [courses.calculus, courses.cpp] };
  const notices = { digest_hour: 9, quiet_start: 22, quiet_end: 8, reminders: true };
  const attempts = [];
  const materials = [];
  return async function request(url, options) {
    const path = new URL(url).pathname;
    const body = typeof options.body === 'string' ? JSON.parse(options.body) : {};
    const open = items.filter(item => !item.completed_at);
    const json = data => Response.json(data);
    if (path === '/api/agenda') return json({ group, items, changes: [] });
    if (path === '/api/homework') return json({ group, items: open.filter(item => item.deadline) });
    if (path === '/api/proposals') return json({ items: [], ai_enabled: false });
    if (path === '/api/imports') {
      if (!body.title.trim()) throw new Error('Введи название задания.');
      const item = items.find(row => row.id === body.target_id);
      const fields = { title: body.title, subject: body.subject, deadline: body.deadline,
        duration: body.duration, requirements: body.requirements };
      return json(save(item ? { ...item, ...fields } : fields));
    }
    if (path.endsWith('/status')) {
      const item = items.find(row => row.id === path.split('/')[3]);
      return json(save({ ...item, completed_at: body.done ? today : null }));
    }
    if (path === '/api/notices') return json(Object.assign(notices, body));
    if (path === '/api/grades') return json({ subjects, overall_ranking: {
      group: { ...rank, audience: group, place: 4, count: 28 },
      cohort: { ...rank, place: 26, count: 186, groups: 7 },
    } });
    if (path.startsWith('/api/grades/')) return json({
      grades: [8, 10, 7, 9].map((value, i) => ({ title: 'Работа № ' + (i + 1), value, maximum: 10, status: null })),
    });
    if (path === '/api/grading') return json({ available: false });
    if (path === '/api/tutor/attempts') {
      const query = new URL(url).searchParams;
      return json({ attempts: attempts.filter(row =>
        row.topic === query.get('topic') && row.subject === query.get('subject')) });
    }
    if (path === '/api/tutor') {
      if (!body.mode) return json({ topics: attempts, ai_enabled: false });
      attempts.unshift({ ...body, tried_at: today, review_on: day(2) });
      return json(attempts[0]);
    }
    if (path === '/api/materials') {
      materials.push({ ...body, material_id: String(materials.length) });
      return json({});
    }
    if (path.startsWith('/api/materials/')) {
      const entry = materials[Number(path.split('/').pop())];
      return json({ ...entry, body: entry.text, url: null });
    }
    if (path === '/api/assistant') {
      const task = items.find(row => row.id === body.item_id) || open[0];
      const hint = task ? 'Ближайшая работа — «' + task.title + '». Срок сдачи — ' + task.deadline_label.toLowerCase() + '.' :
        'Открытых заданий нет.';
      return json({ answer: 'Пример ответа без подключения к ИИ. ' + hint, sources: materials });
    }
    if (path === '/api/plan') {
      const blocks = [];
      const queue = [...open];
      for (const window of body.windows) {
        const start = Date.parse(window.start + ':00+03:00');
        const end = Date.parse(window.end + ':00+03:00');
        if (end <= start) throw new Error('Конец окна должен быть позже начала.');
        let time = start;
        while (queue.length && time + (queue[0].duration || 40) * 60000 <= end) {
          const { title, duration } = queue.shift();
          const minutes = duration || 40;
          const finish = time + minutes * 60000;
          blocks.push({ title, start: new Date(time), end: new Date(finish), minutes, reason: 'Пример' });
          time = finish;
        }
      }
      return json({ blocks, unplanned: queue.map(item => ({ ...item, remaining: item.duration })) });
    }
    throw new Error('Эта функция доступна в Telegram.');
  };
}

const script = asset('app.js').replace("import { apiBaseUrl } from './config.js';", () =>
  `const apiBaseUrl = 'https://preview.invalid';
   const fetch = (${demoApi.toString()})();
   window.Telegram = { WebApp: { initData: 'preview', ready() {}, expand() {} } };`);
const font = readFileSync(join(__dirname, 'public', 'SourceSans3.woff2')).toString('base64');
const css = asset('style.css').replace('./SourceSans3.woff2', 'data:font/woff2;base64,' + font);
const page = asset('index.html')
  .replace('<title>AutoParser</title>', '<title>AutoParser · Интерактивный макет</title>')
  .replace('<link rel="stylesheet" href="./style.css">', () =>
    '<!-- ' + asset('SourceSans3-LICENSE.txt') + ' -->\n<style>' + css + '</style>')
  .replace('<script src="https://telegram.org/js/telegram-web-app.js" defer></script>', '')
  .replace('<script src="./app.js" type="module"></script>', () => '<script type="module">' + script + '</script>')
  .replace('</main>', '</main><footer class="subject">Макет · Данные вымышлены. Изменения хранятся до перезагрузки.</footer>');
if (process.argv[2]) writeFileSync(process.argv[2], page);
else process.stdout.write(page);
