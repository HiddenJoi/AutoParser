// Standalone build modes, the default public configuration and the review clock.
const { chromium } = require('playwright');
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const fs = require('node:fs/promises');
const os = require('node:os');

async function run() {
  const { apiBaseUrl } = await import('../miniapp/public/config.js');
  assert.equal(apiBaseUrl, '');
  const build = (...args) => execFileSync(process.execPath, [path.join(__dirname, '../miniapp/preview.cjs'), ...args],
    { encoding:'utf8', maxBuffer:12 * 1024 * 1024 });
  const input = JSON.parse(build('--graph-input'));
  const keys = new Set(input.nodes.map(r => r.kind + ':' + r.id));
  assert.equal(keys.size, input.nodes.length);
  for (const edge of input.edges) {
    assert.ok(keys.has(edge.from_kind + ':' + edge.from_id));
    assert.ok(keys.has(edge.kind + ':' + edge.target_id));
  }
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'autoparser-mock-'));
  const sample = path.join(temp, 'graph.html');
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    build(sample, '--graph');
    const page = await browser.newPage({ viewport: {width: 390, height: 844} });
    const target = pathToFileURL(sample).href;
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/*', route => {
      if (route.request().url() === target) return route.continue();
      errors.push('Unexpected request');
      return route.abort();
    });
    const button = name => page.getByRole('button', {name, exact:true});
    const clock = new Date('2027-01-03T11:00:00+03:00');
    await page.clock.setFixedTime(clock);
    await page.goto(target);
    await page.locator('.lr-map canvas').waitFor();
    await button('Флэш-карточки').click();
    const subject = page.getByLabel('Предмет карточек');
    await subject.selectOption('linear');
    const count = page.locator('.lr-deck-count strong');
    const initial = Number(await count.first().innerText());
    assert.ok(initial >= 2);
    const question = await page.locator('.lr-flash-face').innerText();
    await button('Показать ответ').click();
    await page.locator('.lr-ratings button').first().click();
    await page.waitForFunction(n => document.querySelector('.lr-deck-count strong')?.textContent === String(n),
      initial - 1);
    assert.notEqual(await page.locator('.lr-flash-face').innerText(), question);
    await button('Закрыть').click();
    await page.clock.setFixedTime(new Date(clock.getTime() + 61000));
    await button('Флэш-карточки').click();
    await subject.selectOption('linear');
    assert.equal(await count.nth(1).innerText(), '1');
    assert.equal(await page.locator('.lr-flash-face').innerText(), question);
    await button('Показать ответ').click();
    await page.locator('.lr-ratings button').last().click();
    await page.locator('.lr-deck-count').last().filter({hasText:'1'}).waitFor();
    assert.equal(await count.nth(1).innerText(), '0');
    await button('Закрыть').click();
    await page.getByRole('tab', {name:'RoadMap'}).click();
    await page.locator('.lr-route .lr-study-link').filter({hasText:'Домашняя работа'}).first().click();
    await page.locator('.focus-clock').waitFor();
    await button('Конспект рядом').click();
    assert.equal(await button('Конспект рядом').getAttribute('aria-pressed'), 'false');
    await button('Начать работу').click();
    await button('Пауза').click();
    page.once('dialog', d => d.dismiss());
    await button('Сбросить').click();
    await button('Продолжить').waitFor();
    page.once('dialog', d => d.accept());
    await button('Сбросить').click();
    await button('Начать работу').waitFor();
    await button('Выполнено').click();
    await button('Открыть снова').click();
    await button('Выполнено').waitFor();
    await button('В графе').click();
    await page.locator('.lr-inspector h2').filter({hasText: 'Пределы'}).waitFor();
    build(sample);
    await page.reload();
    await page.locator('.daily-brief').getByText(/В плане/).waitFor();
    const lab = page.locator('.agenda-card').filter({hasText:'Лабораторная № 4'});
    await lab.locator('.brief-options summary').click();
    await lab.getByRole('button', {name:'Влияние на оценку'}).click();
    await page.getByText('Итог уже опубликован.', {exact:true}).waitFor();
    await page.getByRole('dialog').getByLabel('Период').selectOption('Семестр 1');
    await page.getByLabel('Компонент формулы').selectOption('lab');
    await button('Связать с оценкой').click();
    await lab.locator('.brief-ok').filter({hasText:'Итог лабораторных'}).waitFor();
    await button('Спросить').click();
    await button('План на два часа').click();
    await button('Проверить план на сегодня · 120 мин').click();
    await page.getByRole('dialog').getByText(/Сегодня · до 2 ч работы/).waitFor();
    assert.equal(await page.evaluate(() => document.body.scrollWidth), 390);
    assert.deepEqual(errors, []);
    console.log('Passed standalone graph, clock-based reviews, focus discard and reopen.');
  } finally {
    await browser.close();
    await fs.rm(sample, {force:true});
    await fs.rmdir(temp);
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
