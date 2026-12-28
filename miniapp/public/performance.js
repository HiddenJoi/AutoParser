const displayNumber = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 3 });
const displayThreshold = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 8 });
const fmt = value => value == null ? '—' : displayNumber.format(Number(value));
const when = day => day.slice(0, 10).split('-').reverse().join('.');
function rangeText(bounds) {
  if (!bounds || bounds.minimum == null) return '—';
  const low = fmt(bounds.minimum), high = fmt(bounds.maximum);
  if (+bounds.minimum === +bounds.maximum) return low;
  return low === high ? '≈ ' + low : low + '–' + high;
}
const duration = seconds => {
  const hours = Math.floor(seconds / 3600), minutes = Math.floor(seconds / 60) % 60;
  return hours ? hours + ' ч' + (minutes ? ' ' + minutes + ' мин' : '') :
    seconds && seconds < 60 ? seconds + ' с' : minutes + ' мин';
};

function workspace(ctx, title, action, next) {
  const { root, element: el, button, api, go, signal } = ctx;
  const wrap = el('div', 'performance');
  const head = el('div', 'pf-head');
  const error = el('p', 'pf-error');
  error.setAttribute('role', 'alert');
  const body = el('div');
  head.append(el('h1', '', title), button(action, () => go(next)), button('К оценкам', () => go('grades')));
  wrap.append(head, error, body);
  root.append(wrap);

  // A slow response for a previous slider position must never overwrite a later one.
  let pending, timer;
  function cancel() {
    clearTimeout(timer);
    pending?.abort();
    wrap.removeAttribute('aria-busy');
  }
  signal.addEventListener('abort', cancel, { once: true });
  function load(path, payload, render, delay = 0, onFailure) {
    cancel();
    if (signal.aborted) return;
    const controller = pending = new AbortController();
    const run = async () => {
      try {
        const data = await api('/api/performance/' + path, { signal: controller.signal, body: payload });
        if (!controller.signal.aborted) render(data);
      } catch (err) {
        if (controller.signal.aborted) return;
        if (err.status === 401 || err.status === 403) {
          body.replaceChildren();
          error.textContent = err.status === 401 ? 'Срок входа истёк. Открой Mini App заново.' :
            'Для этих данных нужен доступ владельца.';
          return;
        }
        error.textContent = err.message || 'Не удалось получить данные.';
        onFailure?.();
        if (!err.status || err.status >= 500) {
          error.append(' ', button('Повторить', () => load(path, payload, render, 0, onFailure)));
        }
      } finally {
        if (!controller.signal.aborted) wrap.removeAttribute('aria-busy');
      }
    };
    error.textContent = '';
    wrap.setAttribute('aria-busy', 'true');
    if (!delay) return run();
    timer = setTimeout(run, delay);
  }
  function field(text, control) {
    const label = el('label', 'pf-field');
    label.append(el('span', '', text), control);
    return label;
  }
  function select(options, selected, change) {
    const node = el('select');
    for (const [value, name] of options) node.append(new Option(name, value));
    node.value = selected;
    node.onchange = () => change(node.value);
    return node;
  }
  function input(type, value, attrs = {}) {
    const node = el('input');
    Object.assign(node, { type }, attrs);
    node.value = value ?? '';
    return node;
  }
  function card(title, cls = '') {
    const section = el('section', 'pf-card ' + cls);
    section.append(el('h2', '', title));
    return section;
  }
  function stat(title, value, detail, highlight = false) {
    const node = el('div', 'pf-stat' + (highlight ? ' pf-primary' : ''));
    node.append(el('span', '', title), el('strong', '', value), el('span', '', detail));
    return node;
  }
  return { ...ctx, el, body, error, load, cancel, field, select, input, card, stat };
}

