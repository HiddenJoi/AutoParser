// The main app imports only addOfflineControls. No storage or service worker is
// touched until an explicit save or a visit to the standalone reader.
const DB = 'autoparser-offline-reader';
const STORE = 'library';
const INDEX = 'catalog';
const CATALOG_CHANGED = 'Библиотека изменилась в другой вкладке. Открой её заново.';
const INCOMPLETE = 'Документ изменился или получен не полностью. Открой материал заново и повтори сохранение.';
const UNSUPPORTED = 'В этом окне недоступно локальное хранилище. Для офлайн-чтения нужен браузер с поддержкой HTTPS и сохранения данных.';
const random = size => crypto.getRandomValues(new Uint8Array(size));
const bytes = value => new TextEncoder().encode(value);

function node(tag, name = '', text = '') {
  const view = document.createElement(tag);
  view.className = name;
  view.textContent = text;
  return view;
}
function control(label, run, cls = '') {
  const button = node('button', cls, label);
  button.type = 'button';
  button.addEventListener('click', run);
  return button;
}
function row(...children) {
  const view = node('div', 'of-row');
  view.append(...children);
  return view;
}
const note = text => node('p', 'of-note', text);
const message = () => {
  const output = node('p', 'of-error');
  output.setAttribute('role', 'alert');
  return output;
};
const libraryLink = () => {
  const link = node('a', 'source-link of-link', 'Офлайн-библиотека');
  link.href = new URL('./offline.html', location.href).href;
  return link;
};

function readableError(error) {
  if (error.name === 'QuotaExceededError') return 'Недостаточно места в браузере. Удали ненужные копии и попробуй снова.';
  if (error.name === 'SecurityError') return UNSUPPORTED;
  if (error.name === 'OperationError') return 'Библиотека не открылась. Проверь пароль.';
  return error.name === 'Error' ? error.message : 'Не удалось прочитать или сохранить локальную копию.';
}

function openDB() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => resolve(request.result);
  });
}

async function readRecord(id) {
  const db = await openDB();
  try {
    return await new Promise((resolve, reject) => {
      const read = db.transaction(STORE).objectStore(STORE).get(id);
      read.onsuccess = () => resolve(read.result);
      read.onerror = () => reject(read.error);
    });
  } finally { db.close(); }
}

// A concurrent save must never rewrite the catalog from an older tab.
async function replaceRecords(previous, next, id, encrypted, signal) {
  const db = await openDB();
  try {
    signal?.throwIfAborted();
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, 'readwrite');
      const store = tx.objectStore(STORE);
      const current = store.get(INDEX);
      current.onsuccess = () => {
        if (current.result?.revision !== previous?.revision || signal?.aborted) {
          tx.abort();
          return;
        }
        if (!next) {
          store.clear();
          return;
        }
        store.put(next, INDEX);
        if (encrypted) store.put(encrypted, id);
        else store.delete(id);
      };
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(tx.error || new Error(CATALOG_CHANGED));
    });
  } finally { db.close(); }
}

