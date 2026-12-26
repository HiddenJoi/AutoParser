// Personal learning workspace. All labels, task names, notes and model output are plain text.
const lrKinds = { topic: 'Тема', item: 'Задание', material: 'Материал', document: 'Документ', note: 'Заметка' };
const lrLevels = { new: 'Не изучено', practice: 'Повторить', ready: 'Знаю' };
const lrOrigins = { personal: 'Личная дата', task: 'Из задания', schedule: 'Расписание ВШЭ', archive: 'Архив' };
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

// A bounded neighbourhood keeps long documents discoverable without trying to label thousands of points at once.
function graphScene(host, ui, onChoose, signal) {
  const { tool, row, muted } = ui;
  let nodes = [], edges = [], active, narrow, total = 0, position = { x: 0, y: 0, scale: 1 }, drag;
  function svgNode(tag, attrs, text) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
    if (text) svg.textContent = text;
    return svg;
  }
  const graph = svgNode('svg', { role: 'group', 'aria-label': 'Карта связей', tabindex: '0' });
  const scene = svgNode('g', {});
  const caption = muted('');
  graph.append(scene);
  function transform() {
    const { x, y, scale } = position;
    scene.setAttribute('transform', 'translate(' + x + ' ' + y + ') scale(' + scale + ')');
  }
  function zoom(factor) {
    const { width, height } = graph.viewBox.baseVal;
    const scale = Math.max(.65, Math.min(2.6, position.scale * factor));
    const ratio = scale / position.scale;
    position.x = width / 2 + (position.x - width / 2) * ratio;
    position.y = height / 2 + (position.y - height / 2) * ratio;
    position.scale = scale;
    transform();
  }
  function center() { position = { x: 0, y: 0, scale: 1 }; transform(); }
  const tools = ui.split(caption, row(tool('−', 'Уменьшить', () => zoom(1 / 1.2)),
    tool('+', 'Увеличить', () => zoom(1.2)), tool('⌖', 'Вернуть к центру', center)));
  tools.classList.add('lr-map-tools');
  host.append(tools, graph);
  graph.addEventListener('pointerdown', event => {
    if (event.button !== 0 || event.target.closest('[data-node]')) return;
    drag = { startX: event.clientX, startY: event.clientY, x: position.x, y: position.y, id: event.pointerId };
    graph.setPointerCapture(event.pointerId);
  });
  graph.addEventListener('pointermove', event => {
    if (drag?.id !== event.pointerId) return;
    const unit = graph.viewBox.baseVal.width / graph.getBoundingClientRect().width;
    position.x = drag.x + (event.clientX - drag.startX) * unit;
    position.y = drag.y + (event.clientY - drag.startY) * unit;
    transform();
  });
  graph.addEventListener('lostpointercapture', () => { drag = null; });
  graph.addEventListener('keydown', event => {
    const directions = { ArrowLeft: [28, 0], ArrowRight: [-28, 0], ArrowUp: [0, 28], ArrowDown: [0, -28] };
    const delta = directions[event.key];
    if (event.key === '+' || event.key === '=') zoom(1.2);
    else if (event.key === '-') zoom(1 / 1.2);
    else if (event.key === 'Home') center();
    else if (delta) {
      position.x += delta[0];
      position.y += delta[1];
      transform();
    } else return;
    event.preventDefault();
  });
  function wrap(text, max) {
    const words = text.replace(/\s+/g, ' ').trim();
    if (words.length <= max) return [words];
    const space = words.lastIndexOf(' ', max);
    const split = space > 0 ? space : max;
    const next = words.slice(split).trim();
    return [words.slice(0, split), next.length > max ? next.slice(0, max - 1) + '…' : next];
  }
  // Use fixed, non-overlapping label cells. Choose a nearby free cell for each neighbour,
  // heavily penalising lines through other nodes and keeping unrelated components together.
  function layout(batch, slots) {
    const placed = new Map();
    const pending = slots.slice(1);
    const neighbours = new Map(batch.map(entry => [nodeKey(entry), []]));
    for (const edge of edges) {
      neighbours.get(edge.a)?.push(edge.b);
      neighbours.get(edge.b)?.push(edge.a);
    }
    const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
    function cost(slot, anchors) {
      if (!anchors.length) return -Math.min(...[...placed.values()].map(point => distance(slot, point)));
      let total = 0;
      for (const anchor of anchors) {
        const length = distance(anchor, slot);
        total += length;
        for (const point of placed.values()) {
          if (point === anchor) continue;
          if (distance(anchor, point) + distance(slot, point) < length + 22) total += 900;
        }
      }
      return total;
    }
    for (const entry of batch) {
      const key = nodeKey(entry);
      if (!placed.size) { placed.set(key, slots[0]); continue; }
      const anchors = neighbours.get(key).map(id => placed.get(id)).filter(Boolean);
      const scores = pending.map(slot => cost(slot, anchors));
      const best = scores.indexOf(Math.min(...scores));
      placed.set(key, pending.splice(best, 1)[0]);
    }
    return placed;
  }
  // Keep the arc off unrelated nodes. A straight line passing behind a third
  // marker would otherwise look like two different prerequisite relationships.
  function connector(a, b, markers) {
    const [x, y] = a, [u, v] = b;
    const distance = Math.hypot(u - x, v - y);
    const others = [...markers.values()].filter(point => point !== a && point !== b);
    let best = Infinity, control;
    for (const bend of [0, -56, 56, -104, 104, -168, 168]) {
      const dx = (x + u) / 2 + bend * (y - v) / distance;
      const dy = (y + v) / 2 + bend * (u - x) / distance;
      let penalty = Math.abs(bend);
      for (let i = 1; i < 32 && penalty < best; i++) {
        const t = i / 32, s = 1 - t;
        const px = s*s*x + 2*s*t*dx + t*t*u;
        const py = s*s*y + 2*s*t*dy + t*t*v;
        if (px < 8 || py < 8 || px > (narrow ? 344 : 734) || py > (narrow ? 440 : 430)) penalty += 1000;
        for (const [cx, cy] of others) {
          if ((px - cx)**2 + (py - cy)**2 < 27**2) penalty += 500;
          if (Math.abs(px - cx) < (narrow ? 51 : 61) && py > cy + 18 && py < cy + 51) penalty += 24;
        }
      }
      if (penalty < best) { best = penalty; control = [dx, dy]; }
      if (!best) break;
    }
    return control;
  }
  function draw() {
    narrow = host.clientWidth < 560;
    const slots = narrow
      ? [[176, 199], [73, 92], [276, 95], [72, 299], [274, 302], [177, 386], [177, 22]]
      : [[370, 205], [206, 117], [533, 288], [520, 111], [208, 296], [372, 42], [379, 374],
         [83, 221], [663, 193], [78, 42], [660, 43], [80, 371], [657, 371]];
    graph.setAttribute('viewBox', narrow ? '0 0 352 448' : '0 0 742 438');
    const batch = nodes.slice(0, slots.length);
    caption.textContent = batch.length < total
      ? 'В фокусе ' + batch.length + ' из ' + total
      : 'Узлов ' + total;
    const markers = layout(batch, slots);
    const focused = graph.contains(document.activeElement) && document.activeElement?.dataset?.node;
    scene.replaceChildren();
    if (!batch.length) {
      scene.append(svgNode('text', { x: '50%', y: '50%', 'text-anchor': 'middle' }, 'Нет подходящих узлов'));
    }
    for (const edge of edges) {
      if (!markers.has(edge.a) || !markers.has(edge.b)) continue;
      const [x, y] = markers.get(edge.a);
      const [x2, y2] = markers.get(edge.b);
      const g = svgNode('g', { class: 'lr-edge' + (edge.ai ? ' lr-inferred' : '')
        + (edge.a === active || edge.b === active ? ' lr-direct' : '') });
      const [cx, cy] = connector(markers.get(edge.a), markers.get(edge.b), markers);
      const start = Math.atan2(cy - y, cx - x);
      const angle = Math.atan2(y2 - cy, x2 - cx);
      const offset = edge.b === active ? 25 : 16;
      const endX = x2 - offset * Math.cos(angle), endY = y2 - offset * Math.sin(angle);
      g.append(svgNode('path', { d: ['M', x + Math.cos(start) * 14, y + Math.sin(start) * 14,
        'Q', cx, cy, endX, endY].join(' ') }));
      if (edge.directed) {
        g.append(svgNode('path', { class: 'lr-arrow', transform: 'translate(' + endX + ' ' + endY + ') rotate(' + angle * 180 / Math.PI
          + ')', d: 'M -8 -4 L 0 0 -8 4' }));
      }
      scene.append(g);
    }
    let focus;
    batch.forEach(node => {
      const key = nodeKey(node);
      const [x, y] = markers.get(key);
      const selected = key === active;
      const label = lrKinds[node.kind] + ' «' + node.title + '»';
      const g = svgNode('g', { transform: 'translate(' + x + ' ' + y + ')', 'data-node': key, role: 'button',
        tabindex: '0', 'aria-pressed': String(selected), 'aria-label': label,
        class: 'lr-vertex lr-' + (node.mastery || node.kind) + (selected ? ' lr-current' : '') });
      g.append(svgNode('title', {}, label), svgNode('circle', { r: selected ? 20 : 13, class: 'lr-ring' }));
      if (node.kind === 'topic') g.append(svgNode('circle', { r: selected ? 9 : 6 }));
      else if (node.kind === 'item') g.append(svgNode('path', { d: 'M0 -7L7 0 0 7 -7 0Z' }));
      else g.append(svgNode('rect', { x: -5, y: -5, width: 10, height: 10, rx: 1 }));
      wrap(node.title, narrow ? 14 : 17).forEach((line, k) => {
        g.append(svgNode('text', { y: (selected ? 39 : 31) + k * 16, 'text-anchor': 'middle' }, line));
      });
      g.addEventListener('click', () => onChoose(key));
      g.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          onChoose(key);
          scene.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
        }
      });
      if (focused === key) focus = g;
      scene.append(g);
    });
    const available = narrow ? 116 : 137;
    for (const line of scene.querySelectorAll('.lr-vertex text')) {
      if (line.getComputedTextLength() > available) {
        line.setAttribute('textLength', available);
        line.setAttribute('lengthAdjust', 'spacingAndGlyphs');
      }
    }
    if (focus) focus.focus({ preventScroll: true });
  }
  const observer = new ResizeObserver(() => {
    if (narrow !== (host.clientWidth < 560)) { center(); draw(); }
  });
  observer.observe(host);
  signal.addEventListener('abort', () => observer.disconnect(), { once: true });
  return (list, links, selected, matches) => {
    if (selected !== active) center();
    nodes = list;
    total = matches;
    edges = links;
    active = selected;
    draw();
  };
}

