// Notes, library and focus all open the same reader and resolve links by opaque id.
const paperKinds = ['material', 'document'];
const readPath = ({ kind, id }) => '/api/workspace/read/' + kind + '/' + encodeURIComponent(id);
const same = (a, b) => a && b && a.kind === b.kind && a.id === b.id;
const fold = text => text.trim().toLowerCase().replaceAll('ё', 'е').replace(/\s+/g, ' ');
const labelOf = (data, row) => data.courses[row.course] || row.subject || '';

function tool(ctx, label, symbol, handler, cls = '') {
  const b = ctx.button(label, async () => {
    b.disabled = true;
    try { await handler(b); }
    catch (error) { if (!ctx.signal.aborted) ctx.notify(error.message); }
    finally { b.disabled = false; }
  }, cls);
  if (symbol) b.prepend(ctx.icon(symbol));
  return b;
}

function read(ctx, row, options = {}) {
  const query = new URLSearchParams(options);
  return ctx.api(readPath(row) + (query.size ? '?' + query : ''), { signal: ctx.signal });
}

function rowButton(ctx, row, action, selected) {
  const b = ctx.button('', action || (() => ctx.resource(row)), 'desk-ref');
  const [type, symbol] = ctx.kinds[row.kind];
  b.append(ctx.icon(row.pinned ? 'pin' : symbol), ctx.element('span', '', row.title));
  if (selected) b.setAttribute('aria-current', 'page');
  b.title = type + ' · ' + row.title;
  return b;
}

function selector(ctx, label, rows) {
  const select = ctx.element('select', 'desk-select');
  select.setAttribute('aria-label', label);
  select.add(new Option(label, ''));
  for (const [i, row] of rows.entries()) {
    select.add(new Option(ctx.kinds[row.kind][0] + ' · ' + row.title, String(i)));
  }
  return select;
}

// Never block a reader, the note editor or a running timer on model startup.
export async function graphNeighbours(ctx, data, ref, current) {
  const { signal } = ctx;
  const query = new URLSearchParams({ kind: ref.kind, id: ref.id });
  let retry = true;
  while (current() && !signal.aborted) {
    try {
      const result = await ctx.api('/api/graph-ai?' + query, { signal });
      if (signal.aborted || !current()) return;
      if (result.pending) {
        await new Promise(resolve => setTimeout(resolve, 600));
        continue;
      }
      if (!result.available) return;
      const tags = result.tags.filter(tag => same(tag, ref)).map(entry => entry.tag);
      const neighbours = [];
      for (const edge of result.edges) {
        const from = { kind: edge.from_kind, id: edge.from_id };
        const to = { kind: edge.to_kind, id: edge.to_id };
        const other = same(ref, from) ? to : same(ref, to) ? from : null;
        if (!other) continue;
        const target = data.resources.find(row => same(row, other));
        if (target) neighbours.push(target);
      }
      return { tags, neighbours };
    } catch (error) {
      if (error.status !== 409 || !retry) return;
      retry = false;
    }
  }
}

function relatedByModel(ctx, list, data, ref) {
  const { element: el } = ctx;
  const graphNode = ref.kind + ':' + ref.id;
  const auto = el('div', 'desk-auto');
  const go = tag => ctx.go('graph', { graphNode, tag });
  const open = tool(ctx, 'Показать в графе', 'graph', () => go(), 'desk-ref desk-map');
  auto.append(open);
  list.append(auto);
  queueMicrotask(async () => {
    const result = await graphNeighbours(ctx, data, ref, () => auto.isConnected);
    if (!result || (!result.tags.length && !result.neighbours.length)) return;
    auto.prepend(el('h3', '', 'По смыслу · E5'));
    if (result.tags.length) {
      const labels = el('div', 'desk-keywords');
      for (const name of result.tags) labels.append(ctx.button('#' + name, () => go(name)));
      open.before(labels);
    }
    for (const row of result.neighbours) open.before(rowButton(ctx, row));
  });
}

