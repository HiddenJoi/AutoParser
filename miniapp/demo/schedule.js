// Standalone preview only. Edit in memory and share planned blocks with the study analytics.
export function scheduleDemo({ items, courses = {}, day, today, group, state = {} }) {
  const events = state.scheduleEvents = [];
  let prefs = { start: '09:00', end: '21:00', commute: 30, limit: 240 };
  const time = (offset, hhmm) => day(offset) + 'T' + hhmm + '+03:00';
  const date = delta => new Date(Date.parse(delta)).toISOString().slice(0, 10);
  const task = items.find(row => !row.completed_at);
  if (task) events.push({ id: 'preview-block', item_id: task.id, title: task.title,
    start: time(0, '16:00'), end: time(0, '16:40'), version: 1 });
  events.push({ id: 'preview-appointment', item_id: null, title: 'Тренировка',
    start: time(0, '18:30'), end: time(0, '20:00'), version: 1 });
  const calendar = [];
  const subjects = Object.values(courses);
  for (let offset = -7; offset <= 28; offset++) {
    const weekday = new Date(day(offset)).getUTCDay();
    if (!weekday && offset !== 0) continue;
    const add = (index, beginLesson, endLesson, kindOfWork, auditorium, lecturer) => calendar.push({
      date: day(offset), discipline: subjects[index % subjects.length], kindOfWork, auditorium,
      building: 'Покровка', beginLesson, endLesson, lecturer,
    });
    const first = weekday % 2 === 0;
    add(weekday, first ? '11:10' : '09:30', first ? '12:30' : '10:50', 'Лекция', 'А-307', 'А. В. Орлов');
    if (weekday !== 3) add(weekday + 2, '13:00', '14:20', 'Семинар', 'Б-215', 'Е. М. Петрова');
    if (weekday === 1) add(weekday + 2, '13:00', '14:20', 'Семинар', 'Б-309', 'И. А. Соколов');
  }
  const checked = new Date().toISOString();
  const families = ['лаборатор', 'домашн', 'эссе', 'проект', 'семинар', 'контрольн', 'тест', 'курсов', 'доклад'];
  const subjectsByTitle = new Map(Object.entries(courses).map(([code, title]) => [title.toLowerCase(), code]));
  function courseKey(item) {
    const label = (item.subject || '').toLowerCase();
    return item.course || subjectsByTitle.get(label) || label;
  }
  function family(item) {
    const title = (item.title || '').toLowerCase();
    const kind = families.find(prefix => title.includes(prefix)) || title.replace(/[^\p{L}]+/gu, ' ').trim().split(' ')[0];
    return JSON.stringify([courseKey(item), kind]);
  }
  function summary() {
    const totals = new Map();
    for (const row of state.focusSessions || []) {
      if (!row.ended_at || !Number.isFinite(row.seconds) || row.seconds <= 0) continue;
      totals.set(row.item_id, (totals.get(row.item_id) || 0) + row.seconds);
    }
    // Each completed assignment contributes one sample, even after several sessions.
    const samples = new Map();
    for (const item of items) {
      const seconds = totals.get(item.id) || 0;
      if (!item.completed_at || seconds < 60) continue;
      for (const id of [family(item), courseKey(item)]) {
        if (!samples.has(id)) samples.set(id, []);
        samples.get(id).push(seconds);
      }
    }
    const estimates = new Map();
    for (const [key, values] of samples) {
      const count = values.length;
      values.sort((a, b) => a - b);
      const median = (values[Math.floor((count - 1) / 2)] + values[Math.floor(count / 2)]) / 120;
      // Match the server's nearest-even rounding for exact half minutes.
      const minutes = median % 2 === 0.5 ? Math.floor(median) : Math.round(median);
      estimates.set(key, { minutes: Math.max(1, minutes), count });
    }
    return { totals, estimates };
  }
  state.focusEstimate = item => {
    if (!item || item.completed_at) return null;
    const { estimates } = summary();
    const key = family(item);
    const sample = estimates.get(key) || estimates.get(courseKey(item));
    return sample ? { ...sample, similar: estimates.has(key) } : null;
  };
  function cards() {
    const active = state.activeFocus?.();
    const { totals, estimates } = summary();
    const hint = item => {
      const sample = estimates.get(family(item));
      return sample?.count >= 2 ? { ...sample, similar: true } : null;
    };
    return items.map(item => ({
      ...item, exam_id: (state.exams || []).find(exam => exam.source_id === item.id)?.id,
      estimate: item.duration || item.completed_at ? null : hint(item),
      focused_minutes: Math.floor((totals.get(item.id) || 0) / 60), focus_active: !!active && active.item_id === item.id,
    }));
  }

  let lastSnapshot;
  let revision = 0;
  function week(first) {
    const last = new Date(Date.parse(first) + 6 * 86400000).toISOString().slice(0, 10);
    const visible = value => first <= value && value <= last;
    const allocated = {}, usable = {}, past = {}, misplaced = [];
    const weekly = [];
    const reservations = [];
    const now = Math.floor(Date.now() / 60000) * 60000;
    for (const row of events) {
      const task = items.find(item => item.id === row.item_id);
      const minutes = (Date.parse(row.end) - Date.parse(row.start)) / 60000;
      if (row.item_id && !task) continue;
      if (task && Date.parse(row.end) > now) {
        const cursor = Math.max(now, Date.parse(row.start));
        const remaining = (Date.parse(row.end) - cursor) / 60000;
        const deadline = task.deadline ? Date.parse(task.deadline.length === 10 ?
          task.deadline + 'T00:00+03:00' : task.deadline) : Infinity;
        const credited = Math.max(0, Math.floor((Math.min(deadline, Date.parse(row.end)) - cursor) / 60000));
        usable[task.id] = (usable[task.id] || 0) + credited;
        if (!task.completed_at && remaining > credited) misplaced.push({ ...row, minutes, unusable_minutes: remaining - credited });
        allocated[task.id] = (allocated[task.id] || 0) + remaining;
        reservations.push(row.id);
      } else if (task) past[task.id] = (past[task.id] || 0) + minutes;
      if (visible(row.start.slice(0, 10))) weekly.push({ ...row, minutes,
        title: task?.title || row.title, subject: task?.subject || '' });
    }
    const tasks = cards();
    const exams = (state.exams || []).filter(exam => exam.origin === 'personal');
    const snapshot = JSON.stringify([prefs, tasks, exams, events, reservations]);
    if (snapshot !== lastSnapshot) {
      revision++;
      lastSnapshot = snapshot;
    }
    for (const task of tasks) {
      const target = task.duration || task.estimate?.minutes;
      task.remaining_minutes = task.completed_at ? 0 : target ?
        Math.max(0, target - task.focused_minutes - (usable[task.id] || 0)) : null;
      task.missed_minutes = Math.min(task.remaining_minutes || 0, Math.max(0, (past[task.id] || 0) - task.focused_minutes));
      task.overrun_minutes = target ? Math.max(0, task.focused_minutes - target) : 0;
    }
    return {
      group, prefs, allocated, usable, misplaced, events: weekly, items: tasks, exams, plan_version: first + '-' + revision,
      timetable: { start: day(-7), end: day(28), checked, stale: false,
        lessons: calendar.filter(row => visible(row.date)) },
    };
  }

  const conflict = () => { throw Object.assign(new Error('Данные изменились. Обнови расписание.'), { status: 409 }); };
  return (path, body, searchParams) => {
    if (path === '/api/schedule/preferences') {
      prefs = { ...body };
      return {};
    }
    if (path === '/api/schedule/events') {
      const planned = body.plan_version !== undefined;
      if (planned && (!body.week_start || body.remove?.length)) conflict();
      const snapshot = planned && week(body.week_start);
      const stale = planned && body.plan_version !== snapshot.plan_version;
      const updated = new Map(events.map(row => [row.id, row]));
      for (const row of body.remove || []) {
        if (updated.has(row.id) && updated.get(row.id).version !== row.version) conflict();
        updated.delete(row.id);
      }
      for (const row of body.save || []) {
        const task = items.find(item => item.id === row.item_id);
        if (row.item_id && (!task || task.completed_at)) conflict();
        const previous = updated.get(row.id);
        if (previous?.version === row.version + 1 && previous.start === row.start && previous.end === row.end &&
            previous.item_id === row.item_id && (task || previous.title === row.title)) continue;
        const move = planned && row.move === true && snapshot.misplaced.some(old =>
          old.id === row.id && old.item_id === row.item_id && Date.parse(old.start) >= Date.now() &&
          old.minutes === (Date.parse(row.end) - Date.parse(row.start)) / 60000);
        if (planned && Date.parse(row.start) < Math.floor(Date.now() / 60000) * 60000) conflict();
        if (stale || (planned && ((row.version && !move) || !task)) || row.version !== (previous?.version || 0)) conflict();
        updated.set(row.id, { ...row, title: task?.title || row.title, version: row.version + 1 });
      }
      events.splice(0, events.length, ...updated.values());
      return {};
    }
    return week(date(searchParams?.get('start') || today));
  };
}
