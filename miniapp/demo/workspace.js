// Standalone sample. The optional loopback preview supplies live E5 results.
export function workspaceDemo({ items, courses, state, day, today, graphSample }) {
  const subjects = { ...courses, other: 'Другой предмет' };
  const time = (offset, hhmm) => day(offset) + 'T' + hhmm + ':00+03:00';
  const instant = () => new Date().toISOString();
  const fail = (message, status = 422) => { throw Object.assign(new Error(message), { status }); };
  const subject = row => row.course || Object.keys(courses).find(key => courses[key] === row.subject) || 'other';
  const active = { current: null };
  state.activeFocus = () => active.current;
  let uid = 0;
  Object.assign(items[0], { requirements: 'Решить задачи 12–18 о пределах последовательностей. В № 16 привести доказательство по определению. Сдать один PDF.' });
  Object.assign(items[1], { requirements: 'Реализовать стек и очередь на C++ без контейнеров STL. Добавить тесты для пустой структуры и пояснить сложность операций.' });
  Object.assign(items[2], { requirements: 'Write 220–250 words on the future of urban transport. Support your argument with two examples.' });
  Object.assign(items[3], { requirements: 'Повторить собственные значения, определители и обратные матрицы.' });
  Object.assign(items[4], { requirements: 'Найти кратчайшие пути в графах с неотрицательными весами. Применить алгоритм Дейкстры.' });
  const doc = (id, course, title, pages) => ({ kind: 'document', checked: time(-1, '12:00'),
    id, course, title, pages: pages.length, body: pages.join('\n'), url: null, origin: 'user',
    passages: pages.map((text, i) => ({ text, page: i+1, filename: title + '.pdf' })), offset: 0, next: null, previous: null });
  state.documents = [
    doc('doc-limits', 'calculus', 'Лекция 7. Пределы последовательностей', [
      'Предел последовательности aₙ равен A, если для любого ε > 0 найдётся номер N, начиная с которого |aₙ − A| < ε. Важно, что один номер N подходит для всех n ≥ N.',
      'Пример. Докажем, что 1/n → 0. Для любого ε > 0 выберем целое N > 1/ε. Тогда для каждого n ≥ N имеем 0 < 1/n ≤ 1/N < ε.',
      'Теорема о двух милиционерах. Если aₙ ≤ bₙ ≤ cₙ начиная с некоторого номера и последовательности aₙ и cₙ сходятся к одному пределу L, то bₙ → L.',
    ]),
    doc('doc-stack', 'cpp', 'Стек, очередь и сложность операций', [
      'Стек работает по правилу LIFO. Последний добавленный элемент извлекают первым. Базовые операции — push, pop и top.',
      'Очередь работает по правилу FIFO. За корректность очереди отвечают оба указателя — на первый и последний элементы. При удалении последнего элемента оба нужно сбросить.',
    ]),
    doc('doc-derivative', 'calculus', 'Касательная к графику функции', [
      'Производной функции f в точке x называется предел отношения приращения функции к приращению аргумента, когда приращение аргумента стремится к нулю.',
      'Геометрический смысл производной — угловой коэффициент касательной к графику функции. Правило произведения: (uv)′ = u′v + uv′.',
    ]),
    doc('doc-graph', 'discrete', 'Dijkstra’s algorithm and shortest paths', [
      'Dijkstra shortest paths and graphs: edge relaxation, priority queue, distance array. Edge weights must be non-negative.',
    ]),
  ];
  state.documents[0].pinned = true;
  const material = (id, course, title, body, page) => ({ id, material_id: id, title, course,
    subject: subjects[course], body, text: body, page, created_at: time(-1, '15:20'), url: null });
  state.materials.push(
    material('mat-1', 'linear', 'Определители и обратные матрицы',
      'Матрица $A$ обратима, если $\\det A \\ne 0$.\n\nДля матрицы второго порядка:\n\n$$\\det A = a_{11}a_{22}-a_{12}a_{21}$$', 12),
    material('mat-2', 'cpp', 'Работа с указателями', 'Ссылки, указатели и динамическая память в C++. Не разыменовывай нулевой указатель.', 8),
    material('mat-3', 'calculus', 'Замечательные пределы', 'Первый замечательный предел:\n\n$$\\lim_{x \\to 0} \\frac{\\sin x}{x}=1$$\n\nАргумент измеряется в радианах.', 19),
    material('mat-4', 'english', 'Academic writing', 'An English essay needs a thesis, supporting evidence and a clear conclusion.', 1),
  );
  const ref = (kind, target_id) => ({ kind, target_id });
  const note = (id, title, course, body, links, pinned = false) => ({ id, title, course, body, links,
    pinned, updated_at: time(-1, '19:42'), version: 1 });
  state.notes = [
    note('note-1', 'Как доказать предел', 'calculus',
      '## Определение по Коши\n\nДля любого $\\varepsilon > 0$ найдётся номер $N$, после которого все члены последовательности отличаются от $a$ меньше чем на $\\varepsilon$.\n\n$$\\lim_{n\\to\\infty} \\frac{1}{n}=0$$\n\n**Порядок доказательства**\n\n1. Зафиксировать $\\varepsilon$.\n2. Найти подходящий номер $N$.\n3. Проверить оценку для *всех* $n\\ge N$.\n\nСм. [[Лекция 7. Пределы последовательностей]]',
      [ref('item', '1'), { ...ref('document', 'doc-limits'), from_text: true }], true),
    note('note-2', 'Очередь на двух стеках', 'cpp',
      'Один стек для добавления, второй для извлечения.\n\n- Проверить пустую очередь.\n- Переложить элементы, только когда второй стек пуст.\n\nОценка на одну операцию — **амортизированная** $O(1)$.',
      [ref('item', '2'), ref('topic', 'topic-stack')]),
    note('note-3', 'Алгоритм Дейкстры', 'discrete',
      'Кратчайшие пути в графах. Релаксация ребра и выбор ближайшей непосещённой вершины.', []),
  ];
  state.edges = [{ from_kind: 'document', from_id: 'doc-stack', kind: 'material', target_id: 'mat-2' }];
  state.focusSessions = items.filter(x => x.completed_at).map((x, i) => ({
    id: 'time-' + i, item_id: x.id, started_at: time(-1-i, '14:00'), ended_at: time(-1-i, '14:' + (32 + i * 6)),
    seconds: (32 + i*6) * 60, user_id: 1,
  }));
  state.attempts.push({ subject: subjects.calculus, topic: 'Пределы', result: 'practice', mistake: 'Порядок кванторов',
    tried_at: time(-2, '21:00'), review_on: today });
  state.events = [
    { field: 'deadline', course: 'calculus', title: items[0].title, item_id: '1', observed_at: time(0, '14:32'),
      previous: time(-1, '23:59'), current: items[0].deadline },
    { field: 'grade', course: 'cpp', title: 'Лабораторная № 3. Указатели', observed_at: time(0, '13:15'),
      previous: null, current: '9/10' },
    { field: 'material', course: 'linear', kind: 'material', title: state.materials[0].title,
      id: 'mat-1', observed_at: time(0, '11:20') },
    { field: 'requirements', course: 'calculus', title: items[0].title, item_id: '1', observed_at: time(0, '09:40'),
      previous: 'Решить задачи 12–15 о пределах последовательностей. Сдать один PDF.', current: items[0].requirements },
    { field: 'material', course: 'cpp', kind: 'document', title: state.documents[1].title,
      id: 'doc-stack', observed_at: time(-1, '17:50') },
    { field: 'assignment', course: 'english', title: items[2].title, item_id: '3',
      current: items[2].title, observed_at: time(-1, '13:30') },
  ].map((row, i) => ({ id: i + 1, ...row }));
  const rows = kind => kind === 'item' ? items : state[kind+'s'] || [];
  const find = (kind, id) => rows(kind).find(row => row.id === id);
  const mini = (kind, row) => ({ kind, id: row.id, course: subject(row), title: row.title, pages: row.pages,
    pinned: !!row.pinned, updated_at: row.updated_at, version: row.version, done: !!row.completed_at });
  const resources = () => ['item', 'topic', 'document', 'material', 'note'].flatMap(kind => rows(kind).map(row => mini(kind, row)));
  const edges = () => [...state.edges,
    ...state.notes.flatMap(note => note.links.map(link => ({ from_kind: 'note', from_id: note.id, ...link }))),
    ...state.learningLinks.map(link => ({ from_kind: 'topic', from_id: link.topic_id, ...link }))];
  function read(kind, id) {
    const row = find(kind, id) || fail('Запись недоступна.', 404);
    const links = [], backlinks = [];
    for (const edge of edges()) {
      if (edge.from_kind === kind && edge.from_id === id && find(edge.kind, edge.target_id))
        links.push({ ...mini(edge.kind, find(edge.kind, edge.target_id)), from_text: !!edge.from_text });
      if (edge.kind === kind && edge.target_id === id && find(edge.from_kind, edge.from_id))
        backlinks.push(mini(edge.from_kind, find(edge.from_kind, edge.from_id)));
    }
    return { ...row, ...mini(kind, row), links, backlinks };
  }
  state.example = () => ({ nodes: resources().map(r => {
    const row = find(r.kind, r.id);
    const parts = row.passages || [];
    const slices = [...new Set([parts[0], parts[Math.floor((parts.length - 1) / 2)], parts.at(-1)])].filter(Boolean);
    const body = slices.map(p => p.text.slice(0, Math.floor(640 / slices.length))).join(' ') || row.body || row.requirements || '';
    return { kind: r.kind, id: r.id, title: r.title.slice(0, 180), course: r.course, body: body.slice(0, 700) };
  }), edges: edges() });
  function focus(body, query) {
    const id = body.item_id || query.get('item_id') || active.current?.item_id;
    const item = find('item', id);
    const now = instant();
    const seconds = row => row.seconds + (row.running ? Math.max(0, Math.floor((Date.parse(now)-Date.parse(row.since))/1000)) : 0);
    if (body.action === 'start' && !active.current) {
      active.current = { id: 'session' + ++uid, started_at: now, since: now, running: true, seconds: 0, item_id: id, version: 1 };
    } else if (body.action && body.action !== 'start') {
      const row = active.current;
      if (!row || row.id !== body.id || row.version !== body.version) fail('Таймер уже изменился.', 409);
      row.seconds = seconds(row);
      row.version++;
      row.running = body.action === 'resume';
      row.since = now;
      if (body.action === 'finish') state.focusSessions.push({ ...row, user_id: 1, ended_at: now });
      if (['finish', 'discard'].includes(body.action)) active.current = null;
    }
    const history = state.focusSessions.filter(row => row.item_id === id).reverse();
    const estimate = state.focusEstimate?.(item);
    return { active: active.current && { ...active.current, seconds: seconds(active.current) }, now, item, history, estimate,
      seconds: history.reduce((n, r) => n + r.seconds, 0) };
  }
  const rejected = new Set();
  function graph(body, analysis) {
    if (body.key) {
      if (body.reject) rejected.add(body.key); else rejected.delete(body.key);
      return { ok: true };
    }
    const sample = analysis || graphSample;
    const usable = new Set(state.example().nodes.filter(row => {
      const key = row.kind + ':' + row.id;
      return analysis || (row.title === sample.titles[key] && state.original.get(key) === JSON.stringify(row));
    }).map(r => r.kind + ':' + r.id));
    const valid = (kind, id) => usable.has(kind + ':' + id);
    const tags = sample.tags.filter(t => valid(t.kind, t.id));
    const links = sample.edges.filter(e => valid(e.from_kind, e.from_id) && valid(e.to_kind, e.to_id)
      && !edges().some(x => (x.from_kind === e.from_kind && x.from_id === e.from_id && x.kind === e.to_kind && x.target_id === e.to_id)
        || (x.from_kind === e.to_kind && x.from_id === e.to_id && x.kind === e.from_kind && x.target_id === e.from_id)));
    const hide = row => rejected.has(row.key);
    const hidden = new Set(tags.filter(hide).map(t => JSON.stringify([t.kind, t.id, t.tag])));
    const visible = links.map(e => ({ ...e, tags: e.tags.filter(t =>
      !hidden.has(JSON.stringify([e.from_kind, e.from_id, t])) && !hidden.has(JSON.stringify([e.to_kind, e.to_id, t]))) }));
    return { model: analysis ? 'E5 small · локально' : 'E5 small · пример', available: true, reason: '',
      total: resources().length, indexed: usable.size, tags: tags.filter(t => !hide(t)),
      edges: visible.filter(e => !hide(e)), rejected: [...tags, ...visible].filter(hide) };
  }
  return (path, body, query, method, analysis) => {
    if (path === '/api/graph-ai') return graph(body, analysis);
    if (path === '/api/workspace') {
      const term = query.get('q')?.toLowerCase();
      const all = resources();
      if (term) {
        all.push(...state.exams.map(x => mini('exam', x)));
        for (const row of all.filter(x => x.kind === 'document')) {
          const passages = find(row.kind, row.id).passages;
          const hit = passages.findIndex(p => p.text.toLowerCase().includes(term));
          if (hit >= 0) Object.assign(row, { page: passages[hit].page, filename: passages[hit].filename,
            anchor: 'demo-' + hit, excerpt: passages[hit].text.slice(0, 135) });
        }
      }
      return { courses: subjects,
        subjects: [...new Set(items.map(item => item.subject))].filter(name => term && name.toLowerCase().includes(term)),
        resources: all.filter(r => !term || [r.title, find(r.kind, r.id).body, find(r.kind, r.id).requirements,
          subjects[r.course], find(r.kind, r.id).passages?.map(p => p.text).join(' ')].join(' ').toLowerCase().includes(term)) };
    }
    if (path.endsWith('/focus')) return focus(body, query);
    if (path.includes('/read/')) {
      const record = read(...path.split('/').slice(-2).map(decodeURIComponent));
      if (record.kind === 'document' && (query.has('anchor') || query.has('page'))) {
        record.match = record.passages.findIndex((p, i) => query.has('anchor')
          ? query.get('anchor') === 'demo-' + i : p.page === Number(query.get('page')));
      }
      return record;
    }
    if (path.endsWith('/notes')) {
      const old = find('note', body.id);
      if (old && old.version !== body.version) fail('Заметка уже изменилась в другой вкладке.', 409);
      if (body.delete) {
        state.notes.splice(state.notes.indexOf(old), 1);
        for (const row of state.notes) row.links = row.links.filter(l => l.target_id !== body.id);
        return { deleted: true };
      }
      const row = old || { id: 'custom-' + ++uid, version: 0 };
      if (!old) state.notes.push(row);
      Object.assign(row, { title: body.title, course: body.course, body: body.body, pinned: body.pinned,
        links: body.links, version: row.version + 1, updated_at: instant() });
      for (const [, title] of body.body.matchAll(/\[\[([^\[\]\n]{1,180})]]/g)) {
        const choices = resources().filter(x => x.id !== row.id && x.title.toLowerCase() === title.toLowerCase());
        if (choices.length === 1 && !row.links.some(x => x.target_id === choices[0].id))
          row.links.push({ ...ref(choices[0].kind, choices[0].id), from_text: true });
      }
      return read('note', row.id);
    }
    if (path.endsWith('/pin')) { find(body.kind, body.id).pinned = body.pinned; return { ok: true }; }
    if (path.endsWith('/link')) {
      state.edges = state.edges.filter(x => x.target_id !== body.target_id || x.from_id !== body.from_id);
      if (body.linked) state.edges.push(body);
      return { ok: true };
    }
    if (path.endsWith('/changes')) {
      const group = query.get('filter') || 'all';
      const events = state.events.filter(row => group === 'all' || group ===
        (['material', 'grade'].includes(row.field) ? row.field : 'task'));
      return { courses: subjects, events, next: null };
    }
    if (path.includes('/review/')) {
      const [roundId, ticket] = path.split('/').slice(-2);
      const round = state.rounds.find(x => x.id === roundId);
      const response = round.answers.find(x => x.ticket_id === ticket);
      const exam = find('exam', round.exam_id);
      const excerpts = state.documents.filter(doc => doc.course === exam?.course).flatMap(doc =>
        doc.passages.map((p, i) => ({ ...p, anchor: 'demo-' + i, kind: doc.kind, id: doc.id, title: doc.title })));
      return { ...response, ai_enabled: false, ai_model: null, excerpts };
    }
    fail('Данные примера недоступны.');
  };
}
