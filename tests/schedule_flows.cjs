// Local Chromium regression check. Set NODE_PATH for Playwright and optionally CHROME_EXECUTABLE.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const fixture = '<!doctype html><html lang="ru" data-theme="violet"><meta charset="UTF-8">' +
  '<meta name="viewport" content="width=device-width, initial-scale=1">' +
  '<link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/schedule.css">' +
  '<link rel="stylesheet" href="/layout.css"><main data-view="schedule"></main>' +
  '<script src="/fixture.js" type="module"></script></html>';

const js = `
import { mountSchedule } from '/schedule.js';
import { scheduleDemo } from '/demo.js';

function element(tag, className = '', text = '') {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}
function button(label, action, className = '') {
  const node = element('button', className, label);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}
const state = window.state = {exams: [
  { origin:'personal', id:'exam', title:'Экзамен по анализу', subject:'Анализ', deadline:'2026-12-27' },
]};
const today = '2026-12-26';
const day = offset => new Date(Date.parse(today) + offset * 86400000).toISOString().slice(0, 10);
const courses = { calculus:'Математический анализ', cpp:'Программирование на C++',
  linear:'Линейная алгебра', english:'Английский язык', discrete:'Дискретная математика' };
const items = window.items = ['Домашняя работа № 7. Пределы','Лабораторная № 4. Стек и очередь',
  'Эссе о городах будущего','Подготовиться к коллоквиуму','Задачи на графы'].map((title, i) => ({
    title, subject:Object.values(courses)[i], id:'task-' + i,
    deadline:day([0,0,1,2,2][i]) + 'T18:00+03:00', duration:40,
  }));
const demo = scheduleDemo({ state, items, courses, today, day, group:'262-1' });
const controller = window.controller = new AbortController();
window.moves = [];
await mountSchedule({
  params: location.search === '?budget' ? { autoPlan: true, budgetMinutes: 70, priorityId: 'task-4' } : {},
  root: document.querySelector('main'), signal: controller.signal, element, button, icon: () => element('i', 'icon'),
  go: (page,params) => moves.push({ page, params }), notify: text => moves.push(text),
  api: async (path, {body}) => {
    const url = new URL(path, location.href);
    if (window.conflict && body) {
      window.conflict = false;
      throw Object.assign(new Error('Изменилось в другой вкладке'), { status: 409 });
    }
    const result = demo(url.pathname, body, url.searchParams);
    if (window.newHistory && result.items) {
      result.items = result.items.map(item => item.id === 'task-1' || item.id === 'task-0' ?
        { ...item, duration: null, estimate: { minutes: 25, count: 2, similar: true }, focused_minutes: 5 } : item);
    }
    return result;
  },
});
`;

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 1258, height: 920 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
    await page.clock.setFixedTime(new Date('2026-12-26T04:30:00Z'));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      assert.equal(url.origin, 'https://fixture.test');
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: fixture, headers: {
        'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; form-action 'none'",
      } });
      if (url.pathname === '/layout.css') return route.fulfill({ contentType: 'text/css',
        body: 'main[data-view="schedule"]:not(.x){width:min(100% - 2rem,90rem);margin:1rem auto}' });
      if (url.pathname === '/fixture.js') return route.fulfill({ contentType: 'text/javascript', body: js });
      const asset = url.pathname === '/demo.js' ? 'demo/schedule.js' : 'public' + url.pathname;
      return route.fulfill({ path: path.resolve(__dirname, '../miniapp', asset) });
    });
    const dialog = page.locator('dialog[open]');
    const click = (name, area = page) => area.getByRole('button', { name, exact: true }).click();
    const events = () => page.evaluate(() => state.scheduleEvents);
    const track = date => page.locator('.sch-track[data-date="' + date + '"]');
    const guitar = page.getByRole('button', { name: /Гитара/ });
    await page.goto('https://fixture.test/');
    await track('2026-12-26').waitFor();
    assert.equal(await page.locator('.sch-track').count(), 7);

    await click('Событие');
    await dialog.getByLabel('Название').fill('Гитара');
    await dialog.getByLabel('Начало · МСК').fill('15:00');
    await dialog.getByLabel('Конец · МСК').fill('15:30');
    await click('Добавить', dialog);
    await guitar.waitFor();
    assert.equal((await events()).length, 3);

    await guitar.dragTo(track('2026-12-23'), { targetPosition: { x: 25, y: 360 } });
    await track('2026-12-23').getByRole('button', { name: /Гитара/ }).waitFor();
    assert.equal((await events()).at(-1).start, '2026-12-23T15:00+03:00');
    await guitar.press('Enter');
    await dialog.getByLabel('Дата').fill('2026-12-27');
    await click('Сохранить', dialog);
    assert.equal((await events()).at(-1).version, 3);
    await guitar.click();
    await click('Удалить', dialog);
    await click('Удалить', dialog);
    assert.equal((await events()).length, 2);

    // A session was finished in another tab. The open calendar pulls a fresh
    // estimate, deducts actual work, and never modifies a saved manual block.
    await page.evaluate(() => { window.newHistory = true; });
    await click('Подобрать время');
    const history = dialog.locator('.sch-option').filter({ hasText: 'По истории' });
    assert.equal(await history.count(), 1);
    assert.match(await history.textContent(), /09:00–09:20/);
    assert.match(await history.textContent(), /По таймеру 5 мин/);
    await click('Отмена', dialog);
    assert.equal((await events()).length, 2);
    await page.locator('.sch-track .sch-study').click();
    assert.equal(await dialog.getByLabel('Начало · МСК').inputValue(), '16:00');
    assert.equal(await dialog.getByLabel('Конец · МСК').inputValue(), '16:40');
    await click('Отмена', dialog);
    await page.evaluate(() => { window.newHistory = false; });
    await click('Обновить');

    const deadline = page.locator('.sch-due').getByRole('button', { name: /Лабораторная/ });
    await deadline.dragTo(track('2026-12-26'), { targetPosition: { x: 25, y: 480 } });
    assert.equal(await dialog.getByLabel('Событие или задание').inputValue(), 'task-1');
    await click('Добавить', dialog);
    assert.equal((await events()).at(-1).start, '2026-12-26T17:00+03:00');
    assert.equal(await page.evaluate(() => items[1].deadline), '2026-12-26T18:00+03:00');

    await click('Учебный день');
    await dialog.getByLabel('Дорога в одну сторону, мин').fill('15');
    await click('Сохранить', dialog);
    await click('Учебный день');
    assert.equal(await dialog.getByLabel('Дорога в одну сторону, мин').inputValue(), '15');
    await click('Отмена', dialog);

    await click('Подобрать время');
    const checks = dialog.getByRole('checkbox');
    const count = await checks.count();
    assert.ok(count >= 2);
    await checks.first().uncheck();
    await click('Добавить · ' + (count - 1), dialog);
    assert.equal((await events()).length, count + 2);
    const waiting = page.waitForEvent('download');
    await click('Экспорт .ics');
    const download = await waiting;
    assert.equal(download.suggestedFilename(), 'AutoParser-2026-12-21.ics');
    const parts = [];
    for await (const chunk of await download.createReadStream()) parts.push(chunk);
    const ics = Buffer.concat(parts).toString('utf8').replace(/\r\n /g, '');
    assert.ok(ics.includes('SUMMARY:Личное · Тренировка'));
    assert.ok(ics.includes('DTSTART;VALUE=DATE:20261227'));
    await download.delete();

    await page.getByRole('button', { name: /Экзамен по анализу/ }).click();
    await click('К экзамену', dialog);
    assert.deepEqual(await page.evaluate(() => moves.at(-1)), { page: 'exams', params: { id: 'exam' } });
    await click('Следующая неделя');
    await track('2026-12-28').waitFor();
    await click('Сегодня');
    await track('2026-12-26').waitFor();

    await page.setViewportSize({ width: 375, height: 812 });
    await page.reload();
    await track('2026-12-26').waitFor();
    assert.equal(await page.locator('.sch-track').count(), 1);
    await page.getByRole('button', { name: /Тренировка/ }).click();
    await dialog.getByLabel('Название').fill('Перенесено');
    await page.evaluate(() => { window.conflict = true; });
    await click('Сохранить', dialog);
    await dialog.getByText('Изменилось в другой вкладке').waitFor();
    await click('Обновить', dialog);
    await page.getByRole('button', { name: /Тренировка/ }).click();
    await dialog.getByLabel('Название').fill('Перенесено');
    await click('Сохранить', dialog);
    await page.getByRole('button', { name: /Перенесено/ }).waitFor();
    for (const width of [320, 375, 640, 760, 1024, 1340]) {
      await page.setViewportSize({ width, height: 970 });
      for (const mode of ['Неделя', 'День']) {
        await click(mode);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0,
          'Overflow at ' + width + ' in ' + mode);
      }
    }
    await click('Событие');
    await page.evaluate(() => controller.abort());
    await dialog.waitFor({ state: 'hidden' });
    await page.goto('https://fixture.test/?budget');
    await dialog.getByText(/Сегодня · до 1 ч 10 мин работы/).waitFor();
    assert.match(await dialog.locator('.sch-option').first().textContent(), /Задачи на графы/);
    assert.match(await dialog.textContent(), /Выбрано 1 ч 10 мин/);
    await click('Отмена', dialog);
    const original = await events();
    await page.evaluate(() => { items[0].deadline = '2026-12-26T14:00+03:00'; });
    await click('Обновить');
    await click('Подобрать перенос');
    await dialog.getByText(/Новое время/).waitFor();
    await click('Отмена', dialog);
    assert.deepEqual(await events(), original);
    await click('Подобрать перенос');
    await click('Перенести', dialog);
    const moved = await events();
    assert.equal(moved.length, original.length);
    assert.equal(moved[0].version, 2);
    assert.ok(moved[0].end <= '2026-12-26T14:00+03:00');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

run().then(() => console.log('Schedule browser flows passed.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
