import { studyDeck } from './flashcards.js';
import { fileLayer, isSource, sourceKey, exportGraph } from './layers.js';
import { readingLists, studyRoute } from './route.js';
import { graphScene } from './graph.js';

// Render text through DOM nodes or the safe Markdown and math renderers.
const lrKinds = { topic: 'Тема', item: 'Задание', material: 'Материал', document: 'Документ', note: 'Заметка' };
const lrLevels = { new: 'Не изучено', practice: 'Повторить', ready: 'Знаю' };
const lrOrigins = { personal: 'Личная дата', task: 'Из задания', schedule: 'Расписание ВШЭ', archive: 'Архив' };
const kindName = node => node.kind === 'digest' ? 'Заметка ИИ' : lrKinds[node.kind];
function math(ctx, el, text) {
  const block = el('p', 'lr-copy', text);
  ctx.renderMathText?.(block, text);
  return block;
}
const nodeKey = row => row.kind + ':' + row.id;
const examDay = value => value?.slice(0, 10);
const dayLabel = (value, year = false) => value ? new Date(examDay(value) + 'T12:00:00+03:00')
  .toLocaleDateString('ru-RU', { timeZone: 'Europe/Moscow', day: 'numeric', month: 'short',
    year: year ? 'numeric' : undefined }) : 'Без даты';
const timeLabel = value => value ? new Date(value).toLocaleString('ru-RU', {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Moscow',
}) : '';
const deckLabel = exam => exam.deadline
  ? dayLabel(exam.deadline, true) + (exam.deadline.length > 10 ? ' · ' + exam.deadline.slice(11, 16) + ' МСК' : '')
  : 'Дата уточняется';
const lrText = value => String(value || '').trim().toLowerCase().replaceAll('ё', 'е');
const weak = (ticket, today) => ticket.review_on && ticket.review_on <= today;
const lrKey = record => record?.id ? { id: record.id, version: record.version } : {};

function learningUI(ctx) {
  const { root, element: el, icon, signal } = ctx;
  const section = el('div', 'learning');
  root.replaceChildren(section);
  const api = (path, body) => ctx.api(path, { body, signal });
  const post = body => api('/api/learning', body);
  const warn = error => {
    if (!signal.aborted && error?.name !== 'AbortError') ctx.notify(error.message || 'Не удалось сохранить данные.');
  };
  function group(cls, ...nodes) {
    const div = el('div', 'lr-' + cls);
    div.append(...nodes.filter(node => node != null));
    return div;
  }
  const muted = text => el('p', 'lr-muted', text);
  const row = (...nodes) => group('row', ...nodes);
  const split = (...nodes) => group('split', ...nodes);
  const action = (label, callback, cls = '', symbol = '') => {
    const b = ctx.button(label, async event => {
      if (b.disabled || signal.aborted) return;
      try {
        const task = callback(event);
        if (typeof task?.then === 'function') {
          b.disabled = true;
          await task;
        }
      } catch (error) { warn(error); }
      finally { b.disabled = false; }
    }, cls);
    if (symbol) b.prepend(icon(symbol));
    return b;
  };
  function tool(label, title, callback) {
    const b = action(label, callback, 'lr-tool');
    b.title = title;
    b.setAttribute('aria-label', title);
    return b;
  }
  function field(text, control) {
    const label = el('label', 'lr-field');
    label.append(el('span', '', text), control);
    return label;
  }
  function control(value, maxLength, placeholder, type = 'text', required = false) {
    const item = el(type === 'textarea' ? 'textarea' : 'input');
    if (type !== 'textarea') item.type = type;
    if (maxLength) item.maxLength = maxLength;
    item.placeholder = placeholder || '';
    item.value = value ?? '';
    item.required = required;
    return item;
  }
  function options(select, choices, current = '') {
    select.replaceChildren(...Object.entries(choices).map(([value, name]) => new Option(name, value)));
    if (Object.hasOwn(choices, current)) select.value = current;
    return select;
  }
  function choice(name, choices, current) {
    const select = el('select');
    select.setAttribute('aria-label', name);
    return options(select, choices, current);
  }
  function modal(title, fields, onSubmit, submitLabel = 'Сохранить', destructive = false) {
    const dlg = el('dialog', 'lr-modal');
    dlg.setAttribute('aria-label', title);
    const form = el('form');
    const error = el('p', 'lr-error');
    error.setAttribute('role', 'alert');
    const close = () => dlg.close();
    const cancel = action(onSubmit ? 'Отмена' : 'Закрыть', close);
    const footer = row(cancel);
    const save = el('button', destructive ? 'lr-delete' : 'action', submitLabel);
    save.type = 'submit';
    if (onSubmit) footer.append(save);
    form.append(el('h2', '', title), ...fields, error, footer);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (!onSubmit || save.disabled) return;
      save.disabled = cancel.disabled = true;
      error.textContent = '';
      try {
        await onSubmit();
        close();
      } catch (reason) {
        error.textContent = reason.message || 'Не удалось сохранить данные.';
      } finally { save.disabled = cancel.disabled = false; }
    });
    dlg.append(form);
    section.append(dlg);
    dlg.addEventListener('cancel', event => { if (save.disabled) event.preventDefault(); });
    signal.addEventListener('abort', close, { once: true });
    dlg.addEventListener('close', () => {
      signal.removeEventListener('abort', close);
      dlg.remove();
    }, { once: true });
    dlg.showModal();
    return dlg;
  }
  function remove(kind, record, detail, after) {
    modal('Удалить «' + record.title + '»?', [muted(detail)], async () => {
      await post({ action: 'remove', kind, ...lrKey(record) });
      await after();
    }, 'Удалить', true);
  }
  const level = (value, fallback = 'Нет попыток') =>
    el('span', 'lr-level lr-' + (value || 'none'), lrLevels[value] || fallback);
  return { section, api, post, warn, el, group, muted, row, split, action, tool, field, control, options,
    choice, modal, remove, level };
}

