// Only explicit prerequisites define the order. The model may suggest additional reading.
export function studyRoute(data, goalId, connections) {
  const topics = new Map(data.topics.map(topic => [topic.id, topic]));
  const goal = topics.get(goalId);
  const steps = [], seen = new Set(), path = new Set();
  const edges = new Set();
  const pending = goal ? [{ topic: goal }] : [];
  const tickets = new Map();
  for (const ticket of data.tickets) {
    if (!tickets.has(ticket.topic_id)) tickets.set(ticket.topic_id, []);
    tickets.get(ticket.topic_id).push(ticket);
  }
  const due = row => row.review_on && row.review_on <= data.today;
  const rank = ticket => ticket.result === 'practice' ? 0 : due(ticket) ? 1 : !ticket.result ? 2 : 3;
  const order = { document: 0, material: 1, note: 2, item: 3 };
  while (pending.length) {
    const { topic, finish } = pending.pop();
    const key = 'topic:' + topic.id;
    const relations = connections.get(key) || [];
    if (!finish) {
      if (seen.has(key)) continue;
      if (path.has(key)) return { cycle: true, steps: [], edges: new Set() };
      path.add(key);
      pending.push({ topic, finish: true });
      for (const edge of relations) {
        const link = edge.link;
        if (link?.kind !== 'topic' || link.readonly || link.from_kind || link.topic_id !== topic.id) continue;
        const before = topics.get(link.target_id);
        if (!before) continue;
        edges.add(link);
        pending.push({ topic: before });
      }
      continue;
    }
    path.delete(key);
    seen.add(key);
    const cards = (tickets.get(topic.id) || []).sort((a,b) => rank(a) - rank(b));
    const review = due(topic) || topic.mastery === 'practice' || cards.some(row => due(row) || row.result === 'practice');
    const material = new Map();
    for (const edge of relations) {
      const row = edge.other;
      if (!Object.hasOwn(order, row.kind) || row.done || (edge.ai && row.course !== topic.course)) continue;
      const id = row.kind + ':' + row.id;
      if (!edge.ai || !material.has(id)) material.set(id, edge);
    }
    const resources = [...material.values()].sort((a,b) =>
      Number(!!a.ai) - Number(!!b.ai) || order[a.other.kind] - order[b.other.kind]);
    const reminder = cards.find(row => row.result === 'practice' && row.mistake)?.mistake ||
      (topic.tutor?.result === 'practice' && topic.tutor.mistake);
    steps.push({ key, topic, cards, resources, reminder, state: review ? 'practice' : topic.mastery });
    for (const edge of resources) edges.add(edge.link || edge.ai);
  }
  return { steps, edges };
}

// A new account can start with the actual course files before defining prerequisites.
// Break long reading lists into selectable sections and preserve the source identities.
export function readingLists(data) {
  const subjects = new Map(), lists = new Map();
  for (const row of data.resources) {
    if (!['document', 'material'].includes(row.kind)) continue;
    if (!subjects.has(row.course)) subjects.set(row.course, []);
    subjects.get(row.course).push(row);
  }
  for (const [course, sources] of subjects) {
    sources.sort((a,b) => a.title.localeCompare(b.title, 'ru', { numeric: true }));
    for (let i = 0; i < sources.length; i += 12) {
      const part = sources.slice(i, i + 12);
      const suffix = sources.length > 12 ? ' · ' + (i + 1) + '–' + (i + part.length) : '';
      const steps = part.map(topic => ({ key: topic.kind + ':' + topic.id, topic,
        resources: [], cards: [], state: 'new' }));
      const links = steps.slice(1).map((step, j) => ({ a: steps[j].key, b: step.key, directed: true }));
      lists.set('reading:' + course + ':' + i, { steps, links,
        label: 'Файлы · ' + (data.courses[course] || 'Другой предмет') + suffix });
    }
  }
  return lists;
}
