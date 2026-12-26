// End-to-end self-contained sample, including the user-visible downloads.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs/promises');
const { execFileSync } = require('node:child_process');
const { chromium } = require('playwright');

async function run() {
  const html = execFileSync(process.execPath, [path.join(__dirname, '../miniapp/preview.cjs')], {
    encoding: 'utf8', maxBuffer: 8 * 1024 * 1024,
  });
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 1340, height: 900 } });
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      if (route.request().url() === 'https://preview.test/') return route.fulfill({ contentType: 'text/html', body: html });
      errors.push('External request');
      return route.abort();
    });
    const button = name => page.getByRole('button', { name, exact: true });
    const tab = name => page.getByRole('tab', { name, exact: true });
    const go = async name => {
      await tab(name).click();
      await page.locator('.lr-layer[aria-selected="true"]').filter({ hasText: name }).waitFor();
    };
    const download = async pattern => {
      const [file] = await Promise.all([page.waitForEvent('download'),
        page.getByRole('dialog').getByRole('button', { name: pattern }).click()]);
      const data = await fs.readFile(await file.path());
      await file.delete();
      return data;
    };
    await page.goto('https://preview.test/');
    await page.locator('#studio-rail [data-view="graph"]').click();
    await tab('Исходники').waitFor();
    assert.equal(await page.getByRole('tab').count(), 3);
    await page.locator('.lr-map canvas[data-nodes="8"]').waitFor();
    await button('Экспорт в Obsidian').click();
    const zip = await download(/Скачать ZIP/);
    assert.equal(zip.readUInt16LE(zip.length - 12), 8);
    await button('Список узлов').click();
    await page.locator('.lr-result').filter({ hasText: 'Определители' }).click();
    await button('Скачать .md').click();
    const original = await download(/Скачать .md/);
    assert.ok(original.toString().includes('$$\\det A'));
    await button('Заметка ИИ').click();
    await page.locator('.lr-abstract math').first().waitFor();
    await button('Скачать .md').click();
    assert.ok((await download(/Скачать .md/)).toString().includes('$$\\det A'));
    await button('Экспорт в Obsidian').click();
    const notes = await download(/Скачать ZIP/);
    assert.equal(notes.readUInt16LE(notes.length - 12), 8);
    assert.notDeepEqual(zip, notes);
    await button('Карточки').click();
    await button('Показать ответ').click();
    await page.locator('.lr-flash-back math').first().waitFor();
    await page.keyboard.press('3');
    await page.locator('.lr-deck-count').last().filter({hasText:'1'}).waitFor();
    await button('Закрыть').click();
    await go('RoadMap');
    await page.locator('.lr-step').nth(1).waitFor();
    const progress = page.locator('.lr-route progress');
    const goal = page.getByLabel('Цель подготовки');
    assert.equal(await goal.inputValue(), 'topic-derivative');
    await button('Отметить пройденным · Пределы').click();
    await go('Исходники');
    await go('RoadMap');
    assert.equal(await progress.getAttribute('value'), '1');
    await goal.selectOption('reading:calculus:0');
    assert.equal(await page.locator('.lr-step').count(), 3);
    await button('Открыть файл').first().click();
    await page.locator('#content[data-view=materials][aria-busy=false]').waitFor();
    await page.locator('#studio-tabs').getByText('Граф знаний').click();
    await page.locator('.lr-route').waitFor();
    assert.equal(await goal.inputValue(), 'reading:calculus:0');
    for (const width of [320,390,800,1024]) {
      await page.setViewportSize({ width, height: 790 });
      for (const name of ['Исходники','Заметки ИИ','RoadMap']) {
        await go(name);
        assert.ok(await page.locator('.lr-layer-bar').evaluate(el => el.scrollWidth <= el.clientWidth));
      }
    }
    assert.deepEqual(errors, []);
    console.log('Passed both graph exports, LaTeX, cards, RoadMap, navigation and narrow layouts.');
  } finally { await browser.close(); }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
