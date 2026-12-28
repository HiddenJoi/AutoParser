// Run node tests/chat_preview.cjs. No browser or model required.
const assert = require('node:assert/strict');
const { File } = require('node:buffer');

async function run() {
  const { chatsDemo } = await import('../miniapp/demo/chats.js');
  const api = chatsDemo();
  const list = async () => (await api('/api/chats', {}, 'GET')).chats;
  const send = body => api('/api/assistant', { mode: 'chat', ...body }, 'POST');
  const opening = { request_id: crypto.randomUUID(), question: 'Начнём с двоичного поиска' };
  const first = await send(opening);
  assert.match(first.answer, /Пример/);
  assert.deepEqual(await send(opening), first);
  await assert.rejects(send({ ...opening, question: 'Изменено' }), /уже использован/);
  assert.equal((await list()).length, 1);

  const empty = await api('/api/chats', {}, 'POST');
  const path = '/api/chats/' + empty.id;
  let revision = empty.revision;
  const upload = async (name, text) => {
    const { revision: next, ...file } = await api(path + '/files', {}, 'POST', new File([text], name),
      new URLSearchParams({ revision }));
    revision = next;
    return file;
  };
  const attach = await upload('Тема.md', 'Число итераций');
  assert.deepEqual(Object.keys(attach).sort(), ['filename', 'id', 'size']);
  await assert.rejects(upload('пустой.txt', '  '), /непустой/);
  await assert.rejects(upload('файл.pdf', 'PDF'), /в макете/i);
  await assert.rejects(upload('длинный.txt', 'x'.repeat(1024 ** 2 + 1)), /1 МБ/);
  await api(path + '/rename', { title: '  Практикум  ' }, 'POST');
  const attached = await send({ conversation_id: empty.id, revision, question: 'Что в файле?' });
  assert.equal(attached.title, 'Практикум');
  assert.doesNotMatch(attached.answer, /двоичного/);
  assert.match(attached.answer, /Число итераций/);
  assert.equal(attached.sources[0].filename, attach.filename);
  const detail = await api(path, {}, 'GET');
  assert.equal(detail.turn_count, 1);
  assert.deepEqual(detail.files, [attach]);
  assert.equal(detail.turns[0].files[0].id, attach.id);
  const detached = await api(path + '/files/' + attach.id + '/delete', { revision: attached.revision }, 'POST');
  const next = await send({ conversation_id: empty.id, revision: detached.revision, question: 'А ещё?' });
  assert.match(next.answer, /Что в файле/);
  assert.doesNotMatch(next.answer, /Число итераций/);
  assert.equal(next.sources.length, 0);
  revision = next.revision;
  for (let i = 0; i < 5; ++i) await upload(i + '.tex', 'x');
  await assert.rejects(upload('ещё.txt', 'x'), /пяти/);

  const reply = await send({ conversation_id: first.conversation_id, revision: first.revision, question: 'Продолжай.' });
  assert.match(reply.answer, /двоичного поиска/);
  assert.deepEqual((await list()).map(row => row.turn_count), [2, 2]);
  assert.deepEqual((await list()).map(row => row.file_count), [0, 5]);
  assert.equal((await chatsDemo()('/api/chats', {}, 'GET')).chats.length, 0);
  await api(path + '/delete', {}, 'POST');
  assert.equal((await list()).length, 1);
  await assert.rejects(api(path, {}, 'GET'), /удалён/);
  await assert.rejects(send({ conversation_id: empty.id, question: 'Вернись' }), /удалён/);
}

run().then(() => console.log('Offline chat history and attachments passed.')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