function relationBox(ctx, container, resource, data, change = null) {
  const { element: el } = ctx;
  const list = el('div', 'desk-relations');
  container.replaceChildren(list);
  const links = resource.links || [];
  list.append(el('h3', '', 'Связи · ' + links.length));
  for (const link of links) {
    const row = el('div', 'desk-rel');
    row.append(rowButton(ctx, link));
    if (change) {
      const unlink = tool(ctx, '', 'close', () => change(link, false), 'studio-icon');
      unlink.setAttribute('aria-label', 'Убрать связь с «' + link.title + '»');
      row.append(unlink);
    }
    list.append(row);
  }
  if (change) {
    const choices = data.resources.filter(r => !same(r, resource) && !links.some(x => same(x, r))
      && (resource.kind === 'note' || [...paperKinds, 'item'].includes(r.kind)));
    const select = selector(ctx, 'Добавить связь', choices);
    select.disabled = !choices.length;
    select.addEventListener('change', async () => {
      if (select.value === '') return;
      select.disabled = true;
      try { await change(choices[Number(select.value)], true); }
      catch (error) { if (!ctx.signal.aborted) ctx.notify(error.message); }
      finally { select.disabled = false; select.value = ''; }
    });
    list.append(select);
  }
  const backlinks = resource.backlinks || [];
  list.append(el('h3', '', 'Обратные ссылки · ' + backlinks.length));
  for (const ref of backlinks) list.append(rowButton(ctx, ref));
  if (!backlinks.length) list.append(el('p', 'subject', 'Пока нет ссылок на эту запись.'));
  if (resource.id) relatedByModel(ctx, list, data, resource);
}

