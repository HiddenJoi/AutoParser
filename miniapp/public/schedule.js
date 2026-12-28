// Calendar arithmetic uses the same Moscow wall clock as the assignments API.
// For planning use half-open minute intervals. Deadline markers never occupy guessed durations.
const DAY = 86400000;
const MSK = 3 * 3600000;
const clock = value => String(Math.floor(value / 60)).padStart(2, '0') + ':' + String(value % 60).padStart(2, '0');
const minute = value => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
const stamp = (date, time) => date + 'T' + clock(time) + '+03:00';
const moscow = instant => new Date(+new Date(instant) + MSK).toISOString().slice(0, 16);
const wallTime = value => !value || value.length === 10 ? value : moscow(value);
const shifted = (date, delta) => new Date(Date.parse(date) + DAY * delta).toISOString().slice(0, 10);
const monday = date => shifted(date, -(new Date(date).getUTCDay() + 6) % 7);
const intersects = (a, b) => a.start < b.end && b.start < a.end;
const range = row => row.start == null ? 'Без времени' : clock(row.start) + (row.end == null ? '' : '–' + clock(row.end));
const duration = value => value < 60 ? value + ' мин' : Math.floor(value / 60) + ' ч' + (value % 60 ? ' ' + value % 60 + ' мин' : '');
const dateLabel = (value, options = { day: 'numeric', month: 'long' }) =>
  new Date(value).toLocaleDateString('ru-RU', { timeZone: 'UTC', ...options });
const dateTimeLabel = value => !value ? 'Без срока' : dateLabel(wallTime(value).slice(0, 10)) +
  (value.length === 10 ? '' : ', ' + wallTime(value).slice(11));
const validDate = date => /^\d{4}-\d{2}-\d{2}$/.test(date) && Number.isFinite(Date.parse(date)) && shifted(date, 0) === date;
const validBudget = value => Number.isInteger(value) && value > 0 && value <= 1440;
const weekdays = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
const labels = { lesson: 'Пара', exam: 'Экзамен', deadline: 'Срок', study: 'Подготовка', personal: 'Личное', travel: 'Дорога' };

function lessons(rows) {
  const groups = new Map();
  for (const row of rows) {
    const { date, beginLesson, endLesson, discipline, kindOfWork, building, auditorium, lecturer } = row;
    const id = JSON.stringify([date, beginLesson, endLesson, discipline, kindOfWork]);
    if (!groups.has(id)) groups.set(id, {
      id, date, title: discipline, kind: kindOfWork, type: row.exam_id ? 'exam' : 'lesson', examId: row.exam_id,
      start: minute(beginLesson), end: minute(endLesson), rooms: [], locations: [], details: [], onsite: false,
    });
    const lesson = groups.get(id);
    const location = [building, auditorium].filter(Boolean).join(' · ');
    const detail = [location, lecturer].filter(Boolean).join(' · ');
    if (auditorium && !lesson.rooms.includes(auditorium)) lesson.rooms.push(auditorium);
    if (location && !lesson.locations.includes(location)) lesson.locations.push(location);
    if (detail && !lesson.details.includes(detail)) lesson.details.push(detail);
    if (!/онлайн|online|дистанц|дистант|zoom/i.test(location + ' ' + kindOfWork)) lesson.onsite = true;
  }
  return groups.values();
}

function addTravel(day, commute) {
  const classes = day.events.filter(event => event.onsite);
  if (!commute || !classes.length) return;
  const first = Math.min(...classes.map(event => event.start));
  const last = Math.max(...classes.map(event => event.end));
  if (first > 0) day.events.push({ type: 'travel', date: day.date, start: Math.max(0, first - commute),
    end: first, title: 'В университет' });
  if (last < 1440) day.events.push({ type: 'travel', date: day.date, start: last,
    end: Math.min(last + commute, 1440), title: 'Домой' });
}

function available(date, events, start, end) {
  const slots = [];
  let cursor = start;
  for (const event of events) {
    if (cursor >= end) break;
    if (event.start > cursor) slots.push({ date, start: cursor, end: Math.min(end, event.start) });
    cursor = Math.max(cursor, event.end);
  }
  if (cursor < end) slots.push({ date, start: cursor, end });
  return slots;
}

export function buildSchedule(data, first, now = new Date()) {
  const { prefs, timetable, items } = data;
  const local = moscow(now);
  const today = local.slice(0, 10);
  const days = Array.from({ length: 7 }, (_, index) => {
    const date = shifted(first, index);
    const covered = !!timetable && timetable.start <= date && date <= timetable.end;
    return { date, today: date === today, covered, trusted: covered && !timetable.stale, events: [], markers: [], warnings: [] };
  });
  const calendar = new Map(days.map(day => [day.date, day]));
  for (const lesson of lessons(timetable?.lessons || [])) calendar.get(lesson.date)?.events.push(lesson);
  for (const row of data.events) {
    const from = moscow(row.start);
    const date = from.slice(0, 10);
    const task = items.find(item => item.id === row.item_id);
    calendar.get(date)?.events.push({
      type: row.item_id ? 'study' : 'personal', date, id: row.id, saved: row, task, title: row.title,
      late: data.misplaced?.some(event => event.id === row.id),
      start: minute(from.slice(11)), end: minute(moscow(row.end).slice(11)), subject: row.subject,
    });
  }
  for (const row of [...items, ...data.exams]) {
    const due = wallTime(row.deadline);
    const date = due?.slice(0, 10);
    const day = calendar.get(date);
    if (!day) continue;
    const examId = row.origin === 'personal' ? row.id : row.exam_id;
    const task = row.origin === 'personal' ? null : row;
    const start = due.length === 10 ? null : minute(due.slice(11));
    day.markers.push({ date, id: row.id, type: examId ? 'exam' : 'deadline', title: row.title,
      start, examId, task, subject: row.subject });
    if (examId && !row.completed_at) day.unknownExam = true;
  }
  for (const day of days) {
    addTravel(day, prefs.commute);
    day.events.sort((a, b) => a.start - b.start || b.end - a.end);
    day.markers.sort((a, b) => (a.start ?? -1) - (b.start ?? -1));
    day.planned = 0;
    let previous;
    for (const event of day.events) {
      if (previous && intersects(previous, event)) previous.overlap = event.overlap = true;
      if (!previous || previous.end < event.end) previous = event;
      if (event.type === 'study') day.planned += event.end - event.start;
    }
    day.capacity = Math.max(0, prefs.limit - day.planned);
    if (day.events.some(event => event.overlap)) day.warnings.push('События пересекаются');
    if (day.planned > prefs.limit) day.warnings.push('Сверх лимита на ' + duration(day.planned - prefs.limit));
    if (day.unknownExam) day.warnings.push('Уточни время экзамена');
    const start = day.date === today ? Math.max(minute(prefs.start), Math.ceil(minute(local.slice(11)) / 5) * 5) :
      minute(prefs.start);
    day.slots = day.date < today ? [] : available(day.date, day.events, start, minute(prefs.end));
    day.released = [];
    if (day.trusted && !day.unknownExam) {
      for (const [date, begin, end] of timetable.released || []) {
        if (date !== day.date) continue;
        for (const slot of day.slots) {
          const from = Math.max(slot.start, minute(begin));
          const to = Math.min(slot.end, minute(end));
          if (to - from >= 15) day.released.push({ date, start: from, end: to });
        }
      }
    }
    day.free = day.slots.reduce((sum, slot) => sum + slot.end - slot.start, 0);
  }
  return days;
}

