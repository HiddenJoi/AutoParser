// Real signed Telegram fixture → aiohttp → SQLite → same-origin Mini App.
// Set PYTHON to the project's Python. Set HSE_MODEL_DIR for live local E5 checks.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const { chromium } = require('playwright');

// This fixture deliberately runs without inference. Exercise real isolated file
// extraction and the persisted transcript, including the offline source view.
async function savedChat(page, btn, current) {
  const field = page.getByLabel('Вопрос', { exact: true });
  const log = page.getByRole('log', { name: 'Разговор' });
  await btn('Спросить').click();
  await page.locator('input[name=attachments]').setInputFiles([
    { name: 'План.md', mimeType: 'text/markdown', buffer: Buffer.from('Код проекта Синица-845.') },
    { name: 'Задачи.txt', mimeType: 'text/plain', buffer: Buffer.from('Задача на среду — отчёт.') },
  ]);
  await btn('Убрать Задачи.txt').waitFor({ timeout: 45000 });
  await field.fill('Что в файлах?');
  await btn('Получить ответ').click();
  await log.locator('.student-answer').filter({ hasText: 'Синица-845' }).waitFor();
  await log.locator('summary').filter({hasText: 'План.md'}).first().click();
  await log.locator('details[open]').filter({hasText: 'Синица-845'}).waitFor();
  await btn('Переименовать').click();
  await page.getByLabel('Название чата', {exact: true}).fill('Проверка проекта');
  await btn('Сохранить').click();
  await page.locator('.chat-title h2').filter({ hasText: 'Проверка проекта' }).waitFor();
  await btn('По учёбе').click();
  assert.equal(await log.locator('.chat-question').count(), 0);
  await btn('Чат с ИИ').click();
  await btn('Новый разговор').click();
  assert.equal(await page.locator('.chat-attachment').count(), 0);
  await page.reload();
  await current('today');
  await btn('Спросить').click();
  await btn('Мои чаты').click();
  await btn('Проверка проекта').click();
  await btn('Убрать План.md').waitFor();
  await page.setViewportSize({ width: 375, height: 812 });
  assert.equal(await page.evaluate(() => document.body.scrollWidth), 375);
  assert.equal(await log.locator('.chat-question').count(), 1);
  assert.equal(await page.locator('.chat-attachment').count(), 2);
  const send = await btn('Получить ответ').boundingBox();
  const footer = await page.locator('.navigation').boundingBox();
  assert.ok(send.y + send.height <= footer.y, 'Chat controls must clear the bottom navigation');
  if (process.env.CHAT_SCREENSHOT) await page.screenshot({path: process.env.CHAT_SCREENSHOT, fullPage: true});
  await btn('Убрать План.md').click();
  await btn('Подтвердить удаление').click();
  await btn('Убрать План.md').waitFor({state: 'detached'});
  await field.fill('А что на среду?');
  await btn('Получить ответ').click();
  const next = log.locator('.student-answer').nth(1);
  await next.filter({ hasText: 'отчёт' }).waitFor();
  assert.doesNotMatch(await next.textContent(), /Синица-845/);
  await btn('Удалить чат').click();
  await btn('Подтвердить удаление').click();
  await page.locator('.chat-title').waitFor({state: 'detached'});
  await btn('Мои чаты').click();
  await page.getByText('Пока нет чатов.', { exact: false }).waitFor();
  await page.getByRole('dialog').getByRole('button', {name: 'Закрыть'}).click();
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.locator('[data-tab="today"]').click();
  await current('today');
  console.log('Passed chat creation, multiple attachments, citations, rename, mode switch, reload and deletion.');
}