function noteEditor(ctx, host, initial, data, { compact = false, saved, removed }) {
  const { element: el, icon, signal } = ctx;
  let note = { ...initial, kind: 'note', links: [...(initial.links || [])] };
  let dirty = false;
  let revision = 0;
  let waiting = false;
  const panel = el('article', 'desk-editor' + (compact ? ' is-compact' : ''));
  const sides = el('aside', 'desk-links');
  const top = el('div', 'desk-actions');
  const title = el('input', 'desk-title');
  title.placeholder = 'Название заметки';
  title.setAttribute('aria-label', title.placeholder);
  title.value = note.title || '';
  title.maxLength = 160;
  const course = el('select', 'desk-select');
  course.setAttribute('aria-label', 'Предмет заметки');
  for (const [key, name] of Object.entries(data.courses)) course.add(new Option(name, key));
  course.value = note.course || 'other';
  const pin = tool(ctx, 'Закрепить', 'pin', () => {
    note.pinned = !note.pinned;
    pin.setAttribute('aria-pressed', String(note.pinned));
    pin.lastChild.textContent = note.pinned ? 'Закреплена' : 'Закрепить';
    changed();
  });
  pin.setAttribute('aria-pressed', String(!!note.pinned));
  if (note.pinned) pin.lastChild.textContent = 'Закреплена';
  const save = tool(ctx, 'Сохранить', 'done', submit, 'primary jelly');
  save.dataset.saveNote = '';
  const del = tool(ctx, 'Удалить', '', async () => {
    if (!window.confirm('Удалить заметку «' + note.title + '» и её связи?')) return;
    await ctx.api('/api/workspace/notes', { body: { id: note.id, version: note.version, delete: true }, signal });
    if (signal.aborted) return;
    ctx.setDirty(false);
    ctx.forget('notes', note.id);
    removed(note);
  }, 'desk-delete');
  del.hidden = !note.id || compact;
  const status = el('p', 'desk-save-status subject', note.id ? 'Сохранено' : 'Новая заметка');
  status.setAttribute('role', 'status');
  top.append(course, pin, save);
  const toolbar = el('div', 'desk-format');
  const body = el('textarea', 'desk-write');
  body.value = note.body || '';
  body.placeholder = 'Текст, Markdown, формулы $…$ и ссылки [[Название]]';
  body.setAttribute('aria-label', 'Текст заметки');
  body.maxLength = 32000;
  const render = el('div', 'desk-render');
  const contents = el('div', 'desk-pages');
  contents.append(body, render);
  const modes = new Map();
  let pending;
  function preview() {
    clearTimeout(pending);
    if (!render.hidden) ctx.renderMarkup(render, body.value, name => {
      const targets = data.resources.filter(row => !same(note, row) && fold(row.title) === fold(name));
      return targets.length === 1 ? () => ctx.resource(targets[0]) : null;
    });
  }
  function show(mode) {
    for (const [key, node] of modes) node.setAttribute('aria-pressed', String(key === mode));
    body.hidden = mode === 'read';
    render.hidden = mode === 'write';
    contents.classList.toggle('is-split', mode === 'both');
    preview();
  }
  for (const [mode, label] of [['write', 'Текст'], ['read', 'Просмотр'], ['both', 'Рядом']]) {
    const control = ctx.button(label, () => show(mode));
    toolbar.append(control);
    modes.set(mode, control);
  }
  function insert(start, end, placeholder) {
    const from = body.selectionStart;
    const value = body.value.slice(from, body.selectionEnd) || placeholder;
    body.setRangeText(start + value + end, from, body.selectionEnd, 'end');
    body.setSelectionRange(from + start.length, from + start.length + value.length);
    if (body.hidden) show('write');
    body.focus();
    changed();
  }
  for (const [label, hint, start, end, placeholder] of [
    ['B', 'Полужирный', '**', '**', 'Текст'], ['H', 'Заголовок', '\n## ', '\n', 'Раздел'],
    ['∑', 'Формула LaTeX', '$', '$', '\\frac{a}{b}'], ['[[ ]]', 'Ссылка по названию', '[[', ']]', 'Название'],
  ]) {
    const control = ctx.button(label, () => insert(start, end, placeholder), 'desk-format-key');
    control.title = hint;
    control.setAttribute('aria-label', hint);
    toolbar.append(control);
  }
  function changed() {
    revision++;
    dirty = true;
    ctx.setDirty(true);
    status.textContent = 'Есть изменения · Ctrl + S';
    clearTimeout(pending);
    if (!render.hidden) pending = setTimeout(preview, 220);
  }
  function drawRelations() {
    relationBox(ctx, sides, note, data, (target, add) => {
      if (add) note.links.push(target);
      else {
        const embedded = [...body.value.matchAll(/\[\[([^\[\]\n]{1,180})]]/g)].some(m => fold(m[1]) === fold(target.title));
        if (embedded) return ctx.notify('Сначала убери ссылку [[' + target.title + ']] из текста.');
        note.links = note.links.filter(row => !same(row, target));
      }
      changed();
      drawRelations();
    });
  }
  async function submit() {
    if (waiting || signal.aborted) return;
    if (!title.value.trim()) { title.focus(); status.textContent = 'Укажи название заметки.'; return; }
    const at = revision;
    save.disabled = del.disabled = waiting = true;
    status.textContent = 'Сохранение…';
    try {
      const response = await ctx.api('/api/workspace/notes', { signal, body: {
        id: note.id, version: note.version, title: title.value.trim(), body: body.value, course: course.value,
        pinned: !!note.pinned, links: note.links.filter(row => !row.from_text)
          .map(row => ({ kind: row.kind, target_id: row.id })),
      } });
      if (signal.aborted || !host.contains(panel)) return;
      if (revision !== at) {
        note.id = response.id;
        note.version = response.version;
        status.textContent = 'Остались несохранённые изменения';
      } else {
        note = response;
        title.value = response.title;
        dirty = false;
        ctx.setDirty(false);
        status.textContent = 'Сохранено';
        del.hidden = compact;
        drawRelations();
      }
      saved(response);
    } catch (error) {
      if (!signal.aborted) status.textContent = error.message || 'Не удалось сохранить заметку.';
    } finally { save.disabled = del.disabled = waiting = false; }
  }
  for (const field of [title, body, course]) field.addEventListener('input', changed);
  signal.addEventListener('abort', () => clearTimeout(pending), { once: true });
  const foot = el('div', 'desk-actions');
  foot.append(status, del);
  panel.append(title, top, toolbar, contents, foot);
  host.replaceChildren(panel, sides);
  show('write');
  drawRelations();
  if (!note.id && !compact) title.focus();
  return () => !dirty || ctx.canLeave();
}

