// Real owner-authenticated routes with synthetic records. No model or Telegram access.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const { chromium } = require('playwright');

async function run() {
  const proc = spawn(process.env.PYTHON || 'python', ['-B', '-u', 'tests/studio_server.py', '--agenda'],
    { windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'] });
  const reader = createInterface({ input: proc.stdout });
  const stopped = new Promise(resolve => proc.once('close', resolve));
  const fixture = new Promise((resolve, reject) => {
    reader.once('line', line => resolve(JSON.parse(line)));
    proc.once('error', reject);
    proc.once('close', () => reject(Error('Fixture closed')));
  });
  let browser, page;
  const errors = [];
  try {
    const { server, origin, fixture: initData } = await fixture;
    browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
    page = await browser.newPage({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(15000);
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin === 'https://telegram.org') return route.fulfill({ contentType: 'text/javascript',
        body: 'window.Telegram={WebApp:{initData:' + JSON.stringify(initData) + ',ready(){},expand(){}}};' });
      assert.equal(url.origin, origin);
      const response = await page.request.fetch(new URL(url.pathname + url.search, server).href, {
        method: req.method(), data: req.postDataBuffer() || undefined,
        headers: Object.fromEntries(Object.entries(req.headers()).filter(([k]) => ['authorization','origin','content-type'].includes(k))),
      });
      if (!response.ok()) errors.push(url.pathname + ' ' + response.status());
      await route.fulfill({ response });
    });
    const button = name => page.getByRole('button', { name, exact: true });
    const dialog = page.getByRole('dialog');
    const card = page.locator('.agenda-card').filter({ hasText: 'Лабораторная № 3' });
    await page.goto(origin);
    await page.locator('.daily-brief').getByText(/В плане/).waitFor();
    assert.equal(await card.count(), 2);
    assert.equal(await page.locator('.daily-brief h2').innerText(), 'Предел последовательности');
    await button('Уточнить срок').click();
    await page.locator('input[name=due_time]').fill('23:59');
    await button('Сохранить вручную').click();
    await page.locator('.daily-brief').getByText(/В плане/).waitFor();
    assert.match(await page.locator('.agenda-card').filter({ hasText: 'Предел последовательности' })
      .locator('.deadline').innerText(), /23:59/);
    if (process.env.AGENDA_SHOT) await page.screenshot({path: process.env.AGENDA_SHOT + '-wide.png'});
    await button('Состояние источников').click();
    await dialog.getByText('SmartLMS', {exact:true}).waitFor();
    await dialog.getByRole('button', {name:'Закрыть'}).click();
    await page.setViewportSize({width: 320, height: 820});
    if (process.env.AGENDA_SHOT) await page.screenshot({path: process.env.AGENDA_SHOT + '-small.png'});
    assert.equal(await page.evaluate(() => document.body.scrollWidth), 320);
    await button('Возможный дубль · Лабораторная № 3').click();
    assert(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth));
    await button('Объединить · первая основная').click();
    await card.locator('summary').filter({hasText:'Связанные задания'}).click();
    assert.equal(await card.count(), 1);
    await button('Влияние на оценку').click();
    await dialog.getByLabel('Компонент формулы').selectOption('lab');
    await dialog.getByLabel('Обязательно для сдачи').check();
    await button('Связать с оценкой').click();
    await card.locator('.brief-ok').filter({hasText:'+2.5'}).waitFor();
    await card.locator('summary').click();
    await button('История · hse:smartlms').click();
    await card.getByText('Изменений пока нет.').waitFor();
    await button('Разделить').click();
    await button('Подтвердить разделение').click();
    await card.nth(1).waitFor();
    await button('План на неделю').click();
    await dialog.getByText('Свободное окно', { exact:true }).waitFor();
    await dialog.getByRole('button', {name:'Закрыть'}).click();
    await button('Спросить').click();
    await button('По учёбе').click();
    await page.getByLabel('Вопрос', { exact:true }).fill('Пропустил три дня. Что наверстать за два часа?');
    await button('Получить ответ').click();
    await button('Проверить план на сегодня · 120 мин').click();
    await dialog.getByText(/Сегодня · до 2 ч работы/).waitFor();
    await page.reload();
    await card.first().locator('summary').click();
    await card.first().getByRole('button', {name:'Подобрать материалы'}).click();
    await button('Получить ответ').click();
    // The local encoder can return 202 during cold start. Wait for the final graph response.
    const graph = page.waitForResponse(response =>
      response.url().includes('/api/graph-ai?kind=material') && response.status() !== 202, { timeout: 45000 });
    await button('По тому же предмету · Структуры данных').click();
    await page.locator('.desk-reader h2').filter({ hasText: 'Структуры данных' }).waitFor();
    assert.equal((await graph).status(), 200);
    assert.deepEqual(errors, []);
    console.log('Passed daily agenda, source health, merge/split, grade links, manual planning and study actions.');
  } catch (e) {
    if (page) console.error(errors, (await page.locator('body').innerText()).slice(0,1600));
    throw e;
  } finally {
    if (page) await page.unrouteAll({ behavior: 'wait' });
    if (browser) await browser.close();
    proc.stdin.end('\n');
    await stopped;
  }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
