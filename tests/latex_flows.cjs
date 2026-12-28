// Playwright regression for local KaTeX, assistant sources and the single-file preview.
// Set NODE_PATH and, if needed, CHROME_EXECUTABLE. No Telegram, AI or cloud access.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { readFileSync } = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium } = require('playwright');

const assets = path.resolve(__dirname, '../miniapp/public');
const title = 'Определители и обратные матрицы';
const body = 'Матрица $A$ обратима, если $\\det A \\ne 0$.\n$$\\det A = a_{11}a_{22}-a_{12}a_{21}$$';
const filename = 'Алгебра & матрицы.pdf';

async function offline(browser) {
  const shell = ['offline.html', 'offline.css', 'offline.js', 'offline-sw.js',
    'style.css', 'SourceSans3.woff2', 'katex.min.js', 'markup.js'];
  const server = http.createServer((request, response) => {
    const file = request.url.slice(1);
    if (!file) return response.end('<!doctype html><meta charset="UTF-8"><main></main>');
    if (!shell.includes(file)) return response.writeHead(404).end();
    const type = { '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2' }[path.extname(file)];
    response.writeHead(200, { 'Content-Type': type || 'text/html; charset=utf-8' });
    response.end(readFileSync(path.join(assets, file)));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  const context = await browser.newContext({ viewport: { width: 320, height: 812 } });
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(9000);
    const click = name => page.getByRole('button', { name, exact: true }).click();
    await page.goto(origin);
    await page.evaluate(async material => {
      const { addOfflineControls } = await import('./offline.js');
      addOfflineControls({ root: document.querySelector('main'), signal: new AbortController().signal }, material);
    }, { id: 'm', kind: 'material', title, body });
    await click('Сохранить офлайн');
    const password = 'локальный тест формул';
    await page.locator('dialog input[type="password"]').first().fill(password);
    await page.getByLabel('Повтори пароль').fill(password);
    await click('Сохранить');
    await page.getByText('Сохранено на устройстве').waitFor();
    await context.setOffline(true);
    await page.goto(origin + '/offline.html');
    await page.getByLabel('Пароль библиотеки').fill(password);
    await click('Открыть библиотеку');
    await page.getByRole('button', { name: new RegExp(title) }).click();
    await page.locator('article .md-display math').waitFor();
    assert.equal(await page.locator('article math').count(), 3);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0);
  } finally { await context.close(); server.close(); }
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const errors = [], requests = [];
    const origin = 'https://fixture.test';
    const page = await browser.newPage({ viewport: { width: 320, height: 812 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(6000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      const p = url.pathname;
      const script = body => route.fulfill({ contentType: 'text/javascript', body });
      if (url.origin === 'https://telegram.org') return script('window.Telegram={WebApp:{initData:"test",ready(){},expand(){}}};');
      if (url.origin !== origin) {
        errors.push('Unexpected request ' + url.origin);
        return route.abort();
      }
      if (p === '/config.js') return script('export const apiBaseUrl = window.location.origin;');
      if (p === '/standalone') return route.fulfill({ contentType: 'text/html; charset=utf-8',
        body: execFileSync(process.execPath, [path.join(assets, '../preview.cjs')], { maxBuffer: 12000000 }) });
      if (!p.startsWith('/api/')) return route.fulfill({ path: path.join(assets, p === '/' ? 'index.html' : p.slice(1)) });
      const reply = json => route.fulfill({ json });
      requests.push({ p, query: Object.fromEntries(url.searchParams), data: request.postDataJSON() });
      if (p === '/api/agenda') return reply({ items: [], group: '262-1', changes: [] });
      if (p === '/api/chats/providers') return reply({
        local: { enabled: true, model: 'qwen3:4b-instruct' }, api: { enabled: false, model: null, models: [], host: null },
      });
      if (p === '/api/assistant' && request.postDataJSON().question === 'Только текст') return reply({
        answer: '[ссылка](https://example.test/) $x$\n$y$',
        answer_html: '<p>[ссылка](https://example.test/) $x$<br>$y$</p>',
      });
      if (p === '/api/assistant' && request.postDataJSON().question === 'Старая версия') return reply({
        answer_html: '<p>Значение $A$</p><p>Продолжение <img src=x onerror=alert(1)></p>',
      });
      if (p === '/api/assistant') return reply({
        answer: '**Разбор** \\(x_1\\)\n\n| Матрица | Код |\n|---|---|\n| $A$ | \x60$code$\x60 |',
        answer_html: '<p><strong>Разбор</strong> (x_1)</p><table></table>', model: 'qwen3:4b-instruct',
        sources: [{ material_id: 'm', title }, { title: 'Документ · Матрицы', document_id: 'archive',
          page: 7, filename, group: '262-1' }],
      });
      if (p === '/api/materials/m') return reply({ title, body, subject: 'Алгебра', page: 7 });
      if (p === '/api/hse/documents/archive') return reply({ partial: true,
        passages: [{ filename, text: '\\[\\frac{x}{y}\\]\n$$' + 'x+'.repeat(100) + '1$$' },
          { filename: 'formula.py', text: 'print("$A$")' }] });
      if (p === '/api/hse/status') return reply({ catalog: { algebra: 'Алгебра' }, sources: [], wiki: [],
        documents: [{ origin: 'wiki-drive', indexed: 1, total: 1, pages: 7 }] });
      if (p === '/api/hse/documents') return reply({ documents: [{ origin: 'user', course: 'algebra',
        id: 'm1', title: 'Матрицы.pdf', pages: 7 }] });
      errors.push('Unexpected endpoint ' + p);
      return route.fulfill({ status: 404, json: {} });
    });
    const button = name => page.getByRole('button', { name, exact: true });
    const summary = name => page.locator('summary', { hasText: name });
    await page.goto(origin);
    await button('Спросить').click();
    assert.deepEqual(await page.locator('.question-examples button').allTextContents(),
      ['Расписание', 'SmartLMS', 'Учебный офис', 'Файлы курса', 'План на два часа', 'Влияние на итог']);
    await page.getByLabel('Вопрос', { exact: true }).fill('Что такое $A$?');
    await button('Получить ответ').click();
    await summary('Открыть материал «' + title + '»').click();
    const material = page.locator('details[open]').filter({ has: summary(title) });
    await material.locator('.md-display math').waitFor();
    assert.equal(await material.locator('.md-inline math').count(), 2);
    assert.deepEqual(await material.locator('annotation').allTextContents(),
      ['A', '\\det A \\ne 0', '\\det A = a_{11}a_{22}-a_{12}a_{21}']);
    assert.equal(await material.locator('msub').count(), 4);
    assert.equal(await page.locator('.chat-question math').count(), 1);
    assert.equal(await page.locator('.response-origin').innerText(), 'Qwen3 4B Instruct · локальный разбор');
    assert.equal(await page.locator('.answer-markdown math').count(), 2);
    assert.equal(await page.locator('.answer-markdown strong').innerText(), 'Разбор');
    assert.equal(await page.locator('.answer-markdown table code').innerText(), '$code$');
    await summary('Прочитать страницу 7').click();
    await page.getByText('Показано начало страницы.', { exact: false }).waitFor();
    assert.equal(await page.locator('details mfrac').count(), 1);
    assert.equal(await page.locator('details p').filter({ hasText: 'formula.py' }).innerText(), 'formula.py\nprint("$A$")');
    assert.deepEqual(requests.find(x => x.p.endsWith('/archive')).query, { page: '7', group: '262-1', filename });
    for (const width of [320, 390, 1280]) {
      await page.setViewportSize({ width, height: 812 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0);
      assert.ok(await page.locator('details .md-display').last().evaluate(node => node.scrollWidth > node.clientWidth));
    }
    await summary('Источники и файлы').click();
    await page.getByText(/Папки Google Drive · 1 из 1/).waitFor();
    await summary('Файлы и ссылки').click();
    await button('Спросить по файлу').click();
    await button('Получить ответ').click();
    await page.locator('.response-origin').waitFor();
    assert.equal(requests.filter(r => r.p === '/api/assistant').at(-1).data.document_id, 'm1');
    for (const [index, [question, count]] of [['Только текст', 2], ['Старая версия', 1]].entries()) {
      await page.getByLabel('Вопрос', { exact: true }).fill(question);
      await button('Получить ответ').click();
      const last = page.locator('.answer-markdown.student-text').nth(index);
      await last.locator('math').nth(count - 1).waitFor();
      assert.equal(await last.locator('math').count(), count);
      assert.equal(await last.locator('a, img, [onerror]').count(), 0);
    }

    const rendering = await page.evaluate(async () => {
      const { renderMathText, renderMarkup } = await import('./markup.js');
      const target = document.createElement('div');
      const code = '\x60$code$\x60\n\x60\x60\x60\n$raw$\n\x60\x60\x60\n';
      const literal = 'Стоимость $5 и $10. \\$5.\n<img src=x onerror=alert(1)> ' + code;
      const returned = renderMathText(target, literal + '$x$ и \\(b\\) \\[\n\\sqrt{c}\n\\]\n' +
        '$\\unknown{z}$ $\\href{javascript:alert(1)}{link}$');
      const plain = { same: returned === target, kept: target.textContent.startsWith(literal),
        inline: target.querySelectorAll('.md-inline math').length,
        block: target.querySelectorAll('.md-display math').length,
        invalid: target.querySelector('.md-invalid')?.textContent,
        unsafe: !!target.querySelector('a, [href], img, script, [onerror]') };
      renderMarkup(target, 'Код ' + code + '\n\n$A$ и $$x_2$$');
      const markup = { formulas: target.querySelectorAll('math').length, code: target.querySelectorAll('code').length };
      const katex = window.katex;
      window.katex = undefined;
      renderMathText(target, 'Ошибка $z$');
      window.katex = katex;
      return { plain, markup, fallback: target.textContent };
    });
    assert.ok(rendering.plain.same && rendering.plain.kept);
    assert.ok(rendering.plain.inline >= 2 && rendering.plain.inline <= 3);
    assert.equal(rendering.plain.block, 1);
    assert.equal(rendering.plain.invalid, '$\\unknown{z}$');
    assert.equal(rendering.plain.unsafe, false);
    assert.deepEqual(rendering.markup, { formulas: 2, code: 2 });
    assert.equal(rendering.fallback, 'Ошибка $z$');

    await page.goto(origin + '/standalone');
    await button('Спросить').click();
    await page.getByLabel('Вопрос', { exact: true }).fill('Как найти $\\det A$?');
    await button('Получить ответ').click();
    await page.locator('.chat-question math').waitFor();
    assert.deepEqual(errors, []);
    await offline(browser);
  } finally { await browser.close(); }
}

run().then(() => console.log('LaTeX flows passed.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
