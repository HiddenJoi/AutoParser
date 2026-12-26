// Static file: no server, external requests or model. --live additionally checks the real local encoder.
const assert = require('node:assert/strict');
const { execFileSync, spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const { mkdtempSync, rmdirSync, unlinkSync, existsSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright');

const project = join(__dirname, '..');
async function exercise(browser, url, live) {
  const page = await browser.newPage({ viewport: { width: 1320, height: 880 }, serviceWorkers: 'block' });
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', e => { if (e.type() === 'error') errors.push(e.text().slice(0, 170)); });
  await page.route('**/*', route => {
    const target = route.request().url();
    if (target === url) return route.continue();
    errors.push('Unexpected request to ' + new URL(target).origin);
    return route.abort();
  });
  page.setDefaultTimeout(7500);
  const loaded = view => page.locator('#content[data-view="' + view + '"][aria-busy=false]').waitFor();
  const nav = async view => {
    await page.locator('#studio-rail [data-view="' + view + '"]').click();
    await loaded(view);
  };
  const button = name => page.getByRole('button', { name, exact: true });
  const label = name => page.getByLabel(name, { exact: true });
  try {
    await page.goto(url);
    await loaded('today');
    await button('План на неделю').click();
    await button('Подобрать окна в расписании').click();
    await loaded('schedule');
    await page.getByRole('dialog', { name: 'Подобрать время' }).waitFor();
    await page.keyboard.press('Escape');
    if (live) {
      const bad = await page.request.post(url, { data: { nodes: [], edges: [] } });
      assert.equal(bad.status(), 403, 'POST requires the loopback origin');
      assert.equal((await page.request.get(new URL('/api/agenda', url).href)).status(), 404);
    }
    await page.keyboard.press('Control+k');
    await page.locator('.studio-search').fill('линейная');
    await page.locator('.studio-result').filter({ hasText: 'Предмет' }).click();
    await loaded('today');
    assert(await page.locator('#studio-tabs').getByText('Линейная алгебра').isVisible());
    await nav('notes');
    await button('Новая заметка').click();
    await label('Название заметки').fill('Кратчайшие пути по Дейкстре');
    await label('Текст заметки').fill('## Графы\n\nАлгоритм Дейкстры. Кратчайшие пути и релаксация рёбер. $x^2$');
    await button('Рядом').click();
    await page.locator('.desk-render math').waitFor();
    await button('Закрепить').click();
    await page.keyboard.press('Control+s');
    await page.locator('.desk-save-status').filter({ hasText: 'Сохранено' }).waitFor();
    await page.locator('#studio-tabs').getByText('Кратчайшие пути по Дейкстре').waitFor();
    if (live) {
      const keyword = page.locator('.desk-keywords').getByRole('button', { name: '#кратчайшие пути', exact: true });
      await keyword.waitFor({ timeout: 50000 });
      await keyword.click();
      await loaded('graph');
    } else await nav('graph');
    await page.locator('.lr-ai').filter({ hasText: live ? 'E5 small · локально' : 'E5 small · пример' })
      .waitFor({ timeout: 50000 });
    if (live) {
      assert.equal(await label('Тег ИИ').inputValue(), 'кратчайшие пути');
      assert.equal(await page.locator('.lr-inspector h2').textContent(), 'Кратчайшие пути по Дейкстре');
      await button('Настройки графа').click();
      await label('Тег ИИ').selectOption('');
    }
    if (!live) {
      await button('Все узлы').click();
      await page.locator('.lr-expand[aria-pressed=true]').waitFor();
      await page.locator('.lr-ai').filter({ hasText: 'E5 small · пример' }).waitFor();
    }
    const map = page.locator('.lr-map canvas');
    assert(Number(await map.getAttribute('data-inferred')) > 0);
    assert.equal(Number(await map.getAttribute('data-nodes')), 28);
    await label('Поиск по графу').fill('Кратчайшие пути по Дейкстре');
    await button('Список узлов').click();
    await page.locator('.lr-result').filter({ hasText: 'Кратчайшие пути по Дейкстре' }).click();
    if (live) {
      await button('Скрыть тег кратчайшие пути').waitFor();
      assert(await page.locator('.lr-inspector').getByText(/ИИ · Сходство/).count() > 0);
      await button('Скрыть тег кратчайшие пути').click();
      await button('Скрытые · 1').click();
      await button('Вернуть').click();
      await button('Скрыть тег кратчайшие пути').waitFor();
    } else {
      assert.equal(await page.locator('.lr-inspector [aria-label^="Скрыть тег"]').count(), 0);
      assert.match(await page.locator('.lr-ai').textContent(), /27 из 28/);
    }
    await page.keyboard.press('Control+k');
    await page.locator('.studio-search').fill('двух милиционерах');
    await page.locator('.studio-result').filter({ hasText: 'Лекция 7.' }).click();
    await loaded('materials');
    assert.match(await page.locator('.desk-passage.is-match').textContent(), /Теорема о двух милиционерах/);
    await page.locator('.desk-directory summary').filter({ hasText: 'Файлы и ссылки' }).click();
    await page.locator('.desk-directory input[type=file]').setInputFiles({
      name: 'practice.md', mimeType: 'text/markdown', buffer: Buffer.from('Двоичные деревья поиска'),
    });
    await button('Добавить в поиск').click();
    await page.locator('.desk-reader h2').filter({ hasText: 'practice.md' }).waitFor();
    assert.match(await page.locator('.desk-passage').innerText(), /Двоичные деревья/);
    const [download] = await Promise.all([page.waitForEvent('download'), button('Скачать .txt').click()]);
    assert.match(download.suggestedFilename(), /\.txt$/);
    assert.match(require('node:fs').readFileSync(await download.path(), 'utf8'), /Двоичные деревья поиска/);
    await download.delete();
    await page.locator('.desk-directory summary').filter({ hasText: 'Файлы и ссылки' }).click();
    await page.locator('.document-list .card').filter({ hasText: 'practice.md' })
      .getByRole('button', { name: 'Удалить из базы' }).click();
    await button('Подтвердить удаление').click();
    await page.locator('.desk-reader h2').filter({ hasText: 'Лекция 7.' }).waitFor();
    await loaded('materials');
    assert.equal(await page.locator('.desk-entries').getByText('practice.md').count(), 0);
    await page.keyboard.press('Control+k');
    await page.locator('.studio-search').fill('#пределы');
    await page.keyboard.press('Enter');
    await loaded('graph');
    await page.locator('.lr-ai').filter({ hasText: 'Тегов' }).waitFor({ timeout: 30000 });
    assert.equal(await label('Поиск по графу').inputValue(), 'пределы');
    assert(await page.locator('.lr-result').count() >= 3);
    if (live) {
      await label('Поиск по графу').fill('');
      await button('Добавить тему').click();
      await label('Название темы').fill('Закон Ома');
      await page.getByRole('dialog').getByRole('button', { name: 'Сохранить' }).click();
      await page.locator('.lr-inspector h2').filter({ hasText: 'Закон Ома' }).waitFor();
      await nav('notes');
      await button('Новая заметка').click();
      await label('Название заметки').fill('Ohm’s law');
      await label('Текст заметки').fill('Electric current, voltage and resistance in electric circuits. I = U/R.');
      await page.keyboard.press('Control+s');
      await page.locator('.desk-keywords').getByRole('button', { name: '#закон ома', exact: true })
        .click({ timeout: 30000 });
      await loaded('graph');
      await page.locator('.lr-ai').filter({ hasText: 'Тегов' }).waitFor({ timeout: 30000 });
      assert.equal(await label('Тег ИИ').inputValue(), 'закон ома');
      assert.equal(await page.locator('.lr-result').count(), 2);
      assert.equal(Number(await map.getAttribute('data-inferred')), 1);
      await button('Список узлов').click();
      await page.locator('.lr-result').filter({ hasText: 'Закон Ома' }).click();
      await page.locator('.lr-inspector').getByText('Ohm’s law', { exact: true }).waitFor();
    }
    await page.keyboard.press('Alt+1');
    await loaded('schedule');
    await page.locator('#studio-rail [data-view="settings"]').click();
    await page.getByLabel('Предметы и статусы').uncheck();
    const assign = page.locator('.studio-key').filter({ hasText: 'Граф знаний' }).locator('button');
    await assign.click();
    await page.keyboard.press('Control+Shift+g');
    await page.keyboard.press('Escape');
    await page.reload();
    await loaded('today');
    assert(!await page.locator('.sidebar').isVisible());
    await page.keyboard.press('Control+Shift+g');
    await loaded('graph');
    await page.locator('.lr-ai').filter({ hasText: 'Тегов' }).waitFor({ timeout: 30000 });
    await page.setViewportSize({ width: 320, height: 760 });
    await button('Все разделы').click();
    await page.locator('.studio-result').filter({ hasText: 'Заметки' }).first().click();
    await loaded('notes');
    await page.locator('.desk-directory-title').click();
    assert.equal(await page.locator('.desk-entries').getByText('Кратчайшие пути по Дейкстре').count(), 0);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
    assert.deepEqual(errors, []);
    console.log('Passed ' + (live ? 'live local E5' : 'offline HTML') +
      ' demo, subjects, custom shortcut, panels, notes, graph, file upload and deletion.');
  } catch (error) {
    console.error((await page.locator('body').innerText()).slice(0, 1000), errors);
    throw error;
  } finally { await page.close(); }
}

async function run() {
  const dir = mkdtempSync(join(tmpdir(), 'autoparser-studio-'));
  const file = join(dir, 'preview.html');
  let browser, proc, stopped;
  try {
    execFileSync(process.execPath, ['miniapp/preview.cjs', file], { cwd: project, windowsHide: true });
    browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
    await exercise(browser, pathToFileURL(file).href, false);
    if (process.argv.includes('--live')) {
      proc = spawn(process.env.PYTHON || 'python', ['-B', '-u', 'tests/studio_server.py', '--preview'],
        { cwd: project, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'] });
      stopped = new Promise(resolve => proc.once('close', resolve));
      const reader = createInterface({ input: proc.stdout });
      const { server } = await new Promise((resolve, reject) => {
        reader.once('line', line => resolve(JSON.parse(line)));
        proc.once('error', reject);
        proc.once('close', code => reject(new Error('Preview did not start (' + code + ')')));
      });
      await exercise(browser, server, true);
    }
  } finally {
    if (proc) proc.stdin.end('\n');
    if (browser) await browser.close();
    if (stopped) await stopped;
    if (existsSync(file)) unlinkSync(file);
    rmdirSync(dir);
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
