import { renderMastery, explainMistake, skillNames, preparationCards } from './learning-mastery.js';

export function math(ctx, el, text) {
  const block = el('p', 'lr-copy', text);
  ctx.renderMathText?.(block, text);
  return block;
}
export function examDay(value) {
  return value?.slice(0, 10);
}
export function dayLabel(value, year = false) {
  return value ? new Date(examDay(value) + 'T12:00:00+03:00')
  .toLocaleDateString('ru-RU', { timeZone: 'Europe/Moscow', day: 'numeric', month: 'short',
    year: year ? 'numeric' : undefined }) : 'Без даты';
}
export function timeLabel(value) {
  return value ? new Date(value).toLocaleString('ru-RU', {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Moscow',
}) : '';
}
export function weak(ticket, today) {
  return ticket.review_on && ticket.review_on <= today;
}
export function lrKey(record) {
  return record?.id ? { id: record.id, version: record.version } : {};
}

const deckLabel = exam => exam.deadline
  ? dayLabel(exam.deadline, true) + (exam.deadline.length > 10 ? ' · ' + exam.deadline.slice(11, 16) + ' МСК' : '')
  : 'Дата уточняется';
const lrOrigins = { personal: 'Личная дата', task: 'Из задания', schedule: 'Расписание ВШЭ', archive: 'Архив' };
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

export async function examsPage(ctx, ui) {
  const { signal, go, params = {} } = ctx;
  const { section, api, post, el, group, muted, row, split, action, field, control, choice,
    modal, remove, level } = ui;
  const views = { tickets: 'Экзамены и билеты', mastery: 'Освоение тем', errors: 'Работа над ошибками',
    recent: 'Последние лекции' };
  let study = Object.hasOwn(views, params.study) ? params.study : 'tickets';
  let course = params.course;
  let data, selected = params.id, ticketId = params.ticketId, filter = '', sessionCleanup = () => {};
  const container = group('exam-page');
  const cards = preparationCards(ctx, ui);
  section.append(container);
  signal.addEventListener('abort', () => sessionCleanup(), { once: true });

  async function load() {
    const overview = await api('/api/learning');
    if (signal.aborted) return;
    data = overview;
    if (!data.exams.some(exam => exam.id === selected)) {
      const byCourse = data.exams.filter(exam => !course || exam.course === course);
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
    ctx.remember?.('exams', { id: selected, roundId: round.id, ticketId: focus, study, course }, 'Экзамены', 'cap');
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
    const subject = choice('Предмет', data.courses, exam.course || course);
    const day = control(examDay(exam.deadline), null, '', 'date', true);
    const time = control(exam.deadline?.slice(11, 16), null, '', 'time');
    subject.disabled = Boolean(exam.id);
    modal(exam.id ? 'Изменить экзамен' : 'Новый экзамен', [field('Название экзамена', title),
      field('Предмет', subject), group('pair', field('Дата', day), field('Время по Москве', time)),
      muted('Если время ещё неизвестно, оставь поле пустым.')], async () => {
      const deadline = day.value + (time.value ? 'T' + time.value : '');
      const result = await post({ action: 'exam', ...lrKey(exam), title: title.value, course: subject.value, deadline });
      study = 'tickets';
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
    const skill = choice('Вид проверки', skillNames(), ticket.skill || (ticket.id ? 'general' : 'theory'));
    modal(ticket.id ? 'Изменить билет' : 'Новый билет', [field('Название билета', title), field('Вид проверки', skill), field('Вопросы', prompt),
      field('Ответ для сверки', reference), field('Тема графа', topic),
      muted(ticket.id ? 'После сохранения проверь билет снова. Старые ответы останутся в истории.'
        : 'Ответ для сверки откроется после сдачи. Привяжи билет к теме для прогноза готовности.')], async () => {
      const result = await post({ action: 'ticket', ...lrKey(ticket), exam_id: exam.id, title: title.value,
        prompt: prompt.value, reference: reference.value, topic_id: topic.value, skill: skill.value });
      study = 'tickets';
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
    const body = group('ticket-info', muted(skillNames()[ticket.skill || 'general']));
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
    if (study === 'tickets' && exam) course = exam.course;
    if (!Object.hasOwn(data.courses, course)) course = exam?.course || data.topics[0]?.course || data.resources[0]?.course || 'other';
    ctx.remember?.('exams', { id: selected, ticketId, study, course }, 'Экзамены', 'cap');
    const heading = split(group('intro', el('h1', '', 'Экзамены'),
      muted('К повторению сегодня · ' + data.tickets.filter(ticket => weak(ticket, data.today)).length)),
    action('Добавить экзамен', () => editExam(), 'action', 'plus'));
    const navigation = row();
    for (const [view, name] of Object.entries(views)) {
      const button = action(name, () => {
        study = view;
        if (view === 'tickets' && exam?.course !== course) {
          selected = data.exams.find(item => item.course === course)?.id || selected;
          ticketId = filter = '';
        }
        render();
        container.querySelector('.lr-study-views [aria-pressed=true]')?.focus({ preventScroll: true });
      });
      button.setAttribute('aria-pressed', String(study === view));
      navigation.append(button);
    }
    navigation.classList.add('lr-study-views');
    container.replaceChildren(heading, navigation);
    if (study !== 'tickets') {
      const picker = choice('Предмет подготовки', data.courses, course);
      picker.addEventListener('change', () => {
        course = picker.value;
        render();
        container.querySelector('select')?.focus({ preventScroll: true });
      });
      container.append(field('Предмет подготовки', picker));
      const panel = group('stack');
      container.append(panel);
      renderMastery(ctx, ui, panel, data, course, study, {
        practice: ticket => start(data.exams.find(entry => entry.id === ticket.exam_id),
          { mode: 'ticket', ticket_id: ticket.id }),
        showSession, dayLabel, editTicket, editExam, cards,
      });
      return;
    }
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
    const card = group('answer', muted('Билет ' + (i + 1) + ' из ' + round.answers.length +
      ' · ' + skillNames()[record.skill || 'general']),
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
      if (finished && (record.result === 'practice' || record.mistake)) {
        card.append(action('Объяснить ошибку и дать похожие задачи', () =>
          explainMistake(ctx, exam.course, exam.subject, record), 'lr-text-action'));
      }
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
