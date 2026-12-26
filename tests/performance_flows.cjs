// Local browser fixture. Run with Playwright and optional CHROME_EXECUTABLE.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const fixture = '<!doctype html><html lang="ru"><meta charset="utf-8">' +
  '<meta name="viewport" content="width=device-width, initial-scale=1">' +
  '<link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/performance.css">' +
  '<main style="width:calc(100% - 2rem)"></main><script src="/fixture.js" type="module"></script></html>';
const script = `
import { mountSimulator, mountAnalytics } from '/performance.js';
import { performanceDemo } from '/demo.js';
const root = document.querySelector('main');
const today = '2026-12-26';
const day = n => new Date(Date.parse(today) + 86400000 * n).toISOString().slice(0, 10);
const courses = { cpp: 'Программирование на C++', calculus: 'Математический анализ', english: 'Английский язык' };
const items = [{ id: 'one', course: 'cpp', subject: courses.cpp, deadline: today, completed_at: today }];
const state = {
  focusSessions: [{ item_id: 'one', started_at: today, ended_at: today, seconds: 900 }],
  scheduleEvents: [{ item_id: 'one', start: today + 'T09:00+03:00', end: today + 'T09:45+03:00' }],
};
const demo = performanceDemo({ items, courses, day, today, state });
function element(tag, cls = '', text = '') {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}
function button(label, action, cls) {
  const node = element('button', cls, label);
  node.addEventListener('click', action);
  return node;
}
async function api(url, opts) {
  const parsed = new URL(url, location.href);
  if (window.failure) {
    const status = window.failure;
    window.failure = null;
    throw Object.assign(new Error('Ошибка пересчёта'), { status });
  }
  if (opts.body?.scores?.exam === '1') await new Promise(resolve => setTimeout(resolve, 600));
  return demo(parsed.pathname, opts.body, parsed.searchParams);
}
let current;
async function go(view, params = {}) {
  current?.abort();
  current = new AbortController();
  root.replaceChildren();
  const mount = view === 'analytics' ? mountAnalytics : mountSimulator;
  await mount({ root, api, go, params, element, button, signal: current.signal });
}
await go('simulator');
`;

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 1340, height: 970 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      assert.equal(url.origin, 'https://fixture.test');
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: fixture });
      if (url.pathname === '/fixture.js') return route.fulfill({ contentType: 'text/javascript', body: script });
      const asset = url.pathname === '/demo.js' ? 'demo/performance.js' : 'public' + url.pathname;
      return route.fulfill({ path: path.resolve(__dirname, '../miniapp', asset) });
    });
    const checkWidths = async () => {
      for (const width of [320, 375, 640, 760, 1024, 1340]) {
        await page.setViewportSize({ width, height: 970 });
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
        assert.equal(overflow, 0, 'Viewport ' + width + ' overflows');
      }
    };
    const capture = async name => {
      if (process.env.PERFORMANCE_SCREENSHOT_DIR) {
        await page.screenshot({ fullPage: true,
          path: path.join(process.env.PERFORMANCE_SCREENSHOT_DIR, 'performance-' + name + '.png') });
      }
    };
    await page.goto('https://fixture.test/');
    await page.getByText('Достаточно 6,34').waitFor();
    await checkWidths();
    await capture('simulator');
    const exam = page.getByLabel('Экзамен · балл');
    await exam.fill('1');
    await page.waitForTimeout(170);
    await exam.fill('8');
    await page.getByText('Цель достигнута при этих условиях').waitFor();
    await page.waitForTimeout(600);
    assert.equal(await exam.inputValue(), '8');
    await page.getByLabel('Экзамен · ползунок').press('End');
    await page.locator('.pf-primary strong').getByText('9,1').waitFor();
    await page.getByLabel('Экзамен · вернуть исходный балл').click();
    await page.getByText('Достаточно 6,34').waitFor();
    await page.getByLabel('Формула').selectOption('personal');
    await page.getByText('Изменить состав и веса работ').click();
    await page.getByLabel('Вес в процентах').first().fill('50');
    await page.getByText('Применить веса').click();
    await page.getByText(/на 100% в сумме/).waitFor();
    await page.getByText('Добавить работу').click();
    await page.getByLabel('Название работы').last().fill('Курсовой проект');
    await page.getByLabel('Вес в процентах').last().fill('10');
    await page.getByText('Применить веса').click();
    await page.getByLabel('Курсовой проект · балл').waitFor();
    await page.getByText('Применить вариант').first().click();
    await page.getByText('Цель достигнута при этих условиях').waitFor();
    await page.getByRole('button', { name: 'Аналитика' }).click();
    await page.locator('.pf-days button').first().waitFor();
    await checkWidths();
    await capture('analytics');
    await page.setViewportSize({ width: 320, height: 820 });
    await capture('analytics-small');
    assert.equal(await page.locator('.pf-days button').count(), 90);
    await page.getByLabel('Выборка').selectOption('cohort');
    await page.getByText('26 из 186', { exact: true }).first().waitFor();
    const active = page.locator('.pf-days [aria-pressed=true]');
    await active.press('ArrowLeft');
    assert.match(await active.getAttribute('aria-label'), /19\.12\.2026/);
    await page.getByLabel('Период').selectOption('module2');
    await page.locator('.pf-days button').nth(60).waitFor();
    assert.equal(await page.locator('.pf-days button').count(), 61);
    const dates = page.locator('input[type=date]');
    await dates.first().fill('2026-12-26');
    await dates.last().fill('2026-12-26');
    await page.getByText('Показать', { exact: true }).click();
    await page.getByText('По плану · 45 мин').waitFor();
    assert.equal(await page.locator('.pf-days button').count(), 1);
    assert.match(await active.getAttribute('aria-label'), /Выполнено 1.*Сеансы 1.*15 мин/);
    await page.getByText('Открыть в симуляторе').click();
    await page.getByLabel('Экзамен · балл').waitFor();
    await capture('simulator-small');
    await page.evaluate(() => { window.failure = 503; });
    await exam.fill('9');
    await page.getByRole('button', { name: 'Повторить' }).waitFor();
    assert.equal(await page.locator('.pf-stat').count(), 0);
    await page.getByRole('button', { name: 'Повторить' }).click();
    await page.getByText('Цель достигнута при этих условиях').waitFor();
    await page.evaluate(() => { window.failure = 401; });
    await exam.fill('5');
    await page.getByText(/Срок входа истёк/).waitFor();
    assert.equal(await page.locator('.pf-work').count(), 0);
    assert.deepEqual(errors, []);
    console.log('Performance browser checks passed');
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
