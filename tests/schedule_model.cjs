// Run node tests/schedule_model.cjs. No dependencies or network access.
const assert = require('node:assert/strict');

async function checkPreview() {
  const { scheduleDemo } = await import('../miniapp/demo/schedule.js');
  const today = '2026-12-21';
  const day = offset => new Date(Date.parse(today) + offset * 86400000).toISOString().slice(0, 10);
  const query = new URLSearchParams({ start: today });
  const courses = { cpp: 'C++', other: 'Другой предмет' };
  const context = { day, today, courses, group: '262-1' };
  const minimal = scheduleDemo({ ...context, items: [{ id: 'one', title: 'Задание' }], state: {} });
  const [one] = minimal('/api/schedule', {}, query).items;
  assert.equal(one.focus_active, false);
  assert.equal(one.focused_minutes, 0);
  assert.equal(one.estimate, null);
  assert.deepEqual(minimal('/api/schedule/events', { save: [{
    id: 'personal', version: 0, title: 'Прогулка', start: today + 'T09:00+03:00', end: today + 'T09:15+03:00',
  }] }), {});

  const items = ['a', 'b', 'c', 'manual', 'essay', 'other'].map(id => ({
    id, course: id === 'other' ? 'other' : 'cpp', title: id === 'essay' ? 'Эссе' : 'Лабораторная ' + id,
    completed_at: ['a', 'b'].includes(id) ? day(-1) : null, duration: id === 'manual' ? 45 : null,
  }));
  const focusSessions = [
    { item_id: 'a', ended_at: day(-1), seconds: 600 }, { item_id: 'a', ended_at: day(-1), seconds: 600 },
    { item_id: 'c', ended_at: null, seconds: 600 },
  ];
  let active;
  const state = { focusSessions, activeFocus: () => active };
  const demo = scheduleDemo({ ...context, items, state });
  const get = () => demo('/api/schedule', {}, query);
  const save = body => demo('/api/schedule/events', body);
  const originalNow = Date.now;
  try {
    Date.now = () => Date.parse(today + 'T16:15:15+03:00');
    assert.equal(get().items[2].estimate, null);
    focusSessions.push({ item_id: 'b', ended_at: day(-1), seconds: 2400 });
    const first = get();
    assert.equal(first.plan_version, get().plan_version);
    assert.equal(first.allocated.c, 25);
    assert.equal(first.items[2].focused_minutes, 0);
    assert.deepEqual(first.items[2].estimate, { count: 2, minutes: 30, similar: true });
    assert.equal(first.items[3].duration, 45);
    for (const index of [3, 4, 5]) assert.equal(first.items[index].estimate, null);
    const slot = { id: 'new', version: 0, item_id: 'manual', start: today + 'T17:00+03:00', end: today + 'T17:45+03:00' };
    const batch = { plan_version: first.plan_version, week_start: today, save: [slot] };
    active = { item_id: 'c', running: true };
    assert.equal(get().items[2].focus_active, true);
    active.running = false;
    assert.equal(get().items[2].focus_active, true);
    assert.throws(() => save(batch), { status: 409 });
    active = null;
    focusSessions[2].ended_at = today;
    const finished = get();
    assert.equal(finished.items[2].focused_minutes, 10);
    assert.equal(finished.items[2].focus_active, false);
    assert.notEqual(finished.plan_version, first.plan_version);
    batch.plan_version = finished.plan_version;
    save(batch);
    save(batch);
    assert.throws(() => save({ ...batch, save: [{ ...slot, id: 'duplicate' }] }), { status: 409 });
    assert.equal(state.scheduleEvents.length, 3);
    assert.equal(get().allocated.manual, 45);
    items[3].deadline = today + 'T17:10+03:00';
    const changed = get();
    assert.equal(changed.usable.manual, 10);
    assert.equal(changed.items[3].remaining_minutes, 35);
    assert.equal(changed.misplaced[0].unusable_minutes, 35);
  } finally { Date.now = originalNow; }
}