function formulaSource(ui, data) {
  const { el } = ui;
  const details = el('details', 'pf-formula');
  const labels = {
    archived: 'Сохранённая версия Wiki', stale: 'Wiki давно не обновлялась',
    matched: 'Сверено с Wiki', operator_confirmed: 'Подтверждённая формула',
    changed: 'Правила изменились', personal: 'Личные веса', demo: 'Учебный пример',
  };
  const caption = (labels[data.freshness] || 'Источник') + (data.revision ? ' №' + data.revision : '');
  details.append(el('summary', '', caption + ' · Как считается итог'));
  for (const text of data.rules || []) details.append(el('p', '', text));
  for (const source of data.sources || []) {
    if (!/^https:\/\//i.test(source.url)) continue;
    const link = el('a', '', source.title);
    Object.assign(link, { href: source.url, target: '_blank', rel: 'noopener noreferrer' });
    details.append(link);
  }
  return details;
}

function personalWeights(ui, data, apply) {
  const { el, button, input } = ui;
  const editor = el('details', 'pf-formula');
  const list = el('div'), warning = el('p', 'pf-error');
  warning.setAttribute('role', 'alert');
  const rows = [];
  function add(name, weight) {
    const row = el('div', 'pf-weight');
    const title = input('text', name, { maxLength: 60, placeholder: 'Название работы' });
    title.setAttribute('aria-label', 'Название работы');
    const percent = input('number', weight, { min: 0.01, max: 100, step: 0.01 });
    percent.setAttribute('aria-label', 'Вес в процентах');
    const entry = { title, percent };
    rows.push(entry);
    const remove = button('×', () => {
      row.remove();
      rows.splice(rows.indexOf(entry), 1);
    });
    remove.setAttribute('aria-label', 'Убрать работу');
    row.append(title, percent, el('span', '', '%'), remove);
    list.append(row);
    return title;
  }
  data.components.forEach(part => add(part.name, part.weight));
  const controls = el('div', 'pf-buttons');
  controls.append(button('Добавить работу', () => {
    if (rows.length >= 12) warning.textContent = 'Можно добавить до 12 работ.';
    else add('', '').focus();
  }), button('Применить веса', () => {
    const weights = rows.map(r => ({ name: r.title.value.trim(), weight: r.percent.value }));
    if (weights.some(row => !row.name || +row.weight <= 0) ||
        Math.abs(weights.reduce((sum, row) => sum + +row.weight, 0) - 100) > 1e-8) {
      warning.textContent = 'Заполни названия и положительные веса на 100% в сумме.';
      return;
    }
    warning.textContent = '';
    apply(weights);
  }, 'pf-action'));
  editor.append(el('summary', '', 'Изменить состав и веса работ'), list, warning, controls);
  return editor;
}

function scenario(ui, data, reload) {
  const { el, button, input, field, select, card, stat, body, load, cancel, error } = ui;
  const personal = data.mode === 'personal';
  const options = { course: data.course, mode: data.mode, term: data.term };
  const filters = el('div', 'pf-filters');
  const course = select(data.courses.map(c => [c.id, c.name]), data.course, value =>
    reload({ course: value, mode: data.mode }));
  const term = select(data.terms.map(t => [t, data.course === 'calculus' && t === 'Семестр 2' ?
    'За год (G1 и G2)' : t]), data.term, value => reload({ ...options, term: value }));
  term.disabled = data.terms.length === 1;
  const mode = select([['official', 'Правила курса'], ['personal', 'Личные веса']], data.mode, value =>
    reload({ ...options, mode: value }));
  filters.append(field('Предмет', course), field('Период', term), field('Формула', mode));
  body.replaceChildren(filters);
  if (!data.components?.length) {
    const unavailable = card(data.status === 'rule_changed' ? 'Нужна новая редакция правил' : 'Нет точной формулы');
    if (data.published != null) unavailable.append(el('p', '', 'Опубликованный итог — ' + fmt(data.published)));
    unavailable.append(el('p', '', data.note || 'Для этого курса пока нет формулы.'),
      button('Задать свои веса', () => reload({ ...options, mode: 'personal' }), 'pf-action'));
    body.append(unavailable);
    if (data.rules?.length) body.append(formulaSource(ui, data));
    return;
  }
  const scores = Object.create(null);
  const controls = new Map();
  const stats = el('div', 'pf-stats');
  stats.setAttribute('aria-live', 'polite');
  const note = el('p', 'pf-note');
  const layout = el('div', 'pf-layout');
  const works = card('Работы', 'pf-works');
  const reset = button('Сбросить', () => {
    load('simulate', options, fresh => scenario(ui, fresh, reload));
  });
  const top = el('div', 'pf-head');
  top.append(works.firstChild, reset);
  works.append(top);
  const hint = personal ? 'Личный расчёт. Измени пример весов под свой курс.' :
    'Берём оценки из ведомостей за последние сутки. Для пропусков учитываем весь диапазон баллов.';
  works.append(el('p', 'pf-sub', hint));
  if (personal) {
    options.weights = data.components.map(p => ({ name: p.name, weight: p.weight }));
    works.append(personalWeights(ui, data, weights => {
      const byName = new Map(data.components.map(p => [p.name, controls.get(p.id).number.value]));
      const next = Object.fromEntries(weights.map((p, index) => ['work' + (index + 1), byName.get(p.name) || null]));
      load('simulate', { ...options, weights, scores: next, target: target.value || null }, fresh =>
        scenario(ui, fresh, reload));
    }));
  }
  const side = el('div', 'pf-side');
  const goal = card('Цель');
  const variable = select([['', 'Все неизвестные'], ...data.components.map(p => [p.id, p.name])],
    data.goal?.variable || '', recalculate);
  const target = input('number', data.goal?.target ?? +data.scale * 0.8, { min: 0, max: data.scale, step: 'any' });
  target.oninput = recalculate;
  const targetFields = el('div', 'pf-target');
  targetFields.append(field('Балл из ' + fmt(data.scale), target), field('Что подобрать', variable));
  const result = el('div', 'pf-result');
  goal.append(targetFields, result);
  const impact = card('Что даст больше баллов');
  side.append(goal, impact);
  layout.append(works, side);
  body.append(stats, note, layout, formulaSource(ui, data));

  function clearResult() {
    stats.replaceChildren();
    impact.hidden = true;
    result.replaceChildren();
  }

  function recalculate() {
    cancel();
    const invalid = [...controls.values()].some(({ number }) => !number.validity.valid);
    if (!target.value || !target.validity.valid || invalid) {
      error.textContent = invalid ? 'Проверь шкалу и шаг балла.' : 'Укажи цель в пределах шкалы.';
      clearResult();
      return;
    }
    load('simulate', { ...options, scores: { ...scores }, target: target.value, variable: variable.value || null },
      update, 100, clearResult);
  }

  for (const part of data.components) {
    const row = el('div', 'pf-work');
    const info = el('div', 'pf-work-name');
    const description = el('span');
    info.append(el('strong', '', part.name), description);
    const attrs = { min: 0, max: part.maximum, step: part.step };
    const track = el('div', 'pf-track');
    const fill = el('progress');
    fill.max = +part.maximum;
    fill.setAttribute('aria-hidden', 'true');
    const slider = input('range', part.value ?? 0, attrs);
    track.append(fill, slider);
    const number = input('number', part.value, { ...attrs, placeholder: '—', inputMode: 'decimal' });
    slider.setAttribute('aria-label', part.name + ' · ползунок');
    number.setAttribute('aria-label', part.name + ' · балл');
    function change(value) {
      scores[part.id] = value || null;
      slider.value = value || 0;
      fill.value = +slider.value;
      slider.classList.toggle('pf-empty', !value);
      recalculate();
    }
    number.oninput = () => change(number.value);
    slider.oninput = () => {
      number.value = slider.value;
      change(number.value);
    };
    const undo = button('↶', () => {
      delete scores[part.id];
      number.value = controls.get(part.id).observed ?? '';
      slider.value = number.value || 0;
      recalculate();
    }, 'pf-undo');
    undo.title = 'Вернуть исходный балл';
    undo.setAttribute('aria-label', part.name + ' · вернуть исходный балл');
    const scale = el('div', 'pf-value');
    scale.append(number, el('span', '', '/ ' + fmt(part.maximum)), undo);
    row.append(info, track, scale);
    works.append(row);
    controls.set(part.id, { number, slider, description, row, fill, observed: part.observed });
    if (part.value !== part.observed) scores[part.id] = part.value;
  }

  function update(fresh) {
    if (!fresh.components?.length || fresh.components.length !== controls.size ||
        fresh.components.some(part => !controls.has(part.id))) {
      scenario(ui, fresh, reload);
      return;
    }
    const parts = fresh.components;
    const blocked = fresh.blocked_by || [];
    const detail = [];
    if (fresh.note) detail.push(fresh.note);
    if (blocked.length) detail.push('Блокировка по работам — ' +
      parts.filter(p => blocked.includes(p.id)).map(p => p.name).join(', ') + '.');
    note.textContent = detail.join(' ');
    note.classList.toggle('pf-error', !!blocked.length);
    for (const part of parts) {
      const { slider, number, description, row, fill } = controls.get(part.id);
      controls.get(part.id).observed = part.observed;
      const steps = +part.observed / +part.step;
      number.step = Math.abs(steps - Math.round(steps)) > 1e-8 && part.value === part.observed ? 'any' : part.step;
      if (document.activeElement !== number) number.value = part.value ?? '';
      slider.value = part.value ?? 0;
      fill.value = +slider.value;
      slider.classList.toggle('pf-empty', part.value == null);
      slider.setAttribute('aria-valuetext', part.value == null ? 'Неизвестно' : fmt(part.value));
      row.classList.toggle('pf-edited', part.value !== part.observed);
      const hints = [];
      if (part.weight) hints.push(fmt(part.weight) + '%');
      if (+part.minimum > 0) hints.push('порог ' + displayThreshold.format(+part.minimum));
      if (!personal) hints.push(part.observed == null ? 'Нет балла' : 'В ведомости ' + fmt(part.observed));
      description.textContent = hints.join(' · ');
    }
    const average = fresh.average;
    const actual = fresh.published != null;
    const after = average.scenario;
    const courseCount = after && after.count !== average.count ? average.count + ' → ' + after.count : average.count;
    stats.replaceChildren(
      stat(actual ? 'В ведомости' : 'Без изменений', actual ? fmt(fresh.published) : rangeText(fresh.baseline),
        actual ? 'Опубликованный итог' : personal ? 'Личная шкала' : 'По известным баллам'),
      stat('По сценарию', rangeText(fresh), 'Из ' + fmt(fresh.scale) + ' · ' +
        parts.filter(p => p.value != null).length + ' из ' + parts.length + ' работ', true),
      stat('Средний балл', fmt(average.value) + (after ? ' → ' + rangeText(after) : ''),
        'Учтено предметов · ' + courseCount));
    result.replaceChildren();
    impact.hidden = !fresh.goal;
    if (!fresh.goal) {
      result.append(el('p', 'pf-sub', 'Сначала укажи обе оценки.'));
      return;
    }
    const answer = fresh.goal;
    const names = new Map(parts.map(p => [p.id, p.name]));
    const needed = answer.required || answer.sufficient;
    if (needed) {
      result.append(el('strong', '', (answer.required ? 'Нужно минимум ' : 'Достаточно ') +
        displayThreshold.format(+needed.score)),
        el('p', '', names.get(needed.component)));
      if (answer.sufficient) result.append(el('p', 'pf-sub', 'При шаге 0,01. Точный шаг курса неизвестен.'));
    } else {
      const messages = {
        possible: 'Есть варианты', guaranteed: 'Цель достигнута при этих условиях',
        unreachable: 'Цель недостижима при этих условиях',
      };
      result.append(el('strong', answer.status === 'unreachable' ? 'pf-error' : '', messages[answer.status]));
    }
    if (answer.variable) result.append(el('p', 'pf-sub', 'При подборе значение «' +
      names.get(answer.variable) + '» считается неизвестным.'));
    for (const example of answer.examples || []) {
      const caption = Object.entries(example.scores).map(([id, value]) =>
        names.get(id) + ' ' + displayThreshold.format(+value)).join(' · ');
      const choose = button('Применить вариант', () => {
        for (const [id, value] of Object.entries(example.scores)) {
          scores[id] = value;
          controls.get(id).number.value = value;
          controls.get(id).slider.value = value;
        }
        variable.value = '';
        recalculate();
      });
      const block = el('div', 'pf-example');
      block.append(el('p', '', caption), choose);
      result.append(block);
    }
    const best = Math.max(...parts.map(p => +p.gain));
    const leaders = parts.filter(p => +p.gain === best);
    impact.replaceChildren(impact.firstChild);
    impact.append(el('strong', 'pf-best', best > 0 ? '+' + fmt(best) : 'Нет прироста'),
      el('p', '', best > 0 ? leaders.map(p => p.name).join(', ') : 'Повышение одной работы не изменит итог.'),
      el('p', 'pf-sub', 'Прирост нижней границы, если поднять одну работу до максимума. Пропуски здесь равны нулю.'));
  }
  update(data);
}

export async function mountSimulator(ctx) {
  const ui = workspace(ctx, 'Симулятор оценок', 'Аналитика', 'analytics');
  function reload(options) {
    const params = new URLSearchParams(options);
    ui.body.replaceChildren();
    return ui.load('simulator?' + params, null, data => scenario(ui, data, reload));
  }
  await reload(ctx.params?.course ? { course: ctx.params.course, ...(ctx.params.term ? { term: ctx.params.term } : {}) } : {});
}

function trend(ui, series, title, rank = false) {
  const { el } = ui;
  const chart = el('div', 'pf-chart');
  const points = series?.points;
  if (!points?.length) {
    chart.append(el('p', 'pf-empty-data', rank ?
      'Пока нет снимков рейтинга за этот период. Нужны сопоставимые итоги хотя бы по двум курсам.' :
      'Нет числовых оценок за этот период. История появится после синхронизации ведомостей.'));
    return chart;
  }
  const last = points.at(-1);
  const description = el('div', 'pf-chart-label');
  const value = el('strong'), date = el('span');
  description.append(value, date);
  const meta = el('p', 'pf-sub');
  const svgNode = (tag, attrs) => {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, val] of Object.entries(attrs)) node.setAttribute(key, val);
    return node;
  };
  const svg = svgNode('svg', { viewBox: '0 0 480 144', role: 'img', 'aria-label': title });
  const min = rank ? 1 : 0;
  const max = Math.max(min + 1, series.maximum || 0, ...points.map(p => rank ? p.count : p.value));
  const start = Date.parse(points[0].day), span = Date.parse(last.day) - start;
  const coords = points.map(p => {
    const position = (p.value - min) / (max - min);
    return { x: span ? 8 + (Date.parse(p.day) - start) / span * 464 : 240,
      y: 8 + (rank ? position : 1 - position) * 128 };
  });
  for (const y of [8, 40, 72, 104, 136]) svg.append(svgNode('line', { x1: 0, x2: 480, y1: y, y2: y }));
  if (span) {
    const line = coords.map(p => p.x + ',' + p.y).join(' ');
    svg.append(svgNode('polygon', { points: '8,136 ' + line + ' 472,136' }));
    svg.append(svgNode('polyline', { points: line, fill: 'none' }));
    if (points.length <= 31) {
      for (const point of coords) svg.append(svgNode('circle', { cx: point.x, cy: point.y, r: 3 }));
    }
  }
  const marker = svgNode('circle', { r: 5, class: 'pf-marker' });
  svg.append(marker);
  function label(p) {
    return fmt(p.value) + (rank ? ' из ' + p.count :
      (series.unit || '') + (series.maximum && !series.unit ? ' из ' + fmt(series.maximum) : ''));
  }
  function show(index) {
    const p = points[index];
    value.textContent = label(p);
    date.textContent = when(p.day);
    marker.setAttribute('cx', coords[index].x);
    marker.setAttribute('cy', coords[index].y);
    meta.textContent = rank ? 'Место · ' + p.subjects.join(', ') : (!span ?
      'Один снимок. Для линии нужны разные даты.' : 'Снимки по дням синхронизации · ' + points.length);
  }
  show(points.length - 1);
  if (span) {
    svg.onpointermove = svg.onpointerdown = event => {
      const box = svg.getBoundingClientRect();
      const x = (event.clientX - box.left) * 480 / box.width;
      const nearest = coords.reduce((best, point, i) =>
        Math.abs(point.x - x) < Math.abs(coords[best].x - x) ? i : best, 0);
      show(nearest);
    };
  }
  const axis = el('div', 'pf-axis');
  if (span) axis.append(el('span', '', when(points[0].day)), el('span', '', when(last.day)));
  const history = el('details', 'pf-history');
  history.append(el('summary', '', 'Все значения · ' + points.length));
  const rows = el('div');
  for (const p of points.slice().reverse()) {
    const row = el('div', 'pf-history-row');
    row.append(el('span', '', when(p.day)), el('strong', '', label(p)));
    if (rank) row.append(el('span', '', p.subjects.join(', ')));
    rows.append(row);
  }
  history.append(rows);
  chart.append(description, svg, axis, meta, history);
  return chart;
}