// Opt in with --live-chat and the same STUDENT_AI_* paths as the bot.
async function liveChat(page, btn, current) {
  const replies = page.getByRole('log').locator('.student-answer');
  const ask = async (text, index) => {
    await page.getByLabel('Вопрос', { exact: true }).fill(text);
    await btn('Получить ответ').click();
    const reply = replies.nth(index);
    await reply.locator('.model-answer').or(page.locator('.chat-log .student-message:not(:has(.local-progress))'))
      .first().waitFor({ timeout: 620000 });
    assert.match(await reply.innerText(), /Qwen3 4B Instruct/);
    return reply.locator('.answer-markdown').innerText();
  };
  await btn('Спросить').click();
  await ask('Мой проект называется «Кедр». Запомни его название. Ответь только «Хорошо».', 0);
  await page.reload();
  await current('today');
  await btn('Спросить').click();
  await btn('Мои чаты').click();
  await page.locator('.chat-history button').filter({ hasText: 'Кедр' }).click();
  await replies.first().waitFor();
  await page.locator('input[name=attachments]').setInputFiles({
    name: 'План.txt', mimeType: 'text/plain', buffer: Buffer.from('Номер аудитории для защиты проекта — 538.'),
  });
  await btn('Убрать План.txt').waitFor({ timeout: 45000 });
  const result = await ask('Как называется мой проект и в какой аудитории по файлу пройдёт защита? ' +
    'Назови только название и номер.', 1);
  assert.match(result, /кедр/i);
  assert.match(result, /538/);
  assert.equal(await replies.count(), 2);
  await replies.last().locator('summary').filter({ hasText: 'План.txt' }).click();
  await replies.last().locator('details[open]').filter({ hasText: '538' }).waitFor();
  if (process.env.CHAT_SCREENSHOT) await page.screenshot({path: process.env.CHAT_SCREENSHOT, fullPage: true});
  console.log('Passed live Qwen chat in browser after reload. Answer:', result);
}

