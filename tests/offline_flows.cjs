// Real service worker, WebCrypto and IndexedDB on a temporary loopback server.
// Run node tests/offline_flows.cjs with Playwright and optional CHROME_EXECUTABLE.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium } = require('playwright');

const shell = ['offline.html', 'offline.js', 'offline.css', 'style.css', 'SourceSans3.woff2'];
const source = path.resolve(__dirname, '../miniapp/public');
const html = '<!doctype html><html lang="ru"><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">' +
  '<link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/offline.css">' +
  '<section id="doc"></section><section id="paper"></section><section id="broken"></section>' +
  '<script src="/fixture.js" type="module"></script></html>';
const fixture = `
import { addOfflineControls } from '/offline.js';
const documentRow = {
  id: 'reader', kind: 'document', checked: '2026-12-20', title: 'Пределы',
  offset: 1, previous: 0, next: 2, passages: [{page: 1, filename: 'private-file', text: 'Продолжение'}],
  links: [{title:'Чужая заметка'}], url: 'https://example.test/secret?token=TOKEN',
};
const paper = {
  id: 'text', kind: 'material', title: 'Графы', body: 'Вершины <img src=x> https://example.test/a?token=TOKEN',
  url: 'https://example.test/?token=PRIVATE', backlinks: [{body:'Личные данные'}],
};
const controller = new AbortController();
const api = async (path, { signal }) => (await fetch(path, { signal })).json();
for (const [id, material] of [['doc', documentRow], ['paper', paper], ['broken', { ...documentRow, id: 'broken' }]]) {
  addOfflineControls({ root: document.getElementById(id), api, signal: controller.signal }, material);
}
`;
const calls = [];
const server = http.createServer((request, response) => {
  const url = new URL(request.url, 'http://localhost');
  calls.push(request.url);
  const send = (body, type = 'text/html') => {
    response.writeHead(200, {
      'Content-Type': type + '; charset=utf-8', 'Cache-Control': 'no-store',
      'Content-Security-Policy': "default-src 'none'; script-src 'self'; worker-src 'self'; style-src 'self'; " +
        "font-src 'self'; connect-src 'self'; form-action 'none'; base-uri 'none'",
    });
    response.end(body);
  };
  if (url.pathname === '/') return send(html);
  if (url.pathname === '/fixture.js') return send(fixture, 'text/javascript');
  if (url.pathname.startsWith('/api/workspace/read/document/')) {
    const id = url.pathname.split('/').pop();
    const offset = Number(url.searchParams.get('offset'));
    return send(JSON.stringify({
      kind: 'document', id, offset, checked: '2026-12-20',
      next: id === 'broken' ? offset : offset === 2 ? null : offset + 1,
      passages: [{ filename: 'private-file', page: offset === 2 ? 2 : 1,
        text: ['Начало', 'Продолжение', 'Последняя страница'][offset] }],
    }), 'application/json');
  }
  if (url.pathname === '/favicon.ico') {
    response.writeHead(204);
    return response.end();
  }
  // A static host can canonicalise HTML URLs. Neither the redirect nor the
  // subsequent offline navigation may depend on the main Telegram page.
  if (url.pathname === '/offline.html') {
    response.writeHead(302, { Location: '/offline' });
    return response.end();
  }
  const file = url.pathname === '/offline' ? 'offline.html' : url.pathname.slice(1);
  if (![...shell, 'offline-sw.js'].includes(file)) {
    response.writeHead(404);
    return response.end();
  }
  const type = { '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2' }[path.extname(file)];
  send(readFileSync(path.join(source, file)), type);
});

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  const password = 'локальная проверка на стенде';
  try {
    const context = await browser.newContext({ viewport: { width: 375, height: 812 }, serviceWorkers: 'allow' });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', line => { if (line.type() === 'error') errors.push(line.text()); });
    const click = (name, root = page) => root.getByRole('button', { name, exact: true }).click();
    const dialog = page.locator('dialog[open]');
    const open = async id => click('Сохранить офлайн', page.locator('#' + id));
    const fill = async value => dialog.locator('input[type=password]').first().fill(value);
    const accept = async () => {
      await click('Сохранить', dialog);
      await dialog.getByText('Сохранено на устройстве').waitFor();
      await click('Готово', dialog);
    };
    const unlock = async value => {
      await page.getByLabel('Пароль библиотеки').fill(value);
      await click('Открыть библиотеку');
    };
    const checkWidths = async () => {
      for (const width of [320, 375, 640, 1258]) {
        await page.setViewportSize({ width, height: 830 });
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0);
      }
    };
    await page.goto(origin);
    assert.deepEqual(await page.evaluate(async () => ({
      db: await indexedDB.databases(), workers: (await navigator.serviceWorker.getRegistrations()).length,
    })), { db: [], workers: 0 });
    await open('doc');
    await fill(password);
    await dialog.getByLabel('Повтори пароль').fill('другая строка пароля');
    await click('Сохранить', dialog);
    await dialog.getByText('Пароли не совпадают.').waitFor();
    assert.equal(calls.filter(url => url.includes('/api/')).length, 0);
    await dialog.getByLabel('Повтори пароль').fill(password);
    await accept();
    assert.deepEqual(calls.filter(url => url.includes('/api/')), [0, 1, 2].map(n =>
      '/api/workspace/read/document/reader?offset=' + n));

    await open('paper');
    await fill('ошибка');
    await click('Сохранить', dialog);
    await dialog.getByText(/Проверь пароль/).waitFor();
    await fill(password);
    await accept();
    await open('paper');
    await fill(password);
    await accept();
    await open('broken');
    await fill(password);
    await click('Сохранить', dialog);
    await dialog.getByText(/получен не полностью/).waitFor();
    await click('Отмена', dialog);

    const stored = await page.evaluate(async () => {
      const cache = await caches.open((await caches.keys())[0]);
      const paths = (await cache.keys()).map(request => new URL(request.url).pathname.slice(1));
      const rows = await new Promise((resolve, reject) => {
        const open = indexedDB.open('autoparser-offline-reader');
        open.onsuccess = () => {
          const read = open.result.transaction('library').objectStore('library').getAll();
          read.onsuccess = () => resolve(read.result);
          read.onerror = () => reject(read.error);
          open.result.close();
        };
      });
      const serialized = JSON.stringify(rows) + rows.map(row => new TextDecoder().decode(row.ciphertext)).join('');
      return { serialized, paths, count: rows.length, controlled: !!navigator.serviceWorker.controller,
        encrypted: rows.every(row => row.ciphertext instanceof ArrayBuffer && row.iv.length === 12) };
    });
    assert.equal(stored.count, 3);
    assert.equal(stored.controlled, false);
    assert.ok(stored.encrypted);
    assert.doesNotMatch(stored.serialized, /Пределы|Графы|локальная проверка|TOKEN|Чужая заметка/);
    assert.deepEqual(stored.paths.sort(), [...shell].sort());

    const readsBefore = calls.filter(path => path.includes('/api/')).length;
    await context.setOffline(true);
    await page.goto(origin + '/offline.html');
    await unlock('неверный пароль');
    await page.getByText(/Проверь пароль/).waitFor();
    await unlock(password);
    await page.getByRole('button', { name: /Пределы/ }).waitFor();
    await checkWidths();
    assert.equal(await page.locator('.of-item').count(), 2);
    await page.getByLabel('Поиск по названию').fill('гра');
    assert.equal(await page.locator('.of-item').count(), 1);
    await page.getByRole('button', { name: /Графы/ }).click();
    await page.getByText(/Вершины/).waitFor();
    assert.equal(await page.locator('article img').count(), 0);
    assert.doesNotMatch(await page.locator('body').textContent(), /TOKEN|example.test|Личные данные|PRIVATE/);
    await click('Удалить копию');
    await click('Удалить');
    await page.getByRole('button', { name: /Пределы/ }).click();
    await page.getByText('Последняя страница').waitFor();
    const text = await page.locator('article').textContent();
    assert.match(text, /Начало\s+Продолжение/);
    assert.doesNotMatch(text, /private-file|Чужая заметка/);
    assert.equal(await page.locator('article section').count(), 2);
    await checkWidths();
    await click('Заблокировать');
    await page.getByLabel('Пароль библиотеки').waitFor();
    assert.doesNotMatch(await page.locator('body').textContent(), /Пределы|Последняя страница/);
    await page.goto(origin + '/offline');
    await unlock(password);
    await page.getByRole('button', { name: /Пределы/ }).waitFor();
    assert.equal(await page.locator('.of-item').count(), 1);
    await page.getByRole('button', { name: /Пределы/ }).click();
    await click('Удалить копию');
    await click('Удалить');
    await page.getByText(/пока нет локальных копий/).waitFor();
    await page.reload();
    await page.getByText(/пока нет локальных копий/).waitFor();
    assert.equal(calls.filter(path => path.includes('/api/')).length, readsBefore);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
    server.close();
  }
}

run().then(() => console.log('Offline reader flows passed.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
