// Standalone browser regression check. NODE_PATH must include playwright, CHROME_EXECUTABLE is optional.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

async function open(browser, width = 1280) {
  const page = await browser.newPage({ viewport: { width, height: 900 }, serviceWorkers: 'block' });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(4500);
  const assets = path.resolve(__dirname, '../miniapp');
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    assert.equal(url.origin, 'https://fixture.test');
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html; charset=utf-8', body:
      '<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">' +
      '<link rel="stylesheet" href="/public/style.css"><link rel="stylesheet" href="/public/learning.css">' +
      '<article id="content"></article>' });
    return route.fulfill({ path: path.join(assets, url.pathname.slice(1)) });
  });
  await page.goto('https://fixture.test/');
  await page.evaluate(async () => {
    const { mountExams, mountGraph } = await import('/public/learning.js');
    const { learningDemo } = await import('/demo/learning.js');
    const courses = { calculus: 'Математический анализ', cpp: 'Программирование на C++', linear: 'Линейная алгебра' };
    const day = offset => new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10);
    const items = [
      { id: 'item-limits', course: 'calculus', title: 'Домашняя работа № 7. Пределы' },
      { id: 'item-stack', course: 'cpp', title: 'Лабораторная № 4. Стек и очередь' },
      { id: 'item-long', course: 'linear', title: 'ДлинноеНазвание'.repeat(12) },
      { id: 'item-exam', course: 'cpp', title: 'Устный зачёт', subject: courses.cpp, deadline: day(7) },
      { id: 'unsafe', title: '<svg onload=alert(1)>', course: 'linear' },
    ];
    const state = window.state = {
      documents: [{ id: 'book', title: 'Предел функции', course: 'calculus', pages: 47 }],
      materials: [{ id: 'notes', title: 'Односторонние пределы', subject: courses.calculus }],
      notes: [{ id: 'rules', title: 'Алгоритм решения', course: 'calculus',
        links: [{ kind: 'topic', target_id: 'topic-limits' }, { kind: 'document', target_id: 'book' }] }],
      edges: [{ from_kind: 'document', from_id: 'book', kind: 'material', target_id: 'notes' }],
    };
    const demo = learningDemo({ items, courses, day, today: day(0), state });
    const tags = [
      { key: 'tag-a', kind: 'topic', id: 'topic-limits', tag: 'анализ' },
      { key: 'tag-b', kind: 'document', id: 'book', tag: 'анализ' },
      { key: 'tag-c', kind: 'document', id: 'book', tag: 'теория функций' },
    ];
    const edges = [
      { key: 'edge-a', from_kind: 'topic', from_id: 'topic-limits', to_kind: 'item', to_id: 'item-exam',
        score: .76, tags: ['анализ'] },
      { key: 'edge-b', from_kind: 'material', from_id: 'notes', to_kind: 'note', to_id: 'rules', score: .82 },
    ];
    const rejected = new Set();
    window.modelTags = tags;
    window.graphCalls = 0;
    const api = async (path, { body } = {}) => {
      if (path === '/api/study-digest') return { pending: false, now: new Date().toISOString(), notes: [{
        source_id: 'latest', source_kind: 'document', title: 'Лекция о пределах', course: 'calculus',
        cards: [{ id: 'flash', version: 0, front: 'Что такое предел?', back: 'Определение', intervals: [1, 10, 1440, 5760] }],
      }] };
      if (path === '/api/graph-ai') {
        if (body) {
          if (body.reject) rejected.add(body.key);
          else rejected.delete(body.key);
          return { ok: true };
        }
        window.graphCalls++;
        if (window.modelPending != null) return { pending: true, progress: window.modelPending };
        if (window.graphConflict) {
          window.graphConflict--;
          throw Object.assign(new Error('Граф изменился во время анализа.'), { status: 409 });
        }
        if (window.modelWaiting) await new Promise(resolve => { window.completeModel = resolve; });
        if (window.modelMissing) return { available: false, reason: 'Локальная модель не установлена.' };
        return {
          available: true, model: 'E5 small', total: 14, indexed: 12,
          edges: edges.filter(row => !rejected.has(row.key)), tags: tags.filter(row => !rejected.has(row.key)),
          rejected: [...edges, ...tags].filter(row => rejected.has(row.key)),
        };
      }
      if (body?.action === 'answer') {
        await new Promise(resolve => setTimeout(resolve, 70));
        if (window.blockSave) throw new Error('Нет соединения');
      }
      return structuredClone(demo(path, body, null, body ? 'POST' : 'GET'));
    };
    const root = document.querySelector('#content');
    root.style.width = 'min(90rem, calc(100% - 2rem))';
    root.style.margin = '1rem auto';
    const element = (tag, cls = '', text = '') => {
      const node = document.createElement(tag);
      node.className = cls;
      node.textContent = text;
      return node;
    };
    const button = (text, fn, cls) => {
      const node = element('button', cls, text);
      node.type = 'button';
      node.addEventListener('click', fn);
      return node;
    };
    const icon = () => element('span', 'icon');
    window.notices = [];
    window.tabs = {};
    let controller;
    window.mount = async (view, params = {}) => {
      controller?.abort();
      controller = new AbortController();
      const go = (to, args) => { window.lastRoute = [to, args]; };
      const reviewAnswer = async (holder, round, ticket) => {
        await new Promise(resolve => setTimeout(resolve, 50));
        holder.textContent = 'Сверка ' + round + ' ' + ticket;
      };
      return (view === 'graph' ? mountGraph : mountExams)({
        root, element, button, icon, signal: controller.signal, api, go, params, reviewAnswer,
        remember: (view, args) => { window.tabs[view] = args; },
        setDirty: value => { window.hasChanges = value; }, canLeave: () => !window.hasChanges,
        notify: text => window.notices.push(text),
      });
    };
    await document.fonts.ready;
  });
  return { page, errors };
}

