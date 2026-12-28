import { studyDeck } from './flashcards.js';

export function skillNames() {
  return { theory: 'Теория', problem: 'Решение задач', general: 'Без разделения' };
}

const skills = ['theory', 'problem'];
const due = (ticket, today) => ticket.review_on && ticket.review_on <= today;
const failed = ticket => ticket.result === 'practice' || Boolean(ticket.mistake);
const sourceKey = source => source.kind + ':' + source.id;
const priority = (ticket, today) => due(ticket, today) ? 0 : failed(ticket) ? 1 : !ticket.result ? 2 : 3;

// Each topic has equal weight. Repeating a familiar question cannot increase coverage.
export function masteryProfile(data, course) {
  const exams = new Set(data.exams.filter(exam => exam.course === course).map(exam => exam.id));
  const topics = new Map(data.topics.filter(topic => topic.course === course)
    .map(topic => [topic.id, { ...topic, tickets: [], requires: [], sources: [] }]));
  const tickets = data.tickets.filter(ticket => exams.has(ticket.exam_id))
    .sort((a, b) => priority(a, data.today) - priority(b, data.today)
      || (a.review_on || '').localeCompare(b.review_on || ''));
  const unassigned = [];
  for (const ticket of tickets) {
    const topic = topics.get(ticket.topic_id);
    if (!topic || !skills.includes(ticket.skill)) unassigned.push(ticket);
    topic?.tickets.push(ticket);
  }
  const allTopics = new Map(data.topics.map(topic => [topic.id, topic]));
  const resources = new Map(data.resources.map(source => [sourceKey(source), source]));
  for (const edge of data.links) {
    const topic = topics.get(edge.topic_id);
    if (!topic) continue;
    if (edge.kind === 'topic' && allTopics.has(edge.target_id)) topic.requires.push(allTopics.get(edge.target_id));
    const source = resources.get(edge.kind + ':' + edge.target_id);
    if (source) topic.sources.push(source);
  }
  const rows = [...topics.values()];
  let ready = 0, weak = 0, checked = 0, total = 0;
  for (const topic of rows) {
    topic.parts = skills.map(skill => {
      const pool = topic.tickets.filter(ticket => ticket.skill === skill);
      const current = pool.filter(ticket => ticket.result && !due(ticket, data.today));
      const status = current.some(failed) ? 'practice' :
        current.length && current.length === pool.length ? 'ready' : 'unknown';
      if (status === 'ready') ready++;
      if (status === 'practice') weak++;
      checked += current.length;
      total += pool.length;
      return { skill, pool, status, checked: current.length };
    });
    topic.status = topic.tickets.some(failed) || failed(topic.tutor || {}) || topic.mastery === 'practice'
      ? 'practice' : topic.parts.every(part => part.status === 'ready') ? 'ready' : 'unknown';
  }
  const ordered = ['practice', 'unknown', 'ready'];
  rows.sort((a, b) => ordered.indexOf(a.status) - ordered.indexOf(b.status));
  const units = 2 * rows.length;
  return { rows, tickets, unassigned, ready, weak, units, checked, total, unknown: units - ready - weak };
}

function assistant(ctx, course, title, question) {
  ctx.go('assistant', { course: { course, title }, question: question.slice(0, 2000) });
}

export function explainMistake(ctx, course, subject, record) {
  const clip = (value, limit) => value.length > limit ? value.slice(0, limit) + '…' : value;
  const prompt = ['Объясни ошибку по шагам и дай две похожие задачи для самостоятельного решения. ' +
    'Если данных для вывода мало, задай уточняющий вопрос. Ниже мои записи для разбора.',
  'Билет: ' + clip(record.title, 160)];
  for (const [label, key, limit] of [['Вопрос', 'prompt', 360], ['Мой ответ', 'answer', 520],
    ['Для сверки', 'reference', 350], ['Что вызвало трудность', 'mistake', 300]]) {
    if (record[key]?.trim()) prompt.push(label + ': ' + clip(record[key], limit));
  }
  assistant(ctx, course, subject, prompt.join('\n'));
}