export async function mountGraph(ctx) {
  const ui = learningUI(ctx);
  const { signal, go, params = {} } = ctx;
  const { section, api, post, warn, el, group, muted, row, split, action, tool, field, control, choice,
    options, modal, remove, level } = ui;
  let data = await api('/api/learning');
  if (signal.aborted) return;
  const digests = params.graphLayer === 'digests';
  const roadmap = params.graphLayer === 'roadmap';
  const extended = roadmap || params.extended || (!params.graphLayer &&
    !!(params.topicId || params.graphNode || params.tag || params.query));
  const graphLayer = roadmap ? 'roadmap' : digests ? 'digests' : 'files';
  let projection, waitingFor = params.sourceKey;
  const deck = studyDeck(ctx, ui, data.courses, () => {
    if (!digests || signal.aborted) return;
    resetIndex();
    if (waitingFor) {
      const match = projection.project(waitingFor);
      if (match) {
        waitingFor = '';
        selected = match;
        openPane(info, false);
      } else if (!deck.pending) {
        ctx.notify('Для этого файла нет конспекта. Проверь, есть ли в нём читаемый текст.');
        waitingFor = '';
      }
    }
    refresh();
  });
  const switchTo = (name, more = {}) => go('graph', {
    graphLayer: name, completedSteps: [...doneSteps], lastGoal: routeId || params.lastGoal, ...more,
  });
  const tabs = group('layers');
  tabs.setAttribute('role', 'tablist');
  tabs.setAttribute('aria-label', 'Граф знаний');
  for (const [id, label, icon] of [['files', 'Исходники', 'docs'], ['digests', 'Заметки ИИ', 'note'],
    ['roadmap', 'RoadMap', 'graph']]) {
    const button = action(label, () => switchTo(id), 'lr-layer', icon);
    button.setAttribute('role', 'tab');
    button.setAttribute('aria-selected', String(graphLayer === id));
    tabs.append(button);
  }
  tabs.addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    const step = event.key === 'ArrowRight' ? 1 : -1;
    tabs.children[([...tabs.children].indexOf(event.target) + step + 3) % 3].focus();
  });
  const save = only => {
    const nodes = extended ? all.filter(isSource) : all;
    const keys = new Set(nodes.map(nodeKey));
    const edges = lines.filter(edge => keys.has(edge.a) && keys.has(edge.b));
    return exportGraph(ctx, ui, nodes, edges, tags, data.courses, only);
  };
  const download = action('Obsidian', () => save(), 'lr-download', 'folder');
  download.setAttribute('aria-label', 'Экспорт в Obsidian');
  download.title = 'Скачать все файлы вкладки в формате Markdown';
  const cardsButton = action('Флэш-карточки', () => deck.open(), 'lr-cards-btn', 'cap');
  cardsButton.setAttribute('aria-label', 'Флэш-карточки');
  cardsButton.title = 'Флэш-карточки';
  const header = group('layer-bar', tabs, row(roadmap ? null : download, cardsButton));
  let selected = params.graphNode || (params.topicId ? 'topic:' + params.topicId : '');
  let remembered, rememberedPane;
  let all, index, connections, tags, shown, adjacency, lines, layer;
  let listOffset = 0, relatedOffset = 0, currentTag = params.tag || '', progress = null;
  let ai = {}, loading = true, request = 0;
  const course = choice('Предмет', { '': 'Все предметы', ...data.courses }, params.course || '');
  const kind = choice('Тип узла', { '': 'Все типы', ...(extended ? lrKinds : { document: 'Документ', material: 'Материал' }) });
  kind.hidden = digests;
  const tag = choice('Тег ИИ', { '': 'Все теги' });
  const allTags = '\u0001';
  const search = control('', 100, 'Поиск по графу', 'search');
  search.value = params.query || '';
  search.setAttribute('aria-label', 'Поиск по графу');
  const useAI = control('', null, '', 'checkbox');
  useAI.checked = true;
  const aiSwitch = field('Связи ИИ', useAI);
  const showReason = muted('');
  showReason.setAttribute('role', 'status');
  const restore = action('Скрытые', () => rejectedList());
  const retry = action('Обновить', async () => {
    if (digests) void deck.load();
    await loadAI(true);
  });
  const directory = group('directory');
  const map = group('map');
  const info = group('inspector');
  const suggestions = group('suggestions');
  const counts = el('span', 'lr-counts');
  const status = group('ai', counts, showReason, restore);
  const empty = group('empty', el('h2', '', 'Ничего не найдено'), action('Сбросить фильтры', () => digests && deck.error ? deck.load() : clearFilters));
  const orphans = control('', null, '', 'checkbox');
  orphans.checked = true;
  const depth = choice('Глубина', { 1: 'Один шаг', 2: 'Два шага', 3: 'Три шага' }, '1');
  const defaults = { size: 100, thickness: 100, fade: 50, center: 100, repulsion: 100,
    pull: 100, distance: 94, arrows: false, tagNodes: false, colors: 'topic' };
  const display = { ...defaults };
  const preference = 'autoparser.graph.v1';
  const resetters = [];
  let saved;
  try { saved = JSON.parse(localStorage.getItem(preference)); } catch {}
  function updateDisplay() {
    try { localStorage.setItem(preference, JSON.stringify(display)); } catch {}
    refresh();
  }
  function bind(key, input, property) {
    const initial = defaults[key];
    const valid = value => typeof initial === 'boolean' || (typeof initial === 'string'
      ? Array.from(input.options).some(option => option.value === value)
      : value >= Number(input.min) && value <= Number(input.max));
    if (typeof saved?.[key] === typeof initial && valid(saved[key])) display[key] = saved[key];
    input[property] = display[key];
    resetters.push(() => { input[property] = display[key] = initial; });
    input.addEventListener('input', () => { display[key] = input[property]; updateDisplay(); });
    return input;
  }
  function slider(name, key, min, max) {
    const input = control('', null, '', 'range');
    input.min = min;
    input.max = max;
    input.setAttribute('aria-label', name);
    return field(name, bind(key, input, 'valueAsNumber'));
  }
  function settingsGroup(name, open, ...contents) {
    const details = el('details');
    details.open = open;
    details.append(el('summary', '', name), group('setting-body', ...contents));
    return details;
  }
  const tagNodes = bind('tagNodes', control('', null, '', 'checkbox'), 'checked');
  const filters = group('filters', course, kind, tag, field('Одиночные узлы', orphans),
    aiSwitch, field('Теги как узлы', tagNodes), retry);
  const palette = bind('colors', choice('Цвет узлов', { topic: 'Выделять темы', mono: 'Один цвет',
    course: 'По предметам', level: 'По освоению' }), 'value');
  const arrows = bind('arrows', control('', null, '', 'checkbox'), 'checked');
  const settings = group('settings', settingsGroup('Фильтры', true, filters),
    settingsGroup('Отображение', true, palette, field('Направление изучения', arrows),
      slider('Размер узлов', 'size', 40, 200), slider('Толщина линий', 'thickness', 30, 300),
      slider('Порог подписей', 'fade', 0, 150)),
    settingsGroup('Силы', false, slider('К центру', 'center', 10, 250),
      slider('Отталкивание', 'repulsion', 15, 250), slider('Притяжение', 'pull', 10, 230),
      slider('Длина связей', 'distance', 35, 230)),
    action('Восстановить настройки', () => {
      for (const reset of resetters) reset();
      clearFilters();
      updateDisplay();
      plot.center();
    }),
    muted('Нажми на узел, чтобы открыть его. Правая кнопка или долгое нажатие покажут связи. При наведении подсказки ИИ отмечены пунктиром.'));
  const route = group('route');
  const routeGoal = choice('Цель подготовки', {});
  const routeList = group('itinerary');
  const routeHead = group('route-summary');
  const doneSteps = new Set(params.completedSteps || []);
  let books;
  let routeId = params.routeId || (roadmap && params.lastGoal) || '', routeStep = '';
  routeHead.setAttribute('aria-live', 'polite');
  routeGoal.addEventListener('change', () => {
    routeId = routeGoal.value;
    routeStep = '';
    refresh();
    route.closest('.lr-pane-body').scrollTop = 0;
  });
  const goalField = field('Цель подготовки', routeGoal);
  route.append(goalField, routeHead, routeList);
  function openRoute(id) {
    switchTo('roadmap', { routeId: id });
  }
  function rememberRoute() {
    ctx.remember?.('graph', { graphLayer, routeId, completedSteps: [...doneSteps] }, 'Граф знаний', 'graph');
  }
  function renderRoute() {
    const book = books.get(routeId);
    const plan = book || studyRoute(data, routeId, connections);
    const numbers = new Map(), routeKeys = new Set();
    routeList.replaceChildren();
    routeHead.replaceChildren();
    goalField.hidden = !routeGoal.options.length;
    if (!plan.steps.length) {
      routeHead.append(muted(plan.cycle ? 'Темы ссылаются друг на друга по кругу. Проверь связи «Сначала изучить».'
        : 'Добавь первую тему, чтобы собрать маршрут.'), plan.cycle
          ? action('Проверить связи', () => choose('topic:' + routeId))
          : action('Добавить тему', () => editTopic(), '', 'plus'));
      return;
    }
    const total = plan.steps.length;
    const complete = step => doneSteps.has(step.key) || step.state === 'ready';
    const finished = plan.steps.filter(complete).length;
    const next = plan.steps.find(step => !complete(step));
    const subject = data.courses[plan.steps.at(-1).topic.course];
    const nextExam = data.exams.find(exam => exam.deadline && exam.deadline.slice(0, 10) >= data.today &&
      plan.steps.at(-1).cards.some(ticket => ticket.exam_id === exam.id));
    const head = split(muted(nextExam ? nextExam.title + ' · ' + dayLabel(nextExam.deadline) : subject), el('strong', '', finished + ' из ' + total));
    const bar = el('progress');
    bar.setAttribute('aria-label', 'Пройдено тем');
    bar.max = total;
    bar.value = finished;
    routeHead.append(head, bar);
    if (book) routeHead.append(muted('В порядке названий файлов'));
    if (!next) routeHead.append(el('strong', 'lr-ready', 'Все темы пройдены'));
    if (!plan.steps.some(step => step.key === routeStep)) routeStep = next?.key || plan.steps.at(-1).key;
    for (const [i, step] of plan.steps.entries()) {
      const { topic, resources, cards, key } = step;
      routeKeys.add(key);
      for (const { other } of resources) routeKeys.add(nodeKey(other));
      numbers.set(key, { n: i + 1, complete: complete(step), active: key === routeStep });
      const stepTitle = action(topic.title, () => choose(key), 'lr-text-action');
      stepTitle.title = book ? 'Свойства файла' : 'Свойства темы';
      const number = el('span', 'lr-stop', complete(step) ? '✓' : String(i + 1));
      const label = complete(step) ? el('span', 'lr-level lr-ready', 'Пройдено') : level(step.state);
      const stepBody = group('step-body', split(stepTitle, label));
      const line = group('step', number, stepBody);
      if (key === routeStep) line.setAttribute('aria-current', 'step');
      if (complete(step)) line.classList.add('lr-passed');
      if (step.reminder && !complete(step)) {
        stepBody.append(group('recall', el('strong', '', 'Из прошлой попытки'), math(ctx, el, step.reminder)));
      }
      const links = group('study-links');
      function resourceButton(edge) {
        const { other } = edge;
        const icon = { document: 'docs', material: 'book', note: 'note', item: 'today' }[other.kind];
        const link = action(other.title, () => openResource(other), 'lr-study-link', icon);
        link.title = lrKinds[other.kind] + ' · ' + other.title;
        if (edge.ai) link.append(el('span', 'lr-inferred', 'ИИ'));
        return link;
      }
      function cardButton(ticket) {
        const b = action(ticket.title, () => go('exams', { id: ticket.exam_id, ticketId: ticket.id }), 'lr-study-link', 'cap');
        b.title = 'Билет · ' + ticket.prompt;
        return b;
      }
      const reading = resources.find(edge => edge.other.kind !== 'item');
      const task = resources.find(edge => edge.other.kind === 'item');
      if (reading) links.append(resourceButton(reading));
      if (reading && isSource(reading.other)) links.append(action('Повторить по карточкам',
        () => deck.open(nodeKey(reading.other)), 'lr-study-link', 'bolt'));
      if (cards.length) links.append(cardButton(cards[0]));
      if (task) links.append(resourceButton(task));
      const extras = [...resources.filter(edge => edge !== reading && edge !== task).map(resourceButton),
        ...cards.slice(1).map(cardButton)];
      if (extras.length) {
        const extra = el('details');
        extra.append(el('summary', '', 'Ещё ' + extras.length), ...extras);
        links.append(extra);
      }
      if (book) links.append(action('Открыть файл', () => openResource(topic), 'lr-study-link', 'docs'),
        action('Карточки', () => deck.open(key), 'lr-study-link', 'cap'));
      if (!links.childElementCount) links.append(action('Разобрать с репетитором',
        () => go('tutor', { topic: topic.title, course: topic.course }), 'lr-study-link', 'book'));
      stepBody.append(links);
      if (step.state !== 'ready') {
        const start = cards.length && !complete(step) && key === routeStep
          ? action('Проверить себя', () => go('exams', { id: cards[0].exam_id, ticketId: cards[0].id }), 'action', 'cap')
          : null;
        const mark = action(complete(step) ? 'Вернуть в план' : 'Пройдено', () => {
          if (doneSteps.has(key)) doneSteps.delete(key);
          else doneSteps.add(key);
          routeStep = '';
          refresh();
          routeList.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest' });
        }, 'lr-mark', complete(step) ? 'history' : 'done');
        mark.setAttribute('aria-label', (complete(step) ? 'Вернуть в план' : 'Отметить пройденным') + ' · ' + topic.title);
        stepBody.append(row(start, mark));
      }
      routeList.append(line);
    }
    return { ...plan, routeKeys, numbers };
  }
  const toolbar = group('graph-actions');
  const panels = new Map();
  let pane = null, local = false;
  function glyph(name, symbol, fn) {
    const button = tool('', name, fn);
    button.append(ctx.icon(symbol));
    return button;
  }
  function openPane(target, redraw = true) {
    if (target === route && pane !== route) {
      routeId ||= index?.get(selected)?.kind === 'topic' ? index.get(selected).id : data.topics[0]?.id || routeGoal.value;
      routeGoal.value = routeId || '';
      local = false;
    }
    pane = target;
    section.classList.toggle('lr-route-open', pane === route);
    for (const [content, { shell, button }] of panels) {
      shell.hidden = target !== content;
      button.setAttribute('aria-expanded', String(!shell.hidden));
      button.setAttribute('aria-pressed', String(!shell.hidden));
    }
    section.classList.toggle('lr-pane-open', !!target);
    if (redraw && layer) refresh();
  }
  function panel(name, symbol, content, ...extra) {
    const button = glyph(name, symbol, () => openPane(pane === content ? null : content));
    const close = glyph('Закрыть панель', 'close', () => { openPane(null); button.focus(); });
    const shell = group('pane', group('pane-head', el('strong', '', name), close), group('pane-body', ...extra, content));
    shell.setAttribute('role', 'region');
    shell.setAttribute('aria-label', name);
    panels.set(content, { shell, button });
    toolbar.append(button);
    return shell;
  }
  const localButton = glyph('Локальный граф', 'graph', () => {
    if (pane === route) openPane(null, false);
    local = !local;
    if (local) {
      // The query found a node. Its neighbours need not match that query.
      currentTag = search.value = course.value = kind.value = tag.value = '';
      orphans.checked = true;
      info.dataset.chosen = 'true';
      openPane(null, false);
    }
    refresh();
  });
  const add = glyph('Добавить тему', 'plus', () => editTopic());
  const expand = action('Все узлы', () => switchTo('files', { extended: !extended }), 'lr-expand', 'folder');
  expand.setAttribute('aria-pressed', String(!!extended));
  expand.title = 'Включить темы, задания и личные заметки';
  expand.setAttribute('aria-label', 'Все узлы');
  if (!digests && !roadmap) toolbar.append(expand);
  if (extended) toolbar.append(add);
  toolbar.append(localButton);
  const pathPane = panel('Маршрут подготовки', 'cap', route);
  panels.get(route).button.hidden = !roadmap;
  const lists = panel('Список узлов', 'menu', directory, suggestions);
  const inspector = panel('Свойства узла', 'split', info);
  const optionsPane = panel('Настройки графа', 'settings', settings);
  const finder = group('finder', ctx.icon('search'), search);
  const clear = action('', clearFilters, 'lr-clear');
  clear.title = 'Очистить фильтры';
  clear.setAttribute('aria-label', clear.title);
  const scope = group('scope', depth, clear);
  const bar = group('graph-bar', finder, toolbar);
  section.classList.add('lr-graph');
  section.classList.toggle('lr-digests', digests);
  section.append(header, el('h1', '', 'Граф знаний'), map, bar, scope, status, empty, lists, inspector, optionsPane, pathPane);
  const plot = graphScene(map, ctx, ui, {
    select(key, inspect) {
      if (key.startsWith('tag:')) {
        currentTag = key.slice(4);
        local = false;
        search.value = course.value = kind.value = '';
        orphans.checked = true;
        openPane(null, false);
        showTags();
        refresh();
        return;
      }
      const node = index.get(key);
      if (!node) return;
      if (pane === route && !inspect) {
        if (node.kind === 'topic' || books.has(routeId)) {
          routeStep = key;
          refresh();
          routeList.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest' });
        } else openResource(node);
        return;
      }
      if (node.kind === 'topic' || digests || inspect) choose(key);
      else {
        rememberNode(key, true);
        openResource(node);
      }
    },
    close() { openPane(null); },
  });
  openPane(params.topicId || (params.graphNode && !params.tag && params.inspect !== false) ? info : null);
  function rememberNode(key, inspect) {
    const source = digests && inspect && index.get(key);
    ctx.remember?.('graph', { graphLayer, extended, graphNode: key, inspect, completedSteps: [...doneSteps],
      sourceKey: source ? sourceKey(source) : waitingFor,
      lastGoal: routeId || params.lastGoal }, 'Граф знаний', 'graph');
  }
  if (params.graphNode || params.topicId) info.dataset.chosen = 'true';
  function clearFilters() {
    currentTag = tag.value = course.value = kind.value = search.value = '';
    useAI.checked = orphans.checked = true;
    local = false;
    depth.value = '1';
    listOffset = 0;
    refresh();
  }
  section.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.target.closest('dialog') || (event.target === search && search.value)) return;
    if (pane) openPane(null);
    else if (local) { local = false; refresh(); }
    else clearFilters();
    plot.canvas.focus();
  });
  for (const input of [course, kind, tag, search, useAI, orphans, depth]) input.addEventListener('input', () => {
    listOffset = 0;
    if (input === tag && tag.value === allTags) {
      tag.value = currentTag;
      return pickTag();
    }
    if (input === tag) currentTag = tag.value;
    if (input === useAI && !useAI.checked) currentTag = tag.value = '';
    refresh();
  });

  // Only the visible slice needs DOM nodes. The complete collection remains searchable.
  function paginate(rows, size, name, render, offset = 0) {
    const bar = group('pager');
    const last = Math.max(0, Math.floor((rows.length - 1) / size) * size);
    if (!last) { render(rows, 0); return bar; }
    const status = el('span');
    status.setAttribute('aria-live', 'polite');
    function jump(label, title, target) {
      const b = ctx.button(label, () => show(target()), 'lr-tool');
      b.title = title + ' страница ' + name;
      b.setAttribute('aria-label', b.title);
      return b;
    }
    const first = jump('«', 'Первая', () => 0);
    const prev = jump('‹', 'Предыдущая', () => offset - size);
    const next = jump('›', 'Следующая', () => offset + size);
    const end = jump('»', 'Последняя', () => last);
    bar.append(first, prev, status, next, end);
    function show(start) {
      offset = Math.max(0, Math.min(start, last));
      status.textContent = (offset + 1) + '–' + Math.min(rows.length, offset + size) + ' из ' + rows.length;
      first.disabled = prev.disabled = !offset;
      end.disabled = next.disabled = offset === last;
      render(rows.slice(offset, offset + size), offset);
    }
    show(offset);
    return bar;
  }

  function showTags() {
    const names = layer.names.slice(0, 96);
    if (!loading && !layer.names.includes(currentTag)) currentTag = '';
    if (currentTag && !names.includes(currentTag)) names.push(currentTag);
    options(tag, { '': 'Все теги', ...Object.fromEntries(names.map(value => [value, '#' + value])) }, currentTag);
    if (layer.names.length > 96) tag.add(new Option('Поиск по всем тегам…', allTags));
    tag.disabled = !layer.names.length;
  }
  function pickTag() {
    const query = control('', 50, 'Часть названия', 'search');
    const holder = group('records');
    const pages = group('choices');
    const picker = modal('Все теги', [field('Поиск тегов', query), pages, holder]);
    function show() {
      const q = lrText(query.value);
      pages.replaceChildren(paginate(layer.names.filter(value => lrText(value).includes(q)), 24, 'тегов', names => {
        holder.replaceChildren(...names.map(name => action('#' + name, () => {
          currentTag = name;
          showTags();
          refresh();
          picker.close();
        }, 'lr-text-action')));
        if (!names.length) holder.append(muted('Тег не найден.'));
      }));
    }
    query.addEventListener('input', show);
    show();
  }

  function editTopic(topic = {}) {
    const title = control(topic.title, 100, 'Например, собственные значения', 'text', true);
    const subject = choice('Предмет', data.courses, topic.course || course.value || index.get(selected)?.course);
    const mastery = choice('Уровень', lrLevels, topic.mastery || 'new');
    subject.disabled = Boolean(topic.id);
    modal(topic.id ? 'Изменить тему' : 'Новая тема', [
      field('Название темы', title), field('Предмет', subject), field('Уровень', mastery),
    ], async () => {
      const result = await post({ action: 'topic', ...lrKey(topic), title: title.value,
        course: subject.value, mastery: mastery.value });
      await reload('topic:' + result.id);
    });
  }

  function editLink(node) {
    const topic = node.kind === 'topic';
    if (!topic && !data.topics.length) return editTopic({ course: node.course });
    const types = topic ? { ...lrKinds, topic: 'Сначала изучить тему' } : { topic: 'Тема' };
    const type = choice('Вид связи', types);
    const target = choice('Что связать', {});
    const filter = control('', 100, 'Часть названия', 'search');
    const hint = muted('');
    const pages = group('choices');
    const linked = new Set(data.links.flatMap(link => {
      if (topic && link.topic_id === node.id) return [link.kind + ':' + link.target_id];
      if (!topic && link.kind === node.kind && link.target_id === node.id) return ['topic:' + link.topic_id];
      return [];
    }));
    function showTargets() {
      const query = lrText(filter.value);
      const matches = all.filter(entry => entry.kind === type.value && nodeKey(entry) !== nodeKey(node)
        && !linked.has(nodeKey(entry)) && lrText(entry.title).includes(query));
      matches.sort((a, b) => Number(b.course === node.course) - Number(a.course === node.course)
        || a.title.localeCompare(b.title, 'ru'));
      pages.replaceChildren(paginate(matches, 40, 'вариантов', entries => {
        const choices = entries.map(entry => new Option(entry.title + ' · ' + data.courses[entry.course], entry.id));
        target.replaceChildren(...(choices.length ? choices : [new Option('Нет подходящих записей', '')]));
      }));
      hint.textContent = type.value === 'topic' && topic
        ? 'Стрелка пойдёт от выбранной темы к теме «' + node.title + '».' : 'Связь появится у обоих узлов.';
    }
    target.required = true;
    type.addEventListener('input', showTargets);
    filter.addEventListener('input', showTargets);
    showTargets();
    modal('Связать с «' + node.title + '»', [field('Вид связи', type), field('Поиск', filter),
      field(topic ? 'Связанный узел' : 'Тема', target), pages, hint], async () => {
      await post({ action: 'link', topic_id: topic ? node.id : target.value,
        kind: topic ? type.value : node.kind, target_id: topic ? target.value : node.id });
      await reload(nodeKey(node));
    }, 'Связать');
  }

  async function history(node) {
    const result = await api('/api/learning/topics/' + encodeURIComponent(node.id) + '/errors');
    if (signal.aborted) return;
    const entries = result.errors.map(error => {
      const line = group('entry', el('strong', '', error.title), muted(timeLabel(error.tried_at)),
        math(ctx, el, error.mistake || 'Нужно повторить'));
      if (error.round_id) line.append(action('К попытке', () => go('exams', {
        id: error.exam_id, roundId: error.round_id, ticketId: error.ticket_id,
      })));
      return line;
    });
    modal('Ошибки · ' + node.title, entries.length ? [muted('Последние записи из тренировок и репетитора.'),
      group('records', ...entries)] : [muted('Замечаний по этой теме пока нет.')]);
  }

  function openResource(node) {
    if (node.kind === 'note') go('notes', { noteId: node.id });
    if (node.kind === 'item') go('focus', { itemId: node.id });
    if (node.kind === 'document') go('materials', { documentId: node.id });
    if (node.kind === 'material') go('materials', { materialId: node.id });
  }
  async function feedback(entry, reject) {
    await api('/api/graph-ai', { key: entry.key, reject });
    await loadAI();
    if (!signal.aborted) ctx.notify(reject ? 'Скрыто. Вернуть можно в списке скрытых.' : 'Запись восстановлена.');
  }
  const edgeKey = (edge, side) => edge[side + '_kind'] + ':' + edge[side + '_id'];
  function rejectedList() {
    const holder = group('records');
    const pages = group('choices');
    const picker = modal('Скрытые теги и связи', [pages, holder]);
    const title = key => index.get(projection ? projection.project(key) : key)?.title || 'Недоступный узел';
    function show(offset) {
      if (!ai.rejected?.length) return picker.close();
      pages.replaceChildren(paginate(ai.rejected, 16, 'скрытых записей', (entries, start) => {
        holder.replaceChildren();
        for (const entry of entries) {
          const text = entry.tag ? title(nodeKey(entry)) + ' · #' + entry.tag
            : title(edgeKey(entry, 'from')) + ' ↔ ' + title(edgeKey(entry, 'to'));
          holder.append(group('entry', split(el('span', '', text), action('Вернуть', async () => {
            await feedback(entry, false);
            show(start);
          }))));
        }
      }, offset));
    }
    show(0);
  }
  async function loadAI(reloadBase = false) {
    const version = ++request;
    loading = true;
    progress = null;
    modelStatus();
    try {
      let retried = false;
      while (version === request && !signal.aborted) {
        if (reloadBase) {
          const fresh = await api('/api/learning');
          if (signal.aborted || version !== request) return;
          data = fresh;
          resetIndex();
          ai = {};
          progress = null;
          refresh();
          reloadBase = false;
        }
        let result;
        try { result = await api('/api/graph-ai'); }
        catch (error) {
          if (error.status !== 409 || retried) throw error;
          retried = true;
          reloadBase = true;
          continue;
        }
        if (signal.aborted || version !== request) return;
        if (!result.pending) { ai = result; break; }
        progress = result.progress;
        modelStatus();
        await new Promise(resolve => setTimeout(resolve, 300));
      }
    } catch (reason) {
      if (version === request) ai = { available: false, reason: reason.message || 'Не удалось получить связи ИИ.' };
    }
    if (version !== request || signal.aborted) return;
    loading = false;
    refresh();
  }
  function modelStatus() {
    const count = ai.total > ai.indexed ? ' · Обработано ' + ai.indexed + ' из ' + ai.total : '';
    const pending = progress == null ? 'E5 small ищет связи…' : 'E5 small · локальный анализ ' + progress + '%';
    const model = ai.model === 'intfloat/multilingual-e5-small' ? 'E5 small · локально' : ai.model;
    showReason.textContent = loading ? pending
      : ai.available ? [model || 'E5 small · локально', 'Тегов ' + (ai.tags?.length || 0),
        'Связей ИИ ' + (ai.edges?.length || 0)].join(' · ') + count
        : (ai.reason || 'Поиск по смыслу E5 недоступен.') + ' Ручные связи работают.';
    aiSwitch.hidden = !ai.available;
    tagNodes.disabled = !ai.available || !useAI.checked || !ai.tags?.length;
    restore.hidden = !ai.rejected?.length;
    restore.textContent = 'Скрытые · ' + (ai.rejected?.length || 0);
    retry.disabled = loading;
    showReason.title = showReason.textContent;
  }
  function choose(key) {
    const entry = index.get(key);
    if (!entry || signal.aborted) return;
    if (!shown?.some(node => nodeKey(node) === key)) {
      if (course.value !== entry.course) course.value = '';
      if (kind.value !== entry.kind) kind.value = '';
      currentTag = search.value = tag.value = '';
    }
    waitingFor = '';
    selected = key;
    openPane(info, false);
    info.dataset.chosen = 'true';
    refresh(true);
  }
  async function reload(key) {
    data = await api('/api/learning');
    if (signal.aborted) return;
    resetIndex();
    if (key && index.has(key)) choose(key);
    else refresh();
    void loadAI();
  }
  function resetIndex() {
    layer = null;
    projection = extended ? null : fileLayer(data, digests ? deck.notes : null);
    all = projection?.rows || [...data.topics.map(topic => ({ ...topic, kind: 'topic' })), ...data.resources];
    index = new Map(all.map(node => [nodeKey(node), node]));
    books = roadmap ? readingLists(data) : new Map();
    if (!index.has('topic:' + routeId) && !books.has(routeId)) routeId = '';
    options(routeGoal, Object.fromEntries([...data.topics.map(topic => [topic.id,
      topic.title + ' · ' + data.courses[topic.course]]), ...Array.from(books, ([id, book]) => [id, book.label])]), routeId);
    suggestions.replaceChildren();
    if (extended && data.suggestions?.length) {
      const select = choice('Тема репетитора', Object.fromEntries(data.suggestions.map((entry, i) =>
        [i, entry.title + ' · ' + data.courses[entry.course]])));
      suggestions.append(muted('Из репетитора'), select,
        action('Добавить в граф', () => editTopic(data.suggestions[Number(select.value)]), '', 'plus'));
    }
  }
  function prepareLayer() {
    if (layer?.data === data && layer.ai === ai && layer.enabled === useAI.checked) return;
    adjacency = new Map(all.map(node => [nodeKey(node), new Set()]));
    lines = [];
    connections = new Map();
    tags = new Map();
    function add(edge) {
      if (projection && adjacency.get(edge.a)?.has(edge.b)) return;
      if (edge.a === edge.b || !adjacency.has(edge.a) || !adjacency.has(edge.b)) return;
      for (const [left, right] of [[edge.a, edge.b], [edge.b, edge.a]]) {
        adjacency.get(left).add(right);
        if (!connections.has(left)) connections.set(left, []);
        connections.get(left).push({ ...edge, other: index.get(right) });
      }
      lines.push(edge);
    }
    const project = name => projection ? projection.project(name) : name;
    if (projection) { for (const edge of projection.links) add(edge); }
    else for (const link of data.links) add({ a: link.kind + ':' + link.target_id,
      b: link.from_kind ? link.from_kind + ':' + link.from_id : 'topic:' + link.topic_id,
      directed: !link.readonly && link.kind === 'topic', link });
    const tagIndex = new Map(), tagLinks = [];
    if (ai.available && useAI.checked) {
      for (const edge of ai.edges || []) add({ a: project(edgeKey(edge, 'from')), b: project(edgeKey(edge, 'to')), ai: edge });
      for (const entry of ai.tags || []) {
        const key = project(nodeKey(entry));
        if (!index.has(key)) continue;
        if (!tags.has(key)) tags.set(key, []);
        tags.get(key).push(entry);
        const hub = 'tag:' + entry.tag;
        if (!tagIndex.has(hub)) tagIndex.set(hub, { kind: 'tag', title: '#' + entry.tag, id: entry.tag });
        tagLinks.push({ a: key, b: hub, tag: true });
      }
    }
    const names = Array.from(tagIndex.values(), node => node.id).sort((a, b) => a.localeCompare(b, 'ru'));
    layer = { data, ai, enabled: useAI.checked, names, tagIndex, tagLinks };
    showTags();
  }
  function refresh(reveal = false) {
    if (signal.aborted) return;
    prepareLayer();
    const routing = pane === route;
    if (routing && !routeId) routeId = routeGoal.value;
    const plan = routing && renderRoute();
    finder.hidden = routing;
    scope.hidden = routing;
    const q = lrText(search.value);
    shown = all.filter(node => {
      if (routing) return !plan || plan.routeKeys.has(nodeKey(node));
      if (kind.value && node.kind !== kind.value || course.value && node.course !== course.value) return false;
      const keywords = (tags.get(nodeKey(node)) || []).map(entry => entry.tag);
      if (!tag.disabled && tag.value && !keywords.includes(tag.value)) return false;
      return !q || lrText([node.title, data.courses[node.course], node.body, ...keywords].join(' ')).includes(q);
    });
    const visible = new Set(shown.map(nodeKey));
    if (!routing && !orphans.checked) {
      const connected = new Set();
      if (display.tagNodes) for (const key of tags.keys()) connected.add(key);
      for (const edge of lines) if (visible.has(edge.a) && visible.has(edge.b)) {
        connected.add(edge.a);
        connected.add(edge.b);
      }
      shown = shown.filter(node => connected.has(nodeKey(node)));
      for (const key of visible) if (!connected.has(key)) visible.delete(key);
    }
    function degree(key) {
      let count = 0;
      for (const other of adjacency.get(key)) if (visible.has(other)) count++;
      return count;
    }
    if (!visible.has(selected) || (!data.topics.length && !params.topicId && !loading && !info.dataset.chosen)) {
      let best = -1;
      selected = '';
      for (const node of shown) {
        const key = nodeKey(node);
        const rank = degree(key) + (node.kind === 'topic' ? .5 : 0);
        if (rank > best) { best = rank; selected = key; }
      }
    }
    const records = [];
    const tagged = new Map();
    if (!routing && display.tagNodes) {
      for (const link of layer.tagLinks) if (visible.has(link.a)) {
        if (!tagged.has(link.b)) tagged.set(link.b, []);
        tagged.get(link.b).push(link.a);
      }
    }
    if (local && selected) {
      const reached = new Set([selected]);
      let frontier = [selected];
      for (let d = 0; d < Number(depth.value); d++) {
        const next = [];
        for (const key of frontier) {
          const neighbours = tagged.get(key) || adjacency.get(key);
          for (const other of neighbours) {
            if (visible.has(other) && !reached.has(other)) { reached.add(other); next.push(other); }
          }
          if (display.tagNodes) for (const entry of tags.get(key) || []) {
            const hub = 'tag:' + entry.tag;
            if (!reached.has(hub)) { reached.add(hub); next.push(hub); }
          }
        }
        frontier = next;
      }
      shown = shown.filter(node => reached.has(nodeKey(node)));
      for (const key of visible) if (!reached.has(key)) visible.delete(key);
      for (const key of tagged.keys()) if (!reached.has(key)) tagged.delete(key);
    }
    const graphLinks = plan?.links || lines.filter(edge => visible.has(edge.a) && visible.has(edge.b) &&
      (!plan || plan.edges.has(edge.link || edge.ai)));
    const filters = [course.value && data.courses[course.value], kind.value && lrKinds[kind.value],
      tag.value && '#' + tag.value, !orphans.checked && 'Со связями', !useAI.checked && 'Без ИИ'].filter(Boolean);
    clear.hidden = !filters.length;
    clear.textContent = filters.join(' · ') + '  ×';
    depth.hidden = !local;
    localButton.setAttribute('aria-pressed', String(local));
    localButton.disabled = !local && !shown.length;
    for (const data of shown) records.push({ key: nodeKey(data), data });
    if (tagged.size) {
      for (const link of layer.tagLinks) if (visible.has(link.a) && tagged.has(link.b)) graphLinks.push(link);
      for (const key of tagged.keys()) records.push({ key, data: layer.tagIndex.get(key) });
    }
    counts.textContent = 'Узлов ' + records.length + ' · Связей ' + graphLinks.length;
    empty.hidden = !!shown.length;
    empty.querySelector('h2').textContent = all.length ? 'Ничего не найдено' : 'Здесь появятся твои темы и материалы';
    empty.querySelector('button').hidden = !all.length;
    empty.querySelector('button').textContent = 'Сбросить фильтры';
    download.disabled = (digests && deck.pending) || !all.some(row => isSource(row) || row.kind === 'digest');
    if (routing && !routeId) empty.hidden = true;
    if (!all.length && !extended) {
      empty.querySelector('h2').textContent = digests
        ? (deck.pending || deck.error ? deck.label : 'Нет исходников с читаемым текстом')
        : 'Добавь файл в разделе «Материалы»';
    }
    plot.update(records, graphLinks,
      pane === info || local ? selected : '', plan
        ? { ...display, arrows: true, steps: plan.numbers, distance: 128, colors: 'topic' } : display, Object.keys(data.courses), local);
    if (reveal || remembered == null && params.graphNode) {
      listOffset = Math.max(0, Math.floor(shown.findIndex(node => nodeKey(node) === selected) / 24) * 24);
    }
    const inspect = pane === info;
    if (routing) {
      rememberRoute();
      rememberedPane = 'route';
    } else if (remembered !== selected || rememberedPane !== inspect) {
      if (remembered !== selected) relatedOffset = 0;
      rememberNode(selected, inspect);
      remembered = selected;
      rememberedPane = inspect;
    }
    renderInfo(index.get(selected));
    renderDirectory();
    modelStatus();
    if (digests) {
      showReason.textContent = deck.label;
      showReason.title = deck.label;
    }
    if (digests && !all.length && deck.error) {
      empty.querySelector('button').hidden = false;
      empty.querySelector('button').textContent = 'Повторить';
    }
    if (routing) showReason.textContent = plan?.links ? 'Порядок чтения' : 'Пунктиром показаны рекомендации ИИ';
    if (projection && !digests && ai.available && !loading) {
      showReason.textContent = showReason.textContent.split(' · Тегов')[0] + ' · Тегов ' + layer.names.length +
        ' · Связей ИИ ' + lines.filter(edge => edge.ai).length;
    }
  }
  function renderDirectory() {
    const title = el('h2', '', 'Всего · ' + shown.length);
    const listing = group('catalog');
    const pages = paginate(shown, 24, 'списка узлов', (rows, start) => {
      listOffset = start;
      listing.replaceChildren();
      for (const node of rows) {
        const item = action('', () => {
          choose(nodeKey(node));
          info.scrollIntoView({ block: 'nearest' });
          info.querySelector('h2')?.focus({ preventScroll: true });
        }, 'lr-result');
        item.setAttribute('aria-pressed', String(nodeKey(node) === selected));
        item.append(el('strong', '', node.title),
          el('span', '', kindName(node) + ' · ' + (data.courses[node.course] || 'Другой предмет')));
        listing.append(item);
      }
      if (!shown.length) listing.append(muted(all.length ? 'Проверь поиск или фильтры.' : 'Начни с первой темы.'));
    }, listOffset);
    directory.replaceChildren(split(title, pages), listing);
  }
  function renderInfo(node) {
    info.replaceChildren();
    if (!node) {
      info.append(muted('Выбери узел на карте или в списке.'));
      return;
    }
    const topic = node.kind === 'topic';
    const title = el('h2', '', node.title);
    title.tabIndex = -1;
    const sub = [kindName(node), data.courses[node.course],
      node.done ? 'Выполнено' : node.pages ? node.pages + ' стр.' : null].filter(Boolean).join(' · ');
    info.append(muted(sub), title);
    const controls = row();
    if (!extended) {
      if (digests) {
        const rendered = group('abstract');
        if (node.model === 'qwen3:4b-instruct') {
          info.append(muted('Фрагменты из исходника. Ключевые места выделила ' + (ctx.localModel || 'Qwen3 4B Instruct') + '.'));
        }
        if (ctx.renderMarkup) ctx.renderMarkup(rendered, node.body);
        else rendered.textContent = node.body;
        info.append(rendered);
        const source = { kind: node.source_kind, id: node.source_id };
        controls.append(action('Исходник', () => openResource(source), '', 'docs'));
      } else {
        controls.append(action('Открыть', () => openResource(node), 'action', 'arrow'),
          action('Заметка ИИ', () => switchTo('digests', { sourceKey: nodeKey(node) }), '', 'note'));
      }
      controls.append(action('Карточки', () => deck.open(sourceKey(node)), '', 'cap'),
        action('Скачать .md', () => save(nodeKey(node))));
      info.append(controls);
    } else if (topic) {
      const status = row(level(node.mastery));
      if (node.review_on) status.append(muted(weak(node, data.today) ? 'Срок повторения наступил'
        : 'Следующий раз ' + dayLabel(node.review_on)));
      info.append(status);
      controls.append(action('Изменить', () => editTopic(node), '', 'edit'),
        action('Связать', () => editLink(node), '', 'plus'));
      info.append(controls);
      const repeat = row(action('К репетитору', () => go('tutor', { course: node.course, topic: node.title }), '', 'cap'),
        action('Ошибки', () => history(node)));
      info.append(repeat, action('Построить маршрут', () => openRoute(node.id), '', 'cap'));
    } else {
      controls.append(action('Открыть', () => openResource(node), 'action', 'arrow'),
        action(data.topics.length ? 'Связать с темой' : 'Добавить тему', () => editLink(node), '', 'plus'));
      info.append(controls);
    }
    const keywords = tags.get(selected) || [];
    if (keywords.length) {
      const list = row();
      for (const entry of keywords) {
        const filter = action('#' + entry.tag, () => {
          currentTag = tag.value === entry.tag ? '' : entry.tag;
          listOffset = 0;
          showTags();
          refresh();
        }, 'lr-text-action');
        filter.setAttribute('aria-pressed', String(entry.tag === tag.value));
        list.append(group('tag', filter, tool('×', 'Скрыть тег ' + entry.tag, () => feedback(entry, true))));
      }
      info.append(list);
    }
    const edges = connections.get(selected) || [];
    const manual = edges.filter(edge => !edge.ai);
    const auto = edges.filter(edge => edge.ai);
    const tickets = topic ? data.tickets.filter(item => item.topic_id === node.id) : [];
    if (!edges.length && !tickets.length) info.append(muted('У этого узла пока нет связей.'));
    const links = group('relations');
    function renderRelation(edge) {
      if (edge.ticket) {
        const { ticket } = edge;
        return group('relation', group('related', el('span', 'lr-kind', 'Билет'),
          action(ticket.title, () => go('exams', { id: ticket.exam_id, ticketId: ticket.id }), 'lr-text-action')));
      }
      const { other, link, ai: inferred } = edge;
      const label = inferred ? 'ИИ · Сходство ' + Number(inferred.score).toFixed(2).replace('.', ',')
        : edge.via || (edge.directed ? (edge.b === selected ? 'Сначала изучить' : 'Дальше') : kindName(other));
      const details = group('related', el('span', 'lr-kind', label),
        action(other.title, () => choose(nodeKey(other)), 'lr-text-action'));
      if (inferred?.tags?.length) details.append(muted(inferred.tags.map(value => '#' + value).join(' ')));
      let edit;
      if (inferred) edit = tool('×', 'Скрыть связь с «' + other.title + '»', () => feedback(inferred, true));
      else if (link.readonly) {
        if (!edge.via) details.append(muted(!link.from_kind || link.from_kind === 'note'
          ? 'Ссылка из заметки' : 'Ссылка из материала'));
      }
      else edit = tool('×', 'Убрать связь с «' + other.title + '»', async () => {
        await post({ action: 'unlink', topic_id: link.topic_id, kind: link.kind, target_id: link.target_id });
        await reload(selected);
      });
      const line = split(details, row(other.kind !== 'topic' && !digests
        ? tool('↗', 'Открыть «' + other.title + '»', () => openResource(other)) : null, edit));
      line.classList.add('lr-relation');
      if (inferred) line.classList.add('lr-similar');
      return line;
    }
    const entries = [...manual, ...auto, ...tickets.map(ticket => ({ ticket }))];
    const pages = paginate(entries, 16, 'связей', (rows, start) => {
      relatedOffset = start;
      links.replaceChildren(...rows.map(renderRelation));
    }, relatedOffset);
    if (links.childElementCount) info.append(pages, links);
    if (topic) info.append(action('Удалить тему', () => remove('topic', node,
      'Связи с темой будут удалены. Задания, материалы и заметки сохранятся.', () => reload()), 'lr-danger'));
  }

  resetIndex();
  if (roadmap) {
    routeId ||= data.links.find(link => !link.readonly && !link.from_kind && link.kind === 'topic')?.topic_id;
    openPane(route, false);
  }
  refresh(Boolean(params.topicId || params.graphNode));
  if (digests) void deck.load();
  void loadAI();
}