async function run() {
  const live = process.argv.includes('--live-chat');
  const args = ['-B', '-u', 'tests/studio_server.py'];
  if (live) args.push('--live-chat');
  const proc = spawn(process.env.PYTHON || 'python', args, {
    cwd: path.join(__dirname, '..'), windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
  });
  const reader = createInterface({ input: proc.stdout });
  const fixture = new Promise((resolve, reject) => {
    reader.once('line', line => resolve(JSON.parse(line)));
    proc.once('error', reject);
    proc.once('close', code => reject(new Error('Server did not start (' + code + ')')));
  });
  const stopped = new Promise(resolve => proc.once('close', resolve));
  let browser, page;
  const errors = [];
  try {
    const { server, origin, fixture: initData, neural } = await fixture;
    browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
    page = await browser.newPage({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(9500);
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', e => { if (e.type() === 'error') errors.push(e.text().slice(0,200)); });
    const graphs = [];
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin === 'https://telegram.org') {
        return route.fulfill({ contentType: 'text/javascript', body:
          'window.Telegram={WebApp:{initData:' + JSON.stringify(initData) + ',ready(){},expand(){}}};' });
      }
      assert.equal(url.origin, origin);
      const headers = request.headers();
      const response = await page.request.fetch(new URL(url.pathname + url.search, server).href, {
        timeout: 45000,
        method: request.method(), data: request.postDataBuffer() || undefined,
        headers: Object.fromEntries(Object.entries(headers)
          .filter(([k]) => ['authorization','origin','content-type'].includes(k))),
      });
      if (response.status() >= 400) errors.push(url.pathname + ' ' + response.status());
      if (url.pathname === '/api/graph-ai' && !url.search && request.method() === 'GET' && response.status() === 200) {
        graphs.push(await response.json());
      }
      return route.fulfill({ response });
    });
    const btn = name => page.getByRole('button', { name, exact: true });
    const current = name => page.locator('#content[data-view="'+name+'"][aria-busy=false]').waitFor();
    const nav = async name => {
      await page.locator('#studio-rail [data-view="'+name+'"]').click();
      await current(name);
    };
    await page.goto(origin);
    await current('today');
    if (live) {
      await liveChat(page, btn, current);
      assert.deepEqual(errors, []);
      return;
    }
    await savedChat(page, btn, current);
    await page.locator('.agenda-card').filter({ hasText: 'Предел последовательности' })
      .getByRole('button', { name: 'Начать работу' }).click();
    await current('focus');
    await page.locator('.focus-body math mfrac').first().waitFor();
    await btn('Пауза').waitFor();
    await page.waitForFunction(() => document.querySelector('.focus-clock')?.textContent >= '00:00:01');
    await btn('Пауза').click();
    await btn('Продолжить').waitFor();
    const paused = await page.locator('.focus-clock').textContent();
    await page.reload();
    await current('today');
    await page.locator('.studio-resume').filter({ hasText: 'На паузе' }).click();
    await current('focus');
    await btn('Продолжить').waitFor();
    assert.equal(await page.locator('.focus-clock').textContent(), paused);
    await btn('Продолжить').click();
    await btn('Пауза').waitFor();
    const note = page.getByLabel('Текст заметки');
    await page.getByLabel('Название заметки').fill('Пределы и сходимость');
    await note.fill('## Лемма\n\n**Обоснование** $\\frac{1}{n}$\n\n[[Сходимость]]\n\n<img src=x onerror=alert(1)>\n\n[x](javascript:alert(1))');
    await btn('Просмотр').click();
    assert.equal(await page.locator('.desk-render math').count(), 1);
    assert.equal(await page.locator('.desk-render strong').textContent(), 'Обоснование');
    assert.equal(await page.locator('.desk-render img,.desk-render a').count(), 0);
    await btn('Сохранить').click();
    await page.locator('.desk-save-status').filter({ hasText: 'Сохранено' }).waitFor();
    await btn('Завершить').click();
    await page.locator('.focus-history strong').waitFor();
    await page.locator('.desk-render button').click();
    await current('materials');
    await page.locator('.desk-reader h2').filter({ hasText: 'Сходимость' }).waitFor();
    assert.equal(await page.locator('.desk-passage').count(), 12);
    await btn('Следующие страницы').click();
    await btn('Предыдущие страницы').waitFor();
    assert.equal(await page.locator('.desk-passage').count(), 3);
    await btn('Закрепить').click();
    await btn('Открепить').waitFor();
    await page.locator('.desk-links .desk-ref').filter({ hasText: 'Пределы и сходимость' }).click();
    await current('notes');
    assert.match(await note.inputValue(), /Обоснование/);
    await note.fill('Правка, которую нельзя потерять');
    page.once('dialog', d => d.dismiss());
    await page.locator('#studio-rail [data-view="changes"]').click();
    await current('notes');
    await page.locator('.desk-editor .desk-save-status').click();
    await page.keyboard.press('Control+s');
    await page.locator('.desk-save-status').filter({ hasText: 'Сохранено' }).waitFor();
    assert.equal(await page.locator('.desk-rel .desk-ref').filter({ hasText: 'Сходимость' }).count(), 0);
    await note.fill('Сходимость последовательности. Предел по Коши. [[Сходимость]]');
    await page.keyboard.press('Control+s');
    await page.locator('.desk-save-status').filter({ hasText: 'Сохранено' }).waitFor();
    if (neural) await page.locator('.desk-keywords').getByText('#пределы').waitFor({timeout: 40000});
    await page.keyboard.press('Control+k');
    await page.locator('.studio-search').fill('по Коши');
    await page.locator('.studio-result').filter({ hasText: 'Пределы и сходимость' }).waitFor();
    await page.locator('.studio-search').fill('кватернионы');
    await page.locator('.studio-result').filter({ hasText: 'Вторая часть.pdf' }).click();
    await current('materials');
    assert.equal(await page.locator('.desk-passage.is-match').count(), 1);
    assert.equal(await page.locator('.desk-passage.is-match .student-text').textContent(), 'Кватернионы');
    await btn('Предыдущие страницы').waitFor();
    await nav('graph');
    await page.locator('.lr-ai').filter({ hasText: neural ? 'Тегов' : 'Ручные связи' }).waitFor({ timeout: 40000 });
    assert.equal(graphs[0].available, neural);
    assert.doesNotMatch(await page.locator('#content').textContent(), /Невидимая|Соседняя/);
    const graphTab = name => page.getByRole('tab', {name, exact:true});
    assert.equal(await page.getByRole('tab').count(), 3);
    await graphTab('Заметки ИИ').click();
    await page.locator('.lr-digests').waitFor();
    await btn('Список узлов').click();
    await page.locator('.lr-result').filter({ hasText: 'Критерий обратимости' }).click({timeout:40000});
    await page.locator('.lr-abstract math').first().waitFor();
    assert.doesNotMatch(await page.locator('.lr-catalog').textContent(), /Соседняя группа/);
    await btn('Карточки').click();
    await btn('Показать ответ').click();
    await page.locator('.lr-flash-face math').first().waitFor();
    const grade = page.waitForResponse(response => response.url().endsWith('/api/study-digest/review'));
    await page.locator('.lr-ratings button').nth(2).click();
    assert.equal((await grade).status(), 200);
    await page.locator('.lr-deck-count').last().filter({ hasText: '1' }).waitFor();
    await btn('Закрыть').click();
    await page.reload();
    await current('today');
    await nav('graph');
    await btn('Флэш-карточки').click();
    const selector = page.getByLabel('Источник карточек');
    await selector.locator('option').filter({ hasText: 'Критерий обратимости' }).waitFor({state:'attached',timeout:40000});
    await selector.selectOption({label:'Критерий обратимости'});
    await page.getByText(/Ближайшее повторение/).waitFor();
    // A card already graded for tomorrow still belongs in the downloaded deck.
    const anki = btn('Скачать для Anki · 1');
    await anki.waitFor();
    const selected = await selector.inputValue();
    assert.match(selected, /^material:.+/);
    // An unexpected JSON response must not be saved as a broken .apkg file.
    await page.route('**/api/study-digest/anki', route => route.fulfill({ json: {} }), { times: 1 });
    await anki.click();
    await page.getByText('Сервер не вернул файл. Попробуй снова.').waitFor();
    assert.equal(await selector.inputValue(), selected);
    const [download, request] = await Promise.all([
      page.waitForEvent('download'),
      page.waitForRequest(r => r.url().endsWith('/api/study-digest/anki')),
      anki.click(),
    ]);
    assert.deepEqual(request.postDataJSON(), { course: '', source: selected });
    assert.equal(await page.locator('.lr-flash .lr-error:visible').count(), 0);
    assert.equal(download.suggestedFilename(), 'AutoParser.apkg');
    const packageData = await fs.readFile(await download.path());
    await download.delete();
    assert.equal(packageData.readUInt32LE(0), 0x04034b50);
    assert(packageData.includes(Buffer.from('collection.anki2')));
    await page.setViewportSize({ width: 360, height: 760 });
    assert(await page.locator('.lr-flash').evaluate(d => d.scrollWidth <= d.clientWidth));
    await page.setViewportSize({ width: 1280, height: 900 });
    await btn('Закрыть').click();
    await btn('Все узлы').click();
    await page.locator('.lr-expand[aria-pressed=true]').waitFor();
    await page.locator('.lr-ai').filter({ hasText: neural ? 'Тегов' : 'Ручные связи' }).waitFor({ timeout: 40000 });
    if (neural) {
      assert(graphs[0].tags.some(t => t.kind === 'note' && t.tag === 'пределы'));
      assert(graphs[0].edges.length > 0);
      await btn('Свойства узла').click();
      await page.locator('[aria-label^="Скрыть тег"]').first().click();
      await page.getByRole('button', {name:'Скрытые · 1'}).waitFor();
      await page.reload();
      await current('today');
      await nav('graph');
      await page.getByRole('button', {name:'Скрытые · 1'}).waitFor();
      assert.equal(graphs.at(-1).rejected.length, 1);
    }
    await nav('exams');
    await btn('Разбор').click();
    await btn('Сверить с лекциями').click();
    await page.locator('.desk-review blockquote').waitFor();
    assert.match(await page.locator('.desk-review blockquote').textContent(), /Коши/);
    await nav('changes');
    await page.locator('h1').filter({hasText:'Центр изменений'}).waitFor();
    for (const section of ['schedule','simulator','analytics']) {
      await nav(section);
      await page.locator('#content h1').waitFor();
    }
    await page.setViewportSize({ width: 360, height: 760 });
    await btn('Все разделы').click();
    await page.locator('.studio-result').filter({hasText:'Заметки'}).first().click();
    await current('notes');
    assert(!await page.locator('.desk-directory').evaluate(d => d.open));
    assert.equal(await page.evaluate(() => document.body.scrollWidth), 360);
    assert.deepEqual(errors, []);
    console.log('Passed real Mini App routes, timer, notes, links, Markdown/LaTeX, search, graph (E5=' + neural +
      '), review, Anki download, navigation, narrow layout, CSP.');
  } catch (error) {
    if (page) console.error('Screen:', (await page.locator('body').innerText()).slice(0, 850), errors.slice(0, 8));
    throw error;
  } finally {
    proc.stdin.end('\n');
    if (page) await page.unrouteAll({ behavior: 'ignoreErrors' });
    if (browser) await browser.close();
    await stopped;
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
