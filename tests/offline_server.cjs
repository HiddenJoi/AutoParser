// Check the real aiohttp static routes. Set PYTHON, PYTHONPATH and optionally
// CHROME_EXECUTABLE for local environments without an activated virtualenv.
const assert = require('node:assert/strict');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const { chromium } = require('playwright');

const code = `
import asyncio
import sys
from pathlib import Path
from aiohttp.test_utils import TestServer
from autoparser.config import Sources
from autoparser.miniapp import make_miniapp
from autoparser.store import Database

async def run():
    db = Database(':memory:')
    try:
        app = make_miniapp(db, Sources(), '123:test', 101, 'https://fixture.test', 101,
                           static=Path('miniapp/public').resolve())
        async def record(request, response):
            print('GET', request.path, response.status)
        app.on_response_prepare.append(record)
        async with TestServer(app, host='127.0.0.1') as server:
            print('URL', str(server.make_url('/')))
            await asyncio.to_thread(sys.stdin.readline)
    finally:
        db.close()

asyncio.run(run())
`;

async function run() {
  const app = spawn(process.env.PYTHON || 'python', ['-B', '-u', '-c', code],
    { cwd: path.resolve(__dirname, '..'), stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true });
  const calls = [];
  const output = createInterface({ input: app.stdout });
  const started = new Promise((resolve, reject) => {
    output.on('line', line => {
      if (line.startsWith('URL ')) resolve(line.slice(4));
      else if (line.startsWith('GET ')) calls.push(line.split(' ')[1]);
    });
    app.once('error', reject);
    app.once('close', status => reject(new Error('Could not launch the loopback server, status ' + status)));
  });
  const stopped = new Promise(resolve => app.once('close', resolve));
  let browser;
  try {
    const origin = await started;
    browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
    const context = await browser.newContext({ serviceWorkers: 'allow' });
    const root = await context.request.get(origin + 'offline.html', { maxRedirects: 0 });
    const alias = await context.request.get(origin + 'offline', { maxRedirects: 0 });
    const worker = await context.request.get(origin + 'offline-sw.js', { maxRedirects: 0 });
    assert.equal(root.status(), 200);
    assert.equal(alias.status(), 200);
    assert.equal(worker.status(), 200);
    assert.match(worker.headers()['content-type'], /javascript/);
    assert.equal(await root.text(), await alias.text());
    assert.match(root.headers()['content-security-policy'], /worker-src 'self'/);
    assert.doesNotMatch(await root.text(), /telegram\.org|\/api\/|app\.js/);

    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    page.setDefaultTimeout(15000);
    for (const address of ['offline', 'offline.html']) {
      await page.goto(origin + address);
      await page.getByText(/пока нет локальных копий/).waitFor();
    }
    await page.route(origin + 'fixture', route => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><meta charset="utf-8"><main></main>',
      headers: { 'Content-Security-Policy': root.headers()['content-security-policy'] },
    }));
    await page.goto(origin + 'fixture');
    await page.evaluate(async () => {
      const { addOfflineControls } = await import('./offline.js');
      addOfflineControls({ root: document.querySelector('main'), signal: new AbortController().signal },
        { kind: 'material', id: 'one', title: 'Пробный материал', body: 'Проверка чтения без входа' });
    });
    await page.getByRole('button', { name: 'Сохранить офлайн' }).click();
    const pass = 'проверка чтения в браузере';
    await page.getByLabel('Создай пароль библиотеки').fill(pass);
    await page.getByLabel('Повтори пароль').fill(pass);
    await page.getByRole('button', { name: 'Сохранить', exact: true }).click();
    await page.getByText('Сохранено на устройстве').waitFor();
    await context.setOffline(true);
    await page.goto(origin + 'offline');
    await page.getByLabel('Пароль библиотеки').fill(pass);
    await page.getByRole('button', { name: 'Открыть библиотеку' }).click();
    await page.getByRole('button', { name: /Пробный материал/ }).click();
    await page.getByText('Проверка чтения без входа').waitFor();
    await page.goto(origin + 'offline.html');
    await page.getByRole('button', { name: 'Забыл пароль' }).click();
    await page.getByRole('button', { name: 'Отмена' }).click();
    await page.getByRole('button', { name: 'Забыл пароль' }).click();
    await page.getByRole('button', { name: 'Удалить' }).click();
    await page.getByText(/пока нет локальных копий/).waitFor();
    assert.deepEqual(errors, []);
    assert.deepEqual(calls.filter(url => url.startsWith('/api/') || ['/', '/app.js', '/config.js'].includes(url)), []);
  } finally {
    if (browser) await browser.close();
    if (app.stdin.writable) app.stdin.end('\n');
    await stopped;
  }
}

run().then(() => console.log('Offline aiohttp static routes passed.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