function targetMinutes(task) {
  const hint = task?.estimate;
  return task?.duration || (hint?.similar && hint.count >= 2 ? hint.minutes : 0);
}

function remainingMinutes(data, task) {
  return task ? Math.max(0, targetMinutes(task) - (task.focused_minutes || 0) -
    ((data.usable ?? data.allocated)?.[task.id] || 0)) : 0;
}

function needsCheck(task) {
  if (task?.deadline_conflict) return 'Сверь дату';
  if (task?.duplicate_conflict) return 'Проверь дубликат';
  if (task?.missing_since) return 'Сверь задание в Smart LMS';
  if (task?.update_failed) return 'Источник не обновился';
}

function effortLabel(data, task) {
  const target = targetMinutes(task);
  const labels = [];
  if (target && !task.duration) labels.push('По истории · ' + duration(target) + ' · Похожих работ ' + task.estimate.count);
  if (task.focused_minutes) labels.push('По таймеру ' + duration(task.focused_minutes));
  const planned = (data.usable ?? data.allocated)?.[task.id] || 0;
  if (planned) labels.push('В плане ' + duration(planned));
  const late = (data.allocated?.[task.id] || 0) - planned;
  if (late > 0) labels.push('После срока ' + duration(late));
  if (task.missed_minutes) labels.push('Без отметки таймера ' + duration(task.missed_minutes));
  if (task.overrun_minutes) labels.push('Сверх оценки ' + duration(task.overrun_minutes));
  return labels.join(' · ');
}

// Earliest deadlines first. Leave a short break between suggested blocks. Dates
// without times are treated conservatively, with work ending before the date.
export function proposeSchedule(data, days, allowUnknown = false, { priorityId, budgetMinutes } = {}) {
  const proposals = [];
  const skipped = [];
  const limited = validBudget(budgetMinutes);
  const choices = days.filter(day => !limited || day.today).map(day => ({
    ...day, capacity: limited ? Math.min(day.capacity, budgetMinutes) : day.capacity,
    slots: day.slots.map(slot => ({ ...slot })),
  })).filter(day => !day.unknownExam && (day.trusted || allowUnknown));
  const moves = (data.misplaced || []).filter(row => row.minutes === row.unusable_minutes);
  const tasks = data.items.filter(item => !item.completed_at).sort((a, b) => {
    if (a.id === priorityId || b.id === priorityId) return Number(b.id === priorityId) - Number(a.id === priorityId);
    const left = wallTime(a.deadline) || '~';
    const right = wallTime(b.deadline) || '~';
    return left === right ? (b.priority || 0) - (a.priority || 0) : left < right ? -1 : 1;
  });
  for (const task of tasks) {
    const due = wallTime(task.deadline);
    if (task.focus_active || needsCheck(task) || !targetMinutes(task)) {
      skipped.push({ task, reason: task.focus_active ? 'Открыт таймер' : needsCheck(task) || 'Не указана длительность' });
      continue;
    }
    let left = remainingMinutes(data, task);
    const spread = task.exam_id && left > 45;
    for (const distribute of (spread ? [true, false] : [false])) {
      for (const day of choices) {
        if (!left || proposals.length >= 64 || (due && day.date > due.slice(0, 10))) break;
        let quota = distribute ? 45 : left;
        const deadline = due?.slice(0, 10) === day.date ? (due.length === 10 ? 0 : minute(due.slice(11))) : 1440;
        // Avoid fragmenting a short task if an uninterrupted window exists that day.
        const whole = Math.min(45, left, day.capacity);
        const uninterrupted = day.slots.find(slot => Math.min(slot.end, deadline) - slot.start >= whole);
        const slots = left <= 45 && uninterrupted ? [uninterrupted] : day.slots;
        for (const slot of slots) {
          while (left && quota && proposals.length < 64) {
            const start = slot.start;
            const length = Math.min(45, quota, left, day.capacity, Math.min(slot.end, deadline) - start);
            if (length < Math.min(left, 15)) break;
            const index = moves.findIndex(row => row.item_id === task.id && row.minutes === length);
            const move = index < 0 ? null : moves.splice(index, 1)[0];
            proposals.push({ date: day.date, start, end: start + length, task, move });
            slot.start += length + 5;
            day.capacity -= length;
            quota -= length;
            left -= length;
          }
        }
      }
    }
    if (left) skipped.push({ task, left, reason: 'Осталось ' + duration(left) });
  }
  return { proposals, skipped };
}

// Standalone preview's manual windows reuse the calendar's remaining work,
// unavailable intervals, daily capacity and conservative deadline policy.
export function planWindows(data, today, windows, priorityId, now = new Date()) {
  const days = buildSchedule(data, today, now);
  if (!Array.isArray(windows) || !windows.length || windows.length > 21) throw Error('Укажи от 1 до 21 свободного окна');
  const valid = value => typeof value === 'string' && validDate(value.slice(0, 10)) &&
    /^T(?:[01]\d|2[0-3]):[0-5]\d$/.test(value.slice(10));
  if (windows.some(row => !valid(row?.start) || !valid(row?.end))) throw Error('Укажи дату и время каждого свободного окна');
  const spans = [...windows].sort((a, b) => a.start.localeCompare(b.start));
  for (const [index, { start, end }] of spans.entries()) {
    if (!start || !end || start >= end || start.slice(0, 10) < today || end.slice(0, 10) > days.at(-1).date ||
        spans[index - 1]?.end > start) throw Error('Проверь свободные окна на ближайшие семь дней.');
  }
  for (const day of days) {
    day.slots = day.slots.flatMap(slot => spans.map(window => ({
      start: Math.max(slot.start, window.start.slice(0, 10) < day.date ? 0 :
        window.start.slice(0, 10) === day.date ? minute(window.start.slice(11)) : 1440),
      end: Math.min(slot.end, window.end.slice(0, 10) > day.date ? 1440 :
        window.end.slice(0, 10) === day.date ? minute(window.end.slice(11)) : 0),
    })).filter(slot => slot.start < slot.end));
  }
  const { proposals, skipped } = proposeSchedule(data, days, true, { priorityId });
  const blocks = proposals.map(row => ({ id: row.task.id, title: row.task.title, minutes: row.end - row.start,
    start: stamp(row.date, row.start), end: stamp(row.date, row.end),
    reason: row.task.id === priorityId ? 'Выбранная работа' : row.task.deadline ? 'Ближайший срок' : 'Без срока',
  })).sort((a, b) => a.start.localeCompare(b.start));
  return { blocks, unplanned: skipped.map(({ task, left, reason }) => ({ id: task.id, title: task.title,
    remaining: left ?? task.remaining_minutes, reason: left ? undefined : reason })) };
}

