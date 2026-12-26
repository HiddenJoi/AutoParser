const filters = new Map([
  ['all', 'Все'], ['task', 'Задания'], ['grade', 'Оценки'], ['material', 'Материалы'],
]);
const moscow = { timeZone: 'Europe/Moscow' };
const calendarDay = new Intl.DateTimeFormat('sv-SE', moscow);
const calendarLabel = new Intl.DateTimeFormat('ru-RU', { ...moscow, day: 'numeric', month: 'long', year: 'numeric' });
const clock = new Intl.DateTimeFormat('ru-RU', { ...moscow, hour: '2-digit', minute: '2-digit' });
const shortDate = new Intl.DateTimeFormat('ru-RU', { ...moscow, day: '2-digit', month: '2-digit', year: 'numeric' });

function timestamp(value) {
  if (typeof value !== 'string' || !value) return null;
  const instant = new Date(value);
  return Number.isNaN(+instant) ? null : instant;
}

function display(value, field) {
  if (typeof value !== 'string' && typeof value !== 'number') return '';
  const text = String(value);
  if (field !== 'deadline') return text;
  const date = timestamp(text);
  if (!date) return text;
  return shortDate.format(date) + (text.length > 10 ? ', ' + clock.format(date) : '');
}

function heading(field, previous, current) {
  switch (field) {
    case 'assignment': return 'Новое задание';
    case 'material': return 'Новый материал';
    case 'grade': return !previous ? 'Новая оценка' : !current ? 'Оценка снята' : 'Изменилась оценка';
    case 'title': return 'Изменилось название';
    case 'requirements': return !previous ? 'Добавлены условия' : !current ? 'Условия сняты' : 'Изменились условия';
    case 'deadline': return !previous ? 'Назначен срок' : !current ? 'Срок снят' : 'Срок изменился';
    default: return 'Изменение';
  }
}

// Tokenize without normalizing punctuation, line breaks or spacing. The two
// reconstructed versions must match the originals even when they contain code.
function differences(before, after) {
  const tokens = text => text.match(/[\p{L}\p{M}\p{N}_]+|[^\S\r\n]+|\r\n|[\s\S]/gu) || [];
  const left = tokens(before), right = tokens(after);
  const old = [], current = [];
  function append(out, text, changed) {
    if (!text) return;
    if (out.at(-1)?.changed === changed) out.at(-1).text += text;
    else out.push({ text, changed });
  }
  function common(text) {
    append(old, text, false);
    append(current, text, false);
  }
  let i = 0, endLeft = left.length, endRight = right.length;
  while (i < endLeft && left[i] === right[i]) i++;
  common(left.slice(0, i).join(''));
  while (i < endLeft && i < endRight && left[endLeft - 1] === right[endRight - 1]) {
    endLeft--;
    endRight--;
  }
  const a = left.slice(i, endLeft), b = right.slice(i, endRight);
  // Bound memory and work on long pasted texts. Common edges are still highlighted correctly.
  if (!a.length || !b.length || (a.length + 1) * (b.length + 1) > 120000) {
    append(old, a.join(''), true);
    append(current, b.join(''), true);
  } else {
    const stride = b.length + 1;
    const table = new Uint16Array((a.length + 1) * stride);
    for (let x = a.length - 1; x >= 0; x--) {
      for (let y = b.length - 1; y >= 0; y--) {
        const index = x * stride + y;
        table[index] = a[x] === b[y] ? table[index + stride + 1] + 1 :
          Math.max(table[index + stride], table[index + 1]);
      }
    }
    let x = 0, y = 0;
    while (x < a.length || y < b.length) {
      const index = x * stride + y;
      if (x < a.length && a[x] === b[y]) {
        common(a[x++]);
        y++;
      } else if (x < a.length && (y === b.length || table[index + stride] >= table[index + 1])) {
        append(old, a[x++], true);
      } else append(current, b[y++], true);
    }
  }
  common(left.slice(endLeft).join(''));
  return [old, current];
}

function excerpt(parts) {
  if (parts.reduce((length, part) => length + part.text.length, 0) <= 235) return parts;
  const first = Math.max(0, parts.findIndex(p => p.changed) - 1);
  const result = [];
  for (let i = first; i < Math.min(parts.length, first + 3); i++) {
    const part = parts[i];
    const chars = Array.from(part.text);
    const prefix = i === first && !part.changed && parts.length > 1;
    const limit = part.changed ? 128 : 55;
    let text = chars.length <= limit ? part.text :
      prefix ? '…' + chars.slice(-limit).join('') : chars.slice(0, limit).join('') + '…';
    if (i === first + 2 && i < parts.length - 1 && !text.endsWith('…')) text += '…';
    result.push({ ...part, text });
  }
  return result;
}

function comparison(el, oldText, newText, field) {
  const wrap = el('div', 'ch-comparison');
  if (!oldText && !newText) {
    wrap.append(el('p', 'ch-unavailable', 'Версии недоступны.'));
    return wrap;
  }
  const [old, current] = differences(oldText, newText);
  function line(parts, added, full) {
    const box = el('div', added ? 'ch-added' : 'ch-removed');
    const sign = added ? '+' : '−';
    const name = added ? 'Стало' : 'Было';
    const label = el('span', 'ch-sign', full ? sign + ' ' + name : sign);
    label.setAttribute('aria-label', name);
    const content = el('div', 'ch-content');
    for (const part of full ? parts : excerpt(parts)) {
      if (part.changed) content.append(el(added ? 'ins' : 'del', '', part.text));
      else content.append(document.createTextNode(part.text));
    }
    if (!parts.length) content.append(el('span', 'ch-unavailable', 'Нет значения'));
    box.append(label, content);
    return box;
  }
  const preview = el('div', 'ch-preview');
  if (oldText) preview.append(line(old, false, false));
  if (newText) preview.append(line(current, true, false));
  wrap.append(preview);
  if (field === 'requirements' || field === 'title' || oldText.length > 235 || newText.length > 235) {
    const details = el('details', 'ch-details');
    const versions = el('div', 'ch-versions');
    details.append(el('summary', '', 'Сравнить версии'), versions);
    details.ontoggle = () => {
      if (details.open && !versions.childElementCount) versions.append(line(old, false, true), line(current, true, true));
    };
    wrap.append(details);
  }
  return wrap;
}

