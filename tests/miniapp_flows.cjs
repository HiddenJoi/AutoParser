// Browser regression check. With playwright on NODE_PATH, run node tests/miniapp_flows.cjs.
// Set CHROME_EXECUTABLE to use an existing Chrome installation.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 375, height: 812 }, serviceWorkers: 'block' });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const origin = 'https://fixture.test';
    const assets = path.resolve(__dirname, '../miniapp/public');
    const attempts = [{ result: 'ready', mistake: 'Последняя попытка', tried_at: '2026-12-01', review_on: '2026-12-04' },
      { result: 'practice', mistake: 'Первая попытка', tried_at: '2026-11-30', review_on: '2026-12-01' }];
    const topic = { topic: 'Стек & очередь', subject: 'C++' };
    const documentText = 'Параграф '.repeat(50) + 'Последняя строка';
    const item = { id: 'shared', course: 'cpp', subject: 'C++', title: 'Лаба', deadline: '2026-12-02', deadline_label: '02.12.2026',
      source_deadline: '2026-12-01', version: 'old', bucket: 'upcoming', deadline_conflict: true };
    const writes = [], choices = [];
    const questions = [];
    const personal = [];
    const uploadId = 'a'.repeat(32);
    const wikiSample = { id: 'b'.repeat(32), origin: 'wiki', course: 'cpp', title: 'Public notes', pages: 8 };
    let releaseAnswer;
    let delayedStarted;
    const delayedRequest = new Promise(resolve => { delayedStarted = resolve; });
    let materialLoads = 0;
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin === 'https://telegram.org') {
        return route.fulfill({ contentType: 'text/javascript', body: "window.Telegram={WebApp:{initData:'test',ready(){},expand(){}}};" });
      }
      assert.equal(url.origin, origin);
      const p = url.pathname;
      if (p === '/config.js') return route.fulfill({ contentType: 'text/javascript', body: 'export const apiBaseUrl = window.location.origin;' });
      if (!p.startsWith('/api/')) return route.fulfill({ path: path.join(assets, p === '/' ? 'index.html' : p.slice(1)) });
      assert.equal(request.headers().authorization, 'tma test');
      if (p === '/api/agenda') return route.fulfill({ json: { items: [item], group: '262-1', changes: [] } });
      if (p === '/api/chats/providers') return route.fulfill({ json: {
        local: { enabled: true, model: 'qwen3:4b-instruct' }, api: { enabled: false, model: null, models: [], host: null },
      } });
      if (p === '/api/items/shared/deadline') {
        const { choice, version } = request.postDataJSON();
        choices.push(choice);
        if (item.version === 'old') {
          item.version = 'latest';
          return route.fulfill({ status: 409, json: { error: 'Карточка обновилась.' } });
        }
        assert.equal(version, item.version);
        if (choice === 'source') item.deadline = item.source_deadline;
        item.deadline_conflict = false;
        return route.fulfill({ json: item });
      }
      if (p === '/api/grades') return route.fulfill({ json: {
        subjects: [{ title: 'English Language', course: 'english', sections: [{ id: 'english', title: 'Тесты' }] }],
      } });
      if (p === '/api/grades/english') return route.fulfill({ json: { grades: [] } });
      if (p === '/api/hse/status') return route.fulfill({ json: {
        catalog: { cpp: 'C++', english: 'English Language' }, group: '262-1', sources: [
          { source: 'hse:smartlms', checked: '2026-12-24T11:00:00+00:00' },
          { source: 'schedule:262', checked: '2026-12-24T11:00:00+00:00' }],
        documents: [{origin:'wiki', total: 17, indexed: 15, pages: 31}], wiki: [{stale: false}],
        local_model: 'intfloat/multilingual-e5-small', ai_enabled: true, ai_model: 'qwen3:4b-instruct',
      } });
      if (p === '/api/hse/documents' && request.method() === 'GET') {
        return route.fulfill({ json: { documents: [wikiSample, ...personal] } });
      }
      if (p === '/api/hse/drive/preview') {
        assert.equal(request.postDataJSON().url, 'https://drive.google.com/drive/folders/demo12345');
        return route.fulfill({json: {files: [
          {title: 'Lecture 1', url: 'https://drive.google.com/file/d/aaaaaaa/view'},
          {title: 'Lecture 2', url: 'https://drive.google.com/file/d/bbbbbbb/view'},
        ]}});
      }
      if (p === '/api/hse/documents' && request.method() === 'POST') {
        const doc = request.postDataJSON();
        assert.equal(doc.url, 'https://drive.google.com/file/d/bbbbbbb/view');
        assert.equal(doc.title, 'Lecture 2');
        personal.push({...doc, id: uploadId, origin: 'user', pages: 6});
        return route.fulfill({json: personal.at(-1)});
      }
      if (p === '/api/hse/upload') {
        assert.equal(request.headers()['content-type'], 'application/octet-stream');
        assert.equal(request.postDataBuffer().toString('utf8'), 'personal fixture');
        assert.equal(url.searchParams.get('course'), 'cpp');
        personal.push({origin: 'user', id: uploadId, course: 'cpp', title: url.searchParams.get('filename'), pages: 1});
        return route.fulfill({json: personal.at(-1)});
      }
      if (p === '/api/hse/documents/' + uploadId) {
        assert.equal(url.searchParams.get('page'), '1');
        assert.equal(url.searchParams.get('filename'), 'Лекции/часть 1 + 2.txt');
        assert.equal(url.searchParams.get('group'), '267-2');
        return route.fulfill({json: { passages: [{filename: 'проба.txt', text: 'Полный текст первой страницы.'}] }});
      }
      if (p === '/api/hse/documents/' + uploadId + '/forget') {
        assert.equal(request.method(), 'POST');
        personal.pop();
        return route.fulfill({json: {ok: true}});
      }
      if (p === '/api/assistant') {
        const body = request.postDataJSON();
        questions.push(body);
        if (body.document_id === uploadId) return route.fulfill({ json: {
          answer: 'Цитата из моей работы', sources: [{document_id: uploadId, page: 1, title: 'C++ · проба.txt',
            filename: 'Лекции/часть 1 + 2.txt', group: '267-2'}],
          cost_usd: 0, conversation_id: 'doc-turn', retrieval_model: 'intfloat/multilingual-e5-small',
        }});
        if (body.question === 'Найди материалы') return route.fulfill({ json: {
          answer: 'Фрагмент', sources: [{ material_id: 'local', title: 'Конспект', url: null }],
        } });
        if (body.question === 'Почему у задания такой срок?') return route.fulfill({ json: {
          answer: 'Какой семестр?', conversation_id: 'conversation-A', choices: ['Первый', 'Второй'],
        } });
        if (body.question === 'Первый' && questions.filter(q => q.question === 'Первый').length === 1) {
          return route.abort('connectionreset');
        }
        if (body.question === 'Мой прошлый вопрос' && body.conversation_id) {
          return route.fulfill({ status: 410, json: { error: 'Expired' } });
        }
        if (body.question === 'Отложенный ответ') {
          await new Promise(resolve => { releaseAnswer = resolve; delayedStarted(); });
        }
        return route.fulfill({ json: { answer: 'Ответ на «' + body.question + '»', conversation_id: 'conversation-A' } });
      }
      if (p === '/api/materials/local') {
        materialLoads++;
        return route.fulfill({ json: { title: 'Конспект', subject: 'C++', body: documentText, page: 4, url: null } });
      }
      if (p === '/api/tutor') return route.fulfill({ json: { topics: [{ ...topic, ...attempts[0] }], ai_enabled: false } });
      if (p === '/api/tutor/attempts') {
        assert.deepEqual(Object.fromEntries(url.searchParams), topic);
        return route.fulfill({ json: { attempts } });
      }
      if (p === '/api/proposals') return route.fulfill({ json: { items: [], ai_enabled: false } });
      if (p === '/api/imports') {
        writes.push(request.postDataJSON());
        if (writes.length === 1) return route.abort('connectionreset');
        return route.fulfill({ json: { item: { id: 'manual' } } });
      }
      throw new Error('Unexpected fixture request ' + p);
    });

    const button = name => page.getByRole('button', { name, exact: true });
    await page.goto(origin);
    await page.getByText('Срок источника — 01.12.2026. Твой срок — 02.12.2026.').waitFor();
    await button('Оставить мою дату').click();
    await button('Обновить карточку').click();
    await button('Оставить мою дату').click();
    await button('Оставить мою дату').waitFor({ state: 'detached' });
    assert.equal(item.deadline, '2026-12-02');
    item.deadline_conflict = true;
    item.source_deadline = '2026-12-03';
    item.version = 'changed';
    await page.reload();
    await button('Принять срок источника').click();
    await button('Принять срок источника').waitFor({ state: 'detached' });
    assert.deepEqual(choices, ['keep', 'keep', 'source']);
    assert.equal(item.deadline, '2026-12-03');

    await button('Спросить').click();
    await page.getByText(/Qwen3 4B Instruct.+поиска по смыслу.+E5/).waitFor();
    await page.getByLabel('Вопрос', { exact: true }).fill('Найди материалы');
    await button('Получить ответ').click();
    const material = page.locator('summary', { hasText: 'Открыть материал «Конспект»' });
    await material.click();
    await page.getByText(documentText, { exact: true }).waitFor();
    await page.getByText('C++ · стр. 4', { exact: true }).waitFor();
    await material.click();
    await material.click();
    assert.equal(materialLoads, 1);

    await button('Сегодня').click();
    await button('Почему такой срок?').click();
    await page.getByText('C++ · Лаба', { exact: true }).waitFor();
    await button('Получить ответ').click();
    await button('Первый').click();
    await button('Повторить запрос').click();
    await page.getByText('Ответ на «Первый»', { exact: true }).waitFor();
    assert.equal(await page.getByRole('log').getByText('Почему у задания такой срок?', { exact: true }).count(), 1);
    assert.equal(await page.getByRole('log').getByText('Первый', { exact: true }).count(), 1);
    const [firstTurn, choice, retry] = questions.slice(-3);
    assert.equal(firstTurn.item_id, item.id);
    assert.equal(firstTurn.course, 'cpp');
    assert.equal(firstTurn.conversation_id, undefined);
    assert.match(firstTurn.request_id, /^[\da-f-]{36}$/);
    assert.notEqual(firstTurn.request_id, choice.request_id);
    assert.equal(choice.conversation_id, 'conversation-A');
    assert.equal(choice.course, undefined);
    assert.equal(choice.item_id, undefined);
    assert.deepEqual(choice, retry);
    assert.equal(await page.getByText('C++ · Лаба', { exact: true }).count(), 0);
    assert.equal(await button('Второй').count(), 0);
    const input = page.getByLabel('Вопрос', { exact: true });
    await input.fill('Мой прошлый вопрос');
    await button('Сегодня').click();
    await button('Спросить').click();
    assert.equal(await input.inputValue(), 'Мой прошлый вопрос');
    await page.getByText('Какой семестр?', { exact: true }).waitFor();
    await button('Получить ответ').click();
    await page.getByText(/Время разговора истекло/).waitFor();
    await button('Новый разговор').click();
    assert.equal(await input.inputValue(), 'Мой прошлый вопрос');
    await button('Получить ответ').click();
    await page.getByText('Ответ на «Мой прошлый вопрос»', { exact: true }).waitFor();
    for (const key of ['course', 'item_id', 'conversation_id']) assert.equal(questions.at(-1)[key], undefined);
    assert.equal(await page.getByText('Какой семестр?', { exact: true }).count(), 0);

    await button('Оценки').click();
    await button('English Language').click();
    await button('Спросить о предмете').click();
    await input.fill('Отложенный ответ');
    await button('Получить ответ').click();
    await delayedRequest;
    await page.getByRole('log').locator('.local-progress').waitFor();
    assert.ok(await button('Получить ответ').isDisabled());
    await button('Новый разговор').click();
    const finished = page.waitForResponse(response => response.url().endsWith('/api/assistant'));
    releaseAnswer();
    await finished;
    await page.getByLabel('Вопрос', { exact: true }).waitFor();
    assert.equal(await page.getByRole('log', { includeHidden: true }).textContent(), '');
    assert.equal(questions.at(-1).course, 'english');
    assert.equal(questions.at(-1).item_id, undefined);
    assert.equal(questions.at(-1).conversation_id, undefined);

    const openLibrary = async () => {
      await page.locator('summary', { hasText: 'Источники и файлы' }).click();
      await page.getByText(/Файлы Wiki · 15 из 17/).waitFor();
      await page.getByText(/Qwen3 4B Instruct · настроена на компьютере с ботом/).waitFor();
      await page.getByText(/E5 small · локальный поиск по смыслу/).waitFor();
      await page.locator('summary', { hasText: 'Файлы и ссылки' }).click();
    };
    await openLibrary();
    await page.locator('input[name="document"]').setInputFiles({
      name: 'проба.txt', mimeType: 'text/plain', buffer: Buffer.from('personal fixture'),
    });
    await button('Добавить в поиск').click();
    await page.getByText(/Материал доступен в поиске/).waitFor();
    await button('Спросить по файлу').click();
    assert.match(await input.inputValue(), /проба.txt/);
    await button('Получить ответ').click();
    await page.getByText('Цитата из моей работы', {exact: true}).waitFor();
    await page.getByText('По данным источников · поиск по смыслу E5', {exact: true}).waitFor();
    assert.doesNotMatch(await page.getByRole('log').innerText(), /[$]0|USD|OpenAI/);
    assert.equal(questions.at(-1).course, 'cpp');
    await page.locator('summary', {hasText: 'Прочитать страницу 1'}).click();
    await page.getByText('Полный текст первой страницы.', {exact: true}).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    await button('Новый разговор').click();
    await openLibrary();
    await button('Удалить из базы').click();
    assert.equal(personal.length, 1);
    await button('Подтвердить удаление').click();
    await button('Спросить по файлу').waitFor({state: 'detached'});
    assert.equal(personal.length, 0);
    await page.locator('input[name="share"]').fill('https://drive.google.com/drive/folders/demo12345');
    await button('Добавить в поиск').click();
    await page.getByText(/Выбери файл из папки/).waitFor();
    assert.equal(personal.length, 0);
    await page.getByLabel('Файл из Google Drive').selectOption({label: 'Lecture 2'});
    await button('Добавить в поиск').click();
    await page.getByText('Lecture 2', {exact: true}).waitFor();
    assert.equal(personal.length, 1);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));

    await button('Сегодня').click();
    await button('Начать подготовку').click();
    await page.getByText('Журнал попыток', { exact: true }).click();
    const history = page.locator('details p.student-text');
    await history.nth(1).waitFor();
    assert.deepEqual((await history.allTextContents()).map(t => t.split(' · ')), [
      ['01.12.2026', 'Освоено', 'Последняя попытка', 'Повторить 04.12.2026'],
      ['30.11.2026', 'Нужна практика', 'Первая попытка', 'Повторить 01.12.2026'],
    ]);

    await button('Входящие').click();
    const manual = page.locator('form').filter({ has: button('Сохранить вручную') });
    await manual.getByLabel('Название', { exact: true }).fill('Задача');
    await manual.getByLabel('Предмет', { exact: true }).fill('C++');
    await button('Сохранить вручную').click();
    await manual.getByRole('status').filter({ hasText: /fetch/i }).waitFor();
    await button('Сохранить вручную').click();
    await page.getByRole('heading', { name: 'Сегодня', exact: true }).waitFor();
    assert.equal(writes.length, 2);
    assert.deepEqual(writes[1], writes[0]);
    assert.match(writes[0].request_id, /^[\da-f-]{36}$/);

    // The same calendar date must drive both views, including across New Year in Moscow.
    await page.clock.setFixedTime(new Date('2026-12-30T22:30:00Z'));
    const dated = [
      { ...item, title: 'Стек', deadline: '2026-12-31', bucket: 'today' },
      { ...item, id: 'b', title: 'Очередь', deadline: '2026-12-31T21:15:00Z' },
      { ...item, id: 'c', title: 'Графы', subject: 'Дискретная математика', deadline: '2027-01-01' },
      { ...item, id: 'd', title: 'Сдано', deadline: '2027-01-01', bucket: 'done' },
    ];
    await page.route('**/api/agenda', route => route.fulfill({ json: { items: dated, changes: [], group: '262-1' } }));
    await page.setViewportSize({ width: 1366, height: 800 });
    await page.reload();
    const weekly = page.locator('.chart-day[data-day="2027-01-01"]');
    assert.equal(await weekly.locator('.week-count').textContent(), '2');
    assert.equal(await page.locator('.chart-day[aria-current]').getAttribute('data-day'), '2026-12-31');
    await button('Следующий месяц').click();
    const dateCell = page.locator('.calendar-days [data-day="2027-01-01"]');
    await dateCell.click();
    assert.equal(await weekly.getAttribute('aria-pressed'), 'true');
    const visible = page.locator('.agenda-card:visible h2');
    assert.deepEqual(await visible.allTextContents(), ['Очередь', 'Графы']);
    await page.locator('.subject-choices button').filter({ hasText: 'C++' }).click();
    assert.deepEqual(await visible.allTextContents(), ['Очередь']);
    await page.locator('[data-key="today"]').click();
    assert.equal(await visible.count(), 0);
    await button('Сбросить статус').click();
    await weekly.click();
    assert.equal(await dateCell.getAttribute('aria-pressed'), 'false');
    assert.deepEqual(await visible.allTextContents(), ['Стек', 'Очередь', 'Сдано']);
    await page.setViewportSize({ width: 320, height: 700 });
    await page.locator('.subject-choices:not([open])').waitFor();
    await button('Календарь на месяц').click();
    await dateCell.click();
    assert.deepEqual(await visible.allTextContents(), ['Очередь']);
    await button('Сбросить дату').click();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    assert.deepEqual(errors, []);
    console.log('Passed: deadlines, file upload, Drive preview, document QA, removal, local model status, materials, journal, retry, chat follow-ups, course and item context, navigation, expiry, late replies, calendar and agenda filters.');
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