const escapeText = text => String(text).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '')
  .replace(/[\\,;]/g, '\\$&').replace(/\r\n?|\n/g, '\\n');
const utcStamp = instant => new Date(instant).toISOString().replace(/[-:]|\.\d{3}/g, '');

function foldCalendarLine(line) {
  const utf8 = new TextEncoder();
  if (utf8.encode(line).length <= 75) return line;
  let result = '';
  let bytes = 0;
  for (const char of line) {
    const size = utf8.encode(char).length;
    if (bytes + size > 75) {
      result += '\r\n ';
      bytes = 1;
    }
    result += char;
    bytes += size;
  }
  return result;
}

export function exportCalendar(days, now = new Date()) {
  const lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//AutoParser//Student Schedule//RU', 'CALSCALE:GREGORIAN'];
  for (const day of days) {
    for (const event of [...day.events, ...day.markers]) {
      if (event.type === 'travel') continue;
      const id = event.saved ? 'event' : event.task ? 'task' : event.details ? 'class' : 'exam';
      lines.push('BEGIN:VEVENT', 'UID:' + id + '-' + encodeURIComponent(event.id) + '@autoparser.local',
        'DTSTAMP:' + utcStamp(now));
      if (event.start == null) {
        lines.push('DTSTART;VALUE=DATE:' + day.date.replaceAll('-', ''),
          'DTEND;VALUE=DATE:' + shifted(day.date, 1).replaceAll('-', ''));
      } else {
        lines.push('DTSTART:' + utcStamp(stamp(day.date, event.start)));
        if (event.end != null) lines.push('DTEND:' + utcStamp(stamp(day.date, event.end)));
      }
      if (!event.end) lines.push('TRANSP:TRANSPARENT');
      if (event.saved) lines.push('SEQUENCE:' + event.saved.version);
      const summary = event.kind || labels[event.type];
      const details = [event.subject, ...(event.details || []), event.task?.completed_at && 'Выполнено'].filter(Boolean);
      lines.push('SUMMARY:' + escapeText(summary + ' · ' + event.title));
      if (details.length) lines.push('DESCRIPTION:' + escapeText(details.join('\n')));
      if (event.locations?.length) lines.push('LOCATION:' + escapeText(event.locations.join(' / ')));
      lines.push('END:VEVENT');
    }
  }
  return [...lines, 'END:VCALENDAR'].map(foldCalendarLine).join('\r\n') + '\r\n';
}

// Cluster collisions (including very short entries) into a single keyboard-accessible
// button instead of hiding one event underneath another in a narrow week column.
function clusters(events) {
  const groups = [];
  for (const event of events) {
    const last = groups.at(-1);
    const end = Math.max(event.end, event.start + 28);
    if (last && last.end > event.start) {
      last.rows.push(event);
      last.end = Math.max(last.end, end);
    } else {
      groups.push({ start: event.start, end, rows: [event] });
    }
  }
  return groups;
}

function savedEvent(date, start, end, task, title = '', row = null) {
  return {
    id: row?.id || crypto.randomUUID(), version: row?.version ?? 0, item_id: task?.id ?? null,
    title: task ? null : title.trim(), start: stamp(date, start), end: stamp(date, end),
  };
}

function warningsFor(day, prefs, start, end, task, row, date = day?.date) {
  const warnings = [];
  if (!day?.trusted) warnings.push('На эту дату нет свежего расписания ВШЭ.');
  if (day?.unknownExam) warnings.push('Уточни длительность экзамена.');
  if (day?.events.some(event => (!row || event.id !== row.id) && intersects({ start, end }, event))) {
    warnings.push('Есть пересечение с другим событием.');
  }
  if (task) {
    if (start < minute(prefs.start) || end > minute(prefs.end)) warnings.push('Вне учебного дня.');
    const planned = day?.events.reduce((sum, event) =>
      sum + (event.type === 'study' && event.id !== row?.id ? event.end - event.start : 0), 0);
    if ((planned ?? 0) + end - start > prefs.limit) warnings.push('Выше дневного лимита.');
    if (task.deadline && date && wallTime(task.deadline) < date + 'T' + clock(end)) {
      warnings.push(task.deadline.length === 10 ? 'Сверь время сдачи.' : 'Блок закончится после срока сдачи.');
    }
    if (needsCheck(task)) warnings.push(needsCheck(task) + '.');
  }
  return warnings;
}