// One lazy deck per exam tab, shared by lecture and topic views. No poll until explicitly opened.
export function preparationCards(ctx, ui) {
  let deck, refresh;
  const update = () => refresh?.();
  ui.section.addEventListener('close', update, { signal: ctx.signal, capture: true });
  return (courses, onUpdate) => {
    refresh = onUpdate;
    deck ||= studyDeck(ctx, ui, courses, update);
    return deck;
  };
}

function recentLectures(ctx, ui, panel, data, course, rows, practice, deck) {
  const { group, action, split, muted, row, el } = ui;
  const sources = data.resources.filter(item => item.course === course && ['material', 'document'].includes(item.kind))
    .sort((a, b) => (Date.parse(b.available_at) || 0) - (Date.parse(a.available_at) || 0));
  const lectures = sources.filter(item => /лекци[яийюе]|lecture/i.test(item.title));
  const selected = (lectures.length ? lectures : sources).slice(0, 3);
  if (!selected.length) {
    panel.append(muted('В этом предмете пока нет доступных файлов.'),
      row(action('Открыть материалы', () => ctx.go('materials'))));
    return;
  }
  panel.append(el('h2', '', lectures.length ? 'Лекции по названию' : 'Последние материалы'),
    muted((lectures.length ? '' : 'Лекций по названию не найдено. ') +
      'Порядок по дате добавления личного материала или проверки документа. Дата занятия может отличаться.'));
  const used = new Set();
  for (const item of selected) {
    const key = sourceKey(item);
    const stamp = item.available_at && new Date(item.available_at).toLocaleDateString('ru-RU', { timeZone: 'Europe/Moscow' });
    const box = group('deck', split(el('strong', '', item.title), muted(stamp || 'Дата неизвестна')),
      row(action('Читать', () => ctx.go('materials', item.kind === 'material'
        ? { materialId: item.id } : { documentId: item.id })),
      action('Конспект', () => ctx.go('graph', { graphLayer: 'digests', sourceKey: key })),
      action('Проверить по карточкам', () => deck.open(key), 'action')));
    const linked = rows.filter(topic => topic.sources.some(source => sourceKey(source) === key));
    const practiceSet = linked.flatMap(topic => topic.tickets).filter(ticket => !used.has(ticket.id)).slice(0, 3);
    for (const ticket of practiceSet) {
      used.add(ticket.id);
      box.append(row(practice(ticket)));
    }
    panel.append(box);
  }
  panel.append(row(action('Подготовить вопросы в ассистенте', () => assistant(ctx, course, data.courses[course],
    'Подготовь меня по этим материалам. Дай краткое объяснение, задай вопросы по теории и предложи задачи. ' +
    'Указывай источники и отметь недоступные материалы.\n' + selected.map(item => item.title).join('\n')))));
}

