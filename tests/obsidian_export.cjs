// Run node tests/obsidian_export.cjs with Playwright and optionally CHROME_EXECUTABLE.
// All inputs are synthetic. Chromium runs the inlined module without a server or API.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { crc32 } = require('node:zlib');
const { chromium } = require('playwright');

const decoder = new TextDecoder('utf-8', { fatal: true });
function readZip(data) {
  const end = data.length - 22;
  const u32 = n => data.readUInt32LE(n);
  const u16 = n => data.readUInt16LE(n);
  assert.equal(u32(end), 0x06054b50);
  const count = u16(end + 10);
  assert.equal(u16(end + 8), count);
  const start = u32(end + 16);
  assert.equal(start + u32(end + 12), end);
  const files = new Map(), names = new Set();
  let index = start;
  let next = 0;
  for (let i = 0; i < count; i++) {
    assert.equal(u32(index), 0x02014b50);
    const local = u32(index + 42);
    assert.equal(local, next);
    assert.equal(u32(local), 0x04034b50);
    const size = u32(index + 20);
    const width = u16(index + 28);
    assert.equal(u16(index + 8), 0x0800);
    assert.equal(u16(local + 6), 0x0800);
    assert.equal(u16(index + 10), 0);
    assert.equal(u16(local + 8), 0);
    assert.equal(u32(index + 24), size);
    assert.equal(u32(local + 18), size);
    assert.equal(u32(local + 22), size);
    assert.equal(u16(local + 26), width);
    const name = decoder.decode(data.subarray(index + 46, index + 46 + width));
    assert.equal(decoder.decode(data.subarray(local + 30, local + 30 + width)), name);
    assert.ok(name.endsWith('.md'));
    assert.ok(Buffer.byteLength(name) < 255);
    assert.doesNotMatch(name, /^[ .]|[<>:"/\\|?*#^[\]]|^CON\./iu);
    assert.ok(!names.has(name.normalize('NFKC').toLowerCase()), name + ' collides');
    names.add(name.normalize('NFKC').toLowerCase());
    const from = local + 30 + width + u16(local + 28);
    next = from + size;
    const bytes = data.subarray(from, next);
    assert.equal(u32(index + 16), crc32(bytes), name);
    assert.equal(u32(local + 14), crc32(bytes), name);
    files.set(name.slice(0, -3), decoder.decode(bytes));
    index += 46 + width + u16(index + 30) + u16(index + 32);
  }
  assert.equal(index, end);
  assert.equal(next, start);
  assert.equal(files.size, count);
  return files;
}

function properties(text) {
  const frontmatter = text.match(/^---\n([\s\S]*?)\n---\n/);
  assert.ok(frontmatter);
  return Object.fromEntries(frontmatter[1].split('\n').map(line => {
    const cut = line.indexOf(': ');
    assert.ok(cut > 0);
    return [line.slice(0, cut), JSON.parse(line.slice(cut + 2))];
  }));
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE });
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    page.setDefaultTimeout(15000);
    const attempts = [], downloads = [], errors = [];
    await page.route('**/*', route => {
      attempts.push(route.request().url());
      return route.abort();
    });
    page.on('download', file => downloads.push(file.suggestedFilename()));
    page.on('pageerror', err => errors.push(err.message));
    const source = readFileSync(join(__dirname, '../miniapp/public/obsidian.js'), 'utf8');
    assert.doesNotMatch(source, /^import\s/m);
    const script = source.replace(/^export async function exportObsidian/m, 'async function exportObsidian');
    await page.setContent('<!doctype html><meta charset="utf-8"><body><script type="module">' + script +
      '\nwindow.exportObsidian = exportObsidian;</script></body>');
    await page.waitForFunction(() => typeof window.exportObsidian === 'function');
    await page.evaluate(() => {
      window.runExport = async ({ only, fault, reverse = false }) => {
        const shader = 'Глава '.repeat(90) + '⚡';
        const rows = [
          { kind: 'document', id: 'pdf', title: 'Пределы', course: 'calc', pages: 3 },
          { kind: 'material', id: 'a/b?', title: 'пределы', course: 'calc' },
          { kind: 'digest', id: 'notes', title: 'Разбор #1 · [связь] | лимит', source_kind: 'document',
            source_id: 'pdf', source_title: 'Пределы', body: 'Условие\n\n$$\n\\lim_{x\\to 0} x=0\n$$', page: 1 },
          { kind: 'digest', id: 'other', title: 'CON.md', source_kind: 'document',
            source_id: 'hidden', source_title: 'Первоисточник', body: 'Полный конспект' },
          { kind: 'material', id: 'a', title: '../Лекция: "А" <?> \\тест' },
          { kind: 'material', id: 'b', title: '../Лекция: "А" <?> \\тест' },
          { kind: 'material', id: 'big', title: shader + '1' },
          { kind: 'material', id: 'long', title: shader + '2' },
        ];
        const edges = [
          { a: 'document:pdf', b: 'material:a/b?', ai: {} },
          { b: 'document:pdf', a: 'material:a/b?' },
          { a: 'digest:notes', b: 'document:pdf' },
          { a: 'material:a/b?', b: 'material:b', ai: { score: 0.9 } },
          { a: 'material:b', b: 'material:b' },
          { a: 'material:b', b: 'material:outside' },
        ];
        const tags = new Map([['document:pdf', ['#Пределы', 'пределы', 'Мат_анализ/Неделя 1', 'C++', '2026']
          .map(tag => ({ tag }))]]);
        const controller = new AbortController();
        const calls = [], progress = [];
        const api = async (path, { signal }) => {
          if (signal !== controller.signal || !path.startsWith('/api/workspace/read/')) throw new Error('Bad request');
          calls.push(path);
          const url = new URL(path, 'https://fixture.invalid');
          const id = decodeURIComponent(url.pathname.split('/').at(-1));
          const current = rows.find(row => row.id === id);
          if (!current) throw new Error('Unexpected id ' + id);
          if (fault === 'unavailable' && id === 'a/b?') throw new Error('Материал удалён.');
          if (current.kind === 'material') {
            const body = id === 'big' ? 'Проверка длинного оригинала\n'.repeat(65000) + 'ДО КОНЦА' :
              'Текст ' + id + ' с формулой $x^2 + \\sqrt{x}$\n![рисунок](https://fixture.invalid/image)';
            return { ...current, body: fault === 'empty' ? '' : body, url: 'https://login:password@fixture.invalid/private' };
          }
          const offset = Number(url.searchParams.get('offset'));
          const pages = [
            { filename: 'C:\\private-folder\\Лекция.pdf', page: 1, text: 'Текст первой страницы' },
            { filename: 'C:\\private-folder\\Лекция.pdf', page: 1, text: 'Окончание первой страницы' },
            { filename: 'C:\\private-folder\\Лекция.pdf', page: 2, text: 'Текст второй страницы' },
            { filename: 'Приложение.pdf', page: 1, text: 'Последняя часть' },
          ];
          if (fault === 'abort-during') controller.abort();
          const next = fault === 'cycle' ? offset : fault === 'gap' ? offset + 5 :
            fault === 'partial' ? null : offset === 0 ? 1 : offset === 1 ? 3 : null;
          return { ...current, checked: offset && fault === 'changed' ? 'stamp-2' : 'stamp-1',
            url: 'https://fixture.invalid/doc?id=7&access_token=SECRET#session', next,
            offset: fault === 'offset' ? offset + 1 : offset,
            passages: pages.slice(offset, offset === 1 ? 3 : offset + 1) };
        };
        if (fault === 'abort-before') controller.abort();
        const nodes = fault === 'large' ? Array(65535).fill(rows[0]) : reverse ? rows.reverse() : rows;
        try {
          const result = await window.exportObsidian({ nodes, edges, tags, only, api, signal: controller.signal,
            courses: { calc: 'Математический анализ' }, onProgress(done, all) {
              progress.push([done, all]);
              if (done === all && fault === 'abort-last') controller.abort();
            } });
          return { result, calls, progress };
        } catch (error) {
          return { name: error.name, error: error.message, calls, progress };
        }
      };
    });

    async function download(args = {}) {
      const expected = page.waitForEvent('download');
      const info = await page.evaluate(options => window.runExport(options), args);
      assert.ok(!info.error, info.error);
      const file = await expected;
      const chunks = [];
      for await (const chunk of await file.createReadStream()) chunks.push(chunk);
      const bytes = Buffer.concat(chunks);
      assert.equal(file.suggestedFilename(), info.result.filename);
      assert.equal(bytes.length, info.result.bytes);
      await file.delete();
      return { bytes, ...info };
    }

    const zip = await download();
    assert.match(zip.result.filename, /\.zip$/);
    assert.equal(zip.result.count, 8);
    assert.deepEqual(zip.progress, Array.from({ length: 9 }, (_, i) => [i, 8]));
    assert.deepEqual(zip.calls.filter(path => path.includes('/document/')), [0, 1, 3].map(offset =>
      '/api/workspace/read/document/pdf?offset=' + offset));
    assert.equal(zip.calls.length, 8);
    assert.ok(zip.calls.includes('/api/workspace/read/material/a%2Fb%3F'));
    const files = readZip(zip.bytes);
    assert.equal(files.size, 8);
    for (const [name, text] of files) {
      const { aliases, tags } = properties(text);
      assert.ok(aliases[0] && Array.isArray(tags));
      assert.doesNotMatch(text, /SECRET|private-folder|login:password|access_token/);
      const links = [...text.matchAll(/\[\[([^\]|]+)(?:\|[^\]]*)?]]/g)].map(row => row[1]);
      assert.equal(new Set(links).size, links.length);
      for (const target of links) assert.ok(files.has(target) && name !== target, target);
    }
    const document = [...files.values()].find(text => properties(text).type === 'Документ');
    assert.equal(properties(document).course, 'Математический анализ');
    assert.deepEqual(properties(document).tags, ['Пределы', 'Мат_анализ/Неделя-1', 'Cpp', 'тема/2026']);
    assert.equal(properties(document).source, 'https://fixture.invalid/doc?id=7');
    assert.equal(document.match(/Лекция\.pdf · Страница 1/g).length, 1);
    assert.match(document, /Текст первой страницы\nОкончание первой страницы/);
    assert.match(document, /Текст второй страницы[\s\S]+Приложение\.pdf · Страница 1[\s\S]+Последняя часть/);
    assert.ok([...files.values()].some(text => text.includes('ДО КОНЦА') && text.length > 1500000));
    const article = [...files.values()].find(text => text.includes('Текст a/b?'));
    assert.ok(article.includes('$x^2 + \\sqrt{x}$'));
    assert.match(article, /## Связи[\s\S]*## Похожие материалы/);
    const digest = [...files.values()].find(text => text.includes('Условие'));
    assert.ok(digest.includes('$$\n\\lim_{x\\to 0} x=0\n$$'));
    assert.equal(properties(digest).source_title, 'Пределы');
    assert.equal(properties(digest).page, 1);
    assert.match(digest, /Источник · \[\[Пределы — Документ\]\]/);

    const reversed = readZip((await download({ reverse: true })).bytes);
    assert.deepEqual(reversed, files);
    const one = await download({ only: 'material:a/b?' });
    assert.equal(one.result.count, 1);
    assert.equal(one.result.filename, 'пределы — Материал.md');
    assert.deepEqual(one.calls, ['/api/workspace/read/material/a%2Fb%3F']);
    assert.doesNotMatch(decoder.decode(one.bytes), /\[\[/);
    const note = await download({ only: 'digest:other' });
    assert.deepEqual(note.calls, []);
    assert.match(decoder.decode(note.bytes), /Первоисточник/);
    const before = downloads.length;
    for (const fault of ['cycle', 'offset', 'gap', 'partial', 'changed', 'empty', 'unavailable', 'large',
      'abort-before', 'abort-during', 'abort-last']) {
      const result = await page.evaluate(fault => window.runExport({ fault }), fault);
      assert.ok(result.error, fault);
      if (fault.startsWith('abort')) assert.equal(result.name, 'AbortError');
      if (fault === 'abort-before' || fault === 'large') assert.deepEqual(result.calls, []);
    }
    const absent = await page.evaluate(() => window.runExport({ only: 'digest:missing' }));
    assert.ok(absent.error);
    assert.equal(downloads.length, before);
    assert.deepEqual(errors, []);
    assert.deepEqual(attempts, []);
  } finally { await browser.close(); }
}

run().then(() => console.log('Obsidian graph export passed.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