function charts(ui, data) {
  const { el, card, select, field, button, go } = ui;
  const layout = el('div', 'pf-charts');
  const grades = card('Оценки по предметам');
  const ranking = card('Динамика рейтинга');
  const unique = new Map(data.trends.map(t => [t.course, t.subject]));
  if (unique.size) {
    const controls = el('div', 'pf-filters');
    const plot = el('div'), fields = el('div');
    const subject = select([...unique], data.trends[0].course, choose);
    function choose(course) {
      const series = data.trends.filter(t => t.course === course);
      const metric = select(series.map((t, i) => [String(i), t.name]), '0', render);
      function render(index) {
        plot.replaceChildren(trend(ui, series[index], series[index].name));
      }
      fields.replaceChildren(field('Показатель', metric));
      render(0);
    }
    choose(subject.value);
    controls.append(field('Предмет', subject), fields);
    grades.append(controls, plot, button('Открыть в симуляторе', () => go('simulator', { course: subject.value })));
  } else grades.append(trend(ui));
  const rankPlot = el('div');
  const scope = select([['group', 'Группа'], ['cohort', 'Поток']],
    data.ranks.group.length ? 'group' : 'cohort', drawRank);
  function drawRank(key) {
    rankPlot.replaceChildren(trend(ui, { points: data.ranks[key] }, 'Место в рейтинге', true));
  }
  drawRank(scope.value);
  ranking.append(field('Выборка', scope), rankPlot,
    el('p', 'pf-sub', 'Первое место наверху. Состав предметов и число участников могут меняться.'));
  layout.append(grades, ranking);
  return layout;
}