export function renderMastery(ctx, ui, panel, data, course, study, callbacks) {
  const { action, group, muted, el, row, split, api } = ui;
  const { dayLabel, editTicket, editExam, showSession } = callbacks;
  const profile = masteryProfile(data, course);
  const { rows, tickets, unassigned, ready, units, unknown, checked, total } = profile;
  const current = new Map(data.rounds.filter(round => round.phase !== 'finished').map(round => [round.exam_id, round]));
  const subject = data.courses[course];
  const practice = ticket => {
    const round = current.get(ticket.exam_id);
    if (round) return action('Продолжить тренировку', () => showSession(round.id));
    return action('Проверить · ' + ticket.title, () => callbacks.practice(ticket), 'lr-text-action');
  };
  const cardLists = new Map();
  const deck = callbacks.cards(data.courses, () => {
    if (!panel.isConnected) return;
    const notes = new Map(deck.notes.map(note => [note.source_kind + ':' + note.source_id, note]));
    for (const [list, sources] of cardLists) {
      if (!list.parentElement.open) continue;
      list.replaceChildren();
      if (deck.error) list.append(muted(deck.error), row(action('Обновить', deck.load)));
      else if (deck.pending) list.append(muted(deck.label));
      for (const source of sources) {
        const key = sourceKey(source);
        const cards = notes.get(key)?.cards || [];
        if (!cards.length) continue;
        const fresh = cards.filter(card => !card.due).length;
        const review = cards.filter(card => card.due && Date.parse(card.due) <= Date.now()).length;
        list.append(split(action(source.title, () => deck.open(key), 'lr-text-action'),
          muted('Всего ' + cards.length + ' · новых ' + fresh + ' · повторить ' + review)));
      }
      if (!list.childElementCount) list.append(muted('В связанных файлах пока нет карточек.'));
    }
  });
  if (study === 'recent') return recentLectures(ctx, ui, panel, data, course, rows, practice, deck);
  if (study === 'errors') {
    const errors = tickets.filter(failed);
    const tutor = rows.filter(topic => topic.tutor && failed(topic.tutor));
    panel.append(el('h2', '', 'Последние затруднения · ' + (errors.length + tutor.length)),
      muted('По последней самооценке каждого билета и занятиям с репетитором. В ассистенте откроется черновик.'));
    if (!errors.length && !tutor.length) panel.append(muted('В последних попытках по этому предмету замечаний нет.'));
    const alternatives = (box, topic, original) => {
      const similar = (topic?.tickets || []).filter(t => t !== original)
        .sort((a, b) => Number(b.skill === original?.skill) - Number(a.skill === original?.skill)).slice(0, 3);
      if (similar.length) box.append(muted('Другие билеты этой темы'), row(...similar.map(practice)));
      else box.append(muted(topic ? 'Других билетов по теме пока нет.' : 'Чтобы подобрать другие билеты, привяжи вопрос к теме.'));
    };
    for (const ticket of errors) {
      const topic = rows.find(item => item.id === ticket.topic_id);
      const box = group('deck', split(el('strong', '', ticket.title), muted(topic?.title || 'Без темы')),
        muted(ticket.mistake || 'Нужно повторить'), row(practice(ticket)));
      if (!current.has(ticket.exam_id) && ticket.round_id) {
        box.append(row(action('Открыть разбор', () => showSession(ticket.round_id, ticket.id)),
          action('Объяснить ошибку и дать похожие задачи', async () => {
            const round = await api('/api/learning/rounds/' + encodeURIComponent(ticket.round_id));
            const record = round.answers.find(item => item.ticket_id === ticket.id);
            if (!ctx.signal.aborted && record && round.phase === 'finished') explainMistake(ctx, course, subject, record);
          })));
      }
      alternatives(box, topic, ticket);
      panel.append(box);
    }
    for (const topic of tutor) {
      const record = { title: topic.title, mistake: topic.tutor.mistake };
      const box = group('deck', el('strong', '', topic.title + ' · Репетитор'), muted(record.mistake || 'Нужно повторить'),
        row(action('Объяснить ошибку и дать похожие задачи', () => explainMistake(ctx, course, subject, record))));
      alternatives(box, topic);
      panel.append(box);
    }
    return;
  }

  const percent = n => Math.round(n * 100 / units) + '%';
  const estimate = !checked ? 'Пока нет свежих проверок' : unknown
    ? percent(ready) + ' – ' + percent(ready + unknown) : percent(ready);
  const summary = group('deck', split(el('h2', '', 'Ориентир готовности'), el('strong', 'lr-forecast', estimate)),
    muted('Актуальные самопроверки билетов · ' + checked + ' из ' + total + ' по темам. Вне расчёта · ' + unassigned.length + '.'));
  if (units) {
    const bar = group('mastery-bar');
    bar.setAttribute('aria-hidden', 'true');
    for (const [name, count] of [['ready', ready], ['practice', profile.weak], ['none', unknown]]) {
      const part = el('span', 'lr-' + name);
      part.style.width = count / units * 100 + '%';
      bar.append(part);
    }
    summary.append(bar, row(el('span', 'lr-level lr-ready', 'Освоено · ' + ready),
      el('span', 'lr-level lr-practice', 'Есть ошибки · ' + profile.weak),
      el('span', 'lr-level lr-none', 'Неясно · ' + unknown)),
    muted('В каждой теме две части равного веса — теория и задачи. Для освоения нужны свежие «Знаю» по всем билетам части без замечаний. ' +
      'Диапазон учитывает неизвестные части от нуля до полного освоения. Это самооценка, вероятность сдачи по ней неизвестна.'));
  }
  const dueTickets = tickets.filter(ticket => due(ticket, data.today));
  if (dueTickets.length) summary.append(muted('Пора повторить · ' + dueTickets.length), row(...dueTickets.slice(0, 3).map(practice)));
  panel.append(summary);
  const subjectExams = data.exams.filter(exam => exam.course === course);
  const exam = subjectExams.find(exam => !current.has(exam.id) && exam.deadline?.slice(0, 10) >= data.today) ||
    subjectExams.find(exam => !current.has(exam.id));
  panel.append(split(el('h2', '', 'Карта тем · ' + rows.length),
    action('Темы и связи', () => ctx.go('graph', { extended: true, course }))));
  if (!rows.length) panel.append(muted('Добавь темы предмета в графе и привяжи к ним билеты.'));
  const statuses = { practice: 'Повторить', unknown: 'Мало данных', ready: 'Освоено' };
  for (const topic of rows) {
    const box = group('deck', split(el('strong', '', topic.title),
      el('span', 'lr-level lr-' + topic.status, statuses[topic.status])));
    if (topic.requires.length) box.append(row(muted('Сначала изучить'), ...topic.requires.map(prereq =>
      action(prereq.title, () => ctx.go('graph', { topicId: prereq.id }), 'lr-text-action'))));
    const pair = group('pair');
    for (const part of topic.parts) {
      const { skill, pool, status } = part;
      const column = group('mastery-part', el('strong', '', skillNames()[skill]),
        el('span', 'lr-level lr-' + status, statuses[status] + ' · ' + part.checked + ' из ' + pool.length));
      if (pool.length) {
        column.append(row(practice(pool[0])));
        if (pool[0].review_on) column.append(muted('Повторить ' + dayLabel(pool[0].review_on, true)));
      } else if (exam) column.append(row(action('Добавить билет', () =>
        editTicket(exam, { skill, topic_id: topic.id }), 'lr-text-action')));
      else if (!subjectExams.length) column.append(row(action('Добавить дату экзамена', () => editExam())));
      else column.append(muted('Сначала заверши тренировку.'));
      pair.append(column);
    }
    box.append(pair);
    const sources = topic.sources.filter(item => ['material', 'document'].includes(item.kind));
    if (sources.length) {
      const details = el('details', 'lr-linked-cards');
      const list = group('stack', muted('Загрузка карточек…'));
      cardLists.set(list, sources);
      details.append(el('summary', '', 'Карточки по теме · источников ' + sources.length), list);
      details.addEventListener('toggle', () => { if (details.open) void deck.load(); });
      box.append(details);
    }
    if (topic.tutor) box.append(muted('Репетитор · ' + (failed(topic.tutor) ? 'повторить' : 'знаю') +
      ' · следующая проверка ' + dayLabel(topic.tutor.review_on)));
    box.append(row(action('Маршрут по теме', () => ctx.go('graph', { graphLayer: 'roadmap', routeId: topic.id }), 'lr-text-action'),
      action('Открыть в графе', () => ctx.go('graph', { topicId: topic.id }), 'lr-text-action')));
    panel.append(box);
  }
  if (unassigned.length) {
    const missing = group('deck', el('strong', '', 'Без темы или вида проверки · ' + unassigned.length),
      muted('Для учёта в прогнозе выбери тему и вид проверки, затем пройди билет.'));
    for (const ticket of unassigned) missing.append(split(muted(ticket.title), current.has(ticket.exam_id) ?
      practice(ticket) : action('Настроить', () => editTicket(data.exams.find(entry => entry.id === ticket.exam_id), ticket))));
    panel.append(missing);
  }
}