export async function mountGraph(ctx) {
  const ui = learningUI(ctx);
  const { signal, go, params = {} } = ctx;
  const { section, api, post, warn, el, group, muted, row, split, action, tool, field, control, choice,
    options, modal, remove, level } = ui;
  let data = await api('/api/learning');
  if (signal.aborted) return;
  let selected = params.graphNode || (params.topicId ? 'topic:' + params.topicId : '');
  let remembered;
  let all, index, connections, tags, shown, adjacency, lines, layer;
  let listOffset = 0, relatedOffset = 0, currentTag = params.tag || '', progress = null;
  let ai = {}, loading = true, request = 0;
  const course = choice('Предмет', { '': 'Все предметы', ...data.courses }, params.course || '');
  const kind = choice('Тип узла', { '': 'Все типы', ...lrKinds });
  const tag = choice('Тег ИИ', { '': 'Все теги' });
  const allTags = '\u0001';
  const search = control('', 100, 'Поиск по названию или тегу', 'search');
  search.value = params.query || '';
  search.setAttribute('aria-label', 'Поиск по графу');
  const useAI = control('', null, '', 'checkbox');
  useAI.checked = true;
  const aiSwitch = field('Связи ИИ', useAI);
  const showReason = muted('');
  showReason.setAttribute('role', 'status');
  const restore = action('Скрытые', () => rejectedList());
  const retry = action('Обновить', () => loadAI(true));
  const directory = group('directory');
  const map = group('map');
  const info = group('inspector');
  if (params.graphNode) info.dataset.chosen = 'true';
  const intro = muted('');
  const suggestions = group('suggestions');
  const filters = group('filters', search, course, kind, tag);
  const status = group('ai', showReason, row(aiSwitch, restore, retry));
  const legend = group('legend', el('span', 'lr-manual-key', 'Связь'),
    el('span', 'lr-prior-key', 'Порядок изучения'), el('span', 'lr-auto-key', 'Сходство по ИИ'));
  const explorer = group('workbench', group('canvas', status, map, legend), info);
  section.append(split(group('intro', el('h1', '', 'Граф знаний'), intro),
    action('Добавить тему', () => editTopic(), 'action', 'plus')), filters, explorer, suggestions, directory);
  const plot = graphScene(map, ui, key => choose(key), signal);
  for (const input of [course, kind, tag, search, useAI]) input.addEventListener('input', () => {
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
        el('p', 'lr-copy', error.mistake || 'Нужно повторить'));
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
    const title = key => index.get(key)?.title || 'Недоступный узел';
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
    const pending = progress == null ? 'Локальная модель ищет связи…' : 'Локальный анализ · ' + progress + '%';
    const model = ai.model === 'intfloat/multilingual-e5-small' ? 'E5 small · локально' : ai.model;
    showReason.textContent = loading ? pending
      : ai.available ? [model || 'Локальная модель', 'Тегов ' + (ai.tags?.length || 0),
        'Связей ' + (ai.edges?.length || 0)].join(' · ') + count
        : (ai.reason || 'Локальная модель недоступна.') + ' Ручные связи работают.';
    aiSwitch.hidden = !ai.available;
    restore.hidden = !ai.rejected?.length;
    restore.textContent = 'Скрытые · ' + (ai.rejected?.length || 0);
    retry.disabled = loading;
  }
  function choose(key) {
    const entry = index.get(key);
    if (!entry || signal.aborted) return;
    if (!shown?.some(node => nodeKey(node) === key)) {
      if (course.value !== entry.course) course.value = '';
      if (kind.value !== entry.kind) kind.value = '';
      currentTag = search.value = tag.value = '';
    }
    selected = key;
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
    all = [...data.topics.map(topic => ({ ...topic, kind: 'topic' })), ...data.resources];
    index = new Map(all.map(node => [nodeKey(node), node]));
    intro.textContent = 'Темы · ' + data.topics.length + ' / Материалы, заметки и задания · ' + data.resources.length;
    suggestions.replaceChildren();
    if (data.suggestions?.length) {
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
      if (edge.a === edge.b || !adjacency.has(edge.a) || !adjacency.has(edge.b)) return;
      for (const [left, right] of [[edge.a, edge.b], [edge.b, edge.a]]) {
        adjacency.get(left).add(right);
        if (!connections.has(left)) connections.set(left, []);
        connections.get(left).push({ ...edge, other: index.get(right) });
      }
      lines.push(edge);
    }
    for (const link of data.links) add({ a: link.kind + ':' + link.target_id,
      b: link.from_kind ? link.from_kind + ':' + link.from_id : 'topic:' + link.topic_id,
      directed: !link.readonly && link.kind === 'topic', link });
    const tagOptions = new Set();
    if (ai.available && useAI.checked) {
      for (const edge of ai.edges || []) add({ a: edgeKey(edge, 'from'), b: edgeKey(edge, 'to'), ai: edge });
      for (const entry of ai.tags || []) {
        const key = nodeKey(entry);
        if (!index.has(key)) continue;
        if (!tags.has(key)) tags.set(key, []);
        tags.get(key).push(entry);
        tagOptions.add(entry.tag);
      }
    }
    layer = { data, ai, enabled: useAI.checked, names: [...tagOptions].sort((a, b) => a.localeCompare(b, 'ru')) };
    showTags();
  }
  function refresh(reveal = false) {
    if (signal.aborted) return;
    prepareLayer();
    const q = lrText(search.value);
    shown = all.filter(node => {
      if (kind.value && node.kind !== kind.value || course.value && node.course !== course.value) return false;
      const keywords = (tags.get(nodeKey(node)) || []).map(entry => entry.tag);
      if (!tag.disabled && tag.value && !keywords.includes(tag.value)) return false;
      return !q || lrText([node.title, data.courses[node.course], ...keywords].join(' ')).includes(q);
    });
    const visible = new Set(shown.map(nodeKey));
    const degrees = new Map();
    for (const key of visible) {
      let total = 0;
      for (const other of adjacency.get(key)) if (visible.has(other)) total++;
      degrees.set(key, total);
    }
    const degree = key => degrees.get(key) || 0;
    const ranking = [...shown].sort((a, b) => degree(nodeKey(b)) - degree(nodeKey(a))
      || Number(b.kind === 'topic') - Number(a.kind === 'topic'));
    if (!visible.has(selected) || (!degree(selected) && !data.topics.length && !params.topicId
      && !search.value && !tag.value && !course.value && !kind.value && !loading && !info.dataset.chosen)) {
      selected = ranking.length ? nodeKey(ranking[0]) : '';
    }
    const nearby = new Set(selected ? [selected] : []);
    for (const key of nearby) {
      if (nearby.size >= 13) break;
      for (const next of adjacency.get(key)) {
        if (visible.has(next)) nearby.add(next);
        if (nearby.size === 13) break;
      }
    }
    // Keep disconnected, unrelated singletons in the searchable list below the map.
    const hasEdges = ranking.length && degree(nodeKey(ranking[0]));
    for (const node of ranking) {
      if (!hasEdges || degree(nodeKey(node))) nearby.add(nodeKey(node));
      if (nearby.size >= 13) break;
    }
    plot([...nearby].map(key => index.get(key)), lines, selected, shown.length);
    if (reveal || remembered == null && params.graphNode) {
      listOffset = Math.max(0, Math.floor(shown.findIndex(node => nodeKey(node) === selected) / 24) * 24);
    }
    if (remembered !== selected) {
      relatedOffset = 0;
      ctx.remember?.('graph', { graphNode: selected }, 'Граф знаний', 'graph');
      remembered = selected;
    }
    renderInfo(index.get(selected));
    renderDirectory();
    modelStatus();
  }
  function renderDirectory() {
    const title = el('h2', '', 'Все узлы · ' + shown.length);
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
          el('span', '', lrKinds[node.kind] + ' · ' + (data.courses[node.course] || 'Другой предмет')));
        listing.append(item);
      }
      if (!shown.length) listing.append(muted(all.length ? 'Проверь поиск или фильтры.' : 'Начни с первой темы.'));
    }, listOffset);
    directory.replaceChildren(split(title, pages), listing);
  }
  function renderInfo(node) {
    info.replaceChildren();
    if (!node) {
      info.append(el('h2', '', all.length ? 'Ничего не найдено' : 'Пока нет узлов'),
        muted(all.length ? 'Измени запрос или сбрось фильтры.' : 'Добавь тему и соедини её с заданием или конспектом.'));
      if (all.length) info.append(action('Сбросить фильтры', () => {
        currentTag = course.value = kind.value = search.value = tag.value = '';
        listOffset = 0;
        refresh();
      }));
      return;
    }
    const topic = node.kind === 'topic';
    const title = el('h2', '', node.title);
    title.tabIndex = -1;
    const sub = [lrKinds[node.kind], data.courses[node.course],
      node.done ? 'Выполнено' : node.pages ? node.pages + ' стр.' : null].filter(Boolean).join(' · ');
    info.append(muted(sub), title);
    const controls = row();
    if (topic) {
      const status = row(level(node.mastery));
      if (node.review_on) status.append(muted(weak(node, data.today) ? 'Срок повторения наступил'
        : 'Следующий раз ' + dayLabel(node.review_on)));
      info.append(status);
      controls.append(action('Изменить', () => editTopic(node), '', 'edit'),
        action('Связать', () => editLink(node), '', 'plus'));
      info.append(controls);
      const repeat = row(action('К репетитору', () => go('tutor', { course: node.course, topic: node.title }), '', 'cap'),
        action('Ошибки', () => history(node)));
      info.append(repeat);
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
        : edge.directed ? (edge.b === selected ? 'Сначала изучить' : 'Дальше') : lrKinds[other.kind];
      const details = group('related', el('span', 'lr-kind', label),
        action(other.title, () => choose(nodeKey(other)), 'lr-text-action'));
      if (inferred?.tags?.length) details.append(muted(inferred.tags.map(value => '#' + value).join(' ')));
      let edit;
      if (inferred) edit = tool('×', 'Скрыть связь с «' + other.title + '»', () => feedback(inferred, true));
      else if (link.readonly) details.append(muted(!link.from_kind || link.from_kind === 'note'
        ? 'Ссылка из заметки' : 'Ссылка из материала'));
      else edit = tool('×', 'Убрать связь с «' + other.title + '»', async () => {
        await post({ action: 'unlink', topic_id: link.topic_id, kind: link.kind, target_id: link.target_id });
        await reload(selected);
      });
      const line = split(details, row(other.kind !== 'topic'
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
  refresh(Boolean(params.topicId || params.graphNode));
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
    if (ticket.prompt) body.append(el('p', 'lr-copy', ticket.prompt));
    const topic = data.topics.find(entry => entry.id === ticket.topic_id);
    if (topic) body.append(action('В графе · ' + topic.title, () => go('graph', { topicId: topic.id }), 'lr-text-action'));
    if (ticket.review_on) body.append(muted('Следующее повторение ' + dayLabel(ticket.review_on, true)));
    if (ticket.mistake) body.append(el('p', 'lr-copy', 'Заметка · ' + ticket.mistake));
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
    if (record.mistake) box.append(el('p', 'lr-copy', record.mistake));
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
    if (record.prompt) card.append(el('p', 'lr-copy', record.prompt));
    if (active) draftInput(card, record);
    else {
      card.append(group('quoted', muted('Твой ответ'),
        el('p', 'lr-copy', record.answer.trim() ? record.answer : 'Письменного ответа нет.')));
      const local = pendingDrafts.get(record.ticket_id);
      if (local && local !== record.answer) card.append(group('quoted', muted('Не успело сохраниться'),
        el('p', 'lr-copy', local)));
      if (record.reference?.trim()) card.append(group('quoted', muted('Твой ответ для сверки'),
        el('p', 'lr-copy', record.reference)));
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
