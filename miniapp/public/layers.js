import { exportObsidian } from './obsidian.js';

const key = node => node.kind + ':' + node.id;
export function isSource(row) {
  return row.kind === 'document' || row.kind === 'material';
}
export function sourceKey(row) {
  return row.kind === 'digest' ? row.source_kind + ':' + row.source_id : key(row);
}

// Project the source graph onto summaries, retaining the original feedback keys.
// A shared topic can join files without putting the topic itself on the file map.
export function fileLayer(data, notes) {
  const sources = new Map(data.resources.filter(isSource).map(row => [key(row), row]));
  const rows = notes ? notes.flatMap(note => {
    const source = sources.get(note.source_kind + ':' + note.source_id);
    return source ? [{ ...note, kind: 'digest', source_title: source.title }] : [];
  }) : [...sources.values()];
  const refs = new Map(rows.map(row => [sourceKey(row), key(row)]));
  const project = name => refs.get(name);
  const links = [], groups = new Map();
  for (const link of data.links) {
    const a = project(link.kind + ':' + link.target_id);
    if (!a) continue;
    if (link.from_kind) {
      const b = project(link.from_kind + ':' + link.from_id);
      if (b) links.push({ a, b, link: { ...link, readonly: true }, via: 'Связь файлов' });
    } else if (link.topic_id) {
      if (!groups.has(link.topic_id)) groups.set(link.topic_id, new Set());
      groups.get(link.topic_id).add(a);
    }
  }
  for (const topic of data.topics) {
    const [a, ...others] = groups.get(topic.id) || [];
    for (const b of others) links.push({ a, b, link: { readonly: true }, via: 'Тема · ' + topic.title });
  }
  return { rows, project, links };
}

export function exportGraph(ctx, ui, nodes, lines, tags, courses, only) {
  const { group, muted, modal, el, action } = ui;
  if (!nodes.length) return;
  const total = only ? 1 : nodes.length;
  const status = muted(only ? 'Один файл Markdown с текстом и источником.'
    : 'В архиве ZIP будет по файлу .md на каждый узел. Распакуй его в папку хранилища Obsidian.');
  status.setAttribute('role', 'status');
  const progress = el('progress');
  progress.max = total;
  progress.value = 0;
  progress.hidden = true;
  const controller = new AbortController();
  const cancel = () => controller.abort();
  const run = action(only ? 'Скачать .md' : 'Скачать ZIP · ' + total, async () => {
    progress.hidden = false;
    try {
      const result = await exportObsidian({ nodes, edges: lines, tags, courses, api: ctx.api, only,
        signal: controller.signal, onProgress(done, count) {
          progress.value = done;
          status.textContent = 'Подготовлено ' + done + ' из ' + count;
        } });
      if (controller.signal.aborted) return;
      dlg.close();
      ctx.notify('Подготовлен файл ' + result.filename);
    } catch (error) {
      if (!controller.signal.aborted) status.textContent = error.message || 'Не удалось подготовить файлы.';
    }
  }, 'action');
  const dlg = modal('Экспорт в Obsidian', [group('export', status, progress, run)]);
  ctx.signal.addEventListener('abort', cancel, { once: true });
  dlg.addEventListener('close', () => {
    cancel();
    ctx.signal.removeEventListener('abort', cancel);
  }, { once: true });
}