async function run() {
  await checkPreview();
  const { buildSchedule, proposeSchedule, planWindows, exportCalendar } = await import('../miniapp/public/schedule.js');
  const first = '2026-12-21';
  const date = '2026-12-22';
  const now = new Date('2026-12-21T21:40Z'); // Tuesday in Moscow, Monday in UTC.
  const lesson = { date, beginLesson: '10:00', endLesson: '11:20', discipline: 'Функции',
    kindOfWork: 'Лекция', auditorium: 'А', building: 'Покровка', lecturer: 'И. И. Иванов' };
  const attack = 'Встреча\r\nEND:VEVENT\r\nBEGIN:VEVENT, ; \\ ' + 'Длинное название 🧪 '.repeat(5);
  const data = {
    prefs: { start: '09:00', end: '20:00', commute: 30, limit: 90 },
    timetable: { start: first, end: '2026-12-25', stale: false, lessons: [
      lesson, { ...lesson, auditorium: 'Б' }, { ...lesson, beginLesson: '12:00', endLesson: '13:20' },
      { ...lesson, kindOfWork: 'Онлайн', beginLesson: '16:00', endLesson: '17:00' },
    ] },
    items: [
      { id: 'later', title: 'Не срочно', duration: 35 },
      { id: 'before', title: 'Эссе', duration: 40, deadline: date + 'T09:00Z' },
      { id: 'exam', title: 'Зачёт', duration: 90, exam_id: 'task:exam', deadline: '2026-12-23' },
      { id: 'past', title: 'История', duration: 30, deadline: first },
      { id: 'done', title: 'Выполнено', duration: 45, deadline: date, completed_at: first },
      { id: 'conflict', title: 'Дата спорная', duration: 30, deadline_conflict: true, deadline: date },
      { id: 'unknown', title: 'Нет описания', deadline: date },
    ],
    events: [
      { id: 'reserved', title: 'Эссе', item_id: 'before', version: 1, start: date + 'T14:00+03:00', end: date + 'T14:15+03:00' },
      { id: 'trip', title: attack, item_id: null, version: 1, start: date + 'T18:00+03:00', end: date + 'T19:00+03:00' },
    ],
    exams: [{ origin: 'personal', id: 'extra', title: 'Экзамен', deadline: '2026-12-24T11:00+03:00' }],
    allocated: { before: 15 },
  };
  const days = buildSchedule(data, first, now);
  const [monday, tuesday, wednesday, thursday, , saturday] = days;
  assert.equal(monday.free, 0);
  assert.equal(tuesday.events.filter(row => row.type === 'lesson').length, 3);
  assert.equal(tuesday.events.find(row => row.type === 'lesson').details.length, 2);
  assert.equal(tuesday.events.filter(row => row.type === 'travel').length, 2);
  assert.deepEqual(tuesday.slots.map(({ start, end }) => [start, end]), [
    [540, 570], [680, 720], [830, 840], [855, 960], [1020, 1080], [1140, 1200],
  ]);
  assert.equal(tuesday.capacity, 75);
  assert.equal(tuesday.markers.find(row => row.id === 'before').start, 720);
  assert.equal(wednesday.unknownExam, true);
  assert.equal(thursday.unknownExam, true);
  assert.equal(saturday.trusted, false);

  const updated = { ...data, timetable: { ...data.timetable,
    released: [[date, '13:25', '15:00'], ['2026-12-24', '14:00', '15:00']] } };
  const changed = buildSchedule(updated, first, now);
  // Travel ends at 13:50. Ten minutes until the saved block is too short to suggest.
  assert.deepEqual(changed[1].released, [{ date, start: 855, end: 900 }]);
  assert.deepEqual(changed[3].released, []); // Exam of unknown length.
  updated.timetable.stale = true;
  assert.deepEqual(buildSchedule(updated, first, now)[1].released, []);
  const tied = { ...data, items: [
    { id: 'plain', duration: 20, deadline: '2026-12-25' },
    { id: 'required', duration: 20, deadline: '2026-12-25', priority: 1 },
    { id: 'earlier', duration: 20, deadline: '2026-12-24' },
  ] };
  assert.deepEqual(proposeSchedule(tied, days).proposals.map(p => p.task.id), ['earlier', 'required', 'plain']);

  const plan = proposeSchedule(data, days);
  const adaptive = { ...data, exams: [], events: [], allocated: { essay: 30 }, usable: { essay: 0 },
    misplaced: [{ id: 'late', item_id: 'essay', minutes: 30, unusable_minutes: 30 }],
    items: [{ id: 'essay', duration: 30, deadline: date + 'T12:00+03:00' },
      { id: 'exam', exam_id: 'task:exam', duration: 135, deadline: '2026-12-26' },
      { id: 'missing', duration: 50, missing_since: first }, { id: 'duplicate', duration: 20, duplicate_conflict: true }],
    timetable: { ...data.timetable, lessons: [] } };
  const studyDays = buildSchedule(adaptive, first, now);
  const distributed = proposeSchedule(adaptive, studyDays);
  assert.equal(distributed.proposals[0].move.id, 'late');
  assert.deepEqual(distributed.proposals.slice(1).map(row => row.date), [date, '2026-12-23', '2026-12-24']);
  assert.deepEqual(distributed.skipped.map(row => row.task.id), ['missing', 'duplicate']);
  const budget = proposeSchedule(adaptive, studyDays, false, { budgetMinutes: 65, priorityId: 'exam' });
  assert.equal(budget.proposals[0].task.id, 'exam');
  assert.equal(budget.proposals.reduce((sum, p) => sum + p.end - p.start, 0), 65);
  assert.ok(budget.proposals.every(row => row.date === date));
  assert.deepEqual(proposeSchedule(adaptive, studyDays, false, { budgetMinutes: 2.5 }), distributed);
  const window = { start: date + 'T09:30', end: date + 'T10:20' };
  const manual = planWindows(adaptive, date, [window], 'exam', now);
  assert.deepEqual(manual.blocks.map(row => [row.id, row.minutes]), [['exam', 45]]);
  assert.equal(manual.blocks[0].start, date + 'T09:30+03:00');
  assert.throws(() => planWindows(adaptive, date, [window, window], 'exam', now));
  assert.throws(() => planWindows(adaptive, date, [{ ...window, end: date + 'T25:00' }], 'exam', now));
  const withPastWork = (duration, count, similar, focused = 0, planned = 0, active = false) => {
    const item = { id: 'history', duration, estimate: { minutes: 25, count, similar },
      focused_minutes: focused, focus_active: active };
    return proposeSchedule({ ...data, allocated: { history: planned }, items: [item] }, days).proposals;
  };
  assert.equal(withPastWork(null, 1, true).length, 0);
  assert.equal(withPastWork(null, 2, false).length, 0);
  assert.equal(withPastWork(null, 2, true)[0].end, 565);
  assert.equal(withPastWork(15, 2, true)[0].end, 555);
  assert.equal(withPastWork(15, 2, true, 5, 10).length, 0);
  assert.equal(withPastWork(null, 2, true, 10, 5)[0].end, 550);
  assert.equal(withPastWork(null, 2, true, 10, 15).length, 0);
  assert.equal(withPastWork(null, 2, true, 90).length, 0);
  assert.equal(withPastWork(null, 2, true, 1, 0, true).length, 0);
  assert.equal(plan.proposals[0].task.id, 'before');
  assert.equal(plan.proposals[0].end, 565);
  // The ten minutes of unused capacity are shorter than a 15-minute work segment.
  assert.equal(plan.proposals.filter(row => row.date === date).reduce((n, row) => n + row.end - row.start, 0), 65);
  assert.ok(plan.proposals.every(row => ['before', 'exam', 'later'].includes(row.task.id)));
  assert.ok(plan.proposals.every(row => row.date === date || row.date === '2026-12-25'));
  assert.ok(plan.skipped.some(row => row.task.id === 'past'));
  assert.equal(plan.skipped.find(row => row.task.id === 'exam').left, 50);
  assert.deepEqual(proposeSchedule(data, days), plan);
  for (const timetable of [null, { ...data.timetable, stale: true }]) {
    const unsure = buildSchedule({ ...data, timetable }, first, now);
    assert.equal(proposeSchedule(data, unsure).proposals.length, 0);
    assert.ok(proposeSchedule(data, unsure, true).proposals.length);
  }
  const short = buildSchedule({ ...data, prefs: { ...data.prefs, limit: 1 }, events: [
    ...data.events, { ...data.events[1], id: 'collision', start: date + 'T09:00+03:00', end: date + 'T10:20+03:00' },
  ] }, first, now)[1];
  assert.ok(short.events.find(row => row.id === 'collision').overlap);
  assert.equal(short.warnings.length, 2);
  assert.equal(short.capacity, 0);
  assert.equal(short.slots[0].start, 680);

  const ics = exportCalendar(days, now);
  assert.ok(ics.endsWith('END:VCALENDAR\r\n'));
  assert.ok(ics.split('\r\n').every(line => Buffer.byteLength(line) <= 75));
  const unfolded = ics.replace(/\r\n /g, '');
  assert.ok(unfolded.includes('DTSTART;VALUE=DATE:20261223\r\nDTEND;VALUE=DATE:20261224'));
  assert.ok(unfolded.includes('DTSTART:20261222T110000Z\r\nDTEND:20261222T111500Z'));
  assert.ok(unfolded.includes('DTSTART:20261222T090000Z\r\nTRANSP:TRANSPARENT'));
  assert.ok(unfolded.includes('Встреча\\nEND:VEVENT\\nBEGIN:VEVENT\\, \\; \\\\'));
  assert.ok(unfolded.includes('LOCATION:Покровка · А / Покровка · Б'));
  const count = days.reduce((sum, day) => sum + day.markers.length +
    day.events.filter(event => event.type !== 'travel').length, 0);
  assert.equal(unfolded.match(/^BEGIN:VEVENT\r$/gm).length, count);
  assert.equal(new Set(unfolded.match(/^UID:.*$/gm)).size, count);
  assert.deepEqual(exportCalendar(days, new Date()).replace(/\r\n /g, '').match(/^UID:.*$/gm),
    unfolded.match(/^UID:.*$/gm));
}

run().then(() => console.log('Schedule model and calendar export passed.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
