// Window-local tabs never persist personal titles or documents on a shared device.
const sections = [
  ['schedule', 'Расписание', 'calendar'],
  ['simulator', 'Симулятор оценок', 'sliders'],
  ['graph', 'Граф знаний', 'graph'],
  ['exams', 'Экзамены', 'cap'],
  ['analytics', 'Аналитика', 'activity'],
  ['focus', 'Концентрация', 'focus'],
  ['changes', 'Центр изменений', 'history'],
  ['materials', 'Материалы', 'docs'],
  ['notes', 'Заметки', 'note'],
];
const commands = [
  ...sections,
  ['today', 'Сегодня', 'today'], ['homework', 'Дедлайны', 'clock'], ['grades', 'Оценки', 'grades'],
  ['inbox', 'Входящие', 'inbox'], ['assistant', 'Спросить', 'chat'], ['tutor', 'Репетитор', 'book'],
  ['new-note', 'Создать заметку', 'plus'], ['settings', 'Настройки интерфейса', 'settings'],
];
const kinds = {
  material: ['Материал', 'book'], document: ['Документ', 'docs'], note: ['Заметка', 'note'],
  topic: ['Тема', 'graph'], item: ['Задание', 'today'], exam: ['Экзамен', 'cap'],
};
const defaults = { search: 'Ctrl+KeyK', ...Object.fromEntries(sections.map(([id], i) => [id, 'Alt+Digit' + (i + 1)])) };
const pretty = chord => chord.replace(/Key|Digit/g, '').replaceAll('+', ' + ');
const storageKey = 'autoparser-studio-1';

function shortcut(event) {
  return [event.ctrlKey || event.metaKey ? 'Ctrl' : '', event.altKey ? 'Alt' : '',
    event.shiftKey ? 'Shift' : '', event.code].filter(Boolean).join('+');
}

