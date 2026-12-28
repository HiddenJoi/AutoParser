// Private to this page. Nothing from a chat enters the sample study library or the E5 request.
export function chatsDemo() {
  const chats = new Map();
  function touch(chat) {
    chat.updated_at = new Date().toISOString();
    chats.delete(chat.id);
    chats.set(chat.id, chat);
    return chat;
  }
  const create = () => touch({ id: crypto.randomUUID(), title: '', turns: [], files: [], archived: false, revision: 0 });
  const summary = ({ id, title, updated_at, turns, files, archived, revision }) => ({
    archived, revision,
    id, title: title || 'Новый чат', updated_at, turn_count: turns.length, file_count: files.length,
  });
  const metadata = ({ id, filename, size }) => ({ id, filename, size });
  function detail(chat, query = new URLSearchParams()) {
    const end = Number(query.get('before')) || chat.turns.length;
    const start = Math.max(0, end - (Number(query.get('limit')) || 20));
    return { ...summary(chat), before: start || null, turns: chat.turns.slice(start, end), files: chat.files.map(metadata) };
  }
  function check(chat, revision, archive = false) {
    if (chat.revision !== revision || (chat.archived && !archive)) {
      throw Object.assign(new Error('Чат изменился. Обнови переписку.'), { status: 409 });
    }
  }
  function find(id) {
    const chat = chats.get(id);
    if (!chat) throw new Error('Чат удалён или страница была перезагружена.');
    return chat;
  }
  function reply({ conversation_id, request_id, question, reasoning = false, revision }) {
    if (request_id) {
      for (const chat of chats.values()) {
        const old = chat.turns.find(turn => turn.body.request_id === request_id);
        if (!old) continue;
        if (old.body.question !== question || old.body.reasoning !== reasoning ||
            conversation_id !== old.body.conversation_id || revision !== old.body.revision) throw new Error('Запрос уже использован.');
        return old.result;
      }
    }
    const chat = conversation_id ? find(conversation_id) : create();
    if (conversation_id) check(chat, revision);
    if (!chat.title) {
      const line = question.trim().replace(/\s+/g, ' ');
      const stop = line.slice(0, 61).indexOf('. ');
      const cut = line.slice(0, 60).lastIndexOf(' ');
      chat.title = line.length <= 60 ? line : stop >= 12 ? line.slice(0, stop) : line.slice(0, cut > 0 ? cut : 59) + '…';
    }
    const previous = chat.turns.at(-1)?.body.question;
    const sources = chat.files.map(({ filename, excerpt }) => ({ title: filename, filename, page: 1, excerpt }));
    const lines = ['Пример диалога без запуска ИИ.'];
    if (previous) lines.push('Предыдущий вопрос в этом чате — «' + previous.slice(0, 180) + '».');
    for (const source of sources) lines.push(source.filename + ' · ' + source.excerpt);
    if (!previous && !sources.length) lines.push('Задай ещё один вопрос или прикрепи текстовый файл, чтобы увидеть контекст.');
    const result = { conversation_id: chat.id, title: chat.title, revision: ++chat.revision, elapsed_ms: 0, answer: lines.join('\n\n'),
      sources, model: null, model_calls: 0, status: 'answered' };
    chat.turns.push({ body: { question, reasoning, request_id, conversation_id, revision }, result,
      files: chat.files.map(({ id, filename }) => ({ id, filename })) });
    touch(chat);
    return result;
  }
  return async (path, body, method, file, query = new URLSearchParams()) => {
    if (path === '/api/assistant') return reply(body);
    if (path === '/api/chats/metrics') {
      const all = [...chats.values()].flatMap(chat => chat.turns);
      return { models: all.length ? [{ model: 'Демонстрация', replies: all.length, avg_ms: 0, estimated_usd: 0,
        rated: all.filter(t => t.rating).length, helpful: all.filter(t => t.rating === 1).length }] : [] };
    }
    if (path === '/api/chats') {
      if (method === 'POST') return detail(create());
      const q = (query.get('q') || '').toLowerCase();
      const list = [...chats.values()].reverse().filter(chat => chat.archived === (query.get('archived') === '1') &&
        (summary(chat).title.toLowerCase().includes(q) || chat.turns.some(t =>
          t.body.question.toLowerCase().includes(q) || t.result.answer.toLowerCase().includes(q))));
      const offset = list.findIndex(chat => chat.id === query.get('before')) + 1;
      const end = offset + (Number(query.get('limit')) || 20);
      return { chats: list.slice(offset, end).map(summary), before: end < list.length ? list[end - 1].id : null,
        ai_enabled: false };
    }
    const [, , , id, action, fileId, remove] = path.split('/');
    const chat = find(id);
    if (!action) return detail(chat, query);
    if (method !== 'POST') throw new Error('Неизвестное действие.');
    if (action === 'archive') {
      check(chat, body.revision, true);
      chat.archived = body.archived;
      touch(chat);
      return { archived: chat.archived, revision: ++chat.revision };
    }
    if (action === 'ratings') {
      const turn = chat.turns.find(t => t.body.request_id === fileId);
      if (!turn) throw new Error('Ответ недоступен.');
      turn.rating = body.rating;
      return { rating: turn.rating };
    }
    if (action === 'rename') {
      const title = body.title.trim();
      if (!title || title.length > 80) throw new Error('Введи название до 80 символов.');
      chat.title = title;
      touch(chat);
      return { title };
    }
    if (action === 'delete') {
      chats.delete(id);
      return { ok: true };
    }
    if (action === 'files' && fileId && remove === 'delete') {
      check(chat, body.revision);
      chat.files = chat.files.filter(row => row.id !== fileId);
      touch(chat);
      return { ok: true, revision: ++chat.revision };
    }
    if (action === 'files' && !fileId) {
      if (!(file instanceof File) || !/\.(txt|md|tex)$/i.test(file.name) || file.size > 1024 * 1024) {
        throw new Error('В макете доступны файлы .txt, .md и .tex до 1 МБ.');
      }
      const excerpt = (await file.text()).trim().slice(0, 300);
      if (!excerpt || excerpt.includes('\0')) throw new Error('Выбери непустой текстовый файл.');
      check(find(id), query.has('revision') ? Number(query.get('revision')) : null);
      if (chat.files.length >= 5) throw new Error('В чате может быть до пяти файлов.');
      const row = { id: crypto.randomUUID(), filename: file.name, size: file.size, excerpt };
      chat.files.push(row);
      touch(chat);
      return { ...metadata(row), revision: ++chat.revision };
    }
    throw new Error('Неизвестное действие.');
  };
}
