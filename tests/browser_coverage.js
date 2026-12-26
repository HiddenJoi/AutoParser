// Run from the repository root with Node 24, Playwright and Istanbul on NODE_PATH.
// Source files stay untouched. Only the test server sees the temporary instrumented assets.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { createCoverageMap } = require('istanbul-lib-coverage');

const root = path.resolve(__dirname, '..');

function attach() {
  const { chromium } = require('playwright');
  const launch = chromium.launch.bind(chromium);
  const hits = createCoverageMap({});
  const processed = new WeakSet();
  const read = async target => {
    if (processed.has(target)) return;
    if (target.isClosed?.()) return;
    const entries = await target.evaluate(() => globalThis.__coverage__ || {});
    hits.merge(entries);
    processed.add(target);
  };
  function wrap(target, name, before) {
    const original = target[name].bind(target);
    target[name] = async (...args) => { await before(); return original(...args); };
  }
  const pages = new WeakSet();
  function track(page) {
    if (pages.has(page)) return page;
    pages.add(page);
    wrap(page, 'close', () => read(page));
    for (const name of ['goto', 'reload']) wrap(page, name, async () => {
      if (page.url() !== 'about:blank') await read(page);
      processed.delete(page);
    });
    return page;
  }
  async function collect(context) {
    for (const page of context.pages()) await read(page);
    for (const worker of context.serviceWorkers()) {
      try { await read(worker); } catch (error) {
        if (!/closed|destroyed/i.test(error.message)) throw error;
      }
    }
  }
  chromium.launch = async (...args) => {
    const browser = await launch(...args);
    const open = browser.newPage.bind(browser);
    browser.newPage = async (...args) => track(await open(...args));
    const create = browser.newContext.bind(browser);
    browser.newContext = async (...args) => {
      const context = await create(...args);
      context.on('page', track);
      wrap(context, 'close', () => collect(context));
      return context;
    };
    wrap(browser, 'close', async () => {
      for (const context of browser.contexts()) await collect(context);
    });
    return browser;
  };
  process.on('exit', () => {
    hits.merge(globalThis.__coverage__ || {});
    fs.writeFileSync(process.env.AUTOPARSER_COVERAGE_JS, JSON.stringify(hits));
  });
}

function run() {
  const { createInstrumenter } = require('istanbul-lib-instrument');
  const report = require('istanbul-lib-report');
  const reports = require('istanbul-reports');
  const project = fs.mkdtempSync(path.join(os.tmpdir(), 'autoparser-js-'));
  const out = path.resolve(process.argv[2] || 'dist/coverage-browser');
  const map = createCoverageMap({});
  const tests = fs.readdirSync(path.join(root, 'tests')).filter(name => name.endsWith('.cjs')).sort();
  const pattern = process.argv[3] && new RegExp(process.argv[3]);
  const copy = rel => {
    const target = path.join(project, rel);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.copyFileSync(path.join(root, rel), target);
  };
  for (const name of [...tests, 'studio_server.py']) copy('tests/' + name);
  for (const name of ['preview.cjs', 'local_preview.py']) copy('miniapp/' + name);
  for (const dir of ['miniapp/public', 'miniapp/demo']) {
    for (const name of fs.readdirSync(path.join(root, dir))) {
      const rel = dir + '/' + name;
      if (!fs.statSync(path.join(root, rel)).isFile()) continue;
      copy(rel);
      if (!name.endsWith('.js') || name.endsWith('.min.js')) continue;
      const engine = createInstrumenter({ esModules: true, compact: false,
        coverageGlobalScope: 'globalThis', coverageGlobalScopeFunc: false });
      const instrumented = engine.instrumentSync(fs.readFileSync(path.join(root, rel), 'utf8'), rel);
      map.addFileCoverage(engine.lastFileCoverage());
      fs.writeFileSync(path.join(project, rel), instrumented);
    }
  }
  const failed = [];
  for (const name of tests) {
    if (pattern && !pattern.test(name)) continue;
    const result = path.join(project, name + '.json');
    console.log('Checking', name);
    const child = spawnSync(process.execPath, ['-r', __filename, 'tests/' + name], {
      cwd: project, windowsHide: true, stdio: 'inherit',
      env: { ...process.env, AUTOPARSER_COVERAGE_JS: result, PYTHONDONTWRITEBYTECODE: '1',
        PYTHONPATH: [root, path.join(root, 'tests'), path.join(root, 'hse-api'), process.env.PYTHONPATH]
          .filter(Boolean).join(path.delimiter) },
    });
    if (child.error) throw child.error;
    if (child.status !== 0 || !fs.existsSync(result)) { failed.push(name); continue; }
    map.merge(JSON.parse(fs.readFileSync(result, 'utf8')));
  }
  const context = report.createContext({ dir: out, coverageMap: map,
    sourceFinder: rel => fs.readFileSync(path.resolve(root, rel), 'utf8') });
  for (const format of ['html', 'json-summary', 'text-summary']) reports.create(format).execute(context);
  if (failed.length) throw Error('Failed suites: ' + failed.join(', '));
}

if (require.main === module) run();
else if (process.env.AUTOPARSER_COVERAGE_JS) attach();