function untilExam(exam, today, time) {
  if (!exam.deadline) return 'Нет даты';
  const days = Math.round((Date.parse(examDay(exam.deadline)) - Date.parse(today)) / 86400000);
  if (days < 0) return 'Дата прошла';
  if (!days) {
    if (exam.deadline.length === 10) return 'Сегодня';
    const minutes = Math.ceil((Date.parse(exam.deadline) - time) / 60000);
    if (minutes <= 0) return 'Время наступило';
    return (minutes >= 60 ? Math.floor(minutes / 60) + ' ч ' : '') + (minutes % 60) + ' мин';
  }
  if (days === 1) return 'Завтра';
  const forms = { one: 'день', few: 'дня', many: 'дней' };
  return 'Через ' + days + ' ' + forms[new Intl.PluralRules('ru').select(days)];
}

export async function mountExams(ctx) {
  const ui = learningUI(ctx);
  const { signal, go, params = {} } = ctx;
  const { section, api, post, el, group, muted, row, split, action, field, control, choice,
    modal, remove, level } = ui;
  let data, selected = params.id, ticketId = params.ticketId, filter = '', sessionCleanup = () => {};
  const container = group('exam-page');
  section.append(container);
  signal.addEventListener('abort', () => sessionCleanup(), { once: true });

  async function load() {
    const overview = await api('/api/learning');
    if (signal.aborted) return;
    data = overview;
    if (!data.exams.some(exam => exam.id === selected)) {
      const byCourse = data.exams.filter(exam => !params.course || exam.course === params.course);
      const pending = byCourse.find(exam => data.rounds.some(r => r.exam_id === exam.id && r.phase !== 'finished'));
      const upcoming = byCourse.find(exam => examDay(exam.deadline) >= data.today);
      selected = (pending || upcoming || byCourse.at(-1) || data.exams[0])?.id;
    }
  }
  async function showList(id = selected, focus = null) {
    selected = id;
    ticketId = focus;
    filter = '';
    await load();
    if (signal.aborted) return;
    sessionCleanup();
    sessionCleanup = () => {};
    render();
  }
  async function showSession(id, focus, pendingDrafts) {
    const round = await api('/api/learning/rounds/' + encodeURIComponent(id));
    if (signal.aborted) return;
    const exam = data.exams.find(entry => entry.id === round.exam_id);
    if (!exam) return showList();
    selected = round.exam_id;
    ctx.remember?.('exams', { id: selected, roundId: round.id, ticketId: focus }, 'Экзамены', 'cap');
    sessionCleanup();
    sessionCleanup = renderSession(ctx, ui, container, exam, round, showSession,
      () => showList(round.exam_id), pendingDrafts);
    const target = focus && [...container.querySelectorAll('[data-ticket]')].find(item => item.dataset.ticket === focus);
    (target || container.querySelector('h1'))?.focus({ preventScroll: true });
    (target || container).scrollIntoView({ block: 'nearest' });
  }
  async function start(exam, settings) {
    const result = await post({ action: 'start', exam_id: exam.id, ...settings });
    try { await showSession(result.id); }
    catch (error) {
      if (!signal.aborted) await showList(exam.id);
      throw error;
    }
  }

  function editExam(exam = {}) {
    const title = control(exam.title, 160, 'Например, устный зачёт', 'text', true);
    const course = choice('Предмет', data.courses, exam.course || params.course);
    const day = control(examDay(exam.deadline), null, '', 'date', true);
    const time = control(exam.deadline?.slice(11, 16), null, '', 'time');
    course.disabled = Boolean(exam.id);
    modal(exam.id ? 'Изменить экзамен' : 'Новый экзамен', [field('Название экзамена', title),
      field('Предмет', course), group('pair', field('Дата', day), field('Время по Москве', time)),
      muted('Если время ещё неизвестно, оставь поле пустым.')], async () => {
      const deadline = day.value + (time.value ? 'T' + time.value : '');
      const result = await post({ action: 'exam', ...lrKey(exam), title: title.value, course: course.value, deadline });
      await showList(result.id);
    });
  }
  function editTicket(exam, ticket = {}) {
    const title = control(ticket.title, 160, 'Название или вопрос', 'text', true);
    const prompt = control(ticket.prompt, 2000, 'Условия задачи, дополнительные вопросы', 'textarea');
    const reference = control(ticket.reference, 2000, 'Свой ответ или критерии самопроверки', 'textarea');
    const topics = data.topics.filter(topic => topic.course === exam.course);
    const topic = choice('Тема графа', { '': 'Без привязки',
      ...Object.fromEntries(topics.map(item => [item.id, item.title])) }, ticket.topic_id || '');
    modal(ticket.id ? 'Изменить билет' : 'Новый билет', [field('Название билета', title), field('Вопросы', prompt),
      field('Ответ для сверки', reference), field('Тема графа', topic),
      muted('Ответ для сверки откроется после сдачи. Самооценка обновит уровень темы.')], async () => {
      const result = await post({ action: 'ticket', ...lrKey(ticket), exam_id: exam.id, title: title.value,
        prompt: prompt.value, reference: reference.value, topic_id: topic.value });
      await showList(exam.id, result.id);
    });
  }
  function mock(exam, tickets) {
    const max = Math.min(40, tickets.length);
    const count = control(Math.min(3, max), null, '', 'number', true);
    const minutes = control(20, null, '', 'number', true);
    count.min = minutes.min = '1';
    count.max = String(max);
    minutes.max = '240';
    modal('Пробный экзамен', [muted('Билеты выбираются случайно, без повторений.'),
      group('pair', field('Билетов, до ' + max, count), field('Минут, до 240', minutes)),
      muted('Таймер идёт и при закрытом окне. Когда время истечёт, откроется самопроверка сохранённых ответов.')],
      () => start(exam, { mode: 'mock', minutes: Number(minutes.value), count: Number(count.value) }), 'Начать');
  }
  function ticketRow(exam, ticket, active, index) {
    const details = el('details', 'lr-ticket');
    const title = el('summary');
    const due = weak(ticket, data.today);
    const status = due ? el('span', 'lr-level lr-practice', 'Пора повторить') : level(ticket.result, 'Новый');
    title.append(el('span', 'lr-number', String(index + 1).padStart(2, '0')), el('strong', '', ticket.title), status);
    details.open = ticketId === ticket.id;
    details.dataset.ticket = ticket.id;
    details.append(title);
    const body = group('ticket-info');
    if (ticket.prompt) body.append(math(ctx, el, ticket.prompt));
    const topic = data.topics.find(entry => entry.id === ticket.topic_id);
    if (topic) body.append(action('В графе · ' + topic.title, () => go('graph', { topicId: topic.id }), 'lr-text-action'));
    if (ticket.review_on) body.append(muted('Следующее повторение ' + dayLabel(ticket.review_on, true)));
    if (ticket.mistake) body.append(math(ctx, el, 'Заметка · ' + ticket.mistake));
    if (!active) body.append(row(
      action('Тренироваться', () => start(exam, { mode: 'ticket', ticket_id: ticket.id }), 'action', 'cap'),
      action('Изменить', () => editTicket(exam, ticket), '', 'edit'),
      action('Удалить', () => remove('ticket', ticket,
        'Билет исчезнет из списка. Прошлые попытки сохранятся в истории.', () => showList(exam.id)), 'lr-danger')));
    details.append(body);
    return details;
  }
  function renderDeck(exam, tickets, rounds) {
    const current = rounds.find(round => round.phase !== 'finished');
    const ready = tickets.filter(ticket => ticket.result === 'ready').length;
    const due = tickets.filter(ticket => weak(ticket, data.today)).length;
    const mistakes = tickets.filter(ticket => ticket.result === 'practice' || ticket.mistake).length;
    const title = split(group('intro', muted(lrOrigins[exam.origin] + ' · ' + exam.subject),
      el('h2', '', exam.title)), group('date', el('strong', '', untilExam(exam, data.today, Date.parse(data.now))),
      muted(deckLabel(exam))));
    const panel = group('deck', title);
    if (exam.warning) panel.append(muted(exam.warning));
    if (exam.origin === 'task' && exam.source_id) panel.append(action('Открыть задание',
      () => go('focus', { itemId: exam.source_id }), 'lr-text-action'));
    if (exam.origin === 'personal' && !current) {
      panel.append(row(action('Изменить дату', () => editExam(exam), 'lr-text-action'),
        action('Удалить экзамен', () => remove('exam', exam,
          'Все билеты и история тренировок этого экзамена будут удалены.', () => showList(null)), 'lr-danger')));
    }
    const progress = el('progress');
    progress.max = tickets.length || 1;
    progress.value = ready;
    progress.setAttribute('aria-label', 'Освоено билетов');
    const percent = tickets.length ? Math.round(100 * ready / tickets.length) : 0;
    panel.append(group('progress', split(el('strong', '', 'Знаю ' + ready + ' из ' + tickets.length),
      muted(percent + '%')), progress));
    if (current) {
      const text = current.phase === 'review' ? 'Проверь сохранённые ответы.' : 'Есть незаконченная тренировка.';
      panel.append(group('resume', muted(text), action(current.phase === 'review' ? 'К самопроверке' : 'Продолжить',
        () => showSession(current.id), 'action', 'cap')));
    } else if (tickets.length) {
      panel.append(row(action('Случайный билет', () => start(exam, { mode: 'ticket' }), 'action', 'cap'),
        action('Пробный экзамен', () => mock(exam, tickets), '', 'clock')));
    }
    const tools = split(el('h2', '', 'Билеты · ' + tickets.length), !current
      ? action('Добавить билет', () => editTicket(exam), '', 'plus') : null);
    const list = group('tickets');
    const deck = group('stack', panel, tools);
    if (tickets.length) {
      const views = { all: 'Все', repeat: 'Повторить · ' + due, errors: 'Ошибки · ' + mistakes };
      const buttons = row();
      function display(key) {
        filter = key;
        [...buttons.children].forEach(b => b.setAttribute('aria-pressed', String(b.dataset.view === filter)));
        list.replaceChildren();
        tickets.forEach((ticket, i) => {
          if (filter === 'repeat' && !weak(ticket, data.today)) return;
          if (filter === 'errors' && ticket.result !== 'practice' && !ticket.mistake) return;
          list.append(ticketRow(exam, ticket, current, i));
        });
        if (!list.childElementCount) list.append(muted(filter === 'errors'
          ? 'В последних попытках нет замечаний.' : 'На сегодня повторений нет.'));
      }
      for (const [key, name] of Object.entries(views)) {
        const button = action(name, () => display(key));
        button.dataset.view = key;
        buttons.append(button);
      }
      display(filter || 'all');
      deck.append(buttons);
    } else list.append(muted('Добавь вопросы или задачи для тренировки. К каждому билету можно привязать тему.'));
    deck.append(list);
    const history = rounds.filter(round => round.phase === 'finished');
    if (history.length) {
      const records = group('records');
      for (const round of history) {
        const title = round.mode === 'mock' ? 'Пробный экзамен' : 'Билет';
        records.append(group('entry', split(group('intro',
          el('strong', '', title + ' · Знаю ' + round.correct + ' из ' + round.count), muted(timeLabel(round.completed_at))),
        action('Разбор', () => showSession(round.id), '', 'arrow'))));
      }
      deck.append(el('h2', '', 'История попыток · ' + history.length), records);
    }
    return deck;
  }
  function render() {
    const exam = data.exams.find(entry => entry.id === selected);
    ctx.remember?.('exams', { id: selected, ticketId }, 'Экзамены', 'cap');
    const heading = split(group('intro', el('h1', '', 'Экзамены'),
      muted('К повторению сегодня · ' + data.tickets.filter(ticket => weak(ticket, data.today)).length)),
    action('Добавить экзамен', () => editExam(), 'action', 'plus'));
    container.replaceChildren(heading);
    if (!exam) {
      container.append(group('deck', el('h2', '', 'Пока нет дат экзаменов'),
        muted('Здесь появятся экзамены из заданий и расписания группы. Свою дату можно добавить вручную.')));
      return;
    }
    const menu = group('exam-list');
    menu.setAttribute('role', 'group');
    menu.setAttribute('aria-label', 'Выбор экзамена');
    const exams = [...data.exams].sort((a, b) => {
      const score = exam => !exam.deadline ? 2 : examDay(exam.deadline) < data.today ? 1 : 0;
      return score(a) - score(b);
    });
    const mobileMenu = choice('Выбрать экзамен', Object.fromEntries(exams.map(entry =>
      [entry.id, [dayLabel(entry.deadline), entry.title, entry.subject].join(' · ')])), selected);
    mobileMenu.className = 'lr-exam-picker';
    mobileMenu.addEventListener('change', () => {
      selected = mobileMenu.value;
      ticketId = filter = '';
      render();
      container.querySelector('.lr-exam-picker')?.focus({ preventScroll: true });
    });
    for (const entry of exams) {
      const item = action('', () => {
        selected = entry.id;
        ticketId = filter = '';
        render();
        container.querySelector('.lr-exam-list [aria-pressed="true"]')?.focus({ preventScroll: true });
      }, 'lr-result');
      item.setAttribute('aria-pressed', String(entry.id === selected));
      item.append(el('span', '', dayLabel(entry.deadline) + ' · ' + lrOrigins[entry.origin]),
        el('strong', '', entry.title), el('span', '', entry.subject));
      menu.append(item);
    }
    const tickets = data.tickets.filter(ticket => ticket.exam_id === selected);
    const rounds = data.rounds.filter(round => round.exam_id === selected);
    const deck = renderDeck(exam, tickets, rounds);
    container.append(group('exam-layout', mobileMenu, menu, deck));
    if (ticketId) [...deck.querySelectorAll('[data-ticket]')].find(item => item.dataset.ticket === ticketId)
      ?.scrollIntoView({ block: 'nearest' });
  }
  await load();
  if (signal.aborted) return;
  if (params.roundId) await showSession(params.roundId, ticketId);
  else render();
}