function changeEntry(ctx, event, courses, instant) {
  const { element: el, button, go } = ctx;
  const { field } = event;
  const previous = display(event.previous, field);
  const current = display(event.current, field);
  const row = el('article', 'ch-entry');
  const stamp = el('time', 'ch-time', instant ? clock.format(instant) : '—');
  if (instant) stamp.dateTime = instant.toISOString();
  const content = el('div', 'ch-body');
  const info = el('div', 'ch-info');
  info.append(el('span', 'ch-kind', heading(field, previous, current)));
  const course = Object.hasOwn(courses, event.course) && courses[event.course];
  if (course) info.append(el('span', 'ch-course', course));
  const title = event.title || (field === 'assignment' ? current : '') || 'Без названия';
  content.append(info, el('h3', '', title));
  if (field !== 'material' && field !== 'assignment') {
    content.append(comparison(el, previous, current, field));
  }
  row.append(stamp, content);
  if (field === 'material' && event.id && ['material', 'document'].includes(event.kind)) {
    const key = event.kind === 'document' ? 'documentId' : 'materialId';
    row.append(button('Открыть материал', () => go('materials', { [key]: event.id }), 'ch-link'));
  } else if (field === 'grade') {
    row.append(button('К оценкам', () => go('grades'), 'ch-link'));
  } else if (event.item_id) {
    row.append(button('К заданию', () => go('focus', { itemId: event.item_id }), 'ch-link'));
  }
  return row;
}

export async function mountChanges(ctx) {
  const { element: el, button, api, root, signal } = ctx;
  const wrap = el('div', 'change-log');
  const header = el('div', 'ch-head');
  const title = el('h1', '', 'Центр изменений');
  const refresh = button('Обновить', () => request(filter));
  header.append(title, refresh);
  const tabs = el('div', 'ch-tabs');
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', 'Тип изменений');
  const buttons = new Map();
  for (const [value, label] of filters) {
    const tab = button(label, () => request(value));
    buttons.set(value, tab);
    tabs.append(tab);
  }
  tabs.append(el('span', 'ch-zone', 'Время по Москве'));
  const list = el('div', 'ch-list');
  const status = el('p', 'ch-status');
  status.setAttribute('role', 'status');
  const retry = button('Повторить', () => request(filter, failedOffset));
  const next = button('Показать ещё', () => request(filter, cursor), 'ch-more');
  retry.hidden = next.hidden = true;
  wrap.append(header, tabs, list, status, retry, next);
  root.append(wrap);

  let filter = filters.has(ctx.params?.filter) ? ctx.params.filter : 'all';
  let pending, cursor, failedOffset;
  const seen = new Set(), groups = new Map();
  const today = calendarDay.format(new Date());
  const yesterday = calendarDay.format(Date.now() - 86400000);
  signal.addEventListener('abort', () => pending?.abort(), { once: true });

  function append(data) {
    for (const event of data.events || []) {
      const id = event.id == null ? null : JSON.stringify([event.kind || 'event', event.id]);
      if (id && seen.has(id)) continue;
      if (id) seen.add(id);
      const instant = timestamp(event.observed_at);
      const day = instant ? calendarDay.format(instant) : '';
      if (!groups.has(day)) {
        const section = el('section', 'ch-day');
        const relative = day === today ? 'Сегодня · ' : day === yesterday ? 'Вчера · ' : '';
        section.append(el('h2', '', instant ? relative + calendarLabel.format(instant) : 'Дата неизвестна'));
        list.append(section);
        groups.set(day, section);
      }
      groups.get(day).append(changeEntry(ctx, event, data.courses || {}, instant));
    }
  }

  async function request(value, offset = 0) {
    if (signal.aborted) return;
    pending?.abort();
    const controller = pending = new AbortController();
    filter = value;
    if (!offset) {
      list.replaceChildren();
      seen.clear();
      groups.clear();
    }
    for (const [key, tab] of buttons) tab.setAttribute('aria-pressed', String(key === value));
    list.setAttribute('aria-busy', 'true');
    status.textContent = 'Загружаю изменения…';
    refresh.disabled = true;
    retry.hidden = next.hidden = true;
    try {
      const data = await api('/api/workspace/changes?' + new URLSearchParams({ filter, offset }),
        { signal: controller.signal });
      if (controller.signal.aborted) return;
      append(data);
      cursor = data.next;
      next.hidden = !(Number.isSafeInteger(cursor) && cursor > offset);
      status.textContent = groups.size ? '' : 'Здесь пока нет изменений.';
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error.status === 401 || error.status === 403) {
        list.replaceChildren();
        seen.clear();
        groups.clear();
        status.textContent = error.status === 401 ? 'Срок входа истёк. Открой Mini App заново.' :
          'Для этой истории нужен доступ владельца.';
        return;
      }
      failedOffset = offset;
      status.textContent = error.message || 'Не удалось получить историю.';
      retry.hidden = false;
    } finally {
      if (!controller.signal.aborted) {
        list.removeAttribute('aria-busy');
        refresh.disabled = false;
      }
    }
  }

  await request(filter);
}
