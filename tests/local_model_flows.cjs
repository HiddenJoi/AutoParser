// Playwright only. Intercept every request, including Telegram and every model call.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

function deferred() {
  let release;
  const wait = new Promise(resolve => { release = resolve; });
  return { wait, release };
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 800 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(12000);
    const origin = 'https://fixture.test';
    const assets = path.resolve(__dirname, '../miniapp/public');
    const errors = [], calls = [];
    let requestId, polls = 0;
    const hold = deferred(), lesson = deferred(), note = deferred(), review = deferred();
    const { learningDemo } = await import('../miniapp/demo/learning.js');
    const state = {};
    const day = offset => new Date(Date.UTC(2026, 11, 12 + offset)).toISOString().slice(0, 10);
    const exams = learningDemo({ state, today: day(0), day, items: [],
      courses: { calculus: 'Математический анализ', cpp: 'C++' } });
    for (const round of state.rounds) round.answers[0].answer = 'Мой ответ';
    const model = 'qwen3:4b-instruct';
    let enabled = true;
    const source = { course: 'cpp', title: 'Стек', material_id: 'm1' };
    const generated = { model, answer: 'Пример разбора', model_calls: 1, cost_usd: 0 };
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      const p = url.pathname;
      const script = body => route.fulfill({ contentType: 'text/javascript', body });
      if (url.origin === 'https://telegram.org') return script('window.Telegram={WebApp:{initData:"test",ready(){},expand(){}}};');
      if (url.origin !== origin) {
        errors.push('External request');
        return route.abort();
      }
      if (p === '/config.js') return script('export const apiBaseUrl = window.location.origin;');
      if (!p.startsWith('/api/')) return route.fulfill({ path: path.join(assets, p === '/' ? 'index.html' : p.slice(1)) });
      const reply = (json, status = 200) => route.fulfill({ json, status });
      const body = request.postDataJSON();
      if (body) calls.push({ p, ...body });
      const flags = { ai_enabled: enabled, ai_model: enabled ? model : null };
      if (p === '/api/agenda') return reply({ items: [], group: '262-1', changes: [] });
      if (p === '/api/chats/providers') return reply({
        local: { enabled, model }, api: { enabled: false, model: null, models: [], host: null },
      });
      if (p.startsWith('/api/learning')) return reply(exams(p, body, url.searchParams, request.method()));
      if (p.startsWith('/api/workspace/review/')) return reply({
        ...flags, answer: 'Мой ответ', prompt: 'Вопрос по теме', title: 'Предел', subject: 'Математический анализ',
        excerpts: [{ title: 'Лекция', page: 1, text: 'Определение из лекции.' }],
      });
      if (p === '/api/hse/status') return reply({ ...flags, group: '262-1', sources: [], wiki: [], documents: [] });
      if (p === '/api/proposals') return reply({ ...flags, items: [], spend: { assistant: 42, import: 32 } });
      if (p === '/api/imports' && body.mode === 'extract') {
        await note.wait;
        return reply({ decision: 'reject' });
      }
      if (p === '/api/assistant') {
        assert.equal(body.provider, 'local');
        assert.equal(body.api_model, undefined);
        if (body.question === 'Дождаться') {
          assert.equal(body.mode, 'chat');
          assert.equal(body.poll, true);
          requestId = body.request_id;
          return reply({ status: 'pending', request_id: requestId }, 202);
        }
        if (body.question === 'Разбор') {
          await hold.wait;
          return reply({ ...generated, retrieval_model: 'intfloat/multilingual-e5-small' });
        }
        if (body.question === 'Цитата') return reply({ answer: 'Из материала', sources: [source], model_calls: 1 });
        if (body.question === 'Уточни') return reply({ answer: 'Курс?', status: 'clarification' });
        if (body.question === 'Пусто') return reply({ answer: 'Нет источника', status: 'insufficient' });
        if (body.question === 'Пауза') return reply({}, 504);
        return reply({ error: 'model unavailable' }, 503);
      }
      if (requestId && p === '/api/chats/requests/' + requestId) {
        assert.equal(request.method(), 'GET');
        if (++polls === 1) return reply({ status: 'pending', request_id: requestId }, 202);
        return reply({ ...generated, answer: 'Дождались результата' });
      }
      if (p === '/api/tutor') {
        if (!body) return reply({ ...flags, topics: [] });
        await (body.work === 'Мой ответ' ? review.wait : lesson.wait);
        return reply(generated);
      }
      errors.push('Unexpected route ' + p);
      return reply({}, 404);
    });
    const button = name => page.getByRole('button', { name, exact: true });
    const field = name => page.getByLabel(name, { exact: true });
    const clean = async () => {
      assert.doesNotMatch(await page.locator('#content').innerText(), /OpenAI|[$]\d|USD|расход AI|бюджет/i);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0);
    };
    const ask = async question => {
      await field('Вопрос').fill(question);
      await button('Получить ответ').click();
    };
    const count = endpoint => calls.filter(call => call.p === endpoint).length;
    await page.clock.install();
    await page.goto(origin);
    const methods = await page.evaluate(async () => {
      const { studyDeck } = await import('./flashcards.js');
      const payload = { now: new Date().toISOString(), notes: [], pending: false,
        model: 'intfloat/multilingual-e5-small + qwen3:4b-instruct' };
      const deck = studyDeck({ signal: new AbortController().signal }, { api: async () => payload }, {}, () => {});
      await deck.load();
      return deck.label;
    });
    assert.equal(methods, 'E5 small + Qwen3 4B Instruct');
    await button('Спросить').click();
    await field('Подробный учебный разбор').check();
    await ask('Разбор');
    await page.getByRole('log').locator('.local-progress').waitFor();
    await page.clock.fastForward(65000);
    await page.locator('.local-progress').filter({ hasText: /несколько минут/ }).waitFor();
    assert.match(await page.locator('.local-elapsed').innerText(), /^1:\d\d/);
    await clean();
    await button('Сегодня').click();
    await button('Спросить').click();
    assert.ok(await button('Получить ответ').isDisabled());
    await field('Вопрос').fill('Новый черновик');
    await field('Вопрос').evaluate(node => node.form.requestSubmit());
    await page.clock.fastForward(65000);
    assert.equal(count('/api/assistant'), 1);
    assert.equal(calls[0].reasoning, true);
    hold.release();
    await page.locator('.response-origin.model-answer').filter({ hasText: /Qwen3 4B Instruct.+E5/ }).waitFor();
    assert.equal(await field('Вопрос').inputValue(), 'Новый черновик');
    assert.equal(await page.locator('.local-progress').count(), 0);
    for (const [question, label] of [['Цитата', 'По данным источников · запрос к Qwen3'],
      ['Уточни', 'Уточнение'], ['Пусто', 'Недостаточно данных']]) {
      await ask(question);
      await page.getByText(label, { exact: true }).waitFor();
    }
    assert.equal(await page.locator('.response-origin.model-answer').count(), 1);
    await ask('Пауза');
    await page.getByText(/Обработка могла продолжиться/).waitFor();
    await page.clock.fastForward(120000);
    assert.equal(count('/api/assistant'), 5);
    await ask('Недоступно');
    await page.getByText(/Qwen3 4B Instruct недоступна/).waitFor();
    await ask('Дождаться');
    await page.getByText('Дождались результата').waitFor();
    assert.equal(polls, 2);
    assert.equal(calls.filter(call => call.question === 'Дождаться').length, 1);
    await clean();

    await button('Входящие').click();
    const extract = page.locator('form').filter({ has: button('Предложить изменение') });
    await extract.getByLabel('Предмет', { exact: true }).fill('C++');
    await field('Текст заметки').fill('Сдать работу завтра');
    await button('Предложить изменение').click();
    await page.getByText(/Qwen3 разбирает заметку/).waitFor();
    await extract.evaluate(form => form.requestSubmit());
    await page.clock.fastForward(18000);
    assert.ok(await button('Предложить изменение').isDisabled());
    await clean();
    note.release();
    await page.getByText('Этот вариант уже отклонён.').waitFor();
    assert.equal(count('/api/imports'), 1);

    const launchTutor = async () => {
      await button('Сегодня').click();
      await button('Начать подготовку').click();
      await field('Предмет').fill('C++');
      await page.getByRole('textbox', { name: 'Тема', exact: true }).fill('Стек');
      await field('Задание и моё решение для разбора').fill('Моё решение');
      await button('Получить задания или разбор').click();
      await page.getByText(/Qwen3 разбирает решение/).waitFor();
    };
    await launchTutor();
    await launchTutor();
    await page.clock.fastForward(30000);
    lesson.release();
    await page.getByText('Пример разбора', { exact: true }).waitFor();
    assert.equal(count('/api/tutor'), 1);
    assert.equal(calls.at(-1).mode, 'feedback');
    await clean();
    await button('Подготовка к экзамену').click();
    await button('Разбор').click();
    await button('Сверить с лекциями').click();
    assert.equal(await field('Ответ для проверки').inputValue(), 'Мой ответ');
    await button('Разобрать ответ').click();
    await page.getByText(/Qwen3 сверяет ответ с лекцией/).waitFor();
    assert.ok(await field('Лекция для сверки').isDisabled());
    assert.equal(await field('Ответ для проверки').isEditable(), false);
    review.release();
    await page.locator('.desk-review .response-origin.model-answer').waitFor();
    assert.equal(calls.at(-1).excerpt, 'Вопрос по теме\nЛекция\nОпределение из лекции.');
    assert.equal(count('/api/tutor'), 2);
    assert.ok(await field('Лекция для сверки').isEnabled());
    await clean();
    enabled = false;
    await button('Входящие').click();
    await page.getByText(/разбор заметок отключён/).waitFor();
    assert.equal(await button('Предложить изменение').count(), 0);
    assert.ok(await button('Сохранить вручную').isEnabled());
    await button('Спросить').click();
    await page.locator('summary', { hasText: 'Источники и файлы' }).click();
    await page.getByText(/Qwen3 4B Instruct · отключена/).waitFor();
    await clean();
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
}

run().then(() => console.log('Local model UI flows passed.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
