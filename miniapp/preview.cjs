// Run node miniapp/preview.cjs preview.html to build a standalone, offline mockup.
// Add --graph after the filename to open directly on the knowledge graph.
// This file stays outside public/. The sample data lives only in the open page.
const { readFileSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');
const asset = file => readFileSync(join(__dirname, 'public', file), 'utf8');

function demoApi(modules, graphSample, snapshotOnly = false, localE5 = false) {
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
  const state = { attempts, materials };
  const shared = { items, courses, day, today, group, state, graphSample };
  const workspace = modules.workspaceDemo(shared);
  const learning = modules.learningDemo(shared);
  const study = modules.studyDemo(shared);
  const schedule = modules.scheduleDemo(shared);
  const performance = modules.performanceDemo(shared);
  const chats = modules.chatsDemo();
  if (snapshotOnly) return state.example();
  state.original = new Map(state.example().nodes.map(row => [row.kind + ':' + row.id, JSON.stringify(row)]));
  let latest;
  function analyse() {
    const body = JSON.stringify(state.example());
    if (latest?.body === body) return latest.pending;
    const pending = window.fetch(location.pathname, {
      method: 'POST', credentials: 'omit', redirect: 'error',
      headers: { 'Content-Type': 'application/json' }, body,
    }).then(result => {
      if (!result.ok) throw new Error('Локальный анализ недоступен. Проверь запуск E5.');
      return result.json();
    }).catch(error => {
      if (latest?.pending === pending) latest = undefined;
      throw error;
    });
    latest = { body, pending };
    return pending;
  }
  return async function request(url, options = {}) {
    const path = new URL(url).pathname;
    const query = new URL(url).searchParams;
    const body = typeof options.body === 'string' ? JSON.parse(options.body) : {};
    const open = items.filter(item => !item.completed_at);
    const json = data => Response.json(data);
    if (options.signal?.aborted) throw options.signal.reason;
    if (path.startsWith('/api/chats') || (path === '/api/assistant' && body.mode === 'chat')) {
      return json(await chats(path, body, options.method || 'GET', options.body));
    }
    if (localE5 && path === '/api/graph-ai' && options.method === 'GET') {
      const analysis = await analyse();
      if (options.signal?.aborted) throw options.signal.reason;
      return json(analysis.available ? workspace(path, body, query, options.method, analysis) : analysis);
    }
    const module = path.startsWith('/api/study-digest') ? study :
      path.startsWith('/api/learning') ? learning : path.startsWith('/api/schedule') ? schedule :
      path.startsWith('/api/performance') ? performance :
      (path.startsWith('/api/workspace') || path === '/api/graph-ai') ? workspace : null;
    if (module) return json(await module(path, body, query, options.method || 'GET'));
    if (path === '/api/agenda') return json({ group, items, changes: [],
      active: workspace('/api/workspace/focus', {}, query).active });
    if (path === '/api/homework') return json({ group, items: open.filter(item => item.deadline) });
    if (path === '/api/proposals') return json({ items: [], ai_enabled: false, ai_model: null });
    if (path === '/api/imports') {
      if (!body.title.trim()) throw new Error('Введи название задания.');
      const item = items.find(row => row.id === body.target_id);
      const fields = { title: body.title, subject: body.subject, deadline: body.deadline,
        duration: body.duration, requirements: body.requirements };
      if (item) for (const field of ['title', 'deadline', 'requirements']) {
        if (item[field] !== fields[field]) state.events.unshift({
          id: state.events.length + 1, title: item.title, item_id: item.id, course: item.course, field,
          previous: item[field], current: fields[field], observed_at: new Date().toISOString(),
        });
      }
      return json(save(item ? { ...item, ...fields } : fields));
    }
    if (path.startsWith('/api/items/') && path.endsWith('/status')) {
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
      if (!body.mode) return json({ topics: attempts, ai_enabled: false, ai_model: null });
      attempts.unshift({ ...body, tried_at: today, review_on: day(2) });
      return json(attempts[0]);
    }
    if (path === '/api/materials') {
      if (options.method !== 'POST') return json({ items: materials });
      const id = 'mat-' + (materials.length + 1);
      materials.push({ ...body, id, material_id: id, body: body.text });
      state.events.unshift({ id, title: body.title, kind: 'material', field: 'material', observed_at: new Date().toISOString() });
      return json({ id });
    }
    if (path.startsWith('/api/materials/')) {
      const entry = materials.find(row => row.id === path.split('/').pop());
      return json(entry);
    }
    if (path === '/api/hse/status') return json({ catalog: courses, group, wiki: [], sources: [], documents: [],
      ai_enabled: false, ai_model: null, local_model: localE5 ? 'intfloat/multilingual-e5-small' : null });
    if (path === '/api/hse/documents' && options.method === 'GET') return json({ documents: state.documents });
    if (path.startsWith('/api/hse/documents/') && path.endsWith('/forget')) {
      state.documents = state.documents.filter(doc => doc.id !== path.split('/')[4]);
      return json({ ok: true });
    }
    if (path === '/api/hse/upload' && options.body instanceof File && /\.(txt|md|tex)$/i.test(options.body.name)) {
      const text = await options.body.text();
      const row = { id: 'preview-doc-' + Date.now(), title: options.body.name, course: query.get('course'), pages: 1,
        kind: 'document', checked: new Date().toISOString(), origin: 'user', body: text, offset: 0, next: null, previous: null,
        passages: [{ filename: options.body.name, page: 1, text }] };
      state.documents.push(row);
      return json(row);
    }
    if (path.startsWith('/api/hse/')) throw new Error('В макете доступна локальная загрузка .txt, .md и .tex.');
    if (path === '/api/assistant') {
      const task = items.find(row => row.id === body.item_id) || open[0];
      const hint = task ? 'Ближайшая работа — «' + task.title + '». Срок сдачи — ' + task.deadline_label.toLowerCase() + '.' :
        'Открытых заданий нет.';
      return json({ answer: hint, sources: materials, model: null, model_calls: 0 });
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

// Each module keeps its own scope, exactly as with the ES-module build. Only local named
// exports are supported, so adding an external dependency cannot silently introduce a CDN.
const fixtures = ['workspace', 'learning', 'schedule', 'performance', 'study', 'chats'];
if (process.argv[2] === '--graph-input') {
  const modules = Object.assign({}, ...fixtures.map(name => require('./demo/' + name + '.js')));
  process.stdout.write(JSON.stringify(demoApi(modules, {}, true)));
  process.exitCode = 0;
  return;
}
function inlineModule(source) {
  const exports = [];
  source = source.replace(/^import .*? from '\.\/([\w-]+\.js)';/gm, (_, file) => inlineModule(asset(file)));
  const module = source.replace(/^export ((?:async )?function (\w+))/gm, (_, declaration, name) => {
    exports.push(name);
    return declaration;
  });
  if (!exports.length || /^(import|export)\s/m.test(module)) throw new Error('Unexpected module format');
  return 'const {' + exports + '} = (() => {\n' + module + '\nreturn {' + exports + '};\n})();\n';
}
const sample = JSON.parse(readFileSync(join(__dirname, 'demo/graph-sample.json'), 'utf8'));
const localE5 = process.argv[2] === '--local-e5';
const demos = fixtures.map(name => inlineModule(readFileSync(join(__dirname, 'demo', name + '.js'), 'utf8'))).join('');
const script = demos + asset('app.js').replace(/^import .*? from '\.\/([\w-]+\.js)';/gm, (_, file) => {
  if (file !== 'config.js') return inlineModule(asset(file));
  return "const apiBaseUrl = 'https://preview.invalid';\nconst fetch = (" + demoApi.toString() +
    ')({' + fixtures.map(name => name + 'Demo') + '}, ' + JSON.stringify(localE5 ? {} : sample) +
    ', false, ' + localE5 + ');\n' +
    "window.Telegram = { WebApp: { initData: 'preview', ready() {}, expand() {} } };";
});
const font = readFileSync(join(__dirname, 'public', 'SourceSans3.woff2')).toString('base64');
const inlineScript = source => source.replace(/<\/script/gi, '<\\/script');
const page = asset('index.html')
  .replace('<html lang="ru"', process.argv[3] === '--graph' ? '<html lang="ru" data-preview="graph"' : '<html lang="ru" data-preview')
  .replace('<title>AutoParser</title>', '<title>AutoParser · Интерактивный макет</title>')
  .replace(/<link rel="stylesheet" href="\.\/([\w-]+\.css)">/g, (_, file) =>
    (file === 'style.css' ? '<!-- ' + asset('SourceSans3-LICENSE.txt') + ' -->\n' : '') +
    '<style>' + asset(file).replace('./SourceSans3.woff2', 'data:font/woff2;base64,' + font) + '</style>')
  .replace(/<script src="\.\/(marked|katex)\.min\.js" defer><\/script>/g, (_, name) =>
    '<!-- ' + asset(name + '-LICENSE.txt').replaceAll('--', '—') + ' -->\n<script>' +
    inlineScript(asset(name + '.min.js')) + '</script>')
  .replace('<script src="https://telegram.org/js/telegram-web-app.js" defer></script>', '')
  .replace('<script src="./app.js" type="module"></script>', () => '<script type="module">' + inlineScript(script) + '</script>')
  .replace('</main>', '</main><footer class="subject">Макет · Данные вымышлены. Изменения хранятся до перезагрузки.</footer>');
if (process.argv[2] && !localE5) writeFileSync(process.argv[2], page);
else process.stdout.write(page);