export function createStudio({ element: el, icon, button, api, navigate, authenticated }) {
  const shell = document.querySelector('.shell');
  const rail = document.querySelector('#studio-rail');
  const tabs = document.querySelector('#studio-tabs');
  const search = document.querySelector('#find-studio');
  let dirty = false;
  let activeTab = '';
  let page = 'today';
  let timer;
  let prefs = { keys: { ...defaults } };
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (saved?.keys && Object.values(saved.keys).every(key => typeof key === 'string')) prefs = saved;
  } catch { /* Local storage may be disabled in Telegram. */ }
  const shortcuts = () => ({ ...defaults, ...prefs.keys });
  const opened = new Map();
  const status = el('div', 'studio-toast');
  status.setAttribute('role', 'status');
  status.hidden = true;
  document.body.append(status);
  function notify(message) {
    status.textContent = message;
    status.hidden = false;
    clearTimeout(timer);
    timer = setTimeout(() => { status.hidden = true; }, 4200);
  }
  function changePrefs() {
    shell.classList.toggle('without-left', !!prefs.noLeft);
    shell.classList.toggle('without-right', !!prefs.noRight);
    shell.classList.toggle('without-rail', !!prefs.noRail);
    search.querySelector('kbd').textContent = pretty(shortcuts().search);
    for (const control of rail.querySelectorAll('button')) {
      const key = shortcuts()[control.dataset.view];
      control.dataset.tip = control.getAttribute('aria-label') + (key ? '  ·  ' + pretty(key) : '');
    }
  }
  function save() {
    changePrefs();
    try { localStorage.setItem(storageKey, JSON.stringify(prefs)); }
    catch { notify('Настройки действуют до закрытия страницы.'); }
  }
  const labelled = (title, symbol, run, cls = 'studio-icon') => {
    const node = button('', run, cls);
    node.append(icon(symbol));
    node.setAttribute('aria-label', title);
    return node;
  };
  function popup(label, css = '') {
    document.querySelector('dialog.studio-popup[open]')?.close();
    const modal = el('dialog', 'studio-popup ' + css);
    modal.setAttribute('aria-label', label);
    const head = el('div', 'studio-dialog-head');
    head.append(el('h2', '', label), labelled('Закрыть', 'close', () => modal.close()));
    modal.append(head);
    modal.addEventListener('click', event => {
      if (event.target !== modal) return;
      const rect = modal.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom) modal.close();
    });
    modal.addEventListener('close', () => modal.remove(), { once: true });
    document.body.append(modal);
    return modal;
  }
  function settings() {
    const modal = popup('Настройки интерфейса', 'studio-settings');
    const preferences = el('section', 'studio-prefs');
    preferences.append(el('h3', '', 'Панели на компьютере'));
    for (const [key, name] of [['noRail', 'Инструменты слева'], ['noLeft', 'Предметы и статусы'],
      ['noRight', 'Календарь и действия']]) {
      const label = el('label', '', name);
      const field = el('input');
      field.type = 'checkbox';
      field.checked = !prefs[key];
      field.addEventListener('change', () => { prefs[key] = !field.checked; save(); });
      label.prepend(field);
      preferences.append(label);
    }
    const fields = el('section', 'studio-prefs studio-hotkeys');
    fields.append(el('h3', '', 'Сочетания клавиш'),
      el('p', 'subject', 'Выбери действие и нажми Ctrl или Alt с буквой или цифрой. Esc — отмена.'));
    for (const [id, title] of [['search', 'Поиск и команды'], ...commands]) {
      const line = el('div', 'studio-key');
      const current = () => pretty(shortcuts()[id] || '') || 'Назначить';
      const assign = button(current(), () => { assign.dataset.capture = '1'; assign.textContent = 'Нажми клавиши…'; });
      const reset = () => { delete assign.dataset.capture; assign.textContent = current(); };
      assign.addEventListener('blur', reset);
      assign.addEventListener('keydown', event => {
        if (!assign.dataset.capture || event.key === 'Tab') return;
        event.stopPropagation();
        event.preventDefault();
        if (event.key === 'Escape') return reset();
        if (!(event.ctrlKey || event.altKey || event.metaKey) || !/^(?:Digit[0-9]|Key[A-Z])$/.test(event.code)) return;
        const chord = shortcut(event);
        if (chord === 'Ctrl+KeyS') { assign.textContent = 'Сохранение заметки'; return; }
        if (Object.entries(shortcuts()).some(([other, bound]) => other !== id && bound === chord)) {
          assign.textContent = 'Уже занято';
          return;
        }
        prefs.keys[id] = chord;
        save();
        reset();
      });
      line.append(el('span', '', title), assign);
      fields.append(line);
    }
    fields.append(button('Сбросить сочетания', () => { prefs.keys = { ...defaults }; save(); settings(); }));
    modal.append(preferences, fields);
    modal.showModal();
  }
  function canLeave() {
    if (dirty && !window.confirm('Есть несохранённые изменения. Выйти без сохранения?')) return false;
    dirty = false;
    return true;
  }
  function go(view, params = {}) {
    if (view === 'settings') return settings();
    if (view === 'new-note') return go('notes', { create: true });
    if (canLeave()) navigate(view, params);
  }
  function resource(record, extra = {}) {
    const { kind, id } = record;
    if (kind === 'item') go('focus', { itemId: id, ...extra });
    if (kind === 'note') go('notes', { noteId: id, ...extra });
    if (kind === 'topic') go('graph', { topicId: id, ...extra });
    if (kind === 'exam') go('exams', { id, ...extra });
    if (kind === 'document' || kind === 'material') {
      go('materials', { [kind + 'Id']: id, page: record.page, anchor: record.anchor, ...extra });
    }
  }
  function palette(focusInput = true) {
    const modal = popup(focusInput ? 'Поиск и команды' : 'Все разделы', 'studio-palette');
    const field = el('input', 'studio-search');
    field.type = 'search';
    field.autocomplete = 'off';
    field.placeholder = 'Команда, предмет или фрагмент текста';
    field.setAttribute('aria-label', 'Поиск по рабочему пространству');
    const list = el('div', 'studio-results');
    const live = el('p', 'subject');
    live.setAttribute('role', 'status');
    let active = 0;
    let pending;
    let debounce;
    const entries = [];
    function select(index, scroll = false) {
      if (!entries.length) return;
      entries[active]?.classList.remove('is-selected');
      active = (index + entries.length) % entries.length;
      entries[active].classList.add('is-selected');
      if (scroll) entries[active].scrollIntoView({ block: 'nearest' });
    }
    function add(label, symbol, handler, hint, sub) {
      const node = button('', () => { modal.close(); handler(); }, 'studio-result');
      const idx = entries.length;
      const text = el('span', 'studio-result-title', label);
      if (sub) text.append(el('small', '', sub));
      node.append(icon(symbol), text);
      if (hint) node.append(el('kbd', '', hint));
      node.addEventListener('pointermove', () => select(idx));
      entries.push(node);
      list.append(node);
    }
    function results() {
      pending?.abort();
      clearTimeout(debounce);
      entries.length = 0;
      const needle = field.value.trim().toLowerCase().replaceAll('ё', 'е');
      list.replaceChildren();
      if (needle.startsWith('#')) {
        const query = needle.slice(1).trim().slice(0, 100);
        add(query ? 'Найти в графе · #' + query : 'Граф знаний', 'graph', () => go('graph', { query }), 'Теги ИИ');
      }
      for (const [key, name, symbol] of commands) {
        if (!name.toLowerCase().replaceAll('ё', 'е').includes(needle)) continue;
        add(name, symbol, () => go(key), pretty(shortcuts()[key] || ''));
      }
      select(0);
      live.textContent = needle ? 'Поиск…' : '↑ ↓ Выбор   ·   Enter Открыть   ·   Esc Закрыть';
      if (!needle || !authenticated) return;
      pending = new AbortController();
      const { signal } = pending;
      debounce = setTimeout(async () => {
        try {
          const data = await api('/api/workspace?q=' + encodeURIComponent(needle), { signal });
          if (signal.aborted) return;
          for (const subjectName of data.subjects || []) {
            add(subjectName, 'folder', () => go('today', { subjectName }), 'Предмет');
          }
          for (const row of data.resources) {
            const [type, symbol] = kinds[row.kind];
            const location = [row.filename, row.page && 'стр. ' + row.page].filter(Boolean).join(' · ');
            add(row.title, symbol, () => resource(row), type,
              [location, row.excerpt || data.courses[row.course]].filter(Boolean).join(' · '));
          }
          select(active);
          live.textContent = entries.length ? 'Найдено — ' + entries.length : 'Совпадений нет';
        } catch (error) {
          if (!signal.aborted) live.textContent = error.message || 'Поиск временно недоступен.';
        }
      }, 170);
    }
    field.maxLength = 140;
    field.addEventListener('input', results);
    field.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !event.isComposing) { event.preventDefault(); modal.close(); return; }
      if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); entries[active]?.click(); }
      if (['ArrowDown', 'ArrowUp'].includes(event.key)) {
        event.preventDefault();
        select(active + (event.key === 'ArrowDown' ? 1 : -1), true);
      }
    });
    modal.addEventListener('close', () => { pending?.abort(); clearTimeout(debounce); });
    modal.append(field, list, live);
    results();
    modal.showModal();
    if (focusInput) field.focus();
  }
  function drawTabs() {
    tabs.replaceChildren();
    tabs.hidden = opened.size === 0;
    shell.classList.toggle('has-studio-tabs', !tabs.hidden);
    for (const [key, entry] of opened) {
      const holder = el('div', 'studio-page-tab');
      const target = button(entry.title, () => go(entry.view, entry.params));
      target.prepend(icon(entry.symbol));
      target.title = entry.title;
      target.setAttribute('aria-pressed', String(key === activeTab));
      const close = labelled('Закрыть «' + entry.title + '»', 'close', () => {
        if (key === activeTab && !canLeave()) return;
        opened.delete(key);
        if (key === activeTab) {
          const sibling = [...opened.values()].at(-1);
          go(sibling?.view || 'today', sibling?.params);
        }
        drawTabs();
      });
      holder.append(target, close);
      tabs.append(holder);
      if (key === activeTab) tabs.scrollLeft = holder.offsetLeft - tabs.offsetLeft - 20;
    }
  }
  function remember(view, params, title, symbol = 'folder') {
    activeTab = view + ':' + (params.noteId || params.materialId || params.documentId ||
      params.subjectName || params.gradeSubject?.course || params.itemId || '');
    opened.set(activeTab, { view, params, title, symbol });
    drawTabs();
  }
  function forget(view, id) {
    opened.delete(view + ':' + id);
    drawTabs();
  }
  function entered(view) {
    page = view;
    activeTab = '';
    drawTabs();
    for (const option of rail.children) option.setAttribute('aria-pressed', String(option.dataset.view === page));
    shell.classList.toggle('in-focus', page === 'focus');
  }
  function setTimer(session) {
    const control = rail.querySelector('[data-view="focus"]');
    control.classList.toggle('timer-live', !!session?.running);
    control.classList.toggle('timer-paused', !!session && !session.running);
  }
  for (const [id, name, symbol] of [...sections, commands.at(-1)]) {
    const control = labelled(name, symbol, () => go(id));
    control.dataset.view = id;
    rail.append(control);
  }
  changePrefs();
  search.addEventListener('click', () => palette());
  document.querySelector('#open-studio').addEventListener('click', () => palette(false));
  window.addEventListener('beforeunload', event => {
    if (dirty) { event.preventDefault(); event.returnValue = true; }
  });
  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.isComposing || document.querySelector('dialog[open]')) return;
    if (!(event.ctrlKey || event.metaKey || event.altKey)) return;
    if (shortcut(event) === 'Ctrl+KeyS') {
      const save = document.querySelector('.desk-editor [data-save-note]');
      if (save) {
        event.preventDefault();
        if (!event.repeat) save.click();
      }
      return;
    }
    if (event.repeat) return;
    const match = Object.entries(shortcuts()).find(([, chord]) => chord === shortcut(event));
    if (!match) return;
    if (match[0] !== 'search' && event.target.closest('input, textarea, select, [contenteditable]')) return;
    event.preventDefault();
    if (match[0] === 'search') palette();
    else go(match[0]);
  });
  return { entered, go, notify, canLeave, resource, remember, forget, setTimer,
    setDirty(value) { dirty = value; }, kinds, settings };
}
