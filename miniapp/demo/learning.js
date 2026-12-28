// Isolated preview data. No credentials, persistent storage, model or network requests.
export function learningDemo({ items, courses, day, today, state }) {
  const subjects = { ...courses, other: 'Другой предмет' };
  const courseOf = row => row.course || Object.keys(subjects).find(key => subjects[key] === row.subject) || 'other';
  const date = () => new Date().toISOString();
  const fail = text => { throw new Error(text); };
  const find = (rows, id) => rows.find(row => row.id === id) || fail('Запись недоступна.');
  const erase = (rows, test) => rows.splice(0, rows.length, ...rows.filter(row => !test(row)));
  let sequence = 0;
  const next = () => 'study-' + ++sequence;
  const topics = state.topics = [
    ['topic-limits', 'Пределы', 'calculus', 'practice'],
    ['topic-derivative', 'Производная', 'calculus', 'new'],
    ['topic-pointer', 'Указатели', 'cpp', 'ready'],
    ['topic-stack', 'Стек и очередь', 'cpp', 'practice'],
  ].map(([id, title, course, mastery]) => ({ id, title, course, mastery, version: 1 }));
  const exams = [
    { id: 'exam-calculus', course: 'calculus', title: 'Экзамен по анализу', deadline: day(4) + 'T10:00+03:00' },
    { id: 'exam-cpp', course: 'cpp', title: 'Устный экзамен', deadline: day(9) },
  ].map(exam => ({ ...exam, version: 1, subject: subjects[exam.course], origin: 'personal' }));
  const tickets = state.tickets = [
    ['topic-limits', 'Предел последовательности', 'Сформулируй определение предела и приведи пример.'],
    ['topic-limits', 'Односторонние пределы', 'Когда существует двусторонний предел функции?'],
    ['topic-derivative', 'Производная функции', 'Опиши геометрический смысл производной.'],
    ['topic-derivative', 'Правило произведения', 'Выведи формулу из определения производной.'],
    ['topic-pointer', 'Ссылки и указатели', 'Чем отличаются ссылка и указатель в C++?'],
    ['topic-stack', 'Операции со стеком', 'Объясни, чем стек отличается от очереди.'],
  ].map(([topic_id, title, prompt], index) => ({
    id: 'ticket-' + index, exam_id: 'exam-' + find(topics, topic_id).course,
    title, prompt, topic_id, version: 1, reference: '', skill: index === 3 ? 'problem' : 'theory',
  }));
  const card = ticket => ({
    ticket_id: ticket.id, title: ticket.title, skill: ticket.skill, prompt: ticket.prompt, reference: ticket.reference,
    answer: '', revision: 0, mistake: null, result: null,
  });
  const rounds = state.rounds = [];
  for (const [index, result, mistake] of [[0, 'practice', 'Повторить порядок кванторов.'], [4, 'ready', '']]) {
    const ticket = tickets[index];
    const tried_at = day(-1) + 'T17:00+03:00';
    const score = { tried_at, result, mistake, review_on: today, streak: result === 'ready' ? 1 : 0 };
    const id = next();
    Object.assign(ticket, score, { round_id: id });
    rounds.push({ id, mode: 'ticket', started_at: day(-1) + 'T16:50+03:00', sealed_at: tried_at,
      completed_at: tried_at, exam_id: ticket.exam_id, answers: [{ ...card(ticket), ...score }] });
  }
  const links = state.learningLinks = [
    { topic_id: 'topic-derivative', kind: 'topic', target_id: 'topic-limits' },
    { topic_id: 'topic-stack', kind: 'topic', target_id: 'topic-pointer' },
  ];
  const resources = () => ['item', 'note', 'material', 'document'].flatMap(kind =>
    (kind === 'item' ? items : state[kind + 's'] || []).map(row => ({
      kind, id: row.id, course: courseOf(row), title: row.title, pages: row.pages, done: !!row.completed_at,
      available_at: row.checked || row.created_at,
    })));
  for (const row of resources()) {
    if (row.kind === 'note') continue;
    const topic = topics.find(entry => entry.course === row.course && (
      (entry.id === 'topic-limits' && /предел/i.test(row.title)) ||
      (entry.id === 'topic-derivative' && /производн/i.test(row.title)) ||
      (entry.id === 'topic-pointer' && /указател/i.test(row.title)) ||
      (entry.id === 'topic-stack' && /стек|очеред/i.test(row.title))));
    if (topic) links.push({ topic_id: topic.id, kind: row.kind, target_id: row.id });
  }
  function allExams() {
    const tasks = items.filter(item => item.deadline && /экзамен|зач[её]т|\bexam\b/iu.test(item.title)
      && !/пробн|подготов|регистрац|отмен|предварительн|консультац|вопрос|билет|practice|mock/iu.test(item.title))
      .map(row => ({ id: 'task:' + row.id, title: row.title, subject: row.subject, course: courseOf(row),
        deadline: row.deadline, source_id: row.id, origin: 'task' }));
    const dated = [...exams, ...tasks].sort((a, b) => a.deadline.localeCompare(b.deadline));
    const live = new Set(dated.map(exam => exam.id));
    for (const id of new Set(tickets.map(ticket => ticket.exam_id))) {
      if (!live.has(id)) dated.push({ id, title: 'Архив билетов', subject: 'Источник недоступен',
        deadline: null, course: 'other', origin: 'archive', warning: 'Дату больше нельзя подтвердить.' });
    }
    return dated;
  }
  // The calendar reads the same live list, including dates on tasks edited elsewhere in the preview.
  Object.defineProperty(state, 'exams', { configurable: true, enumerable: true, get: allExams });
  const phase = round => round.completed_at ? 'finished'
    : round.sealed_at || (round.deadline && Date.parse(round.deadline) <= Date.now()) ? 'review' : 'active';
  const open = id => rounds.find(round => round.exam_id === id && !round.completed_at);
  function overview() {
    const rows = resources();
    const attempts = state.attempts || [];
    const backlinks = (state.notes || []).flatMap(note => (note.links || [])
      .map(link => link.kind === 'topic'
        ? { topic_id: link.target_id, kind: 'note', target_id: note.id, readonly: true }
        : { ...link, from_kind: 'note', from_id: note.id, readonly: true }));
    for (const edge of state.edges || []) backlinks.push({ ...edge, readonly: true });
    const same = (attempt, topic) => courseOf(attempt) === topic.course && attempt.topic === topic.title;
    return {
      now: date(), today, courses: subjects, exams: allExams(), resources: rows, links: [...links, ...backlinks],
      topics: topics.map(topic => {
        const tutor = attempts.find(attempt => same(attempt, topic));
        const reviews = tickets.filter(ticket => ticket.topic_id === topic.id).map(ticket => ticket.review_on);
        const review_on = [...reviews, tutor?.review_on].filter(Boolean).sort()[0];
        return { ...topic, tutor, review_on };
      }),
      suggestions: attempts.filter(attempt => !topics.some(topic => same(attempt, topic)))
        .map(row => ({ title: row.topic, course: courseOf(row), mastery: row.result, review_on: row.review_on })),
      tickets: tickets.map(ticket => {
        const active = open(ticket.exam_id);
        return active && phase(active) === 'active' ? { ...ticket, reference: null, mistake: null } : ticket;
      }),
      rounds: rounds.map(({ answers, ...round }) => ({ ...round, phase: phase(round),
        count: answers.length, correct: answers.filter(answer => answer.result === 'ready').length })),
    };
  }
  const guard = (row, body) => {
    if (row.version !== body.version) fail('Запись изменилась. Обнови раздел.');
  };
  function edit(body) {
    const { action, course, mastery, exam_id, topic_id, deadline, prompt, reference } = body;
    const title = body.title?.trim();
    if (!title) fail('Укажи название.');
    const table = action === 'topic' ? topics : action === 'exam' ? exams : tickets;
    const row = body.id ? find(table, body.id) : { id: next(), version: 0 };
    if (body.id) guard(row, body);
    if (action === 'topic') {
      if (topics.some(t => t.id !== row.id && t.course === course && t.title.toLowerCase() === title.toLowerCase())) {
        fail('Такая тема уже есть у этого предмета.');
      }
      Object.assign(row, { course, mastery });
    } else if (action === 'exam') {
      Object.assign(row, { course, deadline: deadline.length === 16 ? deadline + '+03:00' : deadline,
        subject: subjects[course], origin: 'personal' });
    } else {
      const exam = find(allExams(), exam_id);
      if (open(exam_id)) fail('Сначала закончи текущую тренировку.');
      if (topic_id && find(topics, topic_id).course !== exam.course) fail('Выбери тему этого предмета.');
      for (const key of ['result', 'mistake', 'tried_at', 'review_on', 'round_id', 'streak']) delete row[key];
      Object.assign(row, { exam_id, topic_id, prompt, reference, skill: body.skill || row.skill || 'general' });
    }
    Object.assign(row, { title, version: row.version + 1 });
    if (!body.id) table.push(row);
    return { id: row.id };
  }
  function remove(body) {
    const { kind, id } = body;
    const table = kind === 'topic' ? topics : kind === 'exam' ? exams : tickets;
    const row = find(table, id);
    guard(row, body);
    if (kind === 'topic') {
      if (tickets.some(t => t.topic_id === id)) fail('Сначала отвяжи билеты этой темы.');
      erase(links, link => link.topic_id === id || (link.kind === 'topic' && link.target_id === id));
      for (const note of state.notes || []) {
        if (note.links) erase(note.links, link => link.kind === 'topic' && link.target_id === id);
      }
    } else {
      if (open(row.exam_id || row.id)) fail('Сначала закончи текущую тренировку.');
      if (kind === 'exam') {
        erase(rounds, round => round.exam_id === id);
        erase(tickets, ticket => ticket.exam_id === id);
      }
    }
    erase(table, record => record.id === id);
    return { ok: true };
  }
  function link(body) {
    const { topic_id, kind, target_id } = body;
    const match = row => row.topic_id === topic_id && row.kind === kind && row.target_id === target_id;
    if (body.action === 'unlink') erase(links, match);
    else if (!links.some(match)) {
      find(topics, topic_id);
      if (kind === 'topic') {
        find(topics, target_id);
        const needed = new Set([target_id]);
        for (const id of needed) {
          if (id === topic_id) fail('Связь создаст цикл. Проверь порядок изучения тем.');
          for (const row of links) if (row.kind === 'topic' && row.topic_id === id) needed.add(row.target_id);
        }
      } else find(resources().filter(row => row.kind === kind), target_id);
      links.push({ topic_id, kind, target_id });
    }
    return { ok: true };
  }
  function start(body) {
    const { mode, exam_id, ticket_id, count, minutes } = body;
    if (open(exam_id)) fail('Сначала закончи текущую тренировку.');
    const pool = tickets.filter(ticket => ticket.exam_id === exam_id);
    const size = mode === 'mock' ? count : 1;
    if (!pool.length || size > pool.length) fail('Добавь билеты.');
    const answers = [];
    while (answers.length < size) {
      const sample = ticket_id ? find(pool, ticket_id) : pool.splice(Math.floor(Math.random() * pool.length), 1)[0];
      answers.push(card(sample));
    }
    const deadline = mode === 'mock' ? new Date(Date.now() + minutes * 60000).toISOString() : null;
    const id = next();
    rounds.unshift({ id, mode, exam_id, answers, started_at: date(), deadline });
    return { id };
  }
  function training(body) {
    const { action, id, result, mistake, ticket_id } = body;
    const round = find(rounds, id);
    if (phase(round) === 'finished') fail('Тренировка уже завершена.');
    if (action === 'discard') {
      if (round.answers.some(answer => answer.result)) fail('Заверши самопроверку.');
      erase(rounds, item => item === round);
      return { ok: true };
    }
    if (action === 'seal') {
      round.sealed_at = date();
      return { ok: true };
    }
    const answer = round.answers.find(item => item.ticket_id === ticket_id) || fail('Билет недоступен.');
    if (action === 'answer') {
      if (phase(round) !== 'active') fail('Время вышло.');
      if (answer.revision !== body.revision) fail('Ответ уже изменился.');
      answer.answer = body.answer;
      return { revision: ++answer.revision };
    }
    if (phase(round) !== 'review' || answer.result) fail('Этот билет сейчас нельзя оценить.');
    const ticket = find(tickets, ticket_id);
    const streak = result === 'ready' ? (ticket.streak || 0) + 1 : 0;
    const review_on = day([1, 1, 3, 7, 14, 30][Math.min(5, streak)]);
    const score = { result, mistake, streak, review_on, tried_at: date() };
    Object.assign(answer, score);
    Object.assign(ticket, score, { round_id: round.id });
    if (ticket.topic_id) {
      const topic = find(topics, ticket.topic_id);
      topic.mastery = result;
      topic.version++;
    }
    const finished = round.answers.every(entry => entry.result);
    if (finished) round.completed_at = date();
    return { finished, review_on };
  }
  return (path, body = {}, searchParams, method) => {
    if (path.includes('/topics/')) {
      const id = path.split('/')[4];
      const saved = new Set(tickets.filter(ticket => ticket.topic_id === id).map(ticket => ticket.id));
      const errors = rounds.flatMap(round => round.answers
        .filter(row => saved.has(row.ticket_id) && (row.mistake || row.result === 'practice'))
        .map(row => ({ ...row, exam_id: round.exam_id, round_id: round.id })));
      return { errors };
    }
    if (path.includes('/rounds/')) {
      const round = find(rounds, path.split('/').pop());
      return { ...round, phase: phase(round), now: date(),
        answers: round.answers.map(answer => phase(round) === 'active' ? { ...answer, reference: undefined } : answer) };
    }
    if (method === 'GET' || !body?.action) return overview();
    switch (body.action) {
      case 'topic': case 'exam': case 'ticket': return edit(body);
      case 'link': case 'unlink': return link(body);
      case 'remove': return remove(body);
      case 'start': return start(body);
      default: return training(body);
    }
  };
}