async function unlock(password, catalog) {
  const salt = catalog?.salt || random(16);
  const input = await crypto.subtle.importKey('raw', bytes(password), 'PBKDF2', false, ['deriveKey']);
  const key = await crypto.subtle.deriveKey({ name: 'PBKDF2', salt, iterations: 600000, hash: 'SHA-256' },
    input, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
  const entries = catalog ? await decrypt(key, INDEX, catalog) : [];
  return { key, salt, catalog, entries };
}

function options(id, iv) {
  return { name: 'AES-GCM', iv, additionalData: bytes('autoparser-offline/v1/' + id) };
}
async function encrypt(key, id, value) {
  const iv = random(12);
  return { iv, ciphertext: await crypto.subtle.encrypt(options(id, iv), key, bytes(JSON.stringify(value))) };
}
async function decrypt(key, id, record) {
  if (!record) throw new Error(CATALOG_CHANGED);
  const result = await crypto.subtle.decrypt(options(id, record.iv), key, record.ciphertext);
  return JSON.parse(new TextDecoder().decode(result));
}

async function updateLibrary(session, entries, id, pages, signal) {
  const { key, salt, catalog } = session;
  const next = entries.length ? { salt, revision: crypto.randomUUID(), ...await encrypt(key, INDEX, entries) } : null;
  const encrypted = pages ? await encrypt(key, id, pages) : null;
  await replaceRecords(catalog, next, id, encrypted, signal);
  return { ...session, entries, catalog: next };
}

function containsMath(pages) {
  return pages.some(page => /\$|\\\(|\\\[/.test(page.text));
}

async function prepareReader(signal, math) {
  const registration = await navigator.serviceWorker.register('./offline-sw.js', { scope: './offline', updateViaCache: 'none' });
  const worker = registration.installing || registration.waiting || registration.active;
  if (!worker) throw new Error(UNSUPPORTED);
  await new Promise((resolve, reject) => {
    const channel = new MessageChannel();
    const timeout = setTimeout(() => finish(false), 30000);
    function finish(ready) {
      clearTimeout(timeout);
      worker.removeEventListener('statechange', activate);
      signal.removeEventListener('abort', cancel);
      channel.port1.close();
      if (ready) resolve();
      else reject(new Error('Не удалось подготовить страницу для чтения без сети. Проверь соединение и повтори сохранение.'));
    }
    function cancel() { finish(false); }
    function activate() {
      if (worker.state === 'redundant' || signal.aborted) return finish(false);
      if (worker.state !== 'activated') return;
      worker.removeEventListener('statechange', activate);
      channel.port1.onmessage = event => finish(event.data?.ready);
      worker.postMessage({ type: 'prepare-reader', math }, [channel.port2]);
    }
    signal.addEventListener('abort', cancel, { once: true });
    worker.addEventListener('statechange', activate);
    activate();
  });
}

// Keep only the selected title and text. Do not copy URLs, credentials, local
// filenames, linked resources, notes, account identifiers or request metadata.
function plain(value) {
  return String(value || '').replace(/\b(?:(?:https?|ftp|file|tg):\/\/|www\.|mailto:|data:)[^\s<>"']+/giu, '[ссылка]')
    .replace(/(?:^|\s)\S*[?&](?:access_token|token|key|auth|signature|code)=[^\s]*/giu, ' [ссылка]')
    .trim();
}
function pageNumber(value) {
  return Number.isInteger(value) && value > 0 ? value : null;
}
async function collect(material, api, signal, progress) {
  const pages = [];
  if (material.kind === 'material') {
    pages.push({ number: pageNumber(material.page), text: plain(material.body) });
  } else {
    let offset = 0;
    let lastFile;
    let version = material.checked;
    while (true) {
      signal.throwIfAborted();
      const chunk = offset === 0 && material.offset === 0 ? material :
        await api('/api/workspace/read/document/' + encodeURIComponent(material.id) + '?offset=' + offset, { signal });
      if (chunk.kind !== 'document' || chunk.id !== material.id || chunk.offset !== offset ||
          !Array.isArray(chunk.passages) || !chunk.passages.length || (version && chunk.checked !== version)) {
        throw new Error(INCOMPLETE);
      }
      version ||= chunk.checked;
      for (const passage of chunk.passages) {
        if (typeof passage.text !== 'string') throw new Error(INCOMPLETE);
        const previous = pages.at(-1);
        const number = pageNumber(passage.page);
        if (previous && previous.number === number && passage.filename === lastFile) {
          previous.text += '\n\n' + plain(passage.text);
        } else {
          pages.push({ number, text: plain(passage.text) });
        }
        lastFile = passage.filename;
      }
      progress('Загружено фрагментов · ' + (offset + chunk.passages.length));
      if (chunk.next === null) break;
      if (chunk.next !== offset + chunk.passages.length || chunk.next > 1000000) throw new Error(INCOMPLETE);
      offset = chunk.next;
    }
  }
  if (!pages.some(page => page.text)) throw new Error('В материале нет текста для сохранения.');
  return { title: plain(material.title) || 'Материал', pages };
}

const heading = (page, index) => page.number ? 'Страница ' + page.number : 'Часть ' + (index + 1);
function downloadCopy({ title, pages }) {
  const sections = pages.map((page, index) => (pages.length > 1 ? heading(page, index) + '\n' : '') + page.text);
  const file = new Blob(['\ufeff', title, '\n\n', sections.join('\n\n')], { type: 'text/plain;charset=utf-8' });
  const link = node('a');
  link.href = URL.createObjectURL(file);
  link.download = title.replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_').slice(0, 100) + '.txt';
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}

function passwordField(form, caption, create) {
  const label = node('label', 'of-field', caption);
  const input = node('input');
  input.type = 'password';
  input.autocomplete = create ? 'new-password' : 'current-password';
  input.required = true;
  if (create) input.minLength = 12;
  label.append(input);
  form.append(label);
  return input;
}

function credentials(parent, fresh, label, action, cancel) {
  const form = node('form', 'of-form');
  const password = passwordField(form, fresh ? 'Создай пароль библиотеки' : 'Пароль библиотеки', fresh);
  const repeated = fresh ? passwordField(form, 'Повтори пароль', true) : null;
  if (fresh) form.append(note('От 12 символов. Запомни пароль, восстановить его через Telegram нельзя.'));
  const status = note('');
  status.setAttribute('role', 'status');
  const warning = message();
  const submit = node('button', 'primary jelly', label);
  submit.type = 'submit';
  form.append(status, warning, row(submit, ...(cancel ? [cancel] : [])));
  parent.append(form);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    if (fresh && (password.value !== repeated.value || password.value.trim().length < 12)) {
      warning.textContent = password.value !== repeated.value ? 'Пароли не совпадают.' :
        'Введи не менее 12 символов без пробелов по краям.';
      return;
    }
    const value = password.value;
    password.value = '';
    if (repeated) repeated.value = '';
    submit.disabled = true;
    warning.textContent = '';
    status.textContent = 'Открываю библиотеку…';
    try {
      await action(value, text => { status.textContent = text; });
    } catch (error) {
      warning.textContent = readableError(error);
      password.focus();
    } finally {
      submit.disabled = false;
      status.textContent = '';
    }
  });
  password.focus();
}

async function saveDialog(ctx, material) {
  const dialog = node('dialog', 'of-dialog');
  const controller = new AbortController();
  const { signal } = controller;
  const close = () => {
    controller.abort();
    dialog.close();
  };
  ctx.signal.addEventListener('abort', close, { once: true });
  dialog.addEventListener('close', () => {
    controller.abort();
    ctx.signal.removeEventListener('abort', close);
    dialog.remove();
  });
  const title = node('h2', '', 'Сохранить офлайн');
  const body = node('div', 'of-body');
  title.id = 'of-dialog-title';
  dialog.setAttribute('aria-labelledby', title.id);
  dialog.append(title, body);
  document.body.append(dialog);
  dialog.showModal();
  const cancel = control('Отмена', close);
  body.append(note('Проверяю хранилище…'), cancel);
  try {
    if (!isSecureContext || !navigator.serviceWorker || !crypto.subtle || !window.indexedDB) throw new Error(UNSUPPORTED);
    const catalog = await readRecord(INDEX);
    if (signal.aborted) return;
    body.replaceChildren(node('strong', '', plain(material.title)),
      note('Сохраним текст на этом устройстве под паролем. Повторное сохранение заменит предыдущую копию. ' +
        'Изменения и удаление оригинала не затронут сохранённый текст.'));
    credentials(body, !catalog, 'Сохранить', async (password, progress) => {
      const session = await unlock(password, catalog);
      signal.throwIfAborted();
      progress('Загружаю текст…');
      const copy = await collect(material, ctx.api, signal, progress);
      signal.throwIfAborted();
      progress('Готовлю страницу без сети…');
      await prepareReader(signal, containsMath(copy.pages));
      signal.throwIfAborted();
      const ref = JSON.stringify([material.kind, material.id]);
      const id = session.entries.find(entry => entry.ref === ref)?.id || crypto.randomUUID();
      const entry = { id, ref, title: copy.title, count: copy.pages.length, savedAt: new Date().toISOString() };
      const entries = [entry, ...session.entries.filter(old => old.id !== id)];
      progress('Шифрую и сохраняю…');
      await updateLibrary(session, entries, id, copy.pages, signal);
      if (signal.aborted) return;
      const link = libraryLink();
      title.textContent = 'Сохранено на устройстве';
      body.replaceChildren(node('strong', '', copy.title),
        note('Открой эту страницу в том же браузере и профиле. Добавь адрес в закладки, чтобы читать без сети и Telegram.'),
        node('code', 'of-url', link.href), note('У встроенного окна Telegram и внешнего браузера могут быть разные хранилища.'),
        row(link, control('Готово', close, 'primary jelly')));
    }, cancel);
  } catch (error) {
    body.replaceChildren(note(readableError(error)), control('Закрыть', close));
  }
}

export function addOfflineControls(ctx, material = null) {
  if (material && !['material', 'document'].includes(material.kind)) return;
  if (location.protocol === 'file:' || document.documentElement.hasAttribute('data-preview')) {
    if (!material) return;
    const download = control('Скачать .txt', async () => {
      download.disabled = true;
      try {
        const copy = await collect(material, ctx.api, ctx.signal, () => {});
        if (!ctx.signal.aborted) downloadCopy(copy);
      } catch (error) {
        if (!ctx.signal.aborted) ctx.notify(readableError(error));
      } finally { download.disabled = false; }
    }, 'jelly');
    download.title = 'В макете доступна обычная текстовая копия без пароля';
    ctx.root.append(download);
    return;
  }
  if (material) ctx.root.append(control('Сохранить офлайн', () => saveDialog(ctx, material), 'jelly'));
  ctx.root.append(libraryLink());
}

function confirmRemoval(parent, text, run, cancel) {
  const remove = control('Удалить', async () => {
    remove.disabled = true;
    try {
      await run();
    } catch (error) {
      output.textContent = readableError(error);
      remove.disabled = false;
    }
  }, 'of-danger');
  const back = control('Отмена', cancel);
  const output = message();
  parent.replaceChildren(node('h2', '', 'Удалить локальную копию?'), note(text), output, row(back, remove));
  back.focus();
}

async function mountReader(root) {
  let session;
  let revision = 0;
  const headingText = 'Офлайн-библиотека';
  const empty = () => {
    session = null;
    root.replaceChildren(node('h1', '', headingText), note('В этом браузере пока нет локальных копий. ' +
      'Открой материал в AutoParser при подключении к сети и нажми «Сохранить офлайн».'));
  };
  const error = value => {
    const output = message();
    output.textContent = readableError(value);
    root.replaceChildren(node('h1', '', headingText), output, control('Вернуться', lock));
  };
  async function lock() {
    const ticket = ++revision;
    session = null;
    root.replaceChildren(node('h1', '', headingText));
    try {
      if (!crypto.subtle || !window.indexedDB) throw new Error(UNSUPPORTED);
      const catalog = await readRecord(INDEX);
      if (ticket !== revision) return;
      if (!catalog) return empty();
      const panel = node('div', 'of-panel');
      root.append(note('Сохранённые тексты доступны без сети и входа в Telegram.'), panel);
      credentials(panel, false, 'Открыть библиотеку', async password => {
        const current = await unlock(password, catalog);
        if (ticket !== revision) return;
        session = current;
        list();
      });
      const reset = control('Забыл пароль', () => {
        ++revision;
        const text = 'Без пароля восстановить тексты нельзя. Можно стереть все офлайн-копии этого браузера. ' +
          'Материалы в AutoParser сохранятся.';
        confirmRemoval(panel, text, async () => {
          await replaceRecords(catalog, null);
          empty();
        }, lock);
        panel.querySelector('h2').textContent = 'Удалить всю локальную библиотеку?';
      }, 'of-quiet');
      panel.append(reset);
    } catch (problem) { error(problem); }
  }
  const header = (title, first) => {
    const controls = row(...(first ? [first] : []), control('Заблокировать', lock));
    controls.classList.add('of-controls');
    root.replaceChildren(controls, node('h1', '', title));
    window.scrollTo(0, 0);
  };
  function list() {
    ++revision;
    header(headingText);
    const search = node('input', 'of-search');
    search.type = 'search';
    search.placeholder = 'Поиск по названию';
    search.setAttribute('aria-label', search.placeholder);
    const links = node('div', 'of-list');
    root.append(search, links, note('Копии доступны только в этом профиле браузера. Очистка данных сайта удалит их.'));
    function filter() {
      const term = search.value.toLowerCase().trim();
      links.replaceChildren();
      for (const entry of session.entries) {
        if (!entry.title.toLowerCase().includes(term)) continue;
        const saved = new Date(entry.savedAt).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' });
        const open = control('', () => read(entry), 'of-item');
        open.append(node('strong', '', entry.title), node('span', '', saved + ' · частей ' + entry.count));
        links.append(open);
      }
      if (!links.childElementCount) links.append(note('Ничего не найдено.'));
    }
    search.addEventListener('input', filter);
    filter();
  }
  async function read(entry) {
    const ticket = ++revision;
    header(entry.title, control('К библиотеке', list));
    const actions = node('div', 'of-tools');
    const remove = control('Удалить копию', () => {
      const remaining = session.entries.filter(item => item.id !== entry.id);
      const last = remaining.length === 0;
      const text = 'Оригинал в AutoParser сохранится.' + (last ? ' Это последний материал, пароль библиотеки сбросится.' : '');
      confirmRemoval(actions, text, async () => {
        const next = await updateLibrary(session, remaining, entry.id);
        if (ticket !== revision) return;
        session = next;
        if (last) empty();
        else list();
      }, () => read(entry));
    }, 'of-danger');
    actions.append(remove);
    root.append(actions);
    try {
      const record = await readRecord(entry.id);
      if (ticket !== revision) return;
      const pages = await decrypt(session.key, entry.id, record);
      if (ticket !== revision) return;
      let renderMathText;
      if (containsMath(pages)) {
        try {
          // Old copies may only have the text reader cached. Do not fetch
          // extra scripts at unlock time if the local cache is incomplete.
          if (await caches.match('./markup.js') && await caches.match('./katex.min.js')) {
            await import('./katex.min.js');
            ({ renderMathText } = await import('./markup.js'));
          }
        } catch { /* The original plain text remains readable. */ }
        if (ticket !== revision) return;
      }
      const article = node('article', 'of-article');
      const select = node('select');
      select.setAttribute('aria-label', 'Перейти к странице');
      select.onchange = () => article.children[select.selectedIndex].scrollIntoView();
      for (const [index, page] of pages.entries()) {
        const section = node('section');
        if (pages.length > 1) {
          const caption = heading(page, index);
          section.append(node('h2', '', caption));
          select.add(new Option(caption, String(index)));
        }
        section.append(renderMathText ? renderMathText(node('p'), page.text) : node('p', '', page.text));
        article.append(section);
      }
      if (pages.length > 1 && actions.contains(remove)) actions.prepend(select);
      root.append(article);
    } catch (problem) {
      if (ticket === revision) actions.append(note(readableError(problem)));
    }
  }
  window.addEventListener('pagehide', () => {
    ++revision;
    session = null;
    root.replaceChildren();
  });
  window.addEventListener('pageshow', event => { if (event.persisted) lock(); });
  await lock();
}

const readerRoot = document.getElementById('offline-reader');
if (readerRoot) mountReader(readerRoot);