module.exports = { open };

async function largeGraph(browser) {
  const { page, errors } = await open(browser);
  const button = name => page.getByRole('button', { name, exact: true });
  const search = page.getByLabel('Поиск по графу', { exact: true });
  const tag = page.getByLabel('Тег ИИ', { exact: true });
  const title = page.locator('.lr-inspector h2');
  await page.evaluate(() => {
    for (let i = 1; i <= 670; i++) {
      const suffix = String(i).padStart(4, '0');
      const id = 'lecture-' + suffix;
      window.state.documents.push({ id, title: 'Лекция ' + suffix, course: 'calculus' });
      window.state.learningLinks.push({ topic_id: 'topic-limits', kind: 'document', target_id: id });
      window.modelTags.push({ kind: 'document', id, key: 'tag-' + suffix, tag: 'лекция ' + suffix });
    }
    window.modelPending = 37;
    return window.mount('graph', { topicId: 'topic-limits' });
  });
  await page.getByText('E5 small · локальный анализ 37%').waitFor();
  await button('Список узлов').click();
  await button('Последняя страница списка узлов').click();
  await page.locator('.lr-result').getByText('Лекция 0670').waitFor();
  await button('Свойства узла').click();
  await button('Последняя страница связей').click();
  await button('Лекция 0670').waitFor();
  await page.evaluate(() => {
    window.modelPending = null;
    window.graphConflict = 1;
    window.state.documents.push({ id: 'new-book', title: 'Новый практикум', course: 'calculus' });
    window.modelTags.push({ kind: 'document', id: 'new-book', key: 'new-tag', tag: 'анализ' });
  });
  await page.getByText(/E5 small/).waitFor();
  assert.equal(await title.textContent(), 'Пределы');
  await button('Лекция 0670').waitFor();
  await button('Список узлов').click();
  await page.locator('.lr-result').getByText('Новый практикум').waitFor();
  assert.ok(await page.locator('.lr-catalog button').count() <= 24);
  assert.ok(await page.locator('.lr-relation').count() <= 16);
  const map = page.locator('.lr-map canvas');
  assert.ok(Number(await map.getAttribute('data-nodes')) > 680);
  assert.ok(Number(await map.getAttribute('data-edges')) >= 670);
  assert.ok(await page.locator('.learning *').count() < 750);
  await button('Свойства узла').click();
  await button('Ошибки').click();
  await page.getByText('Повторить порядок кванторов.').waitFor();
  await button('Закрыть').click();
  await button('Настройки графа').click();
  await tag.selectOption('анализ');
  assert.equal(await page.locator('.lr-result').count(), 3);
  await button('Список узлов').click();
  await page.locator('.lr-result').getByText('Новый практикум').click();
  await button('Открыть').click();
  assert.deepEqual(await page.evaluate(() => window.lastRoute), ['materials', { documentId: 'new-book' }]);
  await page.evaluate(() => { window.graphConflict = 1; });
  await button('Настройки графа').click();
  await button('Обновить').click();
  await page.getByText(/E5 small/).waitFor();
  assert.equal(await tag.inputValue(), 'анализ');
  assert.equal(await title.textContent(), 'Новый практикум');
  await tag.selectOption('');
  await tag.selectOption({ label: 'Поиск по всем тегам…' });
  await page.getByLabel('Поиск тегов').fill('0670');
  await button('#лекция 0670').click();
  assert.equal(await tag.inputValue(), 'лекция 0670');
  await button('Свойства узла').click();
  await button('Скрыть тег лекция 0670').click();
  await button('Скрытые · 1').click();
  await button('Вернуть').click();
  await button('#лекция 0670').waitFor();
  await search.fill('Лекция 0670');
  await button('Список узлов').click();
  await page.locator('.lr-result').getByText('Лекция 0670').click();
  await button('Открыть').click();
  assert.deepEqual(await page.evaluate(() => window.lastRoute), ['materials', { documentId: 'lecture-0670' }]);
  await page.evaluate(() => window.mount('graph', window.tabs.graph));
  assert.equal(await title.textContent(), 'Лекция 0670');
  await page.setViewportSize({ width: 320, height: 812 });
  await page.getByText(/E5 small/).waitFor();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  await page.evaluate(() => { window.modelPending = 82; });
  await button('Настройки графа').click();
  await button('Обновить').click();
  await page.getByText('E5 small · локальный анализ 82%').waitFor();
  await search.fill('Лекция 0669');
  await page.getByText('E5 small · локальный анализ 82%').waitFor();
  await page.evaluate(() => window.mount('exams'));
  const calls = await page.evaluate(() => window.graphCalls);
  await page.waitForTimeout(380);
  assert.equal(await page.evaluate(() => window.graphCalls), calls, 'polling stopped after leaving the graph');
  assert.deepEqual(errors, []);
  await page.close();
}

