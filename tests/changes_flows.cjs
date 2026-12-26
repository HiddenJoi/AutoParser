// Playwright regression checks for the owner-only change log UI. All responses are local.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const before = 'Решите задачи 1–3. Приложите два файла и пояснение.\nФормат PDF, срок 12 декабря.';
const after = 'Решите задачи 1–5. Приложите три файла и пояснение.\nФормат PDF, срок 19 декабря.';
const oldLong = 'Повторяющийся текст. '.repeat(400) + 'Первое условие\n<script>throw "injected"</script>';
const newLong = 'Другие условия. '.repeat(400) + 'Второе условие\n<img src=x onerror=alert()>';
const fixture = '<!doctype html><html lang="ru"><meta charset="utf-8">' +
  '<meta name="viewport" content="width=device-width, initial-scale=1">' +
  '<link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/changes.css">' +
  '<main style="width:calc(100% - 2rem)"></main><script src="/fixture.js" type="module"></script></html>';
const script = `
import { mountChanges } from '/changes.js';
function element(tag, cls = '', text = '') {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}
function button(label, action, cls) {
  const node = element('button', cls, label);
  node.addEventListener('click', action);
  return node;
}
const current = new AbortController();
const root = document.querySelector('main');
window.actions = [];
const go = (...args) => window.actions.push(args);
const api = async path => {
  const response = await fetch(path);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
};
await mountChanges({ root, element, button, go, api, signal: current.signal });
`;

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    let failure = true;
    const event = { course: 'cpp', observed_at: '2026-12-25T21:15:00Z' };
    const tasks = [
      { ...event, id: 8, item_id: 'one', title: 'Домашняя работа № 5', field: 'requirements', previous: before, current: after },
      { ...event, id: 6, item_id: 'two', title: 'Лабораторная № 9', field: 'deadline',
        previous: '2026-12-26', current: '2026-12-26T21:30:00Z' },
      { ...event, id: 5, title: 'Устаревшая запись', field: 'title', previous: null, current: null },
    ];
    const grade = { ...event, field: 'grade', title: 'Контрольная работа', id: 4, previous: 0, current: 8 };
    const material = { ...event, id: 'm', field: 'material', title: 'Конспект по указателям', kind: 'material' };
    const document = { ...event, id: 'd', field: 'material', title: 'Лекция 3', kind: 'document' };
    const older = { ...tasks[0], id: 1, title: 'Дополнительная работа', previous: oldLong,
      current: newLong, observed_at: '2026-12-25T20:45:00Z' };
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      assert.equal(url.origin, 'https://fixture.test');
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: fixture });
      if (url.pathname === '/fixture.js') return route.fulfill({ contentType: 'text/javascript', body: script });
      if (!url.pathname.startsWith('/api/')) {
        return route.fulfill({ path: path.resolve(__dirname, '../miniapp/public', url.pathname.slice(1)) });
      }
      assert.equal(url.pathname, '/api/workspace/changes');
      const filter = url.searchParams.get('filter'), offset = +url.searchParams.get('offset');
      const data = { courses: { cpp: 'Программирование на C++' }, next: null };
      if (offset > 0) {
        assert.equal(offset, 5);
        if (failure) {
          failure = false;
          return route.fulfill({ status: 503, json: { error: 'Ошибка загрузки' } });
        }
        data.events = [material, document, older];
      } else if (filter === 'task') {
        await new Promise(resolve => setTimeout(resolve, 380));
        data.events = tasks;
      } else if (filter === 'material') data.events = [material, document];
      else if (filter === 'grade') data.events = [];
      else {
        assert.equal(filter, 'all');
        data.events = [...tasks, grade, material];
        data.next = 5;
      }
      await route.fulfill({ json: data });
    });
    const checkWidths = async () => {
      for (const width of [320, 375, 640, 760, 1024, 1200]) {
        await page.setViewportSize({ width, height: 900 });
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
        assert.equal(overflow, 0, 'Viewport ' + width + ' overflows');
      }
    };
    const capture = async name => {
      if (process.env.CHANGES_SCREENSHOT_DIR) {
        await page.screenshot({ fullPage: true,
          path: path.join(process.env.CHANGES_SCREENSHOT_DIR, 'changes-' + name + '.png') });
      }
    };
    await page.goto('https://fixture.test/');
    await page.getByRole('heading', { name: 'Центр изменений' }).waitFor();
    await page.getByText('Срок изменился').waitFor();
    assert.equal(await page.locator('.ch-entry').count(), 5);
    assert.equal(await page.locator('.ch-day').count(), 1);
    assert.match(await page.locator('.ch-day h2').textContent(), /26 декабря/);
    const first = page.locator('.ch-entry').first();
    assert.equal(await first.locator('time').textContent(), '00:15');
    assert.deepEqual(await first.locator('del').allTextContents(), ['3', 'два', '12']);
    assert.deepEqual(await first.locator('ins').allTextContents(), ['5', 'три', '19']);
    assert.match(await page.locator('.ch-entry').nth(1).textContent(), /27\.12\.2026, 00:30/);
    assert.equal(await page.locator('.ch-entry').nth(2).getByRole('button').count(), 0);
    assert.equal(await page.locator('.ch-entry').nth(3).locator('del').textContent(), '0');
    await first.getByText('Сравнить версии').click();
    await first.locator('.ch-versions .ch-content').first().waitFor();
    assert.deepEqual(await first.locator('.ch-versions .ch-content').allTextContents(), [before, after]);
    await checkWidths();
    await capture('desktop');
    await page.setViewportSize({ width: 320, height: 800 });
    await capture('mobile');
    await first.getByText('К заданию').click();
    await page.getByText('Показать ещё').click();
    await page.getByText('Ошибка загрузки').waitFor();
    await page.getByText('Повторить').click();
    await page.getByText('Дополнительная работа').waitFor();
    assert.equal(await page.locator('.ch-entry').count(), 7);
    assert.equal(await page.locator('.ch-day').count(), 2);
    assert.equal(await page.getByText('Показать ещё').isVisible(), false);
    const last = page.locator('.ch-entry').last();
    await last.getByText('Сравнить версии').click();
    await last.locator('.ch-versions .ch-content').first().waitFor();
    assert.deepEqual(await last.locator('.ch-versions .ch-content').allTextContents(), [oldLong, newLong]);
    assert.equal(await page.locator('.ch-entry img, .ch-entry script').count(), 0);
    await page.getByText('Открыть материал').first().click();
    await page.getByText('Открыть материал').last().click();
    assert.deepEqual(await page.evaluate(() => window.actions), [
      ['focus', { itemId: 'one' }], ['materials', { materialId: 'm' }], ['materials', { documentId: 'd' }],
    ]);
    await page.getByRole('button', { name: 'Задания', exact: true }).click();
    await page.getByRole('button', { name: 'Материалы', exact: true }).click();
    await page.getByText('Лекция 3').waitFor();
    await page.waitForTimeout(500);
    assert.equal(await page.locator('.ch-entry').count(), 2);
    await page.getByRole('button', { name: 'Оценки', exact: true }).click();
    await page.getByText('Здесь пока нет изменений.').waitFor();
    await page.getByRole('button', { name: 'Все', exact: true }).click();
    await page.getByText('Контрольная работа').waitFor();
    assert.deepEqual(errors, []);
    console.log('Change log browser checks passed');
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