function reader(ctx, host, article, data, { compact = false, resync = () => {} } = {}) {
  const { element: el, signal } = ctx;
  const panel = el('article', 'desk-reader');
  const sides = el('aside', 'desk-links');
  const top = el('div', 'desk-actions');
  const pin = tool(ctx, '', '', async () => {
    const pinned = !article.pinned;
    await ctx.api('/api/workspace/pin', { signal, body: { id: article.id, kind: article.kind, pinned } });
    article.pinned = pinned;
    refresh();
    resync(article);
  });
  function refresh() {
    pin.setAttribute('aria-pressed', String(!!article.pinned));
    pin.replaceChildren(ctx.icon('pin'), article.pinned ? 'Открепить' : 'Закрепить');
  }
  refresh();
  top.append(pin);
  if (!compact) {
    top.append(tool(ctx, 'Заметка', 'plus', () => ctx.go('notes', {
      create: true, attach: { kind: article.kind, id: article.id }, course: article.course,
    })));
    if (article.kind === 'document') top.append(tool(ctx, 'Спросить по файлу', 'chat', () =>
      ctx.go('assistant', { documentId: article.id, course: { course: article.course, title: article.title },
        question: 'Объясни основные идеи файла «' + article.title + '».' })));
  }
  const external = ctx.sourceLink(article.url, article.title, 'материала');
  if (external) top.append(external);
  ctx.addOfflineControls({ ...ctx, root: top }, article);
  function relations() {
    relationBox(ctx, sides, article, data, async (row, linked) => {
      await ctx.api('/api/workspace/link', { signal, body: { from_kind: article.kind, from_id: article.id,
        kind: row.kind, target_id: row.id, linked } });
      if (linked) article.links.push(row);
      else article.links = article.links.filter(x => !same(x, row));
      relations();
    });
  }
  relations();
  const text = el('div', 'desk-pages-text');
  const pager = el('div', 'desk-actions');
  const change = async offset => {
    const next = await read(ctx, article, { offset });
    if (signal.aborted || !panel.isConnected) return;
    article = next;
    resync(article);
    draw();
    panel.scrollIntoView({ block: 'start' });
  };
  function draw() {
    text.replaceChildren();
    pager.replaceChildren();
    if (article.kind === 'material') {
      if (article.page) text.append(el('p', 'subject', 'Страница ' + article.page));
      const markup = el('div');
      ctx.renderMarkup(markup, article.body);
      text.append(markup);
      return;
    }
    for (const [i, passage] of article.passages.entries()) {
      const part = el('section', 'desk-passage');
      if (article.match === i) part.classList.add('is-match');
      part.append(el('h3', '', [passage.filename, passage.page && 'Стр. ' + passage.page].filter(Boolean).join(' · ')),
        ctx.renderPassage(el('p', 'student-text'), passage));
      text.append(part);
    }
    const hit = text.querySelector('.is-match');
    if (hit) requestAnimationFrame(() => {
      if (hit.isConnected) hit.scrollIntoView({ block: 'center' });
    });
    if (!article.passages.length) text.append(el('p', 'subject', 'Текст этой страницы недоступен.'));
    if (article.previous != null) pager.append(tool(ctx, 'Предыдущие страницы', '', () => change(article.previous)));
    if (article.next != null) pager.append(tool(ctx, 'Следующие страницы', '', () => change(article.next)));
  }
  panel.append(el('p', 'subject', labelOf(data, article)), el('h2', '', article.title), top, text, pager);
  host.replaceChildren(panel, sides);
  draw();
}