async function graphInteraction(browser) {
  const { page, errors } = await open(browser);
  const btn = name => page.getByRole('button', { name, exact: true });
  const label = name => page.getByLabel(name, { exact: true });
  const search = label('Поиск по графу');
  const canvas = page.locator('.lr-map canvas');
  const count = async () => Number(await canvas.getAttribute('data-nodes'));
  const paint = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const mount = async () => {
    await page.evaluate(() => window.mount('graph', { extended: true }));
    await page.getByText(/E5 small/).waitFor();
    await paint();
  };
  await mount();
  const total = await count();
  await search.fill('Предел функции');
  await paint();
  assert.equal(await count(), 1);
  const { x, y, width, height } = await canvas.boundingBox();
  const cx = x + width / 2, cy = y + height / 2;
  await page.mouse.move(cx, cy);
  await page.locator('.lr-hover').filter({ hasText: 'Предел функции' }).waitFor();
  await page.mouse.wheel(0, -180);
  await paint();
  assert(Number(await canvas.getAttribute('data-zoom')) > 100);
  await page.mouse.click(cx, cy, { button: 'right' });
  await page.locator('.lr-inspector h2').filter({ hasText: 'Предел функции' }).waitFor();
  await btn('Локальный граф').click();
  assert.equal(await search.inputValue(), '');
  const one = await count();
  assert(one > 1 && one < total);
  await label('Глубина').selectOption('2');
  assert((await count()) > one);
  await btn('Локальный граф').click();
  assert.equal(await count(), total);
  await btn('Настройки графа').click();
  await label('Теги как узлы').check();
  assert.equal(await count(), total + 2);
  await label('Связи ИИ').uncheck();
  assert.equal(await count(), total);
  await label('Связи ИИ').check();
  await label('Цвет узлов').selectOption('course');
  await label('Размер узлов').fill('140');
  await mount();
  assert.equal(await count(), total + 2);
  await btn('Настройки графа').click();
  assert.equal(await label('Цвет узлов').inputValue(), 'course');
  assert.equal(await label('Размер узлов').inputValue(), '140');
  await btn('Восстановить настройки').click();
  assert.equal(await count(), total);
  await btn('Закрыть панель').click();
  await search.fill('Предел функции');
  await paint();
  await page.mouse.move(cx, cy);
  await page.mouse.down();
  await page.mouse.move(cx + 100, cy + 40, { steps: 4 });
  await page.mouse.up();
  await paint();
  assert.equal(await page.evaluate(() => window.lastRoute), undefined, 'drag does not navigate');
  await btn('Вернуть к центру').click();
  await paint();
  await page.mouse.click(cx, cy);
  assert.deepEqual(await page.evaluate(() => window.lastRoute), ['materials', { documentId: 'book' }]);
  assert.deepEqual(errors, []);
  await page.close();
}

