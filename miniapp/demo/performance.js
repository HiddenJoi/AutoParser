// Isolated sample data for preview.cjs. All formulas here are explicitly illustrative.
export function performanceDemo({ items, courses, day, today, state }) {
  const finals = { cpp: 8, calculus: 9 };
  const names = Object.entries(courses).map(([id, name]) => ({ id, name }));
  const round = value => String(Math.round(value * 1000000) / 1000000);
  const mean = values => values.reduce((a, b) => a + b, 0) / values.length;
  const local = iso => new Date(Date.parse(iso) + 10800000).toISOString().slice(0, 10);
  const fail = message => { throw new Error(message); };

  function simulate({ course = 'cpp', term = 'За курс', mode = 'official', scores = {}, weights,
    target, variable = null }) {
    const personal = mode === 'personal';
    const rows = personal ? (weights || [{ name: 'Текущая работа', weight: 60 },
      { name: 'Экзамен', weight: 40 }]).map((p, i) => ['work' + (i + 1), p.name, +p.weight, null]) :
      course === 'cpp' ? [
        ['exam', 'Экзамен', 30, null], ['contest', 'Итог контестов', 10, 8],
        ['cw1', 'CW1', 10, 10], ['cw2', 'CW2', 10, 7],
        ['lab', 'Итог лабораторных', 25, 9], ['colloc', 'Коллоквиум', 15, 9],
      ] : [
        ['work1', 'Домашние работы', 25, 8], ['work2', 'Контрольные', 20, 10],
        ['work3', 'Работа на семинарах', 15, 7], ['exam', 'Экзамен', 40, null],
      ];
    if (new Set(rows.map(r => r[1].trim().toLowerCase())).size !== rows.length ||
        Math.abs(rows.reduce((sum, r) => sum + r[2], 0) - 100) > 1e-8) fail('Проверь названия и веса работ.');
    const components = rows.map(([id, name, weight, raw]) => {
      const observed = raw == null ? null : String(raw);
      const value = Object.hasOwn(scores, id) ? scores[id] : observed;
      if (value != null && !(+value >= 0 && +value <= 10)) fail('Проверь шкалу работы.');
      return { id, name, weight, maximum: '10', step: '0.01', minimum: '0', value, observed,
        gain: round((10 - +(value ?? 0)) * weight / 100) };
    });
    function bounds(key, skip = null) {
      function sum(fallback) {
        return round(components.reduce((total, row) =>
          total + (row.id === skip ? fallback : row[key] ?? fallback) * row.weight / 100, 0));
      }
      return { minimum: sum(0), maximum: sum(10) };
    }
    const before = bounds('observed'), after = bounds('value'), free = bounds('value', variable);
    const aim = +(target ?? 8);
    const goal = { variable, target: String(aim), status: aim > +free.maximum ? 'unreachable' :
      aim <= +free.minimum ? 'guaranteed' : 'possible' };
    const missing = components.filter(p => p.id === variable || p.value == null);
    if (goal.status === 'possible') {
      let required = aim - +free.minimum;
      const example = {};
      for (const part of missing) {
        const score = Math.max(0, Math.min(10, Math.ceil(required * 10000 / part.weight - 1e-8) / 100));
        required -= score * part.weight / 100;
        example[part.id] = String(score);
      }
      if (missing.length === 1) goal[personal ? 'required' : 'sufficient'] = {
        component: missing[0].id, score: example[missing[0].id],
      };
      else goal.examples = [{ scores: example }];
    }
    const average = { count: 2, value: '8.5' };
    if (term === 'За курс') {
      const others = Object.entries(finals).filter(([id]) => id !== course).map(([, value]) => value);
      average.scenario = { count: others.length + 1, minimum: round(mean([...others, +after.minimum])),
        maximum: round(mean([...others, +after.maximum])) };
    }
    return {
      course, courses: names, mode, term, terms: ['За курс', 'Семестр 1', 'Семестр 2'], status: 'ok',
      components, scale: '10', baseline: before, ...after, goal, average,
      published: !personal && term === 'За курс' ? finals[course] : null,
      freshness: personal ? 'personal' : 'demo',
      note: personal ? 'Личный пример, результаты не сохраняются.' :
        'Учебный пример. В приложении формулы зависят от предмета и периода.',
      rules: ['Сумма баллов с указанными весами без дополнительного округления.'],
    };
  }

  function analytics(params) {
    const period = params.get('period') || '90days';
    const year = +today.slice(0, 4) - (+today.slice(5, 7) < 9 ? 1 : 0);
    const next = year + 1;
    const [start, end] = {
      '30days': [day(-29), today], '90days': [day(-89), today],
      year: [year + '-09-01', next + '-08-31'],
      semester1: [year + '-09-01', year + '-12-31'], semester2: [next + '-01-01', next + '-06-30'],
      module1: [year + '-09-01', year + '-10-31'], module2: [year + '-11-01', year + '-12-31'],
      module3: [next + '-01-01', next + '-03-31'], module4: [next + '-04-01', next + '-06-30'],
      custom: [params.get('start'), params.get('end')],
    }[period];
    const count = (Date.parse(end) - Date.parse(start)) / 86400000 + 1;
    if (!(count >= 1 && count <= 366)) fail('Выбери от 1 до 366 дней.');
    const dates = {}, months = {}, time = {};
    function addTime(date, subject, planned, seconds) {
      dates[date].planned += planned;
      dates[date].seconds += seconds;
      if (seconds > 0) dates[date].sessions++;
      const entry = time[subject] ||= { subject, planned: 0, seconds: 0 };
      entry.planned += planned;
      entry.seconds += seconds;
    }
    for (let i = 0; i < count; i++) {
      const key = day((Date.parse(start) - Date.parse(today)) / 86400000 + i);
      const offset = (Date.parse(today) - Date.parse(key)) / 86400000;
      const month = key.slice(0, 7);
      const entry = dates[key] = { day: key, attempts: 0, done: 0, sessions: 0, seconds: 0, planned: 0 };
      months[month] ||= { month, due: 0, late: 0, overdue: 0 };
      // Prior demo semester. Recent dates reflect edits to the shared preview data.
      if (offset >= 4 && offset <= 112 && (offset * 37) % 17 < 12) {
        entry.done = (offset * 11) % 4;
        entry.attempts = offset % 3;
        months[month].due += entry.done;
        if (entry.done && offset % 7 === 0) months[month].late++;
        addTime(key, names[offset % names.length].name, 30 + offset % 4 * 10, (21 + offset % 31) * 60);
      }
    }
    for (const item of items) {
      if (item.completed_at && dates[local(item.completed_at)]) dates[local(item.completed_at)].done++;
      const due = item.deadline?.slice(0, 10);
      if (!dates[due]) continue;
      const month = months[due.slice(0, 7)];
      month.due++;
      if (item.completed_at && local(item.completed_at) > due) month.late++;
      if (!item.completed_at && item.bucket === 'overdue') month.overdue++;
    }
    for (const event of state.scheduleEvents || []) {
      const item = items.find(row => row.id === event.item_id);
      if (item && dates[local(event.start)]) {
        addTime(local(event.start), item.subject, (Date.parse(event.end) - Date.parse(event.start)) / 60000, 0);
      }
    }
    for (const session of state.focusSessions || []) {
      const item = items.find(row => row.id === session.item_id);
      if (item && session.ended_at && dates[local(session.started_at)]) {
        addTime(local(session.started_at), item.subject, 0, session.seconds);
      }
    }
    const responses = (state.rounds || []).flatMap(round => round.answers || []).filter(a => a.result);
    for (const attempt of [...(state.attempts || []), ...responses]) {
      if (attempt.tried_at && dates[local(attempt.tried_at)]) dates[local(attempt.tried_at)].attempts++;
    }
    const points = values => values.map((value, i) => ({ day: day((i - values.length + 1) * 7), value }))
      .filter(p => dates[p.day]);
    const trends = names.map(({ id, name }, index) => ({
      course: id, subject: name, name: 'Текущий балл', maximum: 10,
      points: points([6, 6.5, 6.2, 7.5, 7, 7.2, 7.4, 8.3, 8.1, 8, 8.3, 8.6, finals[id] || 8]
        .map((value, i) => i === 12 ? value : value - (index * i) % 4 * .2)),
    })).filter(t => t.points.length);
    const rank = (values, size) => points(values).map(p => ({
      ...p, count: size, subjects: [courses.calculus, courses.cpp],
    }));
    return {
      period, start, end, today, trends, days: Object.values(dates), months: Object.values(months),
      time: Object.values(time), ranks: { group: rank([10, 9, 8, 9, 8, 7, 7, 5, 6, 4, 3, 5, 4], 28),
        cohort: rank([72, 66, 64, 69, 57, 55, 53, 38, 41, 28, 22, 30, 26], 186) },
    };
  }

  return (path, body, searchParams) => {
    if (path === '/api/performance/analytics') return analytics(searchParams);
    if (path === '/api/performance/simulator') return simulate(Object.fromEntries(searchParams));
    if (path === '/api/performance/simulate') return simulate(body);
    fail('Неизвестный запрос к демо.');
  };
}