const activityCount = d => d.done + d.sessions + d.attempts;
const heatLevel = count => count === 0 ? 0 : count === 1 ? 1 : count <= 3 ? 2 : count <= 5 ? 3 : 4;

function heatmap(ui, data) {
  const { el, card, button } = ui;
  const section = card('Активность', 'pf-activity');
  const map = el('div', 'pf-map');
  const grid = el('div', 'pf-days');
  const labels = el('div', 'pf-week');
  for (const name of ['Пн', '', 'Ср', '', 'Пт', '', 'Вс']) labels.append(el('span', '', name));
  const skip = (new Date(data.start).getUTCDay() + 6) % 7;
  for (let i = 0; i < skip; i++) grid.append(el('span'));
  const detail = el('p', 'pf-day-info');
  detail.setAttribute('aria-live', 'polite');
  const cells = [];
  let active;
  function show(index, focus) {
    if (!cells[index]) return;
    if (active) {
      active.tabIndex = -1;
      active.setAttribute('aria-pressed', 'false');
    }
    active = cells[index];
    active.tabIndex = 0;
    active.setAttribute('aria-pressed', 'true');
    detail.textContent = active.title;
    if (focus) active.focus();
  }
  data.days.forEach((day, i) => {
    const count = activityCount(day);
    const cell = button('', () => show(i, true), 'pf-heat-' + heatLevel(count));
    cell.title = when(day.day) + ' · Выполнено ' + day.done + ' · Повторения ' + day.attempts +
      ' · Сеансы ' + day.sessions + ' · ' + duration(day.seconds);
    cell.setAttribute('aria-label', cell.title);
    cell.tabIndex = -1;
    cell.onkeydown = event => {
      const delta = { ArrowRight: 7, ArrowLeft: -7, ArrowDown: 1, ArrowUp: -1,
        Home: -i, End: data.days.length - 1 - i }[event.key];
      if (delta == null) return;
      event.preventDefault();
      show(i + delta, true);
    };
    if (day.day > data.today) cell.classList.add('pf-future');
    cells.push(cell);
    grid.append(cell);
  });
  const today = data.days.findIndex(d => d.day === data.today);
  show(today < 0 ? data.days.length - 1 : today, false);
  const legend = el('div', 'pf-legend', '0');
  for (let level = 0; level <= 4; level++) legend.append(el('span', 'pf-heat-' + level));
  legend.append(el('span', '', '6+'));
  const top = el('div', 'pf-head');
  top.append(section.firstChild, legend);
  map.append(labels, grid);
  section.append(top, map, detail, el('p', 'pf-sub', 'Одна клетка — один день. Учитываются выполненные задачи, попытки в тренажёре, проверенные билеты и завершённые сеансы фокуса.'));
  requestAnimationFrame(() => { if (grid.isConnected) grid.scrollLeft = active.offsetLeft - grid.clientWidth * 0.8; });
  return section;
}