async function mastery(browser) {
  const { page, errors } = await open(browser, 320);
  const button = name => page.getByRole('button', { name, exact: true });
  const click = name => button(name).click();
  const width = async () => assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  await page.evaluate(() => window.mount('exams', { study: 'mastery', course: 'calculus' }));
  await page.getByText('Пока нет свежих проверок').waitFor();
  await page.getByText('Сначала изучить', { exact: true }).waitFor();
  await page.getByText('Пора повторить · 1', { exact: true }).waitFor();
  await width();
  await page.getByLabel('Предмет подготовки', { exact: true }).selectOption('cpp');
  await page.getByText('Указатели', { exact: true }).first().waitFor();
  assert.equal(await page.getByText('Пределы', { exact: true }).count(), 0);
  await page.evaluate(() => window.mount('exams', { study: 'errors', course: 'calculus' }));
  await page.getByText('Повторить порядок кванторов.', { exact: true }).waitFor();
  await width();
  await click('Объяснить ошибку и дать похожие задачи');
  const [route, draft] = await page.evaluate(() => window.lastRoute);
  assert.equal(route, 'assistant');
  assert.equal(draft.course.course, 'calculus');
  assert.match(draft.question, /Повторить порядок кванторов/);
  await click('Проверить · Односторонние пределы');
  await page.locator('.lr-answer h2').getByText('Односторонние пределы', { exact: true }).waitFor();
  await click('Сдать на самопроверку');
  await click('Знаю');
  await click('К билетам');
  await click('Освоение тем');
  await page.getByText('0% – 100%', { exact: true }).waitFor();
  await page.evaluate(() => {
    const tomorrow = new Date(Date.now() + 86400000).toISOString().slice(0, 10);
    window.state.tickets[0].review_on = tomorrow;
    Object.assign(window.state.tickets[3], { result: 'ready', review_on: tomorrow });
    return window.mount('exams', { study: 'mastery', course: 'calculus' });
  });
  await page.getByText('25% – 75%', { exact: true }).waitFor();
  await page.getByText(/Актуальные самопроверки билетов · 3 из 4/).waitFor();
  await width();
  await page.evaluate(() => {
    window.state.documents.push(
      { id: 'old', title: 'Лекция 1', course: 'calculus', checked: '2026-01-01' },
      { id: 'latest', title: 'Лекция о пределах', course: 'calculus', checked: '2026-01-04' },
      { id: 'foreign', title: 'Лекция о C++', course: 'cpp', checked: '2026-01-05' });
    return window.mount('exams', { study: 'recent', course: 'calculus' });
  });
  assert.deepEqual(await page.locator('.lr-deck strong').allTextContents(), ['Лекция о пределах', 'Лекция 1']);
  await width();
  await button('Читать').first().click();
  assert.deepEqual(await page.evaluate(() => window.lastRoute), ['materials', { documentId: 'latest' }]);
  await button('Проверить по карточкам').first().click();
  await page.getByText('Что такое предел?').waitFor();
  await click('Показать ответ');
  await page.getByText('Определение', { exact: true }).waitFor();
  await click('Закрыть');
  await page.evaluate(() => {
    window.state.learningLinks.push({ topic_id: 'topic-limits', kind: 'document', target_id: 'latest' });
    return window.mount('exams', { study: 'mastery', course: 'calculus' });
  });
  await page.locator('.lr-linked-cards summary').first().click();
  await page.getByText('Всего 1 · новых 1 · повторить 0', { exact: true }).waitFor();
  await click('Лекция о пределах');
  await page.getByText('Что такое предел?').waitFor();
  await click('Закрыть');
  assert.deepEqual(errors, []);
  await page.close();
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const { page, errors } = await open(browser);
    const button = (name, root = page) => root.getByRole('button', { name, exact: true });
    const label = name => page.getByLabel(name, { exact: true });
    const dialog = page.getByRole('dialog');
    const click = async name => button(name).click();
    const modalSave = async (label = 'Сохранить') => {
      await button(label, dialog).click();
      await dialog.waitFor({ state: 'hidden' });
    };
    const checkWidth = async width => {
      await page.setViewportSize({ width, height: 812 });
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, 'horizontal overflow');
    };
    await page.evaluate(() => { window.modelWaiting = true; return window.mount('graph', { extended: true }); });
    await page.getByText('E5 small ищет связи…').waitFor();
    const canvas = page.locator('.lr-map canvas');
    assert.ok(Number(await canvas.getAttribute('data-nodes')) > 5);
    assert.ok(Number(await canvas.getAttribute('data-edges')) > 0);
    assert.equal(await canvas.getAttribute('data-inferred'), '0');
    assert.equal(await page.locator('.lr-pane:visible').count(), 0);
    await page.evaluate(() => { window.modelWaiting = false; window.completeModel(); });
    await page.getByText(/E5 small/).waitFor();
    assert.ok(Number(await canvas.getAttribute('data-inferred')) > 0);
    assert.equal(await page.locator('[onload]').count(), 0);
    await click('Увеличить');
    await page.locator('.lr-map canvas[data-zoom="120"]').waitFor();
    await click('Вернуть к центру');
    await click('Свойства узла');
    await page.getByText('ИИ · Сходство 0,76').waitFor();
    await click('Скрыть связь с «Устный зачёт»');
    await click('Скрыть тег анализ');
    await click('Скрытые · 2');
    await button('Вернуть', dialog).first().click();
    await button('Вернуть', dialog).click();
    await dialog.waitFor({ state: 'hidden' });
    await click('Настройки графа');
    await label('Тег ИИ').selectOption('анализ');
    assert.equal(await page.locator('.lr-result').count(), 2);
    await label('Тег ИИ').selectOption('');
    await click('Закрыть панель');
    await label('Поиск по графу').fill('Производная');
    await canvas.press('Enter');
    await page.locator('.lr-inspector h2').filter({ hasText: 'Производная' }).waitFor();
    await page.evaluate(() => window.mount('graph', window.tabs.graph));
    assert.equal(await page.locator('.lr-inspector h2').textContent(), 'Производная');
    await page.getByText('Сначала изучить', { exact: true }).waitFor();
    await click('Пределы');
    await click('Ошибки');
    await dialog.getByText('Повторить порядок кванторов.').waitFor();
    await click('Закрыть');
    await click('Открыть «Предел функции»');
    assert.deepEqual(await page.evaluate(() => window.lastRoute), ['materials', { documentId: 'book' }]);
    await click('Связать');
    await label('Вид связи').selectOption('topic');
    await label('Что связать').selectOption('topic-derivative');
    await button('Связать', dialog).click();
    await dialog.getByText(/создаст цикл/).waitFor();
    await click('Отмена');
    await click('Добавить тему');
    await label('Название темы').fill('Непрерывность');
    await modalSave();
    assert.equal(await page.locator('.lr-inspector h2').textContent(), 'Непрерывность');
    await click('Связать');
    await label('Что связать').selectOption('topic-limits');
    await modalSave('Связать');
    await click('Убрать связь с «Пределы»');
    await click('Изменить');
    await label('Уровень').selectOption('ready');
    await modalSave();
    assert.equal(await page.locator('.lr-inspector .lr-level').textContent(), 'Знаю');
    await click('Удалить тему');
    await modalSave('Удалить');
    await page.evaluate(() => { window.modelMissing = true; return window.mount('graph'); });
    await page.getByText(/Ручные связи работают/).waitFor();
    for (const width of [1440, 980, 780, 475, 375, 320]) await checkWidth(width);
    await label('Поиск по графу').fill('несуществующее слово');
    await page.getByText('Ничего не найдено').waitFor();
    await click('Сбросить фильтры');

    await page.evaluate(() => window.mount('exams'));
    for (const width of [320, 375, 720, 980, 1440]) await checkWidth(width);
    await click('Повторить · 1');
    assert.equal(await page.locator('.lr-ticket').count(), 1);
    await click('Все');
    await click('Случайный билет');
    await page.getByText('Тренировка', { exact: true }).waitFor();
    await click('Отменить тренировку');
    await modalSave('Отменить тренировку');
    await click('Добавить экзамен');
    await label('Название экзамена').fill('Линейная алгебра');
    await dialog.getByLabel('Предмет', { exact: true }).selectOption('linear');
    await label('Дата').fill('2029-03-19');
    await modalSave();
    assert.equal(await page.locator('.lr-deck h2').textContent(), 'Линейная алгебра');
    assert.ok(!(await page.locator('.lr-date').innerText()).includes('00:00'));
    await click('Добавить билет');
    await label('Название билета').fill('Собственные значения');
    await label('Вопросы').fill('Дай определение');
    await label('Ответ для сверки').fill('Моя личная формулировка');
    await modalSave();
    await click('Тренироваться');
    assert.equal(await page.getByText('Моя личная формулировка').count(), 0);
    await page.evaluate(() => { window.blockSave = true; });
    await label('Твой ответ').fill('Незавершённый текст');
    assert.equal(await page.evaluate(() => window.hasChanges), true);
    await click('Сохранить и выйти');
    await page.getByText('Нет соединения', { exact: true }).waitFor();
    await page.evaluate(() => { window.blockSave = false; });
    await label('Твой ответ').fill('Краткая версия');
    await label('Твой ответ').dispatchEvent('blur');
    await label('Твой ответ').fill('Проверенный ответ');
    await click('Сохранить и выйти');
    await click('Продолжить');
    assert.equal(await label('Твой ответ').inputValue(), 'Проверенный ответ');
    assert.equal(await page.evaluate(() => window.hasChanges), false);
    await click('Сдать на самопроверку');
    await page.getByText('Моя личная формулировка', { exact: true }).waitFor();
    await label('Заметка об ошибке').fill('Перепутал знак');
    await click('К билетам');
    await page.getByText('Самопроверка', { exact: true }).waitFor();
    await click('Повторить');
    await page.getByText('Разбор попытки', { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => window.hasChanges), false);
    await click('Сверить с лекциями');
    await page.getByText(/^Сверка /).waitFor();
    await page.evaluate(() => window.mount('exams', window.tabs.exams));
    await page.getByText('Разбор попытки', { exact: true }).waitFor();
    await click('К билетам');
    await click('Ошибки · 1');
    await page.locator('.lr-ticket > summary').click();
    await page.getByText('Заметка · Перепутал знак').waitFor();
    await click('Разбор');
    await page.getByText('Перепутал знак').waitFor();
    await click('К билетам');
    await click('Удалить экзамен');
    await modalSave('Удалить');
    await page.evaluate(() => window.mount('exams', { id: 'exam-calculus' }));
    await click('Пробный экзамен');
    await dialog.locator('input').first().fill('2');
    await dialog.locator('input').nth(1).fill('1');
    await modalSave('Начать');
    await page.getByRole('timer').waitFor();
    assert.equal(await page.locator('.lr-answer').count(), 2);
    await label('Твой ответ').first().fill('Сохраняемый ответ');
    await click('Сохранить и выйти');
    await page.evaluate(() => { window.state.rounds[0].deadline = new Date(Date.now() + 700).toISOString(); });
    await click('Продолжить');
    await page.getByText('Самопроверка', { exact: true }).waitFor();
    await page.getByText('Сохраняемый ответ', { exact: true }).waitFor();
    await button('Знаю').first().click();
    await click('Повторить');
    await page.getByText('Разбор попытки', { exact: true }).waitFor();
    await checkWidth(320);
    await page.evaluate(() => {
      window.state.topics.length = 0;
      window.modelMissing = false;
      return window.mount('graph', { extended: true });
    });
    await click('Настройки графа');
    await label('Тег ИИ').selectOption('теория функций');
    assert.equal(await page.locator('.lr-result').count(), 1);
    await label('Тег ИИ').selectOption('');
    assert.ok(Number(await canvas.getAttribute('data-inferred')) > 0);
    assert.deepEqual(errors, []);
    await mastery(browser);
    await largeGraph(browser);
    await graphInteraction(browser);
    console.log('Learning flows passed');
  } finally { await browser.close(); }
}

if (require.main === module) run().catch(error => { console.error(error); process.exitCode = 1; });
