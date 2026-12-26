// node tests/chat_provider_flows.cjs with Playwright on NODE_PATH. All network requests are intercepted.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const assets = path.resolve(__dirname, '../miniapp/public');
const origin = 'https://fixture.test';
const localModel = 'qwen3:4b-instruct';
const models = ['gpt-6-luna', 'gpt-5.6-luna'];

async function exercise(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 812 }, serviceWorkers: 'block' });
  page.setDefaultTimeout(10000);
  const errors = [], sent = [], turns = [], files = [];
  const saved = { id: crypto.randomUUID(), title: 'Разбор поиска', updated_at: new Date().toISOString() };
  let enabled = true, lookupFailed = false, release, pending;
  const hold = new Promise(resolve => { release = resolve; });
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', async route => {
    const request = route.request();
    const { origin: site, pathname: p, searchParams } = new URL(request.url());
    const script = body => route.fulfill({ contentType: 'text/javascript', body });
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (site === 'https://telegram.org') return script('window.Telegram={WebApp:{initData:"fixture",ready(){},expand(){}}};');
    if (site !== origin) {
      errors.push('External request to ' + site);
      return route.abort();
    }
    if (p === '/config.js') return script('export const apiBaseUrl = window.location.origin;');
    if (!p.startsWith('/api/')) return route.fulfill({ path: path.join(assets, p === '/' ? 'index.html' : p.slice(1)) });
    if (p === '/api/agenda') return reply({ items: [], changes: [] });
    if (p === '/api/chats/providers' && lookupFailed) return reply({ error: 'Проверка недоступна' }, 503);
    if (p === '/api/chats/providers' && request.method() === 'GET') return reply({
      local: { enabled: true, model: localModel },
      api: enabled ? { enabled, models, model: models[0], host: 'api.openai.com' }
        : { enabled, models: [], model: null, host: null },
    });
    if (p === '/api/chats/' + saved.id + '/files') {
      files.push({ id: crypto.randomUUID(), filename: searchParams.get('filename'), size: request.postDataBuffer().length });
      return reply(files.at(-1));
    }
    if (p === '/api/chats') return reply({
      chats: [{ ...saved, turn_count: turns.length, file_count: files.length }], ai_enabled: true,
    });
    if (p === '/api/chats/' + saved.id) return reply({ ...saved, files, turns });
    if (p === '/api/assistant') {
      const body = request.postDataJSON();
      sent.push(body);
      if (body.mode !== 'chat') return reply({ answer: 'Из учебных данных' });
      if (body.question === 'Объясни пример' && !pending) {
        pending = body.request_id;
        return reply({ status: 'pending', request_id: pending }, 202);
      }
      if (body.question === 'Другой метод' && body.provider === 'api') return reply({ error: 'Сбой API' }, 503);
      const result = { provider: body.provider, model: body.api_model || localModel, model_calls: 1,
        estimated_cost_usd: body.provider === 'api' ? 0.000332 : undefined,
        answer: 'Разбор ' + body.question, conversation_id: saved.id, title: saved.title };
      turns.push({ body, result, files: [...files] });
      return reply(result);
    }
    if (pending && p === '/api/chats/requests/' + pending && request.method() === 'GET') {
      await hold;
      return reply({ error: 'Ошибка API' }, 502);
    }
    errors.push('Unexpected endpoint ' + p);
    return reply({}, 404);
  });
  const button = name => page.getByRole('button', { name, exact: true });
  const question = page.getByLabel('Вопрос', { exact: true });
  const local = button('Локальная'), api = button('API');
  const send = button('Получить ответ'), retry = button('Повторить запрос');
  const notice = page.locator('.chat-api-notice');
  const model = page.getByLabel('Модель API', { exact: true });
  const label = page.locator('.response-origin.model-answer');
  const noOverflow = async () => assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0);
  const checkLocal = async () => {
    assert.equal(await local.getAttribute('aria-pressed'), 'true');
    assert.equal(await api.getAttribute('aria-pressed'), 'false');
    assert.equal(await notice.isVisible(), false);
    assert.equal(await model.isVisible(), false);
    await noOverflow();
  };
  try {
    await page.goto(origin);
    await button('Спросить').click();
    await checkLocal();
    await question.fill('Двоичный поиск');
    await send.click();
    await label.filter({ hasText: 'Qwen3 4B Instruct' }).waitFor();
    assert.equal(sent[0].provider, 'local');
    assert.equal(sent[0].api_model, undefined);
    await page.locator('input[name="attachments"]').setInputFiles({
      name: 'Пример.txt', mimeType: 'text/plain', buffer: Buffer.from('Тестовые данные'),
    });
    await page.locator('.chat-attachment').filter({ hasText: 'Пример.txt' }).waitFor();
    await question.fill('Объясни пример');
    await api.click();
    assert.equal(await api.getAttribute('aria-pressed'), 'true');
    assert.equal(await model.inputValue(), models[0]);
    assert.deepEqual(await model.locator('option').allTextContents(), ['GPT-6 Luna', 'GPT-5.6 Luna']);
    assert.equal(await notice.count(), 0);
    assert.doesNotMatch(await page.locator('.chat-form').innerText(), /api\.openai\.com|провайдер получит|Платный запрос/);
    assert.equal(sent.length, 1);
    await noOverflow();
    await button('По учёбе').click();
    assert.equal(await api.count(), 0);
    assert.equal(await question.inputValue(), '');
    await question.fill('Сроки');
    await send.click();
    await page.getByText('Из учебных данных', { exact: true }).waitFor();
    for (const key of ['provider', 'api_model', 'conversation_id']) assert.equal(sent[1][key], undefined);
    await button('Чат с ИИ').click();
    await model.waitFor();
    assert.equal(await question.inputValue(), 'Объясни пример');
    await model.selectOption(models[1]);
    assert.equal(await model.inputValue(), models[1]);
    assert.equal(await notice.count(), 0);
    assert.equal(sent.length, 2);
    await send.click();
    await page.locator('.local-progress').filter({ hasText: /API/ }).waitFor();
    for (const control of [send, local, api, model]) assert.ok(await control.isDisabled());
    await noOverflow();
    release();
    await retry.waitFor();
    assert.match(await page.getByRole('log').innerText(), /API · GPT-5\.6 Luna · .*повторе.*оплат/i);
    assert.equal(sent.length, 3);
    assert.equal(sent[2].mode, 'chat');
    assert.equal(sent[2].provider, 'api');
    assert.equal(sent[2].api_model, models[1]);
    assert.equal(sent[2].conversation_id, saved.id);
    assert.equal(sent[2].request_id, pending);
    await retry.click();
    await label.filter({ hasText: 'API · GPT-5.6 Luna' }).waitFor();
    assert.match(await label.last().innerText(), /≈ \$0,000332/);
    assert.deepEqual(sent[3], sent[2]);
    await question.fill('Другой метод');
    await send.click();
    await retry.waitFor();
    assert.match(await page.getByRole('log').innerText(), /API · GPT-5\.6 Luna · Сбой API/);
    await model.selectOption(models[0]);
    await button('Отправить через API').click();
    await retry.waitFor();
    assert.equal(sent[5].provider, 'api');
    assert.equal(sent[5].api_model, models[0]);
    assert.equal(sent[5].question, sent[4].question);
    assert.notEqual(sent[5].request_id, sent[4].request_id);
    assert.match(await page.getByRole('log').innerText(), /API · GPT-6 Luna · Сбой API/);
    await local.click();
    await checkLocal();
    assert.equal(sent.length, 6);
    await button('Повторить локально').click();
    await page.getByText('Разбор Другой метод', { exact: true }).waitFor();
    assert.equal(sent[6].provider, 'local');
    assert.equal(sent[6].api_model, undefined);
    assert.equal(sent[6].question, sent[5].question);
    assert.notEqual(sent[6].request_id, sent[5].request_id);
    await api.click();
    await button('Новый разговор').click();
    await checkLocal();
    assert.equal(await page.locator('.chat-attachment').count(), 0);
    await api.click();
    await button('Мои чаты').click();
    await button(saved.title).click();
    await label.filter({ hasText: 'API · GPT-5.6 Luna' }).waitFor();
    await checkLocal();
    assert.equal(await page.locator('.chat-attachment').count(), 1);
    lookupFailed = true;
    await page.reload();
    await button('Спросить').click();
    await button('Повторить').waitFor();
    assert.ok(await api.isDisabled());
    await checkLocal();
    lookupFailed = false;
    enabled = false;
    await button('Повторить').click();
    await page.getByText(/API не настроен на сервере/).waitFor();
    assert.ok(await api.isDisabled());
    await checkLocal();
    assert.equal(sent.length, 7);
    assert.deepEqual(errors, []);
  } finally {
    release();
    await page.close();
  }
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    for (const width of [320, 1280]) await exercise(browser, width);
  } finally { await browser.close(); }
}

run().then(() => console.log('Chat provider switching passed at 320 and 1280 px.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