function loadCharts(ui, data) {
  const { el, card } = ui;
  const layout = el('div', 'pf-charts');
  const late = card('Просрочки по месяцам');
  const time = card('План и факт по предметам');
  function bar(label, value, max, caption, cls = '') {
    const row = el('div', 'pf-progress ' + cls);
    const progress = el('progress');
    progress.max = max;
    progress.value = value;
    progress.setAttribute('aria-label', label + ' · ' + caption);
    row.append(el('span', '', label), progress, el('span', '', caption));
    return row;
  }
  const maximum = Math.max(1, ...data.months.map(m => m.due));
  for (const month of data.months) {
    const row = el('div', 'pf-bars');
    const name = new Date(month.month + '-01').toLocaleDateString('ru-RU', {
      month: 'long', year: 'numeric', timeZone: 'UTC',
    });
    row.append(el('strong', '', name + ' · сроков ' + month.due),
      bar('Открыты', month.overdue, maximum, month.overdue, 'pf-late'),
      bar('Закрыты позже', month.late, maximum, month.late));
    late.append(row);
  }
  late.append(el('p', 'pf-sub', 'По дате дедлайна. Учитывается последняя отметка о выполнении.'));
  const maxTime = Math.max(1, ...data.time.map(t => Math.max(t.planned * 60, t.seconds)));
  if (!data.time.length) time.append(el('p', 'pf-empty-data', 'Нет учебных блоков и завершённых сеансов за период.'));
  for (const entry of data.time) {
    const row = el('div', 'pf-bars');
    row.append(el('strong', '', entry.subject), bar('План', entry.planned * 60, maxTime, duration(entry.planned * 60)),
      bar('Факт', entry.seconds, maxTime, duration(entry.seconds), 'pf-actual'));
    time.append(row);
  }
  time.append(el('p', 'pf-sub', 'Учебные блоки календаря и завершённые сеансы фокуса без пауз. Время учтено в день начала.'));
  layout.append(late, time);
  return layout;
}

