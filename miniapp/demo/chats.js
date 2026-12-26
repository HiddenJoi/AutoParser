// Private to this page. Nothing from a chat enters the sample study library or the E5 request.
export function chatsDemo() {
  const chats = new Map();
  function touch(chat) {
    chat.updated_at = new Date().toISOString();
    chats.delete(chat.id);
    chats.set(chat.id, chat);
    return chat;
  }
  const create = () => touch({ id: crypto.randomUUID(), title: '', turns: [], files: [] });
  const summary = ({ id, title, updated_at, turns, files }) => ({
    id, title: title || 'Новый чат', updated_at, turn_count: turns.length, file_count: files.length,
  });
  const metadata = ({ id, filename, size }) => ({ id, filename, size });
  const detail = chat => ({ ...summary(chat), turns: chat.turns, files: chat.files.map(metadata) });
  function find(id) {
    const chat = chats.get(id);
    if (!chat) throw new Error('Чат удалён или страница была перезагружена.');
    return chat;
  }
  function reply({ conversation_id, request_id, question, reasoning = false }) {
    if (request_id) {
      for (const chat of chats.values()) {
        const old = chat.turns.find(turn => turn.body.request_id === request_id);
        if (!old) continue;
        if (old.body.question !== question || old.body.reasoning !== reasoning ||
            (conversation_id && conversation_id !== chat.id)) throw new Error('Запрос уже использован.');
        return old.result;
      }
    }
    const chat = conversation_id ? find(conversation_id) : create();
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
    const result = { conversation_id: chat.id, title: chat.title, answer: lines.join('\n\n'),
      sources, model: null, model_calls: 0, status: 'answered' };
    chat.turns.push({ body: { question, reasoning, request_id }, result,
      files: chat.files.map(({ id, filename }) => ({ id, filename })) });
    touch(chat);
    return result;
  }
  return async (path, body, method, file) => {
    if (path === '/api/assistant') return reply(body);
    if (path === '/api/chats') {
      if (method === 'POST') return detail(create());
      return { chats: [...chats.values()].reverse().map(summary), ai_enabled: false };
    }
    const [, , , id, action, fileId, remove] = path.split('/');
    const chat = find(id);
    if (!action) return detail(chat);
    if (method !== 'POST') throw new Error('Неизвестное действие.');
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
      chat.files = chat.files.filter(row => row.id !== fileId);
      touch(chat);
      return { ok: true };
    }
    if (action === 'files' && !fileId) {
      if (!(file instanceof File) || !/\.(txt|md|tex)$/i.test(file.name) || file.size > 1024 * 1024) {
        throw new Error('В макете доступны файлы .txt, .md и .tex до 1 МБ.');
      }
      const excerpt = (await file.text()).trim().slice(0, 300);
      if (!excerpt || excerpt.includes('\0')) throw new Error('Выбери непустой текстовый файл.');
      find(id);
      if (chat.files.length >= 5) throw new Error('В чате может быть до пяти файлов.');
      const row = { id: crypto.randomUUID(), filename: file.name, size: file.size, excerpt };
      chat.files.push(row);
      touch(chat);
      return metadata(row);
    }
    throw new Error('Неизвестное действие.');
  };
}