// Drafts are versioned independently. Each ticket has one write in flight, then the newest edit is flushed.
function renderSession(ctx, ui, container, exam, round, showSession, back, pendingDrafts = new Map()) {
  const { signal } = ctx;
  const { el, group, muted, row, split, action, field, control, modal, post, warn, level } = ui;
  const active = round.phase === 'active';
  const finished = round.phase === 'finished';
  const drafts = [];
  const ungraded = new Set();
  let interval, stopped = false, busy = false, expiring = false;
  function dirty() {
    if (stopped || signal.aborted) return;
    ctx.setDirty?.(drafts.some(draft => draft.record.answer !== draft.input.value || draft.writing)
      || [...ungraded].some(note => note.value.trim()));
  }
  const heading = active ? (round.mode === 'mock' ? 'Пробный экзамен' : 'Тренировка')
    : finished ? 'Разбор попытки' : 'Самопроверка';
  const title = el('h1', '', heading);
  title.tabIndex = -1;
  const timer = el('strong', 'lr-timer');
  timer.setAttribute('role', 'timer');
  const status = muted('');
  status.setAttribute('role', 'status');
  const ticketRows = group('stack');
  const controls = row();
  const discard = action('Отменить тренировку', () => modal('Отменить тренировку?',
    [muted('Ответы этой попытки будут удалены. Прошлые тренировки сохранятся.')], async () => {
      if (busy) return;
      busy = true;
      try {
        await Promise.allSettled(drafts.map(draft => draft.writing));
        await post({ action: 'discard', id: round.id });
        await back();
      } finally { busy = false; }
    }, 'Отменить тренировку', true), 'lr-danger');
  discard.hidden = finished || round.answers.some(answer => answer.result);
  const stack = group('session', split(group('intro', title, muted(exam.title + ' · ' + timeLabel(round.started_at))),
    timer), status, ticketRows, controls, discard);
  if (active && round.deadline) stack.firstElementChild.classList.add('lr-countdown');
  container.replaceChildren(stack);

  function save(draft) {
    clearTimeout(draft.scheduled);
    if (draft.writing) return draft.writing;
    draft.writing = (async () => {
      const record = draft.record;
      while (!stopped && !expiring && draft.input.value !== record.answer) {
        const answer = draft.input.value;
        draft.note.textContent = 'Сохранение…';
        const response = await post({ action: 'answer', id: round.id,
          ticket_id: record.ticket_id, revision: record.revision, answer });
        record.answer = answer;
        record.revision = response.revision;
      }
      draft.note.textContent = 'Сохранено';
    })().catch(error => {
      draft.note.textContent = error.message || 'Ошибка сохранения. Попробуй ещё раз.';
      throw error;
    }).finally(() => {
      draft.writing = null;
      dirty();
    });
    return draft.writing;
  }
  async function flush() {
    await Promise.all(drafts.map(save));
  }
  async function leave(callback) {
    if (busy || stopped || expiring) return;
    busy = true;
    drafts.forEach(draft => { draft.input.readOnly = true; });
    try {
      await flush();
      await callback();
    } finally {
      busy = false;
      if (!expiring) drafts.forEach(draft => { draft.input.readOnly = false; });
    }
  }
  const goBack = action(active ? 'Сохранить и выйти' : 'К билетам', () => {
    if (!active && ctx.canLeave && !ctx.canLeave()) return;
    return leave(back);
  });
  controls.append(goBack);
  function draftInput(holder, record) {
    const input = control(record.answer, 3000, 'Запиши рассуждение или ответ', 'textarea');
    input.rows = 6;
    const note = muted(record.revision ? 'Сохранено' : 'Можно ответить устно.');
    const draft = { input, record, note };
    drafts.push(draft);
    input.addEventListener('input', () => {
      if (busy || expiring) return;
      clearTimeout(draft.scheduled);
      dirty();
      note.textContent = 'Есть изменения';
      draft.scheduled = setTimeout(() => { save(draft).catch(() => {}); }, 350);
    });
    input.addEventListener('blur', () => {
      if (!busy && !expiring && input.value !== record.answer) save(draft).catch(() => {});
    });
    holder.append(field('Твой ответ', input), split(note,
      action('Сохранить ответ', () => save(draft), 'lr-text-action')));
  }
  function assessed(record) {
    const box = group('assessment', row(level(record.result), muted('Повторить ' + dayLabel(record.review_on, true))));
    if (record.mistake) box.append(math(ctx, el, record.mistake));
    return box;
  }
  function gradeInput(card, record) {
    if (record.result) {
      card.append(assessed(record));
      return;
    }
    const note = control('', 600, 'Что разобрать или повторить', 'textarea');
    ungraded.add(note);
    note.addEventListener('input', dirty);
    const grading = group('stack', field('Заметка об ошибке', note));
    async function grade(result) {
      if (busy || stopped) return;
      busy = true;
      try {
        const mistake = note.value.trim();
        const response = await post({ action: 'grade', id: round.id, ticket_id: record.ticket_id, result, mistake });
        if (stopped) return;
        discard.hidden = true;
        ungraded.delete(note);
        dirty();
        Object.assign(record, { result, mistake, review_on: response.review_on });
        grading.replaceWith(assessed(record));
        if (response.finished) await showSession(round.id);
        else {
          status.textContent = 'Осталось проверить · ' + round.answers.filter(entry => !entry.result).length;
          const control = ticketRows.querySelector('textarea');
          control?.focus();
        }
      } finally { busy = false; }
    }
    grading.append(row(action('Повторить', () => grade('practice')),
      action('Знаю', () => grade('ready'), 'action', 'done')));
    card.append(grading);
  }
  round.answers.forEach((record, i) => {
    const card = group('answer', muted('Билет ' + (i + 1) + ' из ' + round.answers.length),
      el('h2', '', record.title));
    card.dataset.ticket = record.ticket_id;
    card.tabIndex = -1;
    if (record.prompt) card.append(math(ctx, el, record.prompt));
    if (active) draftInput(card, record);
    else {
      card.append(group('quoted', muted('Твой ответ'),
        math(ctx, el, record.answer.trim() ? record.answer : 'Письменного ответа нет.')));
      const local = pendingDrafts.get(record.ticket_id);
      if (local && local !== record.answer) card.append(group('quoted', muted('Не успело сохраниться'),
        math(ctx, el, local)));
      if (record.reference?.trim()) card.append(group('quoted', muted('Твой ответ для сверки'),
        math(ctx, el, record.reference)));
      gradeInput(card, record);
      if (finished && record.answer.trim() && typeof ctx.reviewAnswer === 'function') {
        const holder = el('div', 'lr-review');
        card.append(action('Сверить с лекциями', () => ctx.reviewAnswer(holder, round.id, record.ticket_id),
          '', 'book'), holder);
      }
    }
    ticketRows.append(card);
  });
  if (active) {
    status.textContent = round.deadline ? 'Таймер идёт и после выхода.' : 'Без ограничения времени.';
    controls.append(action('Сдать на самопроверку', () => leave(async () => {
      await post({ action: 'seal', id: round.id });
      await showSession(round.id);
    }), 'action', 'done'));
  } else if (finished) {
    const correct = round.answers.filter(record => record.result === 'ready').length;
    status.textContent = 'Знаю ' + correct + ' из ' + round.answers.length + ' · ' + timeLabel(round.completed_at);
  } else status.textContent = 'Сравни ответы и оцени каждый билет. Оценки определяют даты повторений.';

  function visibility() {
    if (!active || stopped || busy || expiring || document.visibilityState !== 'hidden') return;
    flush().catch(warn);
  }
  function unload(event) {
    if (!drafts.some(draft => draft.record.answer !== draft.input.value)) return;
    event.preventDefault();
    event.returnValue = '';
  }
  if (active) {
    document.addEventListener('visibilitychange', visibility);
    window.addEventListener('beforeunload', unload);
  }
  if (active && round.deadline) {
    const end = Date.now() + Date.parse(round.deadline) - Date.parse(round.now);
    const review = async () => {
      await Promise.allSettled(drafts.map(draft => draft.writing));
      if (stopped) return;
      const unsaved = new Map(drafts.map(draft => [draft.record.ticket_id, draft.input.value]));
      await showSession(round.id, null, unsaved);
    };
    function tick() {
      if (stopped || expiring) return;
      const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
      timer.textContent = String(Math.floor(left / 60)).padStart(2, '0') + ':' + String(left % 60).padStart(2, '0');
      timer.classList.toggle('lr-urgent', left <= 60);
      if (left === 1 && !busy) flush().catch(() => {});
      if (left || busy) return;
      expiring = true;
      clearInterval(interval);
      drafts.forEach(draft => { draft.input.readOnly = true; clearTimeout(draft.scheduled); });
      status.textContent = 'Время вышло. Открываю сохранённые ответы…';
      controls.replaceChildren(action('Открыть самопроверку', review));
      review().catch(warn);
    }
    interval = setInterval(tick, 250);
    tick();
  }
  return () => {
    stopped = true;
    ctx.setDirty?.(false);
    clearInterval(interval);
    drafts.forEach(draft => clearTimeout(draft.scheduled));
    document.removeEventListener('visibilitychange', visibility);
    window.removeEventListener('beforeunload', unload);
  };
}
