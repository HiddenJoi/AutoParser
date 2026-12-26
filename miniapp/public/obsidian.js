// Local export only. Content comes from the same authorized reader as the graph.
// Neither the exported Markdown nor any URL in a source document is rendered here.
const LABELS = { document: 'Документ', material: 'Материал', digest: 'Заметка ИИ' };
const encoder = new TextEncoder();
const keyOf = row => row.kind + ':' + row.id;
const fold = text => text.normalize('NFKC').toLowerCase();
const line = value => String(value ?? '').normalize('NFC')
  .replace(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069\s]+/gu, ' ').trim();
const literal = value => line(value).replace(/[\\\x60*_[\]<>|]/g, '\\$&');
const number = value => Number.isSafeInteger(value) && value > 0 ? value : null;

function fileStem(title, fallback) {
  const clean = line(title).replace(/[<>:"/\\|?*#^[\]]+/g, ' ')
    .replace(/\s+/g, ' ').replace(/^[. ]+|[. ]+$/g, '').replace(/(?:\.md)+$/i, '').trim();
  if (!clean) return fallback;
  if (/^(?:con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])\s*(?:\.|$)/i.test(clean)) {
    return fallback + ' — ' + clean;
  }
  return clean;
}

// Respect both UTF-8 filesystem limits and Windows device names. Keep the
// disambiguating suffix visible even for very long titles.
function fit(stem, suffix) {
  const maxBytes = 180 - encoder.encode(suffix).length;
  if (encoder.encode(stem).length <= maxBytes) return stem + suffix;
  let result = '';
  let size = 0;
  for (const char of stem) {
    size += encoder.encode(char).length;
    if (size > maxBytes) break;
    result += char;
  }
  return result.replace(/[ .]+$/g, '') + suffix;
}

function safeTags(entries) {
  const unique = new Map();
  for (const entry of entries || []) {
    const tag = line(entry.tag).replace(/^#+/, '').replace(/\+\+/g, 'pp').split('/')
      .map(part => part.replace(/[^\p{L}\p{M}\p{N}_-]+/gu, '-').replace(/^-+|-+$/g, ''))
      .filter(Boolean).join('/');
    if (!tag) continue;
    const value = /^[\p{N}/]+$/u.test(tag) ? 'тема/' + tag : tag;
    if (!unique.has(fold(value))) unique.set(fold(value), value);
  }
  return [...unique.values()];
}

async function graphFiles(nodes, edges, tags, checkpoint) {
  const records = new Map();
  const counts = new Map();
  for (const node of nodes) {
    if (records.size % 128 === 0) await checkpoint();
    if (!node || !Object.hasOwn(LABELS, node.kind) || !line(node.id) || ['.', '..'].includes(node.id)) {
      throw new Error('В графе есть недоступная запись. Обнови граф и повтори экспорт.');
    }
    const key = keyOf(node);
    if (records.has(key)) throw new Error('В графе повторяется одна и та же запись. Обнови граф.');
    const title = line(node.title) || LABELS[node.kind];
    const base = fileStem(node.kind === 'digest' ? 'Конспект — ' + title : title, LABELS[node.kind]);
    const group = fold(fit(base, ''));
    counts.set(group, (counts.get(group) || 0) + 1);
    records.set(key, { key, title, base, group, node, links: new Map(), tags: safeTags(tags?.get(key)) });
  }
  const names = new Set();
  const sequence = new Map();
  // Stable names even when the displayed graph is sorted differently.
  for (const key of [...records.keys()].sort()) {
    if (names.size % 128 === 0) await checkpoint();
    const file = records.get(key);
    const kind = counts.get(file.group) > 1 ? ' — ' + LABELS[file.node.kind] : '';
    const group = fold(fit(file.base, kind));
    let index = sequence.get(group) || 0;
    do {
      index++;
      file.name = fit(file.base, kind + (index > 1 ? ' (' + index + ')' : ''));
    } while (names.has(fold(file.name)));
    names.add(fold(file.name));
    sequence.set(group, index);
  }
  for (const [index, edge] of edges.entries()) {
    if (index % 512 === 0) await checkpoint();
    const a = records.get(edge.a);
    const b = records.get(edge.b);
    if (!a || !b || a === b) continue;
    // A confirmed relation takes precedence over a similarity suggestion.
    if (!a.links.has(b) || !edge.ai) {
      a.links.set(b, !!edge.ai);
      b.links.set(a, !!edge.ai);
    }
  }
  return records;
}

function sourceUrl(value) {
  if (!value) return '';
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password) return '';
    // Keep common public page selectors. Do not copy signed queries or tokens.
    for (const [key, val] of [...url.searchParams]) {
      if (!/^(?:id|gid|page|p|section|course)$/i.test(key) || !/^[\w.-]+$/.test(val)) url.searchParams.delete(key);
    }
    if (!/^#(?:page|gid)=\d+$/.test(url.hash)) url.hash = '';
    return url.href;
  } catch { return ''; }
}

function ensureActive(signal) {
  if (signal?.aborted) throw new DOMException('Экспорт отменён.', 'AbortError');
}

async function readFile(file, api, signal, checkpoint) {
  const { node, title } = file;
  const fail = () => { throw new Error('Не удалось получить полный текст «' + title +
    '». Проверь доступ к материалу и повтори экспорт.'); };
  if (node.kind === 'digest') {
    if (typeof node.body !== 'string' || !node.body.trim()) fail();
    return { data: node, text: node.body };
  }
  const path = '/api/workspace/read/' + node.kind + '/' + encodeURIComponent(node.id);
  const parts = [];
  const pages = new Set();
  let first, previous, offset = 0;
  while (true) {
    await checkpoint();
    const chunk = await api(path + (node.kind === 'document' ? '?offset=' + offset : ''), { signal });
    ensureActive(signal);
    if (!chunk || (chunk.kind && chunk.kind !== node.kind) || (chunk.id != null && chunk.id !== node.id)) fail();
    if (node.kind === 'material') {
      if (typeof chunk.body !== 'string' || !chunk.body.trim()) fail();
      return { data: chunk, text: chunk.body };
    }
    first ||= chunk;
    if (chunk.offset !== offset || !Array.isArray(chunk.passages) || !chunk.passages.length ||
        chunk.checked !== first.checked || chunk.pages !== first.pages || chunk.title !== first.title) fail();
    for (const passage of chunk.passages) {
      if (typeof passage?.text !== 'string' || !passage.text.trim()) fail();
      const page = number(passage.page);
      const key = JSON.stringify([passage.filename, passage.page]);
      if (previous !== key) {
        const name = line(passage.filename).split(/[\\/]/).at(-1);
        const heading = [literal(name), page && 'Страница ' + page].filter(Boolean).join(' · ');
        if (heading) parts.push((parts.length ? '\n\n' : '') + '## ' + heading + '\n\n');
        previous = key;
        pages.add(key);
      } else {
        parts.push('\n');
      }
      parts.push(passage.text);
    }
    if (chunk.next === null) break;
    if (chunk.next !== offset + chunk.passages.length || !Number.isSafeInteger(chunk.next)) fail();
    offset = chunk.next;
  }
  // The reader reports the number of distinct (file, page) pairs, not passages.
  const expected = number(first.pages) || number(node.pages);
  if (expected && pages.size !== expected) fail();
  return { data: first, text: parts.join('') };
}

function markdown(file, contents, records, courses, single) {
  const { node, title, tags, links } = file;
  const { data, text } = contents;
  const course = line(courses[node.course] || courses[data.course] || data.subject || node.subject || node.course);
  const aliases = [...new Set([title, line(data.title)].filter(Boolean))];
  const yaml = ['---', 'aliases: ' + JSON.stringify(aliases), 'tags: ' + JSON.stringify(tags),
    'type: ' + JSON.stringify(LABELS[node.kind])];
  if (course) yaml.push('course: ' + JSON.stringify(course));
  const source = records.get(node.source_kind + ':' + node.source_id);
  const sourceTitle = source?.title || line(node.source_title);
  const url = sourceUrl(data.url || node.source_url);
  const page = number(data.page) || number(node.page);
  if (sourceTitle) yaml.push('source_title: ' + JSON.stringify(sourceTitle));
  if (url) yaml.push('source: ' + JSON.stringify(url));
  if (page) yaml.push('page: ' + page);
  const reference = target => single ? literal(target.name) : '[[' + target.name + ']]';
  const lines = [...yaml, '---', '', '# ' + literal(title), ''];
  const attribution = [];
  if (source && source !== file) attribution.push(reference(source));
  else if (sourceTitle) attribution.push(literal(sourceTitle));
  if (page) attribution.push('Страница ' + page);
  if (url) attribution.push('[Открыть источник](<' + url + '>)');
  if (attribution.length) lines.push('Источник · ' + attribution.join(' · '), '');
  lines.push(text);
  for (const inferred of [false, true]) {
    const related = [...links].filter(([other, ai]) => ai === inferred && other !== source)
      .map(([other]) => '- ' + reference(other)).sort((a, b) => a.localeCompare(b, 'ru'));
    if (related.length) lines.push('', inferred ? '## Похожие материалы' : '## Связи', '', ...related);
  }
  return lines.join('\n') + '\n';
}

// ZIP STORE, UTF-8 filenames and per-entry CRC-32. No native compression API or
// network-loaded library is required by the file:// preview.
const crcTable = Uint32Array.from({ length: 256 }, (_, value) => {
  for (let bit = 0; bit < 8; bit++) value = (value >>> 1) ^ ((value & 1) ? 0xedb88320 : 0);
  return value;
});
async function crc32(bytes, checkpoint) {
  let crc = 0xffffffff;
  for (let start = 0; start < bytes.length; start += 262144) {
    await checkpoint();
    const end = Math.min(start + 262144, bytes.length);
    for (let i = start; i < end; i++) crc = (crc >>> 8) ^ crcTable[(crc ^ bytes[i]) & 255];
  }
  return (crc ^ 0xffffffff) >>> 0;
}

const tooLarge = () => { throw new Error('Граф слишком большой для одного ZIP. Экспортируй материалы по частям.'); };

function archive(now) {
  const local = [];
  const directory = [];
  let offset = 0;
  let directorySize = 0;
  const time = (now.getHours() << 11) | (now.getMinutes() << 5) | (now.getSeconds() >> 1);
  const date = ((now.getFullYear() - 1980) << 9) | ((now.getMonth() + 1) << 5) | now.getDate();

  function header(name, size, crc, central) {
    const fixed = central ? 46 : 30;
    const buffer = new Uint8Array(fixed + name.length);
    const view = new DataView(buffer.buffer);
    view.setUint32(0, central ? 0x02014b50 : 0x04034b50, true);
    if (central) {
      view.setUint16(4, 20, true);
      view.setUint32(42, offset, true);
    }
    const p = central ? 6 : 4;
    view.setUint16(p, 20, true);
    view.setUint16(p + 2, 0x800, true);
    view.setUint16(p + 6, time, true);
    view.setUint16(p + 8, date, true);
    view.setUint32(p + 10, crc, true);
    view.setUint32(p + 14, size, true);
    view.setUint32(p + 18, size, true);
    view.setUint16(p + 22, name.length, true);
    buffer.set(name, fixed);
    return buffer;
  }

  return {
    add(filename, bytes, crc) {
      const name = encoder.encode(filename);
      if (offset + directorySize + bytes.length + 2 * name.length + 76 + 22 >= 0xffffffff) tooLarge();
      const entry = header(name, bytes.length, crc, false);
      const index = header(name, bytes.length, crc, true);
      // Release the editable byte array before fetching the next document.
      local.push(entry, new Blob([bytes]));
      directory.push(index);
      offset += entry.length + bytes.length;
      directorySize += index.length;
    },
    finish() {
      const end = new DataView(new ArrayBuffer(22));
      end.setUint32(0, 0x06054b50, true);
      end.setUint16(8, directory.length, true);
      end.setUint16(10, directory.length, true);
      end.setUint32(12, directorySize, true);
      end.setUint32(16, offset, true);
      const blob = new Blob([...local, ...directory, end], { type: 'application/zip' });
      if (blob.size !== offset + directorySize + 22) tooLarge();
      return blob;
    },
  };
}

export function download(blob, filename) {
  const link = document.createElement('a');
  const url = URL.createObjectURL(blob);
  try {
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
  } finally {
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }
}

export async function exportObsidian({ nodes, edges = [], tags, courses = {}, api, signal, only, onProgress }) {
  ensureActive(signal);
  const single = only != null;
  if (!nodes?.length) throw new Error('В графе нет материалов для экспорта.');
  if (!single && nodes.length >= 65535) tooLarge();
  let lastYield = performance.now();
  async function checkpoint() {
    ensureActive(signal);
    if (performance.now() - lastYield < 16) return;
    await new Promise(resolve => setTimeout(resolve, 0));
    lastYield = performance.now();
    ensureActive(signal);
  }
  onProgress?.(0, single ? 1 : nodes.length);
  try {
    const records = await graphFiles(nodes, edges, tags, checkpoint);
    if (single && !records.has(only)) throw new Error('Запись недоступна. Выбери материал заново.');
    const selected = single ? [records.get(only)] : [...records.values()];
    const now = new Date();
    const zip = single ? null : archive(now);
    const section = selected.every(file => file.node.kind === 'digest') ? 'Notes' : 'Sources';
    const filename = single ? selected[0].name + '.md' :
      'AutoParser-' + section + '-' + now.toISOString().slice(0, 10) + '.zip';
    let blob;
    let done = 0;
    for (const file of selected) {
      await checkpoint();
      const contents = await readFile(file, api, signal, checkpoint);
      const bytes = encoder.encode(markdown(file, contents, records, courses, single));
      if (single) {
        blob = new Blob([bytes], { type: 'text/markdown;charset=utf-8' });
        if (blob.size !== bytes.length) throw new Error('Не удалось создать файл Markdown.');
      } else {
        zip.add(file.name + '.md', bytes, await crc32(bytes, checkpoint));
      }
      done++;
      onProgress?.(done, selected.length);
    }
    await checkpoint();
    if (zip) blob = zip.finish();
    ensureActive(signal);
    download(blob, filename);
    return { filename, count: selected.length, bytes: blob.size };
  } catch (error) {
    ensureActive(signal);
    if (error instanceof RangeError || error.name === 'QuotaExceededError') {
      throw new Error('Браузеру не хватило места для экспорта. Выбери меньше материалов.');
    }
    throw error;
  }
}