async function library(ctx, notes) {
  const { root, element: el, signal, params } = ctx;
  const data = await ctx.api('/api/workspace', { signal });
  if (signal.aborted) return;
  const top = el('div', 'desk-top');
  const actions = el('div', 'desk-actions');
  if (notes) {
    actions.append(tool(ctx, 'Новая заметка', 'plus', () => ctx.go('notes', { create: true }), 'primary jelly'),
      tool(ctx, 'Материалы', 'docs', () => ctx.go('materials')));
  } else {
    actions.append(tool(ctx, 'Заметки', 'note', () => ctx.go('notes')),
      tool(ctx, 'Граф знаний', 'graph', () => ctx.go('graph')));
    ctx.addOfflineControls({ ...ctx, root: actions });
  }
  top.append(el('h1', '', notes ? 'Заметки' : 'Материалы'), actions);
  const shell = el('div', 'desk-library');
  const sidebar = el('details', 'desk-directory');
  const toggle = el('summary', 'desk-directory-title');
  const desktop = window.matchMedia('(min-width: 761px)');
  sidebar.open = desktop.matches;
  desktop.addEventListener('change', event => { sidebar.open = event.matches; }, { signal });
  sidebar.append(toggle);
  const search = el('input', 'desk-filter');
  search.type = 'search';
  search.placeholder = 'Фильтр по названию';
  search.setAttribute('aria-label', search.placeholder);
  const list = el('div', 'desk-entries');
  const pages = el('div', 'desk-pane');
  if (!notes) sidebar.append(ctx.documentLibrary(params.course, (added, removed) => {
    if (signal.aborted) return;
    if (removed) ctx.forget('materials', removed.id);
    if (added) ctx.resource({ kind: 'document', id: added.id });
    else if (current && !same(current, { kind: 'document', id: removed.id })) ctx.resource(current);
    else ctx.go('materials');
  }));
  sidebar.append(search, list);
  shell.append(sidebar, pages);
  root.append(top, shell);
  let rows = data.resources.filter(r => notes ? r.kind === 'note' : paperKinds.includes(r.kind));
  const ordered = () => rows.sort((a, b) => Number(!!b.pinned) - Number(!!a.pinned)
    || (b.updated_at || '').localeCompare(a.updated_at || '') || a.title.localeCompare(b.title, 'ru'));
  const id = params.noteId || params.materialId || params.documentId;
  let current = id ? rows.find(r => r.id === id && r.kind === (notes ? 'note' : params.materialId ? 'material' : 'document'))
    : params.create ? null : ordered()[0];
  if (id && !current) {
    sidebar.open = true;
    pages.append(el('p', 'notice', 'Запись недоступна. Выбери другую из списка.'));
    ctx.forget(notes ? 'notes' : 'materials', id);
  }
  function drawList() {
    toggle.textContent = (notes ? 'Все заметки' : 'Все материалы') + ' · ' + rows.length;
    list.replaceChildren();
    const filtered = ordered().filter(r => fold(r.title + ' ' + labelOf(data, r)).includes(fold(search.value)));
    for (const pinned of [true, false]) {
      const group = filtered.filter(row => !!row.pinned === pinned);
      if (!group.length) continue;
      const name = pinned ? 'Закреплены' : filtered.some(row => row.pinned) ? 'Остальные' : 'Все';
      list.append(el('h3', '', name + ' · ' + group.length));
      for (const row of group) {
        const control = rowButton(ctx, row, () => ctx.resource(row), same(row, current));
        control.querySelector('span').append(el('small', '', labelOf(data, row)));
        list.append(control);
      }
    }
    if (!filtered.length) list.append(el('p', 'subject', search.value ? 'Совпадений нет' : 'Пока пусто'));
  }
  function resync(row) {
    const slim = { kind: row.kind, id: row.id, title: row.title, course: row.course,
      pinned: row.pinned, updated_at: row.updated_at };
    if (!data.resources.some(r => same(r, slim))) data.resources.push(slim);
    else Object.assign(data.resources.find(r => same(r, slim)), slim);
    current = slim;
    rows = data.resources.filter(r => notes ? r.kind === 'note' : paperKinds.includes(r.kind));
    const target = { [row.kind + 'Id']: row.id };
    if (row.match != null) Object.assign(target, { page: params.page, anchor: params.anchor });
    else if (row.offset) target.offset = row.offset;
    ctx.remember(notes ? 'notes' : 'materials', target, row.title, notes ? 'note' : 'docs');
    drawList();
  }
  search.addEventListener('input', drawList);
  drawList();
  if (id && !current) return;
  const location = {};
  if (params.page) location.page = params.page;
  if (params.anchor) location.anchor = params.anchor;
  if (params.offset) location.offset = params.offset;
  const record = current ? await read(ctx, current, location) : {
    title: '', course: params.course || 'other', links: data.resources.filter(r => same(r, params.attach)),
  };
  if (signal.aborted) return;
  if (current) resync(record);
  if (notes) {
    noteEditor(ctx, pages, record, data, { saved: resync, removed: () => ctx.go('notes') });
  } else if (current) {
    reader(ctx, pages, record, data, { resync });
  } else {
    sidebar.open = true;
    const empty = el('div', 'desk-empty');
    empty.append(el('h2', '', 'Библиотека пока пуста'),
      el('p', '', 'Загрузи файл через «Файлы и ссылки» или добавь текст через «Входящие».'),
      tool(ctx, 'Открыть входящие', 'inbox', () => ctx.go('inbox')));
    pages.append(empty);
  }
}

export function mountNotes(ctx) { return library(ctx, true); }
export function mountMaterials(ctx) { return library(ctx, false); }