export async function mountSchedule(ctx) {
  const { root, api, element, button, icon, signal, go, params = {}, notify } = ctx;
  const today = () => moscow(new Date()).slice(0, 10);
  let selected = validDate(params.date) && !(params.autoPlan && validBudget(params.budgetMinutes)) ? params.date : today();
  let mode = matchMedia('(max-width: 760px)').matches || validDate(params.date) ? 'day' : 'week';
  let first = monday(selected);
  let data, days, dialog, dragging;
  let revision = 0;
  let saving = false;
  const view = element('section', 'schedule-view');
  root.append(view);
  const title = element('h1', '', 'Расписание');
  const content = element('div', 'sch-content');
  const heading = element('div', 'sch-heading');
  view.append(heading, content);
  heading.append(title);
  const pack = (...children) => {
    const row = element('div', 'sch-row');
    row.append(...children);
    return row;
  };
  const action = (label, run, symbol, primary = false) => {
    const node = button(label, run, primary ? 'primary jelly' : 'jelly');
    if (symbol) node.prepend(icon(symbol));
    return node;
  };
  const note = (text, warn = false) => element('p', warn ? 'sch-warning' : 'sch-note', text);
  const chosen = date => days?.find(day => day.date === date);
  const jump = (viewName, options) => {
    dialog?.close();
    go(viewName, options);
  };

  function popup(text) {
    dialog?.close();
    const modal = element('dialog', 'sch-dialog');
    modal.setAttribute('aria-labelledby', 'sch-dialog-title');
    const headline = element('h2', '', text);
    headline.id = 'sch-dialog-title';
    const close = button('×', () => modal.close(), 'sch-close');
    close.setAttribute('aria-label', 'Закрыть');
    const top = pack(headline, close);
    top.classList.add('sch-dialog-title');
    const body = element('form', 'sch-body');
    const error = note('', true);
    error.setAttribute('role', 'alert');
    body.addEventListener('submit', event => event.preventDefault());
    modal.append(top, body, error);
    modal.addEventListener('close', () => {
      if (dialog === modal) dialog = null;
      modal.remove();
    });
    view.append(modal);
    modal.showModal();
    dialog = modal;
    return { modal, body, error };
  }

  function field(parent, label, type, value, options = {}) {
    const wrap = element('label', 'sch-field', label);
    const control = element(type === 'select' ? 'select' : 'input');
    if (type !== 'select') control.type = type;
    Object.assign(control, { required: true, value, ...options });
    wrap.append(control);
    parent.append(wrap);
    return control;
  }

  function submit(panel, label, run, extra = []) {
    const save = element('button', 'primary jelly', label);
    save.type = 'submit';
    const cancel = button('Отмена', () => panel.modal.close());
    const controls = pack(...extra, cancel, save);
    controls.classList.add('sch-actions');
    panel.body.append(controls);
    panel.body.addEventListener('submit', run);
    return save;
  }

  async function commit(path, body, message, panel, date = selected) {
    if (saving || signal.aborted) return;
    saving = true;
    const target = panel?.modal || view;
    target.setAttribute('aria-busy', 'true');
    target.inert = true;
    try {
      await api('/api/schedule/' + path, { body, signal });
      if (signal.aborted) return;
      panel?.modal.close();
      selected = date;
      notify(message);
      await load();
    } catch (error) {
      if (signal.aborted) return;
      if (panel?.modal.open) {
        panel.error.textContent = error.message;
        if ([404, 409].includes(error.status)) {
          panel.error.append(button('Обновить', () => { panel.modal.close(); load(); }));
        }
        panel.error.scrollIntoView({ block: 'nearest' });
      } else {
        notify(error.message);
        if ([404, 409].includes(error.status)) await load();
      }
    } finally {
      saving = false;
      target.inert = false;
      target.removeAttribute('aria-busy');
    }
  }

  function preferences() {
    const panel = popup('Учебный день');
    const { body } = panel;
    const times = pack();
    const start = field(times, 'Начало · МСК', 'time', data.prefs.start);
    const end = field(times, 'Конец · МСК', 'time', data.prefs.end);
    body.append(times);
    const commute = field(body, 'Дорога в одну сторону, мин', 'number', data.prefs.commute, { min: 0, max: 360 });
    body.append(note('Оставим время до первой и после последней очной пары.'));
    const limit = field(body, 'Самостоятельная работа в день, мин', 'number', data.prefs.limit, { min: 1, max: 1440 });
    body.append(note('В лимит входят только блоки подготовки. Встречи, пары и дорога занимают время отдельно.'));
    submit(panel, 'Сохранить', () => {
      if (start.value >= end.value) {
        panel.error.textContent = 'Начало должно быть раньше окончания.';
        return;
      }
      commit('preferences', { start: start.value, end: end.value, commute: +commute.value, limit: +limit.value },
        'Учебный день настроен', panel);
    });
  }

  function removeEvent(row) {
    const panel = popup('Удалить из расписания?');
    panel.body.append(element('strong', '', row.title), note(dateTimeLabel(row.start) + ' · ' + duration(row.minutes)));
    if (row.item_id) panel.body.append(note('Само задание и срок сдачи сохранятся.'));
    submit(panel, 'Удалить', () => commit('events', { remove: [{ id: row.id, version: row.version }] },
      'Событие удалено', panel));
  }

  function editor({ row, task, slot, date = selected } = {}) {
    const panel = popup(row ? 'Изменить событие' : task ? 'Запланировать подготовку' : 'Новое событие');
    const { body } = panel;
    const day = chosen(date);
    const fixed = !!row;
    const tasks = data.items.filter(item => !item.completed_at || item.id === task?.id);
    const type = field(body, 'Событие или задание', 'select', '', { required: false, disabled: fixed });
    type.add(new Option('Личное событие', ''));
    for (const item of tasks) type.add(new Option(item.subject + ' · ' + item.title, item.id));
    type.value = task?.id || '';
    const name = field(body, 'Название', 'text', row?.title || '', { maxLength: 160, placeholder: 'Например, встреча' });
    const dateInput = field(body, 'Дата', 'date', date, { min: '0001-01-01', max: '9999-12-24' });
    const times = pack();
    const window = slot || day?.slots.find(entry => entry.end - entry.start >= 30);
    const start = window?.start ?? minute(data.prefs.start);
    let minutes = row?.minutes ?? Math.min(remainingMinutes(data, task) || 45, 45, window ? window.end - start : 45);
    let customTime = false;
    const from = field(times, 'Начало · МСК', 'time', clock(start));
    const to = field(times, 'Конец · МСК', 'time', clock(Math.min(1439, start + minutes)));
    const hint = note('');
    const effort = note('');
    const warnings = note('', true);
    body.append(times, hint, effort, warnings);
    const currentTask = () => tasks.find(item => item.id === type.value);
    const selectedDay = () => chosen(dateInput.value);
    const update = () => {
      const current = currentTask();
      name.parentElement.hidden = !!current;
      name.disabled = !!current;
      const start = minute(from.value);
      const end = minute(to.value);
      const amount = end > start ? duration(end - start) : '';
      hint.textContent = current ? [amount, dateTimeLabel(current.deadline), 'Срок не изменится'].filter(Boolean).join(' · ') : amount;
      effort.textContent = current ? effortLabel(data, current) : '';
      const issues = warningsFor(selectedDay(), data.prefs, start, end, current, row, dateInput.value);
      if (!row && current?.focus_active) issues.push('По заданию открыт таймер.');
      if (!row && targetMinutes(current) && !remainingMinutes(data, current)) {
        issues.push('Время уже учтено. Это будет дополнительный блок.');
      }
      warnings.textContent = !(end > start) ? 'Проверь время окончания.' : issues.join(' ');
    };
    from.oninput = () => {
      if (from.value) to.value = clock(Math.min(1439, minute(from.value) + minutes));
      update();
    };
    to.oninput = () => {
      if (to.value > from.value) {
        minutes = minute(to.value) - minute(from.value);
        customTime = true;
      }
      update();
    };
    type.onchange = () => {
      if (customTime) return update();
      minutes = Math.min(remainingMinutes(data, currentTask()) || 45, 45,
        window && start === minute(from.value) ? window.end - start : 45);
      from.oninput();
    };
    dateInput.oninput = update;
    update();
    const extra = [];
    if (row) extra.push(button('Удалить', () => removeEvent(row), 'sch-remove'));
    if (task && !task.completed_at) extra.push(button('К таймеру', () => jump('focus', { itemId: task.id })));
    if (task?.completed_at) {
      body.append(note('Задание выполнено. Можно удалить этот блок.'), pack(...extra));
      return;
    }
    const draft = row || { id: crypto.randomUUID(), version: 0 };
    submit(panel, row ? 'Сохранить' : 'Добавить', () => {
      const task = currentTask();
      const start = minute(from.value);
      const end = minute(to.value);
      if (end <= start || (!task && !name.value.trim())) {
        panel.error.textContent = end <= start ? 'Окончание должно быть позже начала.' : 'Введи название события.';
        return;
      }
      const saved = savedEvent(dateInput.value, start, end, task, name.value, draft);
      commit('events', { save: [saved] }, row ? 'Изменения сохранены' : 'Добавлено в расписание', panel, dateInput.value);
    }, extra);
    if (!name.disabled) name.focus();
    else dateInput.focus();
  }

  async function suggestions(priorityId) {
    // A timer can finish in another tab while this calendar is open.
    await load();
    if (!data || signal.aborted) return;
    showSuggestions({ priorityId });
  }
  function showSuggestions({ priorityId, budgetMinutes, planCourse, subject } = {}) {
    const panel = popup('Подобрать время');
    const { body } = panel;
    const limited = validBudget(budgetMinutes);
    const week = buildSchedule(data, first).filter(day => !limited || day.today);
    const unknown = week.some(day => !day.trusted && day.slots.length);
    const scoped = planCourse ? { ...data, items: data.items.filter(item => item.course === planCourse) } : data;
    const priority = scoped.items.find(task => task.id === priorityId && !task.completed_at);
    if (planCourse) body.append(element('strong', '', 'Только задания по предмету «' + (subject || planCourse) + '»'));
    body.append(note((limited ? 'Сегодня · до ' + duration(budgetMinutes) + ' работы' :
      dateLabel(first) + ' — ' + dateLabel(week.at(-1).date)) +
      (priority ? '. Сначала «' + priority.title + '».' : '. Сначала ближайшие сроки.') +
      ' Блоки до 45 минут с перерывами по 5 минут.'));
    const allow = element('input');
    allow.type = 'checkbox';
    if (unknown) {
      const choice = element('label', 'sch-option');
      choice.append(allow, element('span', '', 'Учту пары самостоятельно в дни без свежего расписания ВШЭ'));
      body.append(choice);
    }
    const list = element('div', 'sch-suggestions');
    const total = note('');
    total.setAttribute('aria-live', 'polite');
    body.append(list, total);
    let entries;
    const save = submit(panel, 'Добавить', () => {
      const picked = entries.filter(row => row.check.checked).map(row => row.saved);
      if (picked.length) commit('events', { save: picked, plan_version: data.plan_version, week_start: first },
        'Сохранено блоков подготовки · ' + picked.length, panel);
    });
    function update() {
      const selected = entries.filter(entry => entry.check.checked);
      const count = selected.length;
      const moved = selected.filter(entry => entry.saved.move).length;
      total.textContent = 'Выбрано ' + duration(selected.reduce((n, entry) => n + entry.minutes, 0)) +
        (moved ? ' · К переносу ' + moved : '');
      save.textContent = count ? (moved ? 'Подтвердить · ' : 'Добавить · ') + count : 'Добавить';
      save.disabled = !count;
    }
    function render() {
      const { proposals, skipped } = proposeSchedule(scoped, week, allow.checked, { priorityId, budgetMinutes });
      entries = [];
      list.replaceChildren();
      if (!proposals.length) list.append(note(skipped.length ? (limited ? 'Сегодня подходящих окон нет.' : 'Подходящих окон на этой неделе нет.') :
        'Все задания с оценкой времени уже запланированы или выполнены.'));
      if (proposals.some(row => row.move)) list.append(note('Для переноса выбери новый интервал. До подтверждения старый блок останется на месте.', true));
      if (proposals.some(row => row.task.exam_id)) list.append(note('Если до экзамена есть несколько дней, распределяем подготовку между ними.'));
      let previous;
      for (const slot of proposals.sort((a, b) => a.date.localeCompare(b.date) || a.start - b.start)) {
        if (previous !== slot.date) list.append(element('strong', 'sch-subhead', dateLabel(slot.date)));
        previous = slot.date;
        const option = element('label', 'sch-option');
        const check = element('input');
        check.type = 'checkbox';
        check.checked = !slot.move;
        check.onchange = update;
        const saved = savedEvent(slot.date, slot.start, slot.end, slot.task, '', slot.move);
        if (slot.move) saved.move = true;
        entries.push({ check, saved, minutes: slot.end - slot.start });
        const text = element('span', '', slot.task.title);
        if (slot.move) text.append(note('Перенести с ' + dateTimeLabel(slot.move.start) + ' · старый блок после срока', true));
        text.append(note([slot.task.subject, dateTimeLabel(slot.task.deadline)].filter(Boolean).join(' · ')));
        const effort = effortLabel(data, slot.task);
        if (effort) text.append(note(effort));
        option.append(check, element('b', '', range(slot)), text);
        list.append(option);
      }
      if (skipped.length) {
        list.append(element('strong', 'sch-subhead', 'Можно поставить вручную'));
        for (const row of skipped) {
          const manual = button('', () => editor({ task: row.task }), 'sch-line');
          manual.append(element('span', '', row.task.title), element('span', '', row.reason));
          list.append(manual);
        }
      }
      if (week.some(day => day.unknownExam)) list.append(note('Дни с неизвестной длительностью экзамена пропущены.'));
      if (scoped.items.some(task => task.deadline?.length === 10 && !task.completed_at)) {
        list.append(note('Если время сдачи неизвестно, планируем закончить накануне.'));
      }
      update();
    }
    allow.onchange = render;
    render();
  }

  function details(event) {
    if (event.saved) {
      editor({ row: event.saved, task: event.task, slot: event, date: event.date });
      return;
    }
    const panel = popup(event.title);
    const { body } = panel;
    body.append(note([event.kind || labels[event.type], dateLabel(event.date), range(event) + (event.start == null ? '' : ' МСК')]
      .join(' · ')));
    if (event.subject) body.append(element('strong', '', event.subject));
    if (event.details) {
      if (event.details.length > 1) body.append(note('Варианты для группы. Сверь свою подгруппу.'));
      for (const detail of event.details) body.append(element('p', '', detail));
      if (!chosen(event.date).trusted) body.append(note('Расписание ВШЭ могло устареть.', true));
    }
    if (event.overlap) body.append(note('Есть пересечение с другим событием.', true));
    if (event.type === 'travel') {
      body.append(note('Дорога рассчитана по первой и последней очной паре.'), action('Настроить', preferences));
    }
    const buttons = pack();
    if (event.examId) buttons.append(action('К экзамену', () => jump('exams', { id: event.examId }), 'cap'));
    if (event.task) {
      if (needsCheck(event.task)) body.append(note(needsCheck(event.task) + '.', true));
      if (event.task.completed_at) body.append(note('Задание выполнено.'));
      else {
        const date = event.date < today() ? today() : event.date;
        buttons.append(action('Запланировать', () => editor({ task: event.task, date }), 'plus', true),
          action('К таймеру', () => jump('focus', { itemId: event.task.id }), 'clock'));
      }
    }
    if (buttons.childElementCount) body.append(buttons);
  }

  function listEvents(rows, text) {
    const panel = popup(text);
    for (const row of rows) {
      const entry = button('', () => details(row), 'sch-line sch-' + row.type);
      entry.append(element('strong', '', range(row)), element('span', '', row.title));
      panel.body.append(entry);
    }
  }

  function eventButton(event, compact = false) {
    const entry = button('', () => details(event), 'sch-event sch-' + event.type);
    const label = event.kind || labels[event.type];
    const when = range(event);
    const meta = (mode === 'week' && event.rooms?.length ? event.rooms.join(' / ') : event.locations?.[0]) || event.subject || '';
    const done = !!event.task?.completed_at;
    const warn = event.overlap || event.late || needsCheck(event.task);
    const text = [event.title, label, dateLabel(event.date), when, meta, done && 'Выполнено',
      warn && 'Требует внимания'].filter(Boolean).join(' · ');
    entry.title = text;
    entry.setAttribute('aria-label', text);
    if (done) entry.classList.add('sch-done');
    if (warn) entry.classList.add('sch-flag');
    const whenLabel = compact ? (event.start == null ? label : when) : when;
    entry.append(element('span', 'sch-time', (warn ? '! ' : done ? '✓ ' : '') + whenLabel),
      element('span', 'sch-name', event.title));
    if (!compact) entry.append(element('span', 'sch-meta', [label, meta].filter(Boolean).join(' · ')));
    if (!done && (event.saved || event.task)) {
      entry.draggable = true;
      entry.addEventListener('dragstart', e => {
        dragging = event;
        e.dataTransfer.effectAllowed = event.saved ? 'move' : 'copy';
        e.dataTransfer.setData('text/plain', 'AutoParser');
        entry.classList.add('sch-dragging');
      });
      entry.addEventListener('dragend', () => {
        dragging = null;
        entry.classList.remove('sch-dragging');
        view.querySelectorAll('.sch-drop').forEach(node => node.remove());
      });
    }
    return entry;
  }

  function trackEvents(track, day, origin, scale) {
    const target = e => {
      const y = e.clientY - track.getBoundingClientRect().top;
      const length = dragging?.saved?.minutes ?? Math.min(45, remainingMinutes(data, dragging?.task) || 45);
      const start = Math.max(0, Math.min(1439 - length, origin + Math.round(y / scale / 5) * 5));
      return { date: day.date, start, end: start + length };
    };
    track.addEventListener('dragover', e => {
      if (!dragging || saving) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = dragging.saved ? 'move' : 'copy';
      const slot = target(e);
      let indicator = track.querySelector('.sch-drop');
      if (!indicator) {
        view.querySelectorAll('.sch-drop').forEach(node => node.remove());
        indicator = element('span', 'sch-drop');
        track.append(indicator);
      }
      indicator.textContent = range(slot);
      indicator.style.top = (slot.start - origin) * scale + 'px';
      indicator.style.height = (slot.end - slot.start) * scale + 'px';
    });
    track.addEventListener('dragleave', e => {
      if (!track.contains(e.relatedTarget)) track.querySelector('.sch-drop')?.remove();
    });
    track.addEventListener('drop', e => {
      if (!dragging || saving) return;
      e.preventDefault();
      const slot = target(e);
      const { saved: row, task } = dragging;
      dragging = null;
      track.querySelector('.sch-drop')?.remove();
      if (!row || warningsFor(day, data.prefs, slot.start, slot.end, task, row).length) {
        editor({ row, task, slot, date: day.date });
        return;
      }
      const updated = savedEvent(day.date, slot.start, slot.end, task, row.title, row);
      if (updated.start === row.start && updated.end === row.end) return;
      commit('events', { save: [updated] }, 'Перенесено на ' + dateLabel(day.date) + ', ' + range(slot), null, day.date);
    });
    track.addEventListener('click', e => {
      if (e.target !== track || saving) return;
      editor({ slot: target(e), date: day.date });
    });
  }

  function timeline(visible, pressure) {
    const single = mode === 'day';
    const scale = 1; // One CSS pixel per minute.
    const allEvents = visible.flatMap(day => day.events);
    const origin = Math.floor(Math.min(minute(data.prefs.start), ...allEvents.map(item => item.start)) / 60) * 60;
    const finish = Math.ceil(Math.max(minute(data.prefs.end), ...allEvents.map(item =>
      Math.max(item.end, item.start + 28))) / 60) * 60;
    const height = (Math.min(1440, finish) - origin) * scale;
    const scroll = element('div', 'sch-scroll');
    const grid = element('div', 'sch-grid' + (single ? ' sch-day' : ''));
    scroll.append(grid);
    grid.append(element('div', 'sch-axis-head', 'МСК'));
    for (const day of visible) {
      const current = day.date === today();
      const head = button('', () => change(day.date, 'day'), 'sch-day-head');
      const index = (new Date(day.date).getUTCDay() + 6) % 7;
      const label = weekdays[index] + ' ' + Number(day.date.slice(-2));
      head.append(element('strong', '', label));
      head.setAttribute('aria-label', 'Открыть день · ' + dateLabel(day.date));
      if (current) head.setAttribute('aria-current', 'date');
      if (selected === day.date) head.classList.add('sch-selected');
      if (day.planned) head.append(element('span', '', 'План ' + duration(day.planned)));
      else if (!day.covered) head.append(element('span', '', 'Пары неизвестны'));
      else if (current) head.append(element('span', '', 'Сегодня'));
      else if (!day.events.length) head.append(element('span', '', 'Нет пар'));
      const flags = [...day.warnings];
      if (pressure.has(day.date)) flags.push('Не хватает времени');
      head.title = flags.join(' · ') || dateLabel(day.date);
      if (flags.length) head.append(element('span', 'sch-warning', flags[0]));
      grid.append(head);
    }
    if (visible.some(day => day.markers.length)) {
      grid.append(element('div', 'sch-axis-head sch-axis-due', 'Сроки'));
      for (const day of visible) {
        const markers = element('div', 'sch-due');
        const count = day.markers.length;
        const max = single ? count : count > 2 ? 1 : 2;
        for (const item of day.markers.slice(0, max)) markers.append(eventButton(item, true));
        if (count > max) markers.append(button('Ещё ' + (count - max), () =>
          listEvents(day.markers, 'Сроки · ' + dateLabel(day.date)), 'sch-more'));
        grid.append(markers);
      }
    }
    const axis = element('div', 'sch-axis');
    axis.style.height = height + 'px';
    for (let time = origin; time < Math.min(finish, 1440); time += 60) {
      const label = element('span', '', clock(time));
      label.style.top = (time - origin) * scale + 'px';
      axis.append(label);
    }
    grid.append(axis);
    const currentTime = minute(moscow(new Date()).slice(11));
    for (const day of visible) {
      const track = element('div', 'sch-track');
      track.dataset.date = day.date;
      track.style.height = height + 'px';
      trackEvents(track, day, origin, scale);
      for (const slot of day.slots) {
        const size = (slot.end - slot.start) * scale;
        if (size < 30 || (!single && (!day.trusted || day.unknownExam))) continue;
        const free = button('', () => editor({ date: day.date, slot }), 'sch-slot');
        free.append(element('span', '', (day.trusted && !day.unknownExam ? '+ ' : '? ') + duration(slot.end - slot.start)));
        free.title = (day.trusted && !day.unknownExam ? 'Свободно' : 'Сверь расписание') + ' · ' + range(slot);
        free.setAttribute('aria-label', free.title + ' · ' + dateLabel(day.date));
        free.style.top = (slot.start - origin) * scale + 'px';
        free.style.height = size + 'px';
        track.append(free);
      }
      for (const group of clusters(day.events)) {
        const [event] = group.rows;
        const entry = group.rows.length === 1 ? eventButton(event) :
          button('', () => listEvents(group.rows, dateLabel(day.date)), 'sch-event sch-overlap');
        if (group.rows.length > 1) {
          entry.append(element('span', 'sch-time', range(group)), element('span', 'sch-name',
            'Событий ' + group.rows.length + ' · ' + group.rows.map(item => item.title).join(', ')));
        }
        const top = (group.start - origin) * scale;
        const size = Math.min(height - top, (group.end - group.start) * scale);
        entry.style.top = Math.min(top, height - 28) + 'px';
        entry.style.height = Math.max(26, size - 2) + 'px';
        if (size < 72) entry.classList.add('sch-mid');
        if (size < 38) entry.classList.add('sch-short');
        track.append(entry);
      }
      if (day.date === today() && currentTime >= origin && currentTime < finish) {
        const line = element('div', 'sch-now');
        line.style.top = (currentTime - origin) * scale + 'px';
        track.append(line);
      }
      grid.append(track);
    }
    return scroll;
  }

  function windowsPanel(day) {
    const aside = element('aside', 'sch-aside');
    const trusted = day.trusted && !day.unknownExam;
    aside.append(element('h2', '', trusted ? 'Свободные окна' : 'Промежутки между событиями'));
    if (!trusted) aside.append(note('Перед добавлением блока сверь пары и экзамены.', true));
    else if (day.free) aside.append(note('В пределах лимита · ' + duration(Math.min(day.free, day.capacity))));
    if (!day.slots.length) aside.append(note(day.date < today() ? 'Этот день уже прошёл.' : 'В этот день окон нет.'));
    for (const slot of day.slots) {
      const add = button('', () => editor({ date: day.date, slot }), 'sch-line');
      add.append(element('strong', '', range(slot)), element('span', '', duration(slot.end - slot.start)), icon('plus'));
      aside.append(add);
    }
    aside.append(element('strong', 'sch-subhead', 'Самостоятельная работа'),
      note(duration(day.planned) + ' из ' + duration(data.prefs.limit)));
    for (const issue of day.warnings) aside.append(note(issue, true));
    aside.append(action('Настроить день', preferences, 'clock'));
    return aside;
  }

  function download(visible) {
    const file = new Blob([exportCalendar(visible)], { type: 'text/calendar;charset=utf-8' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(file);
    link.download = 'AutoParser-' + visible[0].date + '.ics';
    view.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }

  function moveBlock(task, row) {
    const when = moscow(row.start);
    const original = () => editor({ task, row: { ...row, title: task.title },
      date: when.slice(0, 10), slot: { start: minute(when.slice(11)), end: minute(moscow(row.end).slice(11)) } });
    if (task.focus_active || needsCheck(task) || Date.parse(row.start) < Date.now()) return original();
    // A move releases its own slot and daily capacity, including for blocks
    // longer than the 45-minute sessions used for new work.
    const without = { ...data, events: data.events.filter(item => item.id !== row.id) };
    const due = wallTime(task.deadline);
    for (const day of buildSchedule(without, first)) {
      if (!day.trusted || day.unknownExam || day.capacity < row.minutes) continue;
      const slot = day.slots.find(({ start, end }) => end - start >= row.minutes &&
        day.date + 'T' + clock(start + row.minutes) <= due);
      if (!slot) continue;
      const change = savedEvent(day.date, slot.start, slot.start + row.minutes, task, '', row);
      change.move = true;
      const panel = popup('Перенести блок до срока?');
      panel.body.append(element('strong', '', task.title), note('Срок сдачи · ' + dateTimeLabel(task.deadline)),
        note('Сейчас · ' + dateTimeLabel(row.start) + ' · ' + duration(row.minutes)),
        note('Новое время · ' + dateTimeLabel(change.start) + '–' + clock(slot.start + row.minutes)));
      submit(panel, 'Перенести', () => commit('events', { save: [change], plan_version: data.plan_version,
        week_start: first }, 'Блок перенесён', panel, day.date), [button('Вручную', original)]);
      return;
    }
    original();
    dialog.querySelector('form').prepend(note('Не удалось подобрать целое окно до срока. Проверь время вручную.', true));
  }

  function adjustments(skipped) {
    const issues = element('details', 'sch-adjust');
    const heading = element('summary');
    issues.append(heading);
    const add = (task, message, label, run) => {
      const row = pack(note(task.title + ' · ' + message), button(label, run, 'sch-more'));
      issues.append(row);
    };
    const active = data.items.filter(task => !task.completed_at);
    for (const row of data.misplaced || []) {
      const task = active.find(task => task.id === row.item_id);
      if (!task) continue;
      const label = dateTimeLabel(row.start) + ' · после срока ' + duration(row.unusable_minutes) +
        ' · срок ' + dateTimeLabel(task.deadline);
      add(task, label, 'Подобрать перенос', () => moveBlock(task, row));
    }
    for (const { task, left } of skipped) {
      const date = wallTime(task.deadline)?.slice(0, 10);
      if (left && date >= today() && chosen(date)?.trusted) {
        add(task, 'До срока может не хватить ' + duration(left), 'В приоритет', () => suggestions(task.id));
      }
    }
    for (const task of active) {
      if (task.focus_active || needsCheck(task)) continue;
      if (task.missed_minutes) add(task, 'Прошло без отметки таймера ' + duration(task.missed_minutes),
        'Перепланировать', () => suggestions(task.id));
      if (targetMinutes(task) && task.focused_minutes >= targetMinutes(task)) {
        add(task, task.overrun_minutes ? 'Работа заняла на ' + duration(task.overrun_minutes) + ' больше оценки' :
          'Оценка времени исчерпана', 'Ещё один блок', () => editor({ task }));
      }
    }
    for (const day of days) {
      for (const slot of day.released) {
        issues.append(pack(note('В расписании освободилось время · ' + dateLabel(day.date) + ', ' + range(slot)),
          button('Занять окно', () => editor({ date: day.date, slot }), 'sch-more')));
      }
      for (const event of day.events) {
        if (event.saved && event.task?.completed_at && Date.parse(event.saved.start) > Date.now()) {
          add(event.task, 'Уже выполнено · ' + dateLabel(day.date) + ', ' + range(event),
            'Освободить окно', () => removeEvent(event.saved));
        }
      }
    }
    if (issues.childElementCount === 1) return null;
    heading.textContent = 'Проверь план · ' + (issues.childElementCount - 1) +
      (data.misplaced?.length ? ' · Есть блоки после срока' : '');
    issues.open = !!data.misplaced?.length;
    return issues;
  }

  function render() {
    days = buildSchedule(data, first);
    const visible = mode === 'day' ? [chosen(selected)] : days;
    const next = action('Событие', () => editor(), 'plus', true);
    const exportButton = action('Экспорт .ics', () => download(visible));
    exportButton.title = 'Импорт в Google Календарь или Календарь Apple · ' + (mode === 'week' ? 'неделя' : 'день');
    exportButton.disabled = !visible.some(day => day.markers.length || day.events.length);
    heading.replaceChildren(title, pack(action('Учебный день', preferences, 'clock'), exportButton, next));
    const step = mode === 'week' ? 7 : 1;
    const prev = button('‹', () => change(shifted(selected, -step)), 'sch-step');
    const after = button('›', () => change(shifted(selected, step)), 'sch-step');
    prev.setAttribute('aria-label', mode === 'week' ? 'Предыдущая неделя' : 'Предыдущий день');
    after.setAttribute('aria-label', mode === 'week' ? 'Следующая неделя' : 'Следующий день');
    const dayButton = button('День', () => change(selected, 'day'));
    const weekButton = button('Неделя', () => change(selected, 'week'));
    dayButton.setAttribute('aria-pressed', mode === 'day');
    weekButton.setAttribute('aria-pressed', mode === 'week');
    const modeButtons = pack(weekButton, dayButton);
    modeButtons.classList.add('sch-mode');
    const dateInput = element('input', 'sch-date');
    Object.assign(dateInput, { type: 'date', min: '0001-01-01', max: '9999-12-24', value: selected });
    dateInput.setAttribute('aria-label', 'Перейти к дате');
    dateInput.onchange = () => {
      if (validDate(dateInput.value) && dateInput.validity.valid) change(dateInput.value);
    };
    const period = mode === 'day' ? dateLabel(selected, { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' }) :
      dateLabel(first) + ' — ' + dateLabel(days.at(-1).date, { day: 'numeric', month: 'long', year: 'numeric' });
    const span = element('h2', 'sch-period', period);
    const controls = pack(pack(prev, after, span), pack(button('Сегодня', () => change(today())), dateInput),
      modeButtons, action('Подобрать время', () => suggestions(), 'bolt'));
    controls.classList.add('sch-controls');
    const info = element('div', 'sch-info');
    for (const key of ['lesson', 'study', 'exam', 'deadline', 'personal', 'travel']) {
      if (key !== 'travel' || data.prefs.commute) info.append(element('span', 'sch-key sch-' + key, labels[key]));
    }
    const group = data.group?.split('-')[0];
    const source = note(group ? 'Общее расписание группы ' + group + ' · МСК' : 'Группа не выбрана · МСК');
    info.append(source);
    content.replaceChildren(controls, info);
    if (!visible.every(day => day.trusted)) {
      const reason = !data.timetable ? 'Нет загруженных пар ВШЭ.' : data.timetable.stale ?
        'Данные ВШЭ могли устареть.' : mode === 'day' ? 'На эту дату нет данных ВШЭ.' : 'Не вся неделя есть в расписании ВШЭ.';
      content.append(note(reason + ' Сверь пары перед планированием.', true));
    }
    const { skipped } = proposeSchedule(data, days);
    const pressure = new Set(skipped.filter(row => row.left && row.task.deadline)
      .map(row => wallTime(row.task.deadline).slice(0, 10)).filter(date => chosen(date)?.trusted && date >= today()));
    const changes = adjustments(skipped);
    if (changes) content.append(changes);
    const calendar = element('div', mode === 'day' ? 'sch-layout' : '');
    calendar.append(timeline(visible, pressure));
    if (mode === 'day') calendar.append(windowsPanel(visible[0]));
    content.append(calendar);
    const footer = pack(note('Переноси блоки мышью или открой событие, чтобы изменить время. Сроки и пары сохранятся.'),
      button('Обновить', () => load(), 'sch-more'));
    footer.classList.add('sch-footer');
    content.append(footer);
  }

  function change(date, nextMode = mode) {
    if (saving || !validDate(date) || date < '0001-01-01' || date > '9999-12-24') return;
    selected = date;
    mode = nextMode;
    if (monday(date) !== first || !data) load();
    else render();
  }

  async function load() {
    const ticket = ++revision;
    first = monday(selected);
    content.setAttribute('aria-busy', 'true');
    if (!data) content.replaceChildren(note('Загружаю расписание…'));
    view.inert = true;
    try {
      const result = await api('/api/schedule?start=' + first, { signal });
      if (signal.aborted || ticket !== revision) return;
      data = result;
      render();
    } catch (error) {
      if (signal.aborted || ticket !== revision) return;
      data = null;
      heading.replaceChildren(title);
      content.replaceChildren(note(error.message, true), action('Попробовать снова', () => load()));
    } finally {
      if (ticket === revision) {
        view.inert = false;
        content.removeAttribute('aria-busy');
      }
    }
  }

  await load();
  if (signal.aborted) return;
  if (params.autoPlan && data) showSuggestions(params);
  else if (params.itemId && data) {
    const task = data.items.find(item => item.id === params.itemId && !item.completed_at);
    if (task) editor({ task });
  }
  signal.addEventListener('abort', () => dialog?.close(), { once: true });
}
