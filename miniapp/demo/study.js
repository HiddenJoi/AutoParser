// Offline sample only. The server uses the local model and persists reviews in SQLite.
export function studyDemo({ state }) {
  const saved = new Map();
  const day = 1440;
  function intervals(minutes) {
    if (minutes < day) return minutes ? [10, 30, day, 4 * day] : [1, 10, day, 4 * day];
    const days = minutes / day;
    return [10, ...[1.2, 2.5, 3.5].map(k => day * Math.min(3650, Math.max(days + 1, Math.round(days * k))))];
  }
  function summarize(item) {
    const source_kind = item.passages ? 'document' : 'material';
    const id = source_kind + ':' + item.id;
    const blocks = item.passages || [{ text: item.body, page: item.page }];
    const cards = [], lines = [];
    for (const block of blocks) {
      for (const text of block.text.split(/\n\s*\n/).map(line => line.trim())) {
        if (cards.length >= 4 || !text || text.length > 900) continue;
        const formula = text.match(/\$\$[^$]+\$\$/);
        const point = text.match(/^(.{5,75}?) (?:—|называется|работает по правилу|равен|если|это) (.+)$/u);
        if (!point && !formula && !/\p{L}{4}/u.test(text)) continue;
        const front = formula ? 'Восстанови формулу · ' + (blocks.length === 1 && lines.length
          ? lines.at(-1).replace(/^- /, '').replace(/ \*\(стр.+$/, '') : item.title) :
          point ? text.slice(0, text.length - point[2].length) + '[…]' :
          text.replace(/\p{L}[\p{L}-]{4,}(?!.*\p{L}{5,})/u, '[…]');
        if (front === text) continue;
        const back = formula ? formula[0] : text;
        const key = id + ':' + cards.length + ':' + text;
        const review = saved.get(key) || { version: 0, due: null, intervals: intervals(0) };
        cards.push({ id: key, front, back, page: block.page, ...review });
        lines.push('- ' + text + (block.page ? ' *(стр. ' + block.page + ')*' : ''));
      }
    }
    return { id, source_kind, source_id: item.id, course: item.course, title: item.title,
      body: '## Главное\n\n' + lines.join('\n') + '\n\nИсточник — ' + item.title, cards };
  }
  return (path, body) => {
    const notes = [...state.documents, ...state.materials].map(summarize).filter(row => row.cards.length);
    const now = new Date().toISOString();
    if (path === '/api/study-digest') return { model: 'Локальный пример', notes, now, pending: false };
    const card = notes.flatMap(row => row.cards).find(card => card.id === body.id);
    if (!card || card.version !== body.version || card.due > now) throw new Error('Обнови колоду.');
    const minutes = card.intervals[body.rating - 1];
    const review = { version: card.version + 1, intervals: intervals(minutes),
      due: new Date(Date.now() + minutes * 60000).toISOString() };
    saved.set(card.id, review);
    return { ...review, now };
  };
}