export function splitReader(ctx, host, data, item, ref, initial, updated) {
  const { element: el, signal } = ctx;
  const top = el('div', 'desk-split-top');
  const body = el('div', 'desk-split-content');
  const subjects = [item.subject, ...data.resources.filter(r => r.kind === 'item' && r.id === item.id)
    .map(r => data.courses[r.course])];
  const direct = [...ref.links, ...ref.backlinks];
  const rank = r => (direct.some(x => same(r, x)) ? 4 : 0) + (subjects.includes(labelOf(data, r)) ? 2 : 0) + !!r.pinned;
  const choices = data.resources.filter(r => r.kind === 'note' || paperKinds.includes(r.kind))
    .sort((a, b) => rank(b) - rank(a));
  const select = selector(ctx, 'Выбери заметку или материал', choices);
  let selection = '';
  let ticket = 0;
  let leave = () => true;
  async function pick(target) {
    if (!leave()) { select.value = selection; return; }
    const token = ++ticket;
    leave = () => true;
    selection = target ? String(choices.findIndex(r => same(r, target))) : '';
    select.value = selection;
    body.replaceChildren(el('p', 'subject', 'Загрузка…'));
    try {
      const row = target ? await read(ctx, target) : { title: 'Конспект · ' + item.title.slice(0, 140),
        course: ref.course, links: [ref] };
      if (token !== ticket || signal.aborted) return;
      if (!target || target.kind === 'note') {
        leave = noteEditor(ctx, body, row, data, {
          compact: true, removed: () => pick(null), saved(note) {
            let index = choices.findIndex(x => same(note, x));
            if (index < 0) {
              index = choices.push(note) - 1;
              select.add(new Option('', String(index)));
              data.resources.push({ kind: 'note', id: note.id, title: note.title, course: note.course });
            } else choices[index] = note;
            select.options[index + 1].textContent = 'Заметка · ' + note.title;
            selection = select.value = String(index);
            updated(note);
          },
        });
      } else {
        reader(ctx, body, row, data, { compact: true });
      }
    } catch (error) {
      if (token === ticket && !signal.aborted) body.replaceChildren(el('p', 'student-message', error.message));
    }
  }
  select.addEventListener('change', () => pick(select.value === '' ? null : choices[Number(select.value)]));
  top.append(select, tool(ctx, 'Новая заметка', 'plus', () => pick(null)));
  host.append(top, body);
  pick(initial || choices.find(x => x.kind === 'note' && direct.some(d => same(x, d))));
  return pick;
}

export async function reviewAnswer(ctx, holder, roundId, ticketId) {
  const { element: el, signal } = ctx;
  const path = '/api/workspace/review/' + encodeURIComponent(roundId) + '/' + encodeURIComponent(ticketId);
  const review = await ctx.api(path, { signal });
  if (signal.aborted) return;
  const controls = el('div', 'desk-review');
  holder.replaceChildren(controls);
  if (!review.excerpts.length) {
    controls.append(el('p', 'subject', 'Совпадений в доступных лекциях нет. Загрузи материал по теме.'),
      tool(ctx, 'К материалам', 'docs', () => ctx.go('materials')));
    return;
  }
  const sources = el('select', 'desk-select');
  sources.setAttribute('aria-label', 'Лекция для сверки');
  for (const [i, source] of review.excerpts.entries()) {
    const file = source.filename !== source.title ? source.filename : '';
    sources.add(new Option([source.title, file, source.page && 'стр. ' + source.page].filter(Boolean).join(' · '), String(i)));
  }
  const quote = el('blockquote');
  const result = el('div', 'student-answer');
  const actions = el('div', 'desk-actions');
  const selected = () => review.excerpts[Number(sources.value)];
  function refresh() { ctx.renderPassage(quote, selected()); result.replaceChildren(); }
  sources.addEventListener('change', refresh);
  refresh();
  controls.append(sources, quote, actions, result);
  actions.append(tool(ctx, 'Открыть источник', 'book', () => ctx.resource(selected())));
  if (review.ai_enabled) {
    const work = el('textarea', 'desk-feedback');
    work.value = review.answer.slice(0, 2000);
    work.maxLength = 2000;
    work.setAttribute('aria-label', 'Ответ для проверки');
    actions.before(el('p', 'subject', ctx.localModel + ' сравнит ответ с выбранной цитатой локально. Подсказка не меняет самооценку.'), work);
    actions.append(tool(ctx, 'Разобрать ответ', 'chat', async () => {
      if (!work.value.trim()) return work.focus();
      const quote = selected();
      sources.disabled = work.readOnly = true;
      try {
        const response = await ctx.localAnalysis('/api/tutor', { mode: 'feedback', work: work.value,
          subject: review.subject.slice(0, 100), topic: review.title.slice(0, 100),
          excerpt: (review.prompt.slice(0, 420) + '\n' + quote.title.slice(0, 70) + '\n' + quote.text).slice(0, 2000),
        }, result, 'Qwen3 сверяет ответ с лекцией…');
        if (!signal.aborted) ctx.renderAnswer(result, response);
      } catch (error) { if (!signal.aborted) result.textContent = error.message; }
      finally { sources.disabled = work.readOnly = false; }
    }, 'primary'));
  } else controls.append(el('p', 'subject', 'Для самопроверки сравни ответ с цитатой. Локальный разбор отключён.'));
}
