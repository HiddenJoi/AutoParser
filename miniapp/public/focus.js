function duration(seconds) {
  const values = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, Math.floor(seconds) % 60];
  return values.map(n => String(n).padStart(2, '0')).join(':');
}

export async function mountFocus(ctx) {
  const { root, params, api, signal, element: el, icon, button, go, notify } = ctx;
  const itemKey = params.itemId ? '?item_id=' + encodeURIComponent(params.itemId) : '';
  const endpoint = '/api/workspace/focus';
  const fetchState = () => api(endpoint + itemKey, { signal });
  const [data, first] = await Promise.all([api('/api/workspace', { signal }), fetchState()]);
  if (signal.aborted) return;
  let state = first;
  const top = el('div', 'desk-top');
  const controls = el('div', 'desk-actions');
  top.append(el('h1', '', 'Концентрация'), controls);
  root.append(top);
  ctx.setTimer(state.active);
  if (!state.item) {
    const list = el('div', 'focus-picker');
    list.append(el('h2', '', 'Выбери задание'));
    for (const row of data.resources.filter(r => r.kind === 'item' && !r.done)) {
      const open = button('', () => ctx.resource(row), 'desk-ref');
      open.append(icon('play'), el('span', '', row.title), el('small', 'subject', data.courses[row.course]));
      list.append(open);
    }
    if (list.children.length === 1) list.append(el('p', 'subject', 'Открытых заданий нет.'),
      button('Добавить задание', () => go('inbox'), 'primary'));
    root.append(list);
    return;
  }
  const item = state.item;
  const ref = await api('/api/workspace/read/item/' + encodeURIComponent(item.id), { signal });
  if (signal.aborted) return;
  ctx.remember('focus', { itemId: item.id }, item.title, 'focus');
  const layout = el('div', 'focus-layout');
  const panel = el('section', 'focus-task');
  const alongside = el('section', 'focus-side');
  const withNotes = button('Конспект рядом', () => showPane(alongside.hidden));
  withNotes.prepend(icon('split'));
  const assistant = button('Спросить по заданию', () =>
    go('assistant', { item, question: 'Помоги разобраться с заданием «' + item.title + '».' }));
  assistant.prepend(icon('chat'));
  controls.append(assistant, withNotes);
  function showPane(visible) {
    alongside.hidden = !visible;
    withNotes.setAttribute('aria-pressed', String(visible));
    layout.classList.toggle('is-alone', !visible);
  }
  showPane(true);
  const title = el('div', 'focus-head');
  title.append(el('p', 'subject', item.subject), el('h2', '', item.title),
    el('p', '', item.deadline_label || 'Без срока'));
  const timer = el('section', 'focus-timer');
  const task = el('div', 'focus-body');
  task.append(el('h3', '', 'Условие'));
  if (item.requirements) task.append(ctx.renderMathText(el('p', 'student-text'), item.requirements));
  else task.append(el('p', 'subject', 'Отдельного условия нет. Его можно добавить в карточку.'));
  const actions = el('div', 'desk-actions');
  const source = ctx.sourceLink(item.url, item.title);
  if (source) actions.append(source);
  actions.append(button('Уточнить', () => go('inbox', { item })),
    button('В расписание', () => go('schedule', { itemId: item.id })),
    button('В графе', () => go('graph', { graphNode: 'item:' + item.id })));
  const done = button('', async () => {
    if (state.active?.item_id === item.id) return notify('Сначала заверши таймер, чтобы сохранить время.');
    done.disabled = true;
    try {
      const next = await api('/api/items/' + encodeURIComponent(item.id) + '/status',
        { body: { done: !item.completed_at }, signal });
      if (signal.aborted) return;
      item.completed_at = (next.item || next).completed_at;
      labelDone();
      notify(item.completed_at ? 'Задание выполнено' : 'Задание снова открыто');
    } catch (error) { notify(error.message); }
    finally { done.disabled = false; }
  });
  const labelDone = () => done.replaceChildren(icon('done'), item.completed_at ? 'Открыть снова' : 'Выполнено');
  labelDone();
  actions.append(done);
  task.append(actions);
  const related = el('section', 'focus-resources');
  const history = el('section', 'focus-history');
  panel.append(title, timer, task, related, history);
  layout.append(panel, alongside);
  root.append(layout);
  const linked = [...ref.links, ...ref.backlinks];
  const direct = row => linked.some(r => r.id === row.id && row.kind === r.kind);
  let recommendations = [], generation = 0;
  const similar = row => recommendations.some(r => r.kind === row.kind && r.id === row.id);
  async function updateSuggestions() {
    const mine = ++generation;
    const result = await ctx.graphNeighbours(ctx, data, ref, () => mine === generation && related.isConnected);
    if (!result || mine !== generation || signal.aborted) return;
    recommendations = result.neighbours;
    drawResources();
  }
  const pick = ctx.splitReader(alongside, data, item, ref, params.open, note => {
    const previous = linked.findIndex(r => r.kind === 'note' && r.id === note.id);
    if (previous !== -1) linked.splice(previous, 1);
    if (note.links.some(x => x.kind === 'item' && x.id === item.id)) linked.push(note);
    const old = data.resources.find(r => r.kind === 'note' && r.id === note.id);
    if (old) Object.assign(old, { title: note.title, course: note.course, pinned: note.pinned });
    drawResources();
    updateSuggestions();
  });
  function drawResources() {
    related.replaceChildren(el('h3', '', 'Материалы и заметки'));
    const references = data.resources.filter(x => ['note', 'material', 'document'].includes(x.kind) &&
      (direct(x) || similar(x) || (ref.course !== 'other' && x.course === ref.course)));
    references.sort((a, b) => Number(direct(b)) - Number(direct(a)) || Number(similar(b)) - Number(similar(a))
      || Number(!!b.pinned) - Number(!!a.pinned));
    for (const row of references.slice(0, 7)) {
      const open = button('', () => {
        showPane(true);
        pick(row);
        if (window.innerWidth < 920) alongside.scrollIntoView({ block: 'start' });
      }, 'desk-ref');
      open.append(icon(ctx.kinds[row.kind][1]), el('span', '', row.title),
        el('small', '', direct(row) ? 'Связано' : similar(row) ? 'По смыслу · E5' : 'По предмету'));
      related.append(open);
    }
    for (const topic of [...linked, ...recommendations].filter(r => r.kind === 'topic')) {
      const open = button(topic.title, () => ctx.resource(topic), 'desk-ref');
      open.prepend(icon('graph'));
      if (!direct(topic)) open.append(el('small', '', 'По смыслу · E5'));
      related.append(open);
    }
    if (related.children.length === 1) related.append(el('p', 'subject', 'Выбери документ или создай заметку в соседней панели.'));
  }
  drawResources();
  updateSuggestions();

  let base = Date.now();
  let elapsed;
  let busy = false;
  function tick() {
    if (!elapsed) return;
    const active = state.active;
    const live = active?.item_id === item.id ? active : null;
    const seconds = live ? live.seconds + (live.running ? Math.max(0, Math.floor((Date.now() - base) / 1000)) : 0) : 0;
    elapsed.textContent = duration(seconds);
  }
  function drawTimer() {
    base = Date.now();
    timer.replaceChildren();
    history.replaceChildren();
    const active = state.active;
    const inUse = active && active.item_id !== item.id;
    ctx.setTimer(active);
    elapsed = el('time', 'focus-clock');
    elapsed.setAttribute('aria-label', 'Время текущей сессии');
    tick();
    const actions = el('div', 'desk-actions');
    const status = el('p', 'subject', inUse ? 'Открыта другая сессия' : !active ? 'Таймер' :
      active.running ? 'В работе' : 'Пауза');
    const command = (label, symbol, action, cls = '') => {
      const b = button(label, () => act(action), cls);
      if (symbol) b.prepend(icon(symbol));
      actions.append(b);
    };
    if (inUse) {
      const other = data.resources.find(x => x.kind === 'item' && x.id === active.item_id);
      actions.append(button('К таймеру · ' + (other?.title || 'Другое задание'), () => go('focus'), 'primary'));
    } else if (!active) command('Начать работу', 'play', 'start', 'primary jelly');
    else {
      if (active.running) command('Пауза', 'pause', 'pause');
      else command('Продолжить', 'play', 'resume');
      command('Завершить', 'done', 'finish', 'primary');
      command('Сбросить', '', 'discard');
    }
    timer.append(status, elapsed, actions);
    const total = el('p', 'subject', 'Сохранено · ' + duration(state.seconds));
    const estimate = state.estimate;
    if (item.duration) total.append('   /   План · ' + item.duration + ' мин');
    timer.append(total);
    if (estimate) {
      timer.append(el('p', 'focus-estimate', 'Ориентир · ' + estimate.minutes + ' мин · ' +
        (estimate.similar ? 'Похожих работ' : 'Работ по предмету') + ' — ' + estimate.count));
    }
    if (state.history.length) {
      history.append(el('h3', '', 'Последние сессии'));
      for (const entry of state.history) {
        const row = el('p');
        row.append(el('span', 'subject', ctx.displayDate(entry.started_at)), el('strong', '', duration(entry.seconds)));
        history.append(row);
      }
    }
  }
  async function act(action) {
    if (busy) return;
    if (action === 'discard' && !window.confirm('Сбросить текущую сессию без сохранения времени?')) return;
    busy = true;
    const body = { action, item_id: item.id, id: state.active?.id, version: state.active?.version };
    for (const control of timer.querySelectorAll('button')) control.disabled = true;
    try {
      const next = await api(endpoint, { body, signal });
      if (!signal.aborted) {
        state = next;
        if (action === 'finish') notify('Время сохранено · ' + duration(state.history[0].seconds));
      }
    } catch (error) {
      if (!signal.aborted) {
        notify(error.message);
        try { state = await fetchState(); } catch { /* Offline; retain the last confirmed state. */ }
      }
    } finally { busy = false; if (!signal.aborted) drawTimer(); }
  }
  drawTimer();
  if (params.start && !state.active) {
    params.start = false;
    await act('start');
  }
  if (signal.aborted) return;
  const interval = setInterval(tick, 1000);
  signal.addEventListener('abort', () => clearInterval(interval), { once: true });
  document.addEventListener('visibilitychange', async () => {
    if (document.hidden || busy) return;
    const prior = state;
    try {
      const next = await fetchState();
      if (!signal.aborted && !busy && state === prior) { state = next; drawTimer(); }
    } catch (error) { if (!signal.aborted) notify(error.message); }
  }, { signal });
}