export async function mountAnalytics(ctx) {
  const ui = workspace(ctx, 'Аналитика', 'Симулятор', 'simulator');
  const { body, el, field, select, input, button, load, stat } = ui;
  function fetchPeriod(options) {
    return load('analytics?' + new URLSearchParams(options), null, show);
  }
  function show(data) {
    const filters = el('div', 'pf-filters pf-dates');
    const period = select([
      ['30days', 'Последние 30 дней'], ['90days', 'Последние 90 дней'], ['year', 'Учебный год'],
      ['semester1', 'Семестр 1'], ['semester2', 'Семестр 2'], ...[1, 2, 3, 4].map(i => ['module' + i, 'Модуль ' + i]),
      ['custom', 'Свои даты'],
    ], data.period, value => {
      if (value !== 'custom') fetchPeriod({ period: value });
    });
    const first = input('date', data.start), last = input('date', data.end);
    first.oninput = last.oninput = () => { period.value = 'custom'; };
    const apply = button('Показать', () => fetchPeriod({ period: 'custom', start: first.value, end: last.value }));
    filters.append(field('Период', period), field('С', first), field('По', last), apply);
    const note = el('p', 'pf-sub', 'Даты указаны по Москве. Границы модулей и семестров примерные, их можно изменить.');
    const total = key => data.days.reduce((sum, day) => sum + day[key], 0);
    const days = data.days.filter(day => activityCount(day) > 0).length;
    const pending = data.months.reduce((sum, month) => sum + month.overdue, 0);
    const late = data.months.reduce((sum, month) => sum + month.late, 0);
    const stats = el('div', 'pf-stats');
    stats.append(stat('Выполнено задач', fmt(total('done')), 'Активных дней · ' + days, true),
      stat('Просрочено', fmt(pending), 'Закрыто позже срока · ' + late),
      stat('В фокусе', duration(total('seconds')), 'По плану · ' + duration(total('planned') * 60)));
    body.replaceChildren(filters, note, stats, charts(ui, data), heatmap(ui, data), loadCharts(ui, data));
  }
  await fetchPeriod({ period: '90days' });
}
