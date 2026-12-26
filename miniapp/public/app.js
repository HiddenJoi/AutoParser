import { apiBaseUrl } from './config.js';
import { createStudio } from './studio.js';
import { mountSchedule } from './schedule.js';
import { mountSimulator, mountAnalytics } from './performance.js';
import { mountGraph, mountExams } from './learning.js';
import { mountChanges } from './changes.js';
import { graphNeighbours, mountMaterials, mountNotes, reviewAnswer, splitReader } from './desk.js';
import { mountFocus } from './focus.js';
import { renderMarkup, renderMathText } from './markup.js';
import { addOfflineControls } from './offline.js';

const telegram = window.Telegram?.WebApp;
const content = document.querySelector('#content');
const themePicker = document.querySelector('#theme');
const tabs = document.querySelectorAll('[data-tab]');
const localModel = 'Qwen3 4B Instruct';
const preview = document.documentElement.hasAttribute('data-preview');
const chatFormats = preview ? '.txt,.md,.tex' : '.pdf,.docx,.pptx,.xlsx,.txt,.md,.csv,.tsv,.tex,.ipynb,.py,.cpp,.h';
const fileLimitMB = preview ? 1 : 16;
const moscowTime = new Intl.DateTimeFormat('ru-RU', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'Europe/Moscow',
});
const moscowDate = new Intl.DateTimeFormat('sv-SE', {
  year: 'numeric', month: '2-digit', day: '2-digit', timeZone: 'Europe/Moscow',
});
const calendarDay = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', timeZone: 'UTC' });
const weekday = new Intl.DateTimeFormat('ru-RU', { weekday: 'short', timeZone: 'UTC' });
const agendaBuckets = {
  overdue: 'Просрочено', today: 'На сегодня', upcoming: 'Предстоит', undated: 'Без срока', done: 'Выполнено',
};

let tab = document.documentElement.dataset.preview === 'graph' ? 'graph' : 'today';
let subject = null;
let section = null;
let subjectFilter = '';
let request;
let selectedItem = null;
// Switching to a course or a task must never send a saved chat's draft or attachments.
const conversations = { chat: newChat(), study: newChat() };
const chatDrafts = new Map();
const pendingChats = new Map();
let chatMode = 'chat';
let routeParams = {};
const screens = {
  schedule: mountSchedule, simulator: mountSimulator, analytics: mountAnalytics,
  graph: mountGraph, exams: mountExams, changes: mountChanges, notes: mountNotes,
  materials: mountMaterials, focus: mountFocus,
};
const studio = createStudio({ element, icon, button, api, navigate, authenticated: !!telegram?.initData });

function newChat(draft = '', item = null, course = null) {
  return { draft, item, course, id: null, turns: [], files: [], detailed: false, provider: 'local' };
}

function element(tag, className = '', text = '') {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function button(label, action, className = '') {
  const node = element('button', className, label);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', '#i-' + name);
  svg.append(use);
  return svg;
}

function applyTheme(theme) {
  const selected = ['violet', 'graphite', 'light'].includes(theme) ? theme : 'violet';
  document.documentElement.dataset.theme = selected;
  themePicker.value = selected;
  const styles = getComputedStyle(document.documentElement);
  const background = styles.getPropertyValue('--background').trim();
  const surface = styles.getPropertyValue('--surface').trim();
  if (telegram?.isVersionAtLeast?.('6.1')) telegram.setBackgroundColor(background);
  if (telegram?.isVersionAtLeast?.('6.9')) telegram.setHeaderColor(background);
  if (telegram?.isVersionAtLeast?.('7.10')) telegram.setBottomBarColor(surface);
}

let savedTheme;
try { savedTheme = localStorage.getItem('autoparser-theme'); } catch { /* Storage can be disabled. */ }
applyTheme(savedTheme);
themePicker.addEventListener('change', () => {
  applyTheme(themePicker.value);
  try { localStorage.setItem('autoparser-theme', themePicker.value); } catch { /* Keep the session theme. */ }
});

function heading(title, group) {
  const row = element('div', 'heading');
  const name = element('h1', '', title);
  name.tabIndex = -1;
  row.append(name);
  if (group) {
    const badge = element('p', 'group', `Группа ${group}`);
    badge.prepend(icon('users'));
    row.append(badge);
  }
  content.append(row);
  return row;
}

function notice(text, actionLabel, action) {
  const box = element('div', 'notice');
  const message = element('p', '', text);
  message.setAttribute('role', 'status');
  box.append(message);
  if (action) box.append(button(actionLabel, action));
  content.append(box);
}

function sourceLink(url, title, type = 'задания') {
  let target;
  try { target = new URL(url); } catch { return null; }
  if (target.protocol !== 'https:' || target.username || target.password) return null;
  const link = element('a', 'source-link', 'Источник ↗');
  link.href = target.href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.setAttribute('aria-label', `Источник ${type} «${title}»`);
  if (telegram?.openLink) {
    link.addEventListener('click', (event) => {
      event.preventDefault();
      telegram.openLink(target.href);
    });
  }
  return link;
}

function chartCard(title, caption) {
  const chart = element('figure', 'card chart-card');
  const header = element('figcaption', 'chart-heading');
  header.append(element('h2', '', title));
  if (caption) header.append(element('span', 'subject', caption));
  chart.append(header);
  return chart;
}

function chartBars(rows, maximum, select) {
  const list = element('ul', 'chart-bar-list');
  for (const row of rows) {
    const item = element('li');
    const control = select ? button('', () => select(row.key), 'chart-bar-button') : element('div', 'chart-bar-static');
    if (select) {
      control.dataset.key = row.key;
      control.setAttribute('aria-pressed', 'false');
    }
    const label = element('span', 'chart-bar-label', row.label);
    const value = element('strong', 'chart-bar-value', row.display ?? String(row.value));
    const track = element('progress', 'chart-progress');
    track.max = maximum;
    track.value = row.value;
    track.setAttribute('aria-hidden', 'true');
    control.append(label, value, track);
    item.append(control);
    list.append(item);
  }
  return list;
}

function showHomework({ group, items }) {
  heading('Ближайшие задания', group);
  if (!items.length) {
    notice(group ? 'Ближайших заданий пока нет.' : 'Укажи группу в чате через /group.');
    return;
  }

  const counts = new Map();
  for (const item of items) counts.set(item.subject, (counts.get(item.subject) ?? 0) + 1);
  const subjects = [...counts.keys()];
  const filter = element('div', 'filter');
  const label = element('label', '', 'Предмет');
  const select = element('select');
  select.id = 'subject-filter';
  label.htmlFor = select.id;
  select.append(new Option('Все предметы', ''));
  for (const name of subjects) select.append(new Option(name, name));
  select.value = subjects.includes(subjectFilter) ? subjectFilter : '';
  filter.append(label, select);
  const list = element('ul', 'list');
  const rows = subjects.map(name => ({ key: name, label: name, value: counts.get(name) }))
    .sort((a, b) => b.value - a.value);
  const chart = chartCard('Задания по предметам', `Всего заданий: ${items.length}`);
  const bars = chartBars(rows, rows[0].value, name => {
    select.value = select.value === name ? '' : name;
    drawTasks();
  });
  chart.append(bars);
  if (subjects.length > 1) content.append(chart);
  content.append(filter, list);

  function drawTasks() {
    subjectFilter = select.value;
    for (const control of bars.querySelectorAll('button')) {
      control.setAttribute('aria-pressed', String(control.dataset.key === subjectFilter));
    }
    list.replaceChildren();
    for (const item of items) {
      if (subjectFilter && item.subject !== subjectFilter) continue;
      const card = element('li', 'card task');
      const details = element('div', 'task-details');
      details.append(element('p', 'subject', item.label), element('h2', '', item.title),
        element('p', 'deadline', item.deadline_label));
      card.append(details);
      const link = sourceLink(item.url, item.title);
      if (link) card.append(link);
      list.append(card);
    }
  }

  drawTasks();
  select.addEventListener('change', drawTasks);
}

function pickList(items, choose) {
  const list = element('ul', 'list');
  for (const item of items) {
    const row = element('li');
    const choice = button(item.title, () => choose(item), 'pick');
    const arrow = element('span', '', '›');
    arrow.setAttribute('aria-hidden', 'true');
    choice.append(arrow);
    row.append(choice);
    list.append(row);
  }
  content.append(list);
}

function back() {
  if (screens[tab]) return studio.go('today');
  if (tab !== 'grades' || !subject) return;
  if (section && subject.sections.length > 1) section = null;
  else subject = section = null;
  render(true);
}

function showOverallRanking(ranking) {
  const card = element('section', 'card overall-ranking');
  card.append(element('h2', '', 'Общий рейтинг'));
  const ranks = element('dl', 'rankings');
  for (const scope of ['group', 'cohort']) {
    const rank = ranking[scope];
    const entry = element('div');
    const title = scope === 'group' ? (rank ? `Группа ${rank.audience}` : 'Группа') : 'Поток';
    entry.append(element('dt', '', title));
    if (!rank) {
      entry.append(element('dd', '', 'Мало данных для сравнения'));
    } else {
      entry.append(element('dd', 'overall-place', `${rank.place} из ${rank.count}`));
      const average = Number(rank.average).toLocaleString('ru-RU', { maximumFractionDigits: 2 });
      entry.append(element('p', 'rank-coverage', `Средний балл ${average} из 10`),
        element('p', 'rank-coverage', rank.subjects.join(' · ')));
      if (scope === 'cohort') entry.append(element('p', 'rank-coverage', `Групп в выборке: ${rank.groups}`));
    }
    ranks.append(entry);
  }
  card.append(ranks, element('p', 'ranking-note', 'Для сравнения нужны итоговые оценки по одним и тем же предметам.'));
  content.append(card);
}

function showGrades(data) {
  if (!subject) {
    heading('Мои оценки');
    if (!data.hint && data.overall_ranking) showOverallRanking(data.overall_ranking);
    const tools = element('div', 'studio-grade-tools');
    tools.append(button('Симулятор оценок', () => studio.go('simulator'), 'primary'),
      button('Аналитика', () => studio.go('analytics')),
      button('Рассчитать итоговую', showGrading, 'grade-calculator'));
    content.append(tools);
    if (data.hint || !data.subjects.length) {
      notice(data.hint || 'Для выбранной группы пока нет ведомостей. Источники доступны через /status.');
    } else {
      pickList(data.subjects, (chosen) => {
        subject = chosen;
        section = chosen.sections.length === 1 ? chosen.sections[0] : null;
        render(true);
      });
    }
    return;
  }

  studio.remember('grades', { gradeSubject: subject }, subject.title, 'grades');
  content.append(button(section && subject.sections.length > 1 ? '← К разделам' : '← К предметам', back, 'back'));
  const askCourse = button('Спросить о предмете', () => openTab('assistant', null, `Мои оценки по ${subject.title}?`, subject));
  if (!section) {
    heading(subject.title);
    content.append(askCourse);
    pickList(subject.sections, (chosen) => {
      section = chosen;
      render(true);
    });
    return;
  }

  heading(section.title);
  const gradeTools = element('div', 'studio-grade-tools');
  gradeTools.append(askCourse, button('Симулятор оценок', () => studio.go('simulator', { course: subject.course })));
  content.append(element('p', 'context', subject.title), gradeTools);
  if (data.hint) {
    notice(data.hint);
    return;
  }
  if (data.last_success) {
    const updated = moscowTime.format(new Date(data.last_success));
    const message = data.update_failed ? ' · обновление не удалось' : '';
    content.append(element('p', 'updated', `Обновлено ${updated} МСК${message}`));
  }
  if (!data.grades.length) {
    const empty = data.last_success ? 'В разделе пока нет оценок.' : 'Ожидается первое обновление.';
    notice(data.update_failed && !data.last_success ? 'Первое обновление не удалось. Проверь /status в чате.' : empty);
    return;
  }
  const scores = data.grades.flatMap(grade => {
    const value = gradeNumber(grade.value);
    const maximum = gradeNumber(grade.maximum);
    if (value === null || value < 0 || maximum === null || maximum <= 0 || value > maximum) return [];
    const percent = Math.round(100 * (value / maximum));
    return [{ label: grade.title, value: 100 * (value / maximum), display: `${percent}%` }];
  });
  if (scores.length > 1) {
    const chart = chartCard('Баллы в разделе', 'Доля от максимума');
    chart.append(chartBars(scores.slice(0, 6), 100));
    if (scores.length > 6) {
      const more = element('details', 'chart-more');
      more.append(element('summary', '', `Остальные работы · ${scores.length - 6}`), chartBars(scores.slice(6), 100));
      chart.append(more);
    }
    content.append(chart);
  }
  const list = element('ul', 'list');
  for (const grade of data.grades) {
    const row = element('li', 'card grade-row');
    const result = element('div', 'grade-value');
    if (grade.value !== null || grade.maximum !== null) {
      const points = grade.maximum === null ? grade.value : `${grade.value ?? '—'} / ${grade.maximum}`;
      result.append(element('p', '', points));
    }
    if (grade.status !== null) result.append(element('p', 'grade-status', grade.status));
    row.append(element('p', 'grade-title', grade.title), result);
    const value = gradeNumber(grade.value);
    const maximum = gradeNumber(grade.maximum);
    if (value !== null && value >= 0 && maximum > 0 && value <= maximum) {
      const bar = element('progress', 'score-bar');
      bar.max = maximum;
      bar.value = value;
      bar.setAttribute('aria-hidden', 'true');
      row.append(bar);
    }
    if (grade.course_final) row.prepend(element('strong', 'course-final', 'Итог за предмет'));
    if (grade.ranking || (grade.course_final && value !== null)) {
      const ranks = element('dl', 'rankings');
      const groupRank = grade.ranking?.group;
      const cohortRank = grade.ranking?.cohort;
      const groupLabel = groupRank?.audience?.includes('-') ? 'Подгруппа' : 'Группа';
      for (const [label, rank] of [[groupRank ? `${groupLabel} ${groupRank.audience}` : groupLabel, groupRank],
        ['Поток', cohortRank]]) {
        const cell = element('div');
        cell.append(element('dt', '', label), element('dd', '', rank ? `${rank.place} из ${rank.count}` : 'Недостаточно данных'));
        if (rank && rank === cohortRank) cell.append(element('span', 'rank-coverage', `Групп в выборке: ${rank.groups}`));
        ranks.append(cell);
      }
      row.append(ranks);
    }
    list.append(row);
  }
  content.append(list);
  if (data.grades.some(grade => grade.ranking?.group || grade.ranking?.cohort)) {
    content.append(element('p', 'ranking-note', 'Одинаковые баллы делят одно место.'));
  }
}

function gradeNumber(raw) {
  const text = String(raw ?? '').trim().replace(',', '.');
  if (!/^[+-]?\d+(?:\.\d+)?$/.test(text)) return null;
  const parsed = Number(text);
  return Number.isFinite(parsed) ? parsed : null;
}

async function showGrading() {
  if (content.querySelector('#grade-calculation')) return;
  const block = element('div', 'card student-form');
  block.id = 'grade-calculation';
  content.append(block);
  try {
    const data = await api('/api/grading');
    if (!data.available) {
      block.append(element('p', 'student-message', 'Калькулятор появится после подключения подтверждённой формулы предмета.'));
      return;
    }
    block.append(element('h2', '', `${data.course} · ${data.term}`));
    const source = sourceLink(data.source, 'Правила оценивания');
    if (source) block.append(source);
    const form = element('form', 'student-form');
    const scores = {};
    for (const part of data.components) {
      const field = input(form, `${part.name} · до ${part.maximum}, вес ${part.weight}`, part.id, 'number', part.observed);
      field.min = '0'; field.max = part.maximum; field.step = 'any';
      scores[part.id] = field;
    }
    const target = input(form, 'Целевой балл', 'target', 'number');
    target.min = '0'; target.max = data.scale; target.step = 'any';
    const variableLabel = element('label', 'student-field', 'Компонент для расчёта цели');
    const variable = element('select');
    for (const part of data.components) variable.append(new Option(part.name, part.id));
    variableLabel.append(variable);
    form.append(variableLabel);
    submit(form, 'Рассчитать', async () => {
      const result = await api('/api/grading', { body: {
        scores: Object.fromEntries(Object.entries(scores).map(([key, field]) => [key, field.value || null])),
        target: target.value || null, variable: variable.value,
      } });
      const lines = [result.result == null ? `Не хватает баллов · ${result.missing.join(', ')}` : `Итог · ${result.result}`];
      if (result.blocked_by.length) lines.push(`Не пройден порог · ${result.blocked_by.join(', ')}`);
      if (result.target_status === 'possible') lines.push(`Требуется · ${result.required}`);
      if (result.target_status === 'unreachable') lines.push('Цель недостижима при этих баллах.');
      if (result.target_status === 'missing') lines.push('Для цели укажи остальные баллы.');
      return lines.join('\n');
    });
    block.append(form);
  } catch (error) { block.append(element('p', 'student-message', error.message)); }
}

async function api(path, options = {}) {
  const { body, signal, pdf, binary } = options;
  const headers = { Authorization: `tma ${telegram.initData}` };
  if (body) headers['Content-Type'] = binary ? 'application/octet-stream' : pdf ? 'application/pdf' : 'application/json';
  const response = await fetch(`${apiBaseUrl.replace(/\/$/, '')}${path}`, {
    headers, credentials: 'omit', cache: 'no-store', redirect: 'error', signal,
    method: body ? 'POST' : 'GET', body: body && (pdf || binary ? body : JSON.stringify(body)),
  });
  if (response.ok && options.download) {
    if (response.headers.get('Content-Type')?.split(';')[0] !== 'application/octet-stream') {
      throw new Error('Сервер не вернул файл. Попробуй снова.');
    }
    return response.blob();
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(result.error || 'Запрос не выполнен. Попробуй снова.');
    error.status = response.status;
    throw error;
  }
  return result;
}

// A generation request can outlive its view. Count elapsed time, not estimated progress,
// and stop updating the clock immediately when its view is replaced.
function showGenerationProgress(target, message, started = Date.now(), local = true) {
  const signal = request?.signal;
  const line = element('span', 'local-progress');
  line.setAttribute('role', 'status');
  const label = element('span', '', message);
  const elapsed = element('span', 'local-elapsed');
  elapsed.setAttribute('aria-hidden', 'true');
  line.append(label, elapsed);
  target.replaceChildren(line);
  let long = false;
  function tick() {
    const seconds = Math.max(0, Math.floor((Date.now() - started) / 1000));
    elapsed.textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
    if (local && !long && seconds >= 15) {
      long = true;
      label.textContent = message + ' На процессоре это может занять несколько минут.';
    }
  }
  tick();
  const timer = setInterval(() => line.isConnected ? tick() : stop(), 1000);
  function stop() {
    clearInterval(timer);
    signal?.removeEventListener('abort', stop);
    line.remove();
  }
  signal?.addEventListener('abort', stop, { once: true });
  return stop;
}

function localFailure(error) {
  if ([408, 502, 504, 524].includes(error.status) || error instanceof TypeError) {
    return 'Связь с локальным ботом прервалась. Обработка могла продолжиться. Проверь соединение перед повтором.';
  }
  if (error.status === 503) return localModel + ' недоступна. Проверь запуск локальной модели.';
  if (error.status === 429) return 'Локальная модель занята. Повтори запрос позже.';
  if (error.status >= 500) return 'Не удалось получить ответ от локального бота. Проверь его работу.';
  return error.message || 'Не удалось получить ответ.';
}

// Reopening an exercise while the first request is running may attach to it.
// Neither the input nor the result is persisted in the browser.
const analyses = new Map();
async function localAnalysis(path, body, status, message) {
  const key = JSON.stringify([path, body]);
  if (!analyses.has(key)) {
    const result = api(path, { body }).finally(() => analyses.delete(key));
    analyses.set(key, { result, started: Date.now() });
  }
  const job = analyses.get(key);
  const stop = showGenerationProgress(status, message, job.started);
  try {
    const result = await job.result;
    if (path === '/api/tutor' && !result.answer && !result.answer_html) {
      throw new Error('Локальная модель не вернула разбор.');
    }
    return result;
  } catch (error) {
    throw new Error(localFailure(error));
  } finally { stop(); }
}

function openTab(next, item = null, question = '', course = null) {
  studio.go(next, { item, question, course });
}

function navigate(next, params) {
  const { item = null, question = '', course = null } = params;
  if (next === 'assistant' && (item || course || question)) {
    chatMode = 'study';
    conversations.study = newChat(question, item, course);
    if (params.documentId) conversations.study.document = params.documentId;
  }
  tab = next;
  routeParams = params;
  subject = params.gradeSubject || null;
  section = subject?.sections.length === 1 ? subject.sections[0] : null;
  selectedItem = item;
  render(true);
}

function input(form, title, name, type = 'text', value = '') {
  const label = element('label', 'student-field', title);
  const field = element(type === 'textarea' ? 'textarea' : 'input');
  if (type !== 'textarea') field.type = type;
  field.name = name;
  field.value = value ?? '';
  label.append(field);
  form.append(label);
  return field;
}

function submit(form, title, handler) {
  const status = element('p', 'student-message');
  status.setAttribute('role', 'status');
  const control = element('button', 'action', title);
  control.type = 'submit';
  form.append(control, status);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (control.disabled) return;
    control.disabled = true;
    status.textContent = 'Обработка…';
    try {
      status.textContent = await handler(status) || '';
    } catch (error) {
      status.textContent = error.message;
    } finally {
      control.disabled = false;
    }
  });
}

function displayDate(value) {
  if (!value) return 'срок уточняется';
  if (value.length === 10) return value.split('-').reverse().join('.');
  return `${moscowTime.format(new Date(value))} МСК`;
}

function changeList(changes) {
  const list = element('ul', 'list');
  for (const change of changes) {
    const line = element('li', 'card');
    line.append(element('strong', '', change.title));
    if (change.field === 'deadline') {
      line.append(element('p', 'deadline', `${displayDate(change.previous)} → ${displayDate(change.current)}`));
    } else if (change.field === 'grade') {
      line.append(element('p', 'deadline', change.previous ? `${change.previous} → ${change.current}` : change.current));
    } else if (change.field === 'requirements' || change.field === 'title') {
      line.append(renderMathText(element('p', 'student-text'), change.current));
    }
    if (change.evidence) line.append(renderMathText(element('blockquote', 'student-text'), change.evidence));
    line.append(element('p', 'subject', moscowTime.format(new Date(change.observed_at))));
    const link = sourceLink(change.url, change.title);
    if (link) line.append(link);
    list.append(line);
  }
  return list;
}

function dueDay(item) {
  if (!item.deadline || item.bucket === 'done' || item.completed_at) return null;
  if (item.deadline.length === 10) return item.deadline;
  return moscowDate.format(new Date(item.deadline));
}

function monthCalendar(counts, start, choose) {
  const panel = element('section', 'calendar');
  panel.id = 'month-calendar';
  panel.setAttribute('aria-label', 'Календарь заданий');
  const controls = element('div', 'calendar-heading');
  const month = element('h2');
  month.setAttribute('aria-live', 'polite');
  const cells = element('div', 'calendar-days');
  const cursor = new Date(start);
  cursor.setUTCDate(1);
  const title = new Intl.DateTimeFormat('ru-RU', { month: 'long', year: 'numeric', timeZone: 'UTC' });

  function navigate(label, offset) {
    const control = button('', () => {
      cursor.setUTCMonth(cursor.getUTCMonth() + offset);
      draw();
    });
    control.setAttribute('aria-label', label);
    control.append(icon('down'));
    return control;
  }
  function draw() {
    month.textContent = title.format(cursor).replace(/\sг\.$/, '');
    cells.replaceChildren();
    for (const name of ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']) cells.append(element('span', '', name));
    const date = new Date(cursor);
    const offset = (cursor.getUTCDay() + 6) % 7;
    while (date.getUTCMonth() === cursor.getUTCMonth()) {
      const key = date.toISOString().slice(0, 10);
      const count = counts.get(key) || 0;
      const control = button(String(date.getUTCDate()), () => choose(key));
      control.dataset.day = key;
      control.disabled = !count;
      if (date.getUTCDate() === 1) control.style.gridColumnStart = String(1 + offset);
      if (date.getTime() === start.getTime()) control.setAttribute('aria-current', 'date');
      control.setAttribute('aria-pressed', String(panel.dataset.selected === key));
      control.setAttribute('aria-label', `${calendarDay.format(date)}, открытых заданий — ${count}`);
      cells.append(control);
      date.setUTCDate(date.getUTCDate() + 1);
    }
  }
  controls.append(month, navigate('Предыдущий месяц', -1), navigate('Следующий месяц', 1));
  panel.append(controls, cells);
  draw();
  return panel;
}

function weekChart(items, selectDay) {
  const counts = new Map();
  for (const item of items) {
    const day = dueDay(item);
    if (day) counts.set(day, (counts.get(day) || 0) + 1);
  }
  const start = new Date(moscowDate.format(new Date()) + 'T00:00:00Z');
  const days = Array.from({ length: 7 }, (_, index) => {
    const date = new Date(start);
    date.setUTCDate(start.getUTCDate() + index);
    const key = date.toISOString().slice(0, 10);
    return { date, key, count: counts.get(key) || 0 };
  });
  const peak = Math.max(1, ...days.map(day => day.count));
  const figure = element('figure', 'week-chart');
  const caption = element('figcaption', 'chart-heading');
  caption.append(element('h2', '', 'Дедлайны на неделю'), element('span', 'chart-range',
    `${calendarDay.format(start)} — ${calendarDay.format(days[6].date)} · МСК`));
  const bars = element('div', 'week-bars');
  const reset = button('Сбросить дату', () => choose(null), 'chart-reset');
  reset.hidden = true;
  const calendar = monthCalendar(counts, start, choose);
  const toggle = button('', () => {
    toggle.setAttribute('aria-expanded', String(calendar.classList.toggle('expanded')));
  }, 'calendar-toggle');
  toggle.append(icon('today'));
  toggle.setAttribute('aria-controls', calendar.id);
  toggle.setAttribute('aria-expanded', 'false');
  toggle.setAttribute('aria-label', 'Календарь на месяц');
  caption.append(toggle);
  let selected = null;
  function choose(key) {
    selected = selected === key ? null : key;
    calendar.dataset.selected = selected || '';
    for (const control of [...bars.children, ...calendar.querySelectorAll('[data-day]')]) {
      control.setAttribute('aria-pressed', String(control.dataset.day === selected));
    }
    if (!selected && document.activeElement === reset) {
      const fallback = toggle.offsetWidth ? toggle : calendar.querySelector(':enabled');
      (bars.querySelector(':enabled') || fallback).focus();
    }
    reset.hidden = !selected;
    selectDay(selected);
  }
  for (const { key, date, count } of days) {
    const control = button('', () => choose(key), 'chart-day');
    control.dataset.day = key;
    if (date.getTime() === start.getTime()) control.setAttribute('aria-current', 'date');
    control.disabled = count === 0;
    control.setAttribute('aria-pressed', 'false');
    const dayText = calendarDay.format(date);
    control.setAttribute('aria-label', `${dayText}, открытых заданий — ${count}`);
    const track = element('span', 'week-track');
    const fill = element('span', 'week-fill');
    fill.style.height = `${100 * count / peak}%`;
    fill.append(element('span', 'week-count', String(count)));
    track.append(fill);
    control.append(track, element('span', 'weekday', weekday.format(date)),
      element('span', 'day-number', String(date.getUTCDate())));
    bars.append(control);
  }
  figure.append(caption, bars, reset);
  return { figure, calendar };
}

function todayActions() {
  const actions = element('section', 'today-actions');
  actions.append(element('h2', '', 'Быстрые действия'));
  for (const [label, symbol, action] of [
    ['Есть 40 минут', 'bolt', () => openTab('assistant', null, 'Что можно сделать за 40 минут?')],
    ['План на неделю', 'today', showPlan],
    ['Начать подготовку', 'cap', () => openTab('tutor')],
  ]) {
    const control = button(label, action, 'jelly quick-action');
    control.prepend(icon(symbol));
    control.append(icon('arrow'));
    actions.append(control);
  }
  return actions;
}

function taskHeader(item) {
  const row = element('div', 'task-head');
  const symbol = ['cpp', 'python', 'algorithms', 'software'].includes(item.course) ? 'code' :
    ['calculus', 'discrete', 'linear', 'algebra'].includes(item.course) ? 'function' : 'book';
  const tile = element('span', 'subject-icon ' + symbol);
  tile.append(icon(symbol));
  const description = element('div', 'task-details');
  description.append(element('p', 'subject', item.subject), element('h2', '', item.title));
  const deadline = element('p', 'deadline', item.deadline_label);
  deadline.prepend(icon('clock'));
  row.append(tile, description, deadline);
  return row;
}

function subjectChoices(items, onSelect) {
  const panel = element('details', 'subject-choices student-group');
  const desktop = window.matchMedia('(min-width: 1000px)');
  panel.open = desktop.matches;
  desktop.addEventListener('change', event => { panel.open = event.matches; }, { signal: request.signal });
  panel.append(element('summary', '', 'Предметы'));
  const counts = new Map();
  for (const { subject } of items) counts.set(subject, (counts.get(subject) || 0) + 1);
  const all = button('Все предметы', () => select(all, null));
  all.prepend(icon('book'));
  all.append(element('span', '', items.length));
  const initial = counts.has(routeParams.subjectName) ? routeParams.subjectName : null;
  all.setAttribute('aria-pressed', String(!initial));
  panel.append(all);
  function select(control, name) {
    panel.querySelector('[aria-pressed="true"]').setAttribute('aria-pressed', 'false');
    control.setAttribute('aria-pressed', 'true');
    onSelect(name);
  }
  for (const [name, count] of counts) {
    const choice = button(name, () => {
      if (choice.getAttribute('aria-pressed') === 'true') select(all, null);
      else select(choice, name);
    });
    choice.prepend(icon('folder'));
    choice.append(element('span', '', count));
    choice.setAttribute('aria-pressed', String(initial === name));
    panel.append(choice);
  }
  return panel;
}

function showToday({ group, items, changes, active }) {
  studio.setTimer(active);
  const sessionItem = items.find(item => item.id === active?.item_id);
  const openTimer = () => studio.go('focus', { itemId: active.item_id });
  const row = heading('Сегодня', group);
  row.classList.add('today-heading');
  const date = new Intl.DateTimeFormat('ru-RU', {
    weekday: 'long', month: 'long', day: 'numeric', timeZone: 'Europe/Moscow',
  });
  const add = button('Добавить задание', () => openTab('inbox'), 'primary jelly');
  add.prepend(icon('plus'));
  row.querySelector('h1').after(element('p', 'today-date', date.format(new Date())));
  row.append(add);
  const dashboard = element('div', 'dashboard');
  const sidebar = element('aside', 'sidebar');
  const tools = element('aside', 'tools');
  const overview = element('section', 'overview');
  const agenda = element('div', 'agenda');
  const groups = element('div', 'agenda-groups');
  let day = null;
  let bucket = null;
  let selectedSubject = items.some(item => item.subject === routeParams.subjectName) ? routeParams.subjectName : null;
  const { figure, calendar } = weekChart(items, selected => {
    day = selected;
    filterTasks();
  });
  overview.append(row);
  if (sessionItem) {
    const timer = button('', openTimer, 'studio-resume');
    timer.append(icon(active.running ? 'focus' : 'pause'),
      element('span', '', (active.running ? 'В работе' : 'На паузе') + ' · ' + sessionItem.title), icon('arrow'));
    overview.append(timer);
  }
  overview.append(figure);
  if (items.length) sidebar.append(subjectChoices(items, selected => {
    selectedSubject = selected;
    routeParams = { subjectName: selected };
    if (selected) studio.remember('today', routeParams, selected);
    else studio.entered('today');
    filterTasks();
  }));
  tools.append(calendar, todayActions());
  dashboard.append(overview, sidebar, tools, agenda);
  content.append(dashboard);
  const counts = new Map(Object.keys(agendaBuckets).map(key => [key, 0]));
  for (const item of items) counts.set(item.bucket, (counts.get(item.bucket) ?? 0) + 1);
  const rows = Object.entries(agendaBuckets).flatMap(([key, label]) => {
    const value = counts.get(key);
    return value ? [{ key, label, value }] : [];
  });
  const filterStatus = element('p', 'subject agenda-filter-status');
  filterStatus.setAttribute('role', 'status');
  filterStatus.hidden = true;

  function filterTasks() {
    let matching = 0;
    for (const block of groups.children) {
      const cards = block.querySelectorAll('.agenda-card');
      for (const card of cards) {
        card.hidden = Boolean((day && card.dataset.day !== day) || (bucket && block.dataset.bucket !== bucket) ||
          (selectedSubject && card.dataset.subject !== selectedSubject));
      }
      const visible = block.querySelectorAll('.agenda-card:not([hidden])').length;
      matching += visible;
      block.hidden = !visible;
      block.querySelector('summary').textContent = `${block.dataset.label} · ${visible}`;
      if ((day || bucket || selectedSubject) && visible) block.open = true;
    }
    filterStatus.hidden = !day && !bucket && !selectedSubject;
    const filters = [selectedSubject, day && displayDate(day), agendaBuckets[bucket]].filter(Boolean).join(' · ');
    filterStatus.textContent = filters + (matching ? ` · Заданий по фильтру: ${matching}` : ' · Заданий нет');
  }
  if (rows.length) {
    const chart = chartCard('Статусы заданий');
    chart.classList.add('status-chart');
    chart.querySelector('h2').prepend(icon('pie'));
    const reset = button('Сбросить статус', () => selectBucket(null), 'chart-status-reset');
    reset.hidden = true;
    const bars = chartBars(rows, items.length, key => selectBucket(bucket === key ? null : key));
    function selectBucket(key) {
      bucket = key;
      if (!bucket && document.activeElement === reset) bars.querySelector('button[aria-pressed="true"]')?.focus();
      reset.hidden = !bucket;
      for (const control of bars.querySelectorAll('button')) {
        control.setAttribute('aria-pressed', String(control.dataset.key === bucket));
      }
      filterTasks();
    }
    chart.append(bars, reset);
    sidebar.append(chart);
    agenda.append(filterStatus);
  }
  const settings = element('details', 'student-group');
  const summary = element('summary', '', 'Сводка и напоминания');
  summary.prepend(icon('bell'));
  settings.append(summary);
  settings.addEventListener('toggle', async () => {
    if (!settings.open || settings.querySelector('form')) return;
    const form = element('form', 'card student-form');
    settings.append(form);
    try {
      const data = await api('/api/notices');
      const digest = input(form, 'Час утренней сводки по Москве (−1 — выключить)', 'digest_hour', 'number', data.digest_hour);
      const start = input(form, 'Тихие часы с', 'quiet_start', 'number', data.quiet_start);
      const end = input(form, 'Тихие часы до', 'quiet_end', 'number', data.quiet_end);
      for (const field of [digest, start, end]) { field.required = true; field.min = field === digest ? '-1' : '0'; field.max = '23'; }
      const reminders = input(form, 'Напоминать о сдаче в ближайшие сутки', 'reminders', 'checkbox');
      reminders.checked = Boolean(data.reminders);
      submit(form, 'Сохранить настройки', async () => {
        await api('/api/notices', { body: { digest_hour: Number(digest.value), quiet_start: Number(start.value),
          quiet_end: Number(end.value), reminders: reminders.checked } });
        return 'Настройки сохранены.';
      });
    } catch (error) {
      form.replaceWith(element('p', 'student-message', error.message));
    }
  });
  if (!items.length) agenda.append(element('p', 'notice',
    'Активных заданий пока нет. Добавь своё или подключи учебный источник в чате.'));
  for (const [key, label] of Object.entries(agendaBuckets)) {
    const tasks = items.filter((item) => item.bucket === key);
    if (!tasks.length) continue;
    const block = element('details', 'student-group');
    block.dataset.bucket = key;
    block.dataset.label = label;
    block.open = key !== 'done';
    block.append(element('summary', '', `${label} · ${tasks.length}`));
    const list = element('ul', 'list');
    for (const item of tasks) {
      const card = element('li', 'card agenda-card');
      card.dataset.day = dueDay(item) || '';
      card.dataset.subject = item.subject;
      card.append(taskHeader(item));
      if (item.last_success) card.append(element('p', 'subject',
        `${item.update_failed ? 'Сбой обновления. Последние данные' : 'Проверено'} · ${moscowTime.format(new Date(item.last_success))}`));
      if (item.deadline_conflict) {
        const message = element('p', 'student-message',
          'Срок источника — ' + displayDate(item.source_deadline) + '. Твой срок — ' + displayDate(item.deadline) + '.');
        message.setAttribute('role', 'status');
        const choices = element('div', 'student-actions');
        card.append(message, choices);
        for (const [choice, label] of [['source', 'Принять срок источника'], ['keep', 'Оставить мою дату']]) {
          choices.append(button(label, async () => {
            for (const control of choices.children) control.disabled = true;
            try {
              await api('/api/items/' + encodeURIComponent(item.id) + '/deadline', { body: { choice, version: item.version } });
              if (card.isConnected) await render();
            } catch (error) {
              message.textContent = error.message;
              if (error.status === 409) choices.replaceChildren(button('Обновить карточку', () => render()));
              else for (const control of choices.children) control.disabled = false;
            }
          }));
        }
      } else if (item.source_conflict) card.append(element('p', 'student-message', 'Источник обновился после твоего уточнения.'));
      if (item.requirements) card.append(renderMathText(element('p', 'student-text'), item.requirements));
      const link = sourceLink(item.url, item.title);
      const controls = element('div', 'student-actions task-actions');
      const status = element('p', 'student-message');
      status.setAttribute('role', 'status');
      controls.append(button(item.completed_at ? 'Открыть снова' : 'Выполнено', async (event) => {
        if (item === sessionItem && !item.completed_at) {
          studio.notify('Сначала заверши таймер, чтобы сохранить время.');
          return openTimer();
        }
        event.currentTarget.disabled = true;
        const control = event.currentTarget;
        try {
          await api(`/api/items/${item.id}/status`, { body: { done: !item.completed_at } });
          if (card.isConnected) render(true);
        } catch (error) {
          status.textContent = error.message;
          control.disabled = false;
        }
      }), button('Уточнить', () => openTab('inbox', item)),
      button('Почему такой срок?', () => openTab('assistant', item, 'Почему у задания такой срок?')));
      controls.children[0].prepend(icon('done'));
      controls.children[1].prepend(icon('edit'));
      controls.children[2].prepend(icon('chat'));
      if (!item.completed_at || item === sessionItem) {
        const label = item === sessionItem ? 'К таймеру' : sessionItem ? 'Открыть задание' : 'Начать работу';
        const start = button(label, () => studio.go('focus', { itemId: item.id, start: !sessionItem }), 'studio-start jelly');
        start.prepend(icon(sessionItem ? 'focus' : 'play'));
        controls.prepend(start);
      }
      if (link) controls.append(link);
      card.append(controls, status);
      list.append(card);
    }
    block.append(list);
    groups.append(block);
  }
  tools.append(settings);
  agenda.append(groups);
  if (selectedSubject) {
    studio.remember('today', { subjectName: selectedSubject }, selectedSubject);
    filterTasks();
  }
  if (changes.length) agenda.append(element('h2', '', 'Последние изменения'), changeList(changes));
  const feed = button('Центр изменений', () => studio.go('changes'), 'studio-shortcut');
  feed.prepend(icon('history'));
  agenda.append(feed);
}

function showPlan() {
  let dialog = content.querySelector('dialog');
  if (dialog) { dialog.showModal(); return; }
  dialog = element('dialog', 'card student-plan');
  dialog.setAttribute('aria-label', 'План на неделю');
  const form = element('form', 'student-form');
  const schedule = button('Подобрать окна в расписании', () => {
    dialog.close();
    studio.go('schedule', { autoPlan: true });
  }, 'primary jelly');
  schedule.prepend(icon('calendar'));
  form.append(element('h2', '', 'План на неделю'), schedule, element('p', 'subject',
    'Автоподбор учитывает пары, дорогу и личные планы. Или укажи свободные окна вручную на ближайшие семь дней. Время московское.'));
  const fields = element('div', 'student-form');
  const windows = [];
  const addWindow = () => {
    const span = element('fieldset');
    span.append(element('legend', '', 'Свободное окно'));
    const start = input(span, 'Начало', 'start', 'datetime-local');
    const end = input(span, 'Конец', 'end', 'datetime-local');
    start.required = end.required = true;
    windows.push({ span, start, end });
    span.append(button('Убрать окно', () => span.remove()));
    fields.append(span);
  };
  form.append(fields, button('Добавить окно', addWindow));
  addWindow();
  const output = element('div', 'student-text');
  output.setAttribute('aria-live', 'polite');
  submit(form, 'Составить план', async () => {
    const result = await api('/api/plan', { body: { windows: windows.filter((row) => row.span.isConnected)
      .map(({ start, end }) => ({ start: start.value, end: end.value })) } });
    output.replaceChildren();
    if (result.blocks.length) {
      const minutesByDay = new Map();
      for (const block of result.blocks) {
        const start = new Date(block.start);
        const day = moscowDate.format(start);
        const endDay = moscowDate.format(new Date(block.end));
        const minutes = day === endDay ? block.minutes : Math.round((Date.parse(endDay + 'T00:00:00+03:00') - start) / 60000);
        minutesByDay.set(day, (minutesByDay.get(day) ?? 0) + minutes);
        if (minutes < block.minutes) {
          minutesByDay.set(endDay, (minutesByDay.get(endDay) ?? 0) + block.minutes - minutes);
        }
      }
      const rows = [...minutesByDay.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([day, minutes]) => ({
        label: calendarDay.format(new Date(day + 'T00:00:00Z')), value: minutes, display: `${minutes} мин`,
      }));
      const total = rows.reduce((sum, row) => sum + row.value, 0);
      const chart = chartCard('Запланировано по дням', `Всего ${total} мин · МСК`);
      chart.append(chartBars(rows, Math.max(...minutesByDay.values())));
      output.append(chart);
    }
    for (const block of result.blocks) output.append(element('p', '',
      `${moscowTime.format(new Date(block.start))} · ${block.minutes} мин · ${block.title} · ${block.reason}`));
    for (const item of result.unplanned) output.append(element('p', 'subject',
      `${item.title} · ${item.remaining == null ? 'укажи длительность' : `не помещается ${item.remaining} мин`}`));
    if (!result.blocks.length && !result.unplanned.length) output.append(element('p', '', 'Открытых заданий нет.'));
  });
  dialog.append(form, output, button('Закрыть', () => dialog.close()));
  content.append(dialog);
  dialog.showModal();
}

function showInbox({ items, ai_enabled }) {
  const target = selectedItem;
  heading('Входящие');
  const form = element('form', 'card student-form');
  content.append(form);
  if (target) form.append(element('p', 'subject', `Уточнение для «${target.title}»`));
  const title = input(form, 'Название', 'title', 'text', target?.title);
  const course = input(form, 'Предмет', 'subject', 'text', target?.subject);
  const due = input(form, 'Срок', 'deadline', 'date', target?.deadline?.slice(0, 10));
  const duration = input(form, 'Длительность в минутах', 'duration', 'number', target?.duration);
  duration.min = '1';
  duration.max = '600';
  const requirements = input(form, 'Условие', 'requirements', 'textarea', target?.requirements);
  const dateValue = () => target?.deadline?.slice(0, 10) === due.value ? target.deadline.slice(0, 16) : due.value;
  const requestId = crypto.randomUUID();
  submit(form, 'Сохранить вручную', async () => {
    await api('/api/imports', { body: { mode: 'manual', request_id: requestId, target_id: target?.id,
      version: target?.version, title: title.value, subject: course.value, deadline: dateValue(),
      requirements: requirements.value, duration: duration.value ? Number(duration.value) : null } });
    if (form.isConnected) openTab('today');
  });
  const library = element('details', 'student-group');
  library.append(element('summary', '', 'Учебные материалы'));
  const material = element('form', 'card student-form');
  const materialTitle = input(material, 'Название материала', 'title');
  const materialSubject = input(material, 'Предмет', 'subject', 'text', target?.subject);
  const materialUrl = input(material, 'Ссылка на источник', 'url', 'url');
  const materialText = input(material, 'Текст материала', 'text', 'textarea');
  for (const field of [materialTitle, materialSubject, materialText]) field.required = true;
  const pageNumber = addPdfPreview(material, materialText);
  submit(material, 'Сохранить материал', async () => {
    await api('/api/materials', { body: { title: materialTitle.value, subject: materialSubject.value,
      url: materialUrl.value, text: materialText.value, page: pageNumber() } });
    return 'Материал сохранён. Его можно найти через «Спросить».';
  });
  library.append(documentLibrary(target?.course), material,
    button('Найти материал', () => openTab('assistant', null, 'Найди материалы по ')));
  content.append(library);
  if (ai_enabled) {
    const extract = element('form', 'card student-form');
    extract.append(element('h2', '', 'Разобрать заметку'));
    const subjectName = input(extract, 'Предмет', 'subject', 'text', target?.subject);
    subjectName.required = true;
    subjectName.maxLength = 100;
    const note = input(extract, 'Текст заметки', 'text', 'textarea');
    note.required = true;
    note.maxLength = 3000;
    const reference = input(extract, 'Дата объявления', 'reference_date', 'date');
    const getPage = addPdfPreview(extract, note);
    extract.append(element('p', 'subject', localModel + ' разберёт заметку на компьютере с ботом. Проверь предложенные поля перед сохранением.'));
    submit(extract, 'Предложить изменение', async status => {
      const result = await localAnalysis('/api/imports', { mode: 'extract', target_id: target?.id,
        subject: subjectName.value, text: note.value, reference_date: reference.value, page: getPage() },
        status, 'Qwen3 разбирает заметку…');
      if (!result.decision && extract.isConnected) render(true);
      return result.decision === 'reject' ? 'Этот вариант уже отклонён.' : 'Предложение готово.';
    });
    content.append(extract);
  } else if (!preview) content.append(element('p', 'subject', 'Локальный разбор заметок отключён. Задания можно добавить вручную.'));
  for (const item of items) {
    const review = element('form', 'card student-form');
    review.append(element('h2', '', item.target_id ? 'Предложено уточнение' : 'Предложено задание'),
      element('p', 'subject', 'Сверь поля с исходной заметкой. Изменения вступят в силу после принятия.'),
      renderMathText(element('blockquote', 'student-text'), item.evidence));
    const source = sourceLink(item.fields.url, item.fields.title || 'Объявление');
    if (source) review.append(source);
    const edits = {};
    for (const [name, caption] of Object.entries({ title: 'Название', subject: 'Предмет', deadline: 'Срок', requirements: 'Условие' })) {
      if (name in item.fields || name === 'deadline') {
        const time = name === 'deadline' && item.fields.deadline?.length > 10;
        const kind = name === 'deadline' ? (time ? 'datetime-local' : 'date') : name === 'requirements' ? 'textarea' : 'text';
        edits[name] = input(review, caption, name, kind, time ? item.fields.deadline.slice(0, 16) : item.fields[name]);
      }
    }
    const reject = button('Отклонить', async () => {
      try {
        await api(`/api/proposals/${item.id}/decision`, { body: { decision: 'reject' } });
        if (review.isConnected) render(true);
      } catch (error) { review.querySelector('[role=status]').textContent = error.message; }
    });
    review.append(reject);
    submit(review, 'Принять', async () => {
      const body = { decision: 'accept' };
      for (const [name, field] of Object.entries(edits)) {
        if (name !== 'deadline' || field.value || 'deadline' in item.fields) body[name] = field.value;
      }
      await api(`/api/proposals/${item.id}/decision`, { body });
      if (review.isConnected) openTab('today');
    });
    content.append(review);
  }
}

function addPdfPreview(form, text) {
  const file = input(form, 'PDF до 1 МБ', 'pdf', 'file');
  file.accept = 'application/pdf,.pdf';
  const page = input(form, 'Страница PDF', 'page', 'number', '1');
  page.min = '1';
  page.max = '100';
  const info = element('p', 'student-message');
  info.setAttribute('role', 'status');
  let preview;
  form.append(button('Загрузить текст страницы', async () => {
    if (!file.files[0]) { info.textContent = 'Выбери PDF.'; return; }
    try {
      preview = await api(`/api/imports/preview?page=${encodeURIComponent(page.value)}`, { body: file.files[0], pdf: true });
      text.value = preview.text;
      info.textContent = 'Текст страницы загружен. Оставь нужный фрагмент.';
    } catch (error) { info.textContent = error.message; }
  }), info);
  return () => preview?.text.includes(text.value.trim()) ? preview.page : undefined;
}

function apiModelName(id) {
  if (id === 'gpt-6-luna') return 'GPT-6 Luna';
  if (id === 'gpt-5.6-luna') return 'GPT-5.6 Luna';
  return id;
}

function answerOrigin(result) {
  if (preview) return 'Демонстрационные данные';
  if (result.provider === 'api' && result.model) {
    const cost = result.estimated_cost_usd;
    const estimate = Number.isFinite(cost) && cost > 0
      ? ' · ≈ $' + cost.toLocaleString('ru-RU', { maximumSignificantDigits: 3 }) : '';
    return 'API · ' + apiModelName(result.model) + estimate;
  }
  const generated = result.model === 'qwen3:4b-instruct';
  let origin;
  if (generated) origin = localModel + ' · локальный разбор';
  else if (result.model) origin = 'Ответ модели';
  else if (result.status === 'insufficient') origin = 'Недостаточно данных';
  else if (result.status === 'clarification' || result.choices?.length) origin = 'Уточнение';
  else origin = result.sources?.length ? 'По данным источников' : 'Локальные данные';
  // A model call can select a source without authoring the answer.
  if (!result.model && result.model_calls > 0) origin += ' · запрос к Qwen3';
  if (result.retrieval_model) origin += result.retrieval_model === 'intfloat/multilingual-e5-small'
    ? ' · поиск по смыслу E5' : ' · поиск по смыслу';
  return origin;
}

function renderAnswer(container, result) {
  const body = element('div', 'answer-markdown');
  // Markdown can consume LaTeX escapes and underscores. The API returns raw
  // text and either a plain paragraph with line breaks or a Markdown result.
  // Rebuild rich answers from the original text with the same safe renderer
  // as the reader. A plain answer must not turn into Markdown links.
  if (result.answer && result.answer_html && !/^<p>(?:[^<]|<br>)*<\/p>$/.test(result.answer_html)) {
    renderMarkup(body, result.answer);
  } else {
    let text = result.answer;
    if (!text && result.answer_html) {
      // Older responses may contain only HTML. Keep their text, never insert
      // the parsed nodes into the document.
      const source = document.createElement('template');
      source.innerHTML = result.answer_html;
      for (const tag of source.content.querySelectorAll('script,style')) tag.remove();
      for (const tag of source.content.querySelectorAll('p,br,li,tr')) tag.after('\n');
      text = source.content.textContent.trimEnd();
    }
    body.classList.add('student-text');
    renderMathText(body, text);
  }
  const origin = element('p', 'subject response-origin', answerOrigin(result));
  if (result.model) origin.classList.add('model-answer');
  container.replaceChildren(body, origin);
}

function expandableResult(label, load) {
  const details = element('details', 'student-group');
  details.append(element('summary', '', label));
  const body = element('div', 'student-text');
  body.setAttribute('aria-live', 'polite');
  details.append(body);
  let loaded = false;
  details.addEventListener('toggle', async () => {
    if (!details.open || loaded) return;
    loaded = true;
    body.textContent = 'Загрузка…';
    try { body.replaceChildren(...await load()); }
    catch (error) { body.textContent = error.message; loaded = false; }
  });
  return details;
}

function materialResult(source) {
  return expandableResult('Открыть материал «' + source.title + '»', async () => {
    const item = await api('/api/materials/' + encodeURIComponent(source.material_id));
    const meta = item.subject + (item.page ? ' · стр. ' + item.page : '');
    const nodes = [element('p', 'subject', meta), renderMathText(element('p', 'student-text'), item.body)];
    const link = sourceLink(item.url, 'Источник');
    if (link) nodes.push(link);
    return nodes;
  });
}

function documentLibrary(initialCourse, onChange) {
  return expandableResult('Файлы и ссылки', async () => {
    const [status, list] = await Promise.all([api('/api/hse/status'), api('/api/hse/documents')]);
    const upload = element('form', 'card student-form');
    const label = element('label', 'student-field', 'Предмет для файла');
    const select = element('select');
    for (const [key, name] of Object.entries(status.catalog)) {
      const option = element('option', '', name);
      option.value = key;
      select.append(option);
    }
    if (initialCourse && status.catalog[initialCourse]) select.value = initialCourse;
    label.append(select);
    upload.append(label);
    const url = input(upload, 'Ссылка на файл или папку', 'share', 'url');
    url.placeholder = 'Dropbox, Google Drive, Яндекс Диск, ВШЭ';
    const folderChoice = element('label', 'student-field', 'Файл из Google Drive');
    const folderFiles = element('select');
    folderChoice.append(folderFiles);
    const clearFolder = () => {
      folderChoice.remove();
      folderFiles.replaceChildren();
    };
    url.addEventListener('input', clearFolder);
    const file = input(upload, 'Или файл с устройства до 16 МБ', 'document', 'file');
    file.accept = '.pdf,.txt,.md,.csv,.tsv,.tex,.docx,.pptx,.xlsx,.zip,.ipynb,.py,.cpp,.h';
    const name = input(upload, 'Название для ссылки, необязательно', 'label');
    name.maxLength = 200;
    upload.append(element('p', 'subject', 'Текст хранится в личной базе. Для поиска по PDF нужен текстовый слой.'));
    const entries = element('div', 'document-list');
    const documents = new Map(list.documents.filter(d => d.origin === 'user').map(d => [d.id, d]));
    function draw() {
      entries.replaceChildren();
      for (const doc of documents.values()) {
        const row = element('div', 'card');
        row.append(element('strong', '', doc.title), element('p', 'subject',
          status.catalog[doc.course] + ' · ' + (doc.error || 'Страниц в индексе — ' + doc.pages)));
        const controls = element('div', 'student-actions');
        controls.append(button('Спросить по файлу', () => {
          studio.go('assistant', { documentId: doc.id, question: 'Что в файле «' + doc.title + '»?',
            course: { course: doc.course, title: doc.title } });
        }));
        const remove = button('Удалить из базы', async () => {
          if (remove.dataset.confirm !== '1') {
            remove.dataset.confirm = '1';
            remove.textContent = 'Подтвердить удаление';
            return;
          }
          remove.disabled = true;
          try {
            await api('/api/hse/documents/' + encodeURIComponent(doc.id) + '/forget', { body: {} });
            documents.delete(doc.id);
            draw();
            onChange?.(null, doc);
          } catch (error) {
            remove.disabled = false;
            row.append(element('p', 'student-message', error.message));
          }
        });
        controls.append(remove);
        row.append(controls);
        entries.append(row);
      }
    }
    draw();
    submit(upload, 'Добавить в поиск', async () => {
      const entry = file.files[0];
      if (Boolean(entry) === Boolean(url.value.trim())) throw new Error('Выбери один файл или укажи одну ссылку.');
      if (entry && entry.size > 16 * 1024 * 1024) throw new Error('Файл больше 16 МБ.');
      if (!entry && !folderFiles.options.length && /^https:\/\/drive\.google\.com\/drive\/(?:u\/\d+\/)?folders\//.test(url.value.trim())) {
        const folder = url.value.trim();
        const listing = await api('/api/hse/drive/preview', { body: { url: folder } });
        if (url.value.trim() !== folder) return 'Ссылка изменилась. Открой новую папку.';
        for (const doc of listing.files) folderFiles.add(new Option(doc.title, doc.url));
        if (!folderFiles.options.length) return 'В папке нет доступных файлов.';
        url.closest('label').after(folderChoice);
        folderFiles.focus();
        return (listing.partial ? 'Список неполный. ' : '') + 'Выбери файл из папки и нажми «Добавить в поиск».';
      }
      const selectedTitle = folderFiles.selectedOptions[0]?.textContent || '';
      const record = entry
        ? await api('/api/hse/upload?' + new URLSearchParams({ course: select.value, filename: entry.name }),
          { body: entry, binary: true })
        : await api('/api/hse/documents', { body: { course: select.value, url: folderFiles.value || url.value.trim(),
          title: name.value.trim() || selectedTitle } });
      documents.set(record.id, record);
      draw();
      url.value = file.value = name.value = '';
      clearFolder();
      onChange?.(record);
      return 'Материал доступен в поиске. Страниц с текстом — ' + record.pages + '.';
    });
    return [upload, entries];
  });
}

function studyStatus() {
  return expandableResult('Источники и файлы', async () => {
    const status = await api('/api/hse/status');
    const lines = [];
    const lms = status.sources.find(s => s.source === 'hse:smartlms');
    const group = (status.group || '').split('-')[0];
    const timetable = status.sources.find(s => s.source === 'schedule:' + group);
    for (const [name, row] of [['SmartLMS', lms], ['Расписание ' + group, timetable]]) {
      lines.push(name + ' · ' + (row?.error || (row?.checked ? displayDate(row.checked) : 'нет данных')));
    }
    lines.push('Wiki · проверено курсов — ' + status.wiki.filter(s => !s.stale).length);
    if (preview) lines.push('Демонстрация · генерация ответов отключена');
    else if (status.ai_enabled != null) {
      const name = status.ai_model && status.ai_model !== 'qwen3:4b-instruct' ? 'Локальная модель' : localModel;
      lines.push(name + (status.ai_enabled ? ' · настроена на компьютере с ботом' : ' · отключена'));
    }
    if (status.local_model) lines.push('E5 small · локальный поиск по смыслу');
    else if (!preview) lines.push('Поиск по смыслу E5 отключён');
    for (const source of status.documents) {
      const label = {wiki: 'Файлы Wiki', 'wiki-drive': 'Папки Google Drive', user: 'Личные файлы'}[source.origin];
      lines.push((label || 'Файлы') + ' · ' + source.indexed +
        ' из ' + source.total + ' · страниц ' + source.pages);
    }
    return [element('p', 'subject student-text', lines.join('\n')), documentLibrary()];
  });
}

function renderPassage(node, passage) {
  if (/\.(?:cpp|h|py|csv|tsv)$/i.test(passage.filename || passage.title || '')) {
    node.textContent = passage.text;
    return node;
  }
  return renderMathText(node, passage.text);
}

function assistantAnswer(result) {
  const response = element('div', 'card student-answer');
  renderAnswer(response, result);
  for (const source of result.sources || []) {
    if (source.excerpt && source.filename) {
      response.append(expandableResult(source.title || source.filename, async () => [
        renderPassage(element('p', 'student-text'), { filename: source.filename, text: source.excerpt }),
      ]));
    }
    if (source.document_id && source.page) {
      const title = source.title?.split(' · ')[1] || source.filename || source.title || 'Документ';
      response.append(expandableResult('Прочитать страницу ' + source.page + ' · ' + title, async () => {
        const query = new URLSearchParams({ page: source.page });
        if (source.filename) query.set('filename', source.filename);
        if (source.group) query.set('group', source.group);
        const data = await api('/api/hse/documents/' + encodeURIComponent(source.document_id) + '?' + query);
        const names = new Set(data.passages.map(row => row.filename));
        const parts = data.passages.map(row => {
          const part = renderPassage(element('p', 'student-text'), row);
          if (names.size > 1 && row.filename) part.prepend(row.filename + '\n');
          return part;
        });
        if (data.partial) parts.push(element('p', 'muted', 'Показано начало страницы. Полный текст смотри в оригинале.'));
        return parts;
      }));
    }
    if (source.material_id) {
      response.append(materialResult(source));
    } else {
      const link = sourceLink(source.url, source.title);
      if (link) {
        link.textContent = source.title || 'Источник ↗';
        link.setAttribute('aria-label', link.textContent);
        response.append(link);
      }
    }
  }
  return response;
}

function chatPath(id) {
  return '/api/chats/' + encodeURIComponent(id);
}

function rememberChatDraft() {
  const { id, draft, detailed } = conversations.chat;
  if (!id) return;
  if (draft) chatDrafts.set(id, { draft, detailed });
  else chatDrafts.delete(id);
}

function chatDialog(label) {
  const dialog = element('dialog', 'studio-popup chat-dialog');
  dialog.setAttribute('aria-label', label);
  const header = element('div', 'studio-dialog-head');
  const close = button('', () => dialog.close(), 'studio-icon');
  close.setAttribute('aria-label', 'Закрыть');
  close.append(icon('close'));
  header.append(element('h2', '', label), close);
  dialog.append(header);
  dialog.addEventListener('close', () => dialog.remove(), { once: true });
  content.append(dialog);
  dialog.showModal();
  return dialog;
}

async function openChatHistory() {
  const dialog = chatDialog('Мои чаты');
  const list = element('div', 'chat-history');
  const status = element('p', 'student-message', 'Загружаю чаты…');
  status.setAttribute('role', 'status');
  dialog.append(status, list);
  const signal = request.signal;
  async function open(id) {
    if (list.getAttribute('aria-busy') === 'true') return;
    list.setAttribute('aria-busy', 'true');
    status.textContent = 'Открываю переписку…';
    try {
      const active = conversations.chat;
      const pending = pendingChats.get(id) || (active.id === id && active.uploading && active);
      const saved = pending || await api(chatPath(id), { signal });
      if (!dialog.open || signal.aborted) return;
      rememberChatDraft();
      conversations.chat = pending || { ...newChat(), ...saved, ...chatDrafts.get(id), provider: 'local' };
      chatDrafts.delete(id);
      chatMode = 'chat';
      dialog.close();
      render(true);
    } catch (error) {
      status.textContent = localFailure(error);
      list.removeAttribute('aria-busy');
    }
  }
  try {
    const { chats } = await api('/api/chats', { signal });
    if (!dialog.open || signal.aborted) return;
    status.textContent = chats.length ? '' : 'Пока нет чатов. Отправь сообщение или прикрепи файл.';
    for (const entry of chats) {
      const control = button('', () => open(entry.id));
      control.setAttribute('aria-label', entry.title);
      if (entry.id === conversations.chat.id) control.setAttribute('aria-current', 'true');
      const info = displayDate(entry.updated_at) + ' · Вопросов ' + entry.turn_count +
        (entry.file_count ? ' · Файлов ' + entry.file_count : '');
      control.append(element('strong', '', entry.title), element('span', 'subject', info));
      list.append(control);
    }
  } catch (error) { status.textContent = localFailure(error); }
}

function manageChat(chat, action, file) {
  const rename = action === 'rename';
  const dialog = chatDialog(rename ? 'Переименовать чат' : file ? 'Убрать файл?' : 'Удалить чат?');
  const form = element('form', 'student-form');
  dialog.append(form);
  let title;
  if (rename) {
    title = input(form, 'Название чата', 'title', 'text', chat.title);
    title.required = true;
    title.maxLength = 80;
    title.focus();
    title.select();
  } else {
    form.append(element('p', '', file
      ? 'Файл «' + file.filename + '» и сообщения с ним больше не попадут в контекст модели. ' +
        'Старые ответы и цитаты останутся в чате.'
      : 'Переписка «' + chat.title + '» и все её файлы будут удалены без возможности восстановления.'));
  }
  form.append(button('Отмена', () => dialog.close()));
  submit(form, rename ? 'Сохранить' : 'Подтвердить удаление', async () => {
    const path = chatPath(chat.id) + (file ? '/files/' + encodeURIComponent(file.id) : '') + '/' + action;
    dialog.oncancel = event => event.preventDefault();
    const dismiss = dialog.querySelectorAll('button[type="button"]');
    for (const button of dismiss) button.disabled = true;
    try {
      const result = await api(path, { body: rename ? { title: title.value.trim() } : {} });
      if (rename) chat.title = result.title;
      else if (file) {
        chat.files = chat.files.filter(item => item.id !== file.id);
        chat.fileError = '';
      } else if (conversations.chat === chat) conversations.chat = newChat();
      dialog.close();
      if (dialog.isConnected) render(!file);
    } finally {
      dialog.oncancel = null;
      for (const button of dismiss) button.disabled = false;
    }
  });
}

async function uploadChatFiles(chat, files) {
  if (!files.length || chat.uploading || chat.turns.at(-1)?.pending) return;
  const errors = [];
  chat.fileError = '';
  for (const file of files) {
    if (chat.files.length >= 5) {
      errors.push('В чате может быть до пяти файлов. Убери лишние и попробуй снова.');
      break;
    }
    if (!file.size || file.size > fileLimitMB * 1024 * 1024) {
      errors.push(file.name + ' · Нужен непустой файл до ' + fileLimitMB + ' МБ.');
      continue;
    }
    if (!chatFormats.split(',').some(suffix => file.name.toLowerCase().endsWith(suffix))) {
      errors.push(file.name + ' · Неподдерживаемый тип файла. Доступны ' + chatFormats.replaceAll(',', ', ') + '.');
      continue;
    }
    chat.uploading = file.name;
    redrawChat(chat);
    try {
      if (!chat.id) {
        const saved = await api('/api/chats', { body: {} });
        chat.id = saved.id;
        chat.title = saved.title;
      }
      const path = chatPath(chat.id) + '/files?' + new URLSearchParams({ filename: file.name });
      const record = await api(path, { body: file, binary: true });
      if (!chat.files.some(item => item.id === record.id)) chat.files.push(record);
    } catch (error) {
      errors.push(file.name + ' · ' + localFailure(error));
      if (!chat.id) break;
    }
  }
  chat.uploading = null;
  chat.fileError = errors.join('\n');
  redrawChat(chat);
}

function chatFiles(form, actions, chat, busy) {
  const files = element('div', 'chat-files');
  const picker = element('input');
  picker.type = 'file';
  picker.name = 'attachments';
  picker.hidden = true;
  picker.multiple = true;
  picker.accept = chatFormats;
  picker.disabled = busy || chat.files.length >= 5;
  picker.addEventListener('change', () => uploadChatFiles(chat, Array.from(picker.files)));
  const attach = button('Файлы', () => picker.click(), 'chat-attach');
  attach.setAttribute('aria-label', 'Прикрепить файлы');
  attach.prepend(icon('plus'));
  attach.disabled = picker.disabled;
  const help = preview ? 'До 5 файлов TXT, MD или TeX по 1 МБ' :
    'До 5 файлов по 16 МБ · PDF с текстом, Office, текст и код';
  attach.title = help;
  actions.append(picker, attach);
  for (const file of chat.files) {
    const row = element('div', 'chat-attachment');
    const remove = button('', () => manageChat(chat, 'delete', file));
    remove.append(icon('close'));
    remove.disabled = busy;
    remove.setAttribute('aria-label', 'Убрать ' + file.filename);
    row.title = file.filename;
    row.append(icon('docs'), element('span', '', file.filename), remove);
    files.append(row);
  }
  const status = element('p', 'student-message', chat.uploading ? 'Читаю ' + chat.uploading + '…' : chat.fileError);
  status.setAttribute('role', 'status');
  if (chat.files.length) form.append(files);
  if (!chat.turns.length) form.append(element('span', 'subject', help));
  form.append(status);
}

function apiAvailable(chat) {
  const config = chat.providers?.api;
  return !preview && config?.enabled === true && !!config.host &&
    Array.isArray(config.models) && config.models.includes(chat.apiModel);
}

function chatProvider(form, chat, busy) {
  const row = element('div', 'chat-provider');
  const picker = element('div', 'chat-provider-switch');
  picker.setAttribute('role', 'group');
  picker.setAttribute('aria-label', 'Где получить ответ');
  const description = element('div', 'subject chat-provider-info');
  description.setAttribute('aria-live', 'polite');
  row.append(picker, description);
  form.append(row);
  const external = chat.provider === 'api';
  const choose = provider => {
    if (busy || provider === chat.provider || (provider === 'api' && !apiAvailable(chat))) return;
    chat.provider = provider;
    redrawChat(chat);
  };
  const local = button('Локальная', () => choose('local'));
  const remote = button('API', () => choose('api'));
  local.setAttribute('aria-pressed', String(!external));
  remote.setAttribute('aria-pressed', String(external));
  local.disabled = busy;
  remote.disabled = true;
  picker.append(local, remote);
  if (preview) {
    description.textContent = 'API недоступен в макете.';
    return;
  }
  function display() {
    remote.disabled = busy || !apiAvailable(chat);
    description.replaceChildren();
    if (external) {
      const model = element('select');
      model.name = 'api_model';
      model.setAttribute('aria-label', 'Модель API');
      for (const id of chat.providers.api.models) model.add(new Option(apiModelName(id), id));
      model.value = chat.apiModel;
      model.disabled = busy;
      model.addEventListener('change', () => {
        chat.apiModel = model.value;
        redrawChat(chat);
        content.querySelector('select[name="api_model"]')?.focus({ preventScroll: true });
      });
      description.append(model);
      return;
    }
    if (!chat.providers.local.enabled) description.append(element('p', '', 'Только поиск по файлам.'));
    if (!apiAvailable(chat)) {
      const help = element('details');
      help.append(element('summary', '', 'API не настроен на сервере.'),
        element('p', '', 'Укажи OPENAI_API_KEY в .env на сервере и перезапусти бота.'));
      description.append(help);
    } else if (chat.providers.local.enabled) description.textContent = localModel;
  }
  if (chat.providers) return display();
  // Keep the composer usable while loading server capabilities. No automatic
  // provider switch, even when only the remote model is configured.
  description.textContent = 'Проверяю доступность API…';
  chat.loadingProviders ??= api('/api/chats/providers').then(config => {
    if (!config.local || !config.api) throw new Error();
    chat.providers = config;
    chat.apiModel = config.api.model;
  }).finally(() => { delete chat.loadingProviders; });
  chat.loadingProviders.then(() => {
    if (row.isConnected) display();
  }).catch(() => {
    description.replaceChildren('Не удалось проверить API. ', button('Повторить', () => redrawChat(chat)));
  });
}

function redrawChat(conversation) {
  if (conversations[chatMode] !== conversation || tab !== 'assistant') return;
  const active = document.activeElement;
  const editing = active?.name === 'question';
  const selection = editing && [active.selectionStart, active.selectionEnd];
  render();
  if (editing) {
    const input = content.querySelector('textarea[name="question"]');
    input?.focus({ preventScroll: true });
    input?.setSelectionRange(...selection);
    input?.scrollIntoView({ block: 'nearest' });
  }
}

async function sendChatTurn(turn) {
  const conversation = conversations[chatMode];
  if (turn.pending) return;
  const savedId = chatMode === 'chat' && conversation.id;
  if (savedId) pendingChats.set(savedId, conversation);
  turn.pending = true;
  turn.started = Date.now();
  turn.error = null;
  redrawChat(conversation);
  try {
    let result = await api('/api/assistant', { body: turn.body });
    while (turn.body.poll && result.status === 'pending' && result.request_id === turn.body.request_id) {
      result = await api('/api/chats/requests/' + encodeURIComponent(turn.body.request_id));
    }
    if (!result.answer && !result.answer_html) throw new Error('Ответ не получен.');
    turn.result = result;
    conversation.id = result.conversation_id || null;
    if (result.title) conversation.title = result.title;
  } catch (error) {
    turn.error = error;
  } finally {
    turn.pending = false;
    if (savedId) pendingChats.delete(savedId);
    redrawChat(conversation);
  }
}

function chatHeader(chat, busy, expired) {
  const title = heading('Спросить');
  const controls = element('div', 'chat-controls');
  const history = button('Мои чаты', openChatHistory);
  history.prepend(icon('history'));
  history.disabled = busy;
  controls.append(history);
  if (!expired) {
    const fresh = button('Новый разговор', () => {
      if (chatMode === 'chat') rememberChatDraft();
      conversations[chatMode] = newChat();
      render(true);
    });
    fresh.prepend(icon('plus'));
    fresh.title = 'Новый разговор';
    fresh.setAttribute('aria-label', 'Новый разговор');
    fresh.disabled = !!chat.uploading;
    controls.append(fresh);
  }
  title.append(controls);
  const modes = element('div', 'chat-modes');
  for (const [mode, label, glyph] of [['chat', 'Чат с ИИ', 'chat'], ['study', 'По учёбе', 'cap']]) {
    const control = button(label, () => {
      if (chatMode === mode) return;
      chatMode = mode;
      render(true);
    });
    control.prepend(icon(glyph));
    control.setAttribute('aria-pressed', String(chatMode === mode));
    modes.append(control);
  }
  content.append(modes);
  if (chatMode === 'chat' && chat.id) {
    const row = element('div', 'chat-title');
    const rename = button('Переименовать', () => manageChat(chat, 'rename'));
    const remove = button('Удалить чат', () => manageChat(chat, 'delete'));
    rename.disabled = remove.disabled = busy;
    row.append(element('h2', '', chat.title || 'Новый чат'), rename, remove);
    content.append(row);
  }
}

function sameAttachments(turn, chat) {
  return turn.body.conversation_id === (chat.id || undefined) && turn.files.length === chat.files.length &&
    turn.files.every((file, index) => file.id === chat.files[index].id);
}

function sameProvider(turn, chat) {
  return (turn.body.provider || 'local') === chat.provider &&
    (chat.provider !== 'api' || turn.body.api_model === chat.apiModel);
}

function chatFailure(turn) {
  if (turn.body.provider !== 'api') return localFailure(turn.error);
  const { status, message } = turn.error;
  const prefix = 'API · ' + apiModelName(turn.body.api_model) + ' · ';
  if (!status || [408, 502, 504, 524].includes(status)) {
    return prefix + 'Связь прервалась. Запрос мог выполниться. При повторе возможна дополнительная оплата.';
  }
  return prefix + message;
}

function askChat(text, retry = false) {
  const chat = conversations[chatMode];
  const last = chat.turns.at(-1);
  const question = text.trim();
  if (!question || last?.pending || chat.uploading || last?.error?.status === 410) return;
  if (chat.provider === 'api' && !apiAvailable(chat)) return;
  chat.fileError = '';
  if (!retry) chat.draft = '';
  if (last?.error && last.body.question === question && (retry || last.body.reasoning === chat.detailed) &&
      sameProvider(last, chat) && sameAttachments(last, chat)) {
    sendChatTurn(last);
    return;
  }
  if (retry) chat.turns.pop();
  const body = { question, request_id: crypto.randomUUID(), conversation_id: chat.id || undefined,
    reasoning: chat.detailed };
  if (chatMode === 'chat') {
    body.mode = 'chat';
    body.poll = true;
    body.provider = chat.provider;
    if (chat.provider === 'api') body.api_model = chat.apiModel;
  }
  else {
    body.document_id = chat.document;
    if (!chat.id) {
      body.item_id = chat.item?.id;
      body.course = chat.course?.course || chat.item?.course;
    }
  }
  const turn = { body, files: [...chat.files] };
  chat.turns.push(turn);
  sendChatTurn(turn);
}

function showAssistant() {
  const chat = conversations[chatMode];
  const free = chatMode === 'chat';
  const { turns, item, course } = chat;
  const last = turns.at(-1);
  const expired = last?.error?.status === 410;
  const busy = !!(last?.pending || chat.uploading);
  chatHeader(chat, busy, expired);
  const log = element('div', 'chat-log');
  log.setAttribute('role', 'log');
  log.setAttribute('aria-label', 'Разговор');
  content.append(log);
  let previousFiles = '';
  for (const turn of turns) {
    const question = renderMathText(element('p', 'chat-question student-text'), turn.body.question);
    const files = (turn.files || []).map(file => file.filename).join(', ');
    if (files && files !== previousFiles) question.prepend(element('span', 'chat-turn-files', files));
    previousFiles = files;
    log.append(question);
    if (turn.result) {
      const response = assistantAnswer(turn.result);
      const choices = turn === last && chat.id && turn.result.choices;
      if (Array.isArray(choices) && choices.length) {
        const actions = element('div', 'student-actions');
        for (const choice of choices) actions.append(button(choice, () => askChat(choice)));
        response.append(actions);
      }
      log.append(response);
    } else if (turn.pending) {
      const progress = element('p', 'student-message');
      log.append(progress);
      const remote = turn.body.provider === 'api';
      showGenerationProgress(progress, remote ? 'Жду ответ API…' : 'Готовлю ответ локально…', turn.started, !remote);
    } else if (turn.error) {
      const message = expired && turn === last ? (free ? 'Чат больше недоступен.' :
        'Время разговора истекло. Начни новый разговор с этим вопросом.')
        : chatFailure(turn);
      log.append(element('p', 'student-message', message));
      if (turn === last) {
        if (expired) log.append(button('Новый разговор', () => {
          conversations[chatMode] = newChat(turn.body.question);
          render(true);
        }));
        else {
          const label = !sameProvider(turn, chat) ? (chat.provider === 'api' ? 'Отправить через API' : 'Повторить локально')
            : sameAttachments(turn, chat) ? 'Повторить запрос' : 'Отправить с текущими файлами';
          const retry = button(label, () => askChat(turn.body.question, true));
          retry.disabled = busy;
          log.append(retry);
        }
      }
    }
  }
  if (last) log.scrollTop = log.lastElementChild.offsetTop - log.offsetTop;
  if (expired) return;
  const form = element('form', 'card student-form chat-form');
  if ((!chat.id || chat.document) && (item || course)) {
    form.append(element('p', 'subject', item ? `${item.subject} · ${item.title}` :
      (chat.document ? 'Поиск в файле · ' : '') + course.title));
  }
  const question = input(form, '', 'question', 'textarea', chat.draft);
  question.setAttribute('aria-label', 'Вопрос');
  question.rows = 2;
  question.autocomplete = 'off';
  question.placeholder = free ? 'Напиши сообщение или задай вопрос о файле' : 'Спроси об оценках, сроках или материалах';
  question.required = true;
  question.maxLength = 2000;
  question.addEventListener('input', () => { chat.draft = question.value; });
  const actions = element('div', 'chat-send');
  if (free) {
    chatFiles(form, actions, chat, busy);
    chatProvider(form, chat, busy);
  }
  const reasoning = input(actions, free ? 'Подробно' : 'Подробный учебный разбор', 'reasoning', 'checkbox');
  reasoning.setAttribute('aria-label', 'Подробный учебный разбор');
  reasoning.checked = chat.detailed;
  reasoning.addEventListener('change', () => { chat.detailed = reasoning.checked; });
  const send = element('button', 'action', free ? 'Отправить' : 'Получить ответ');
  send.setAttribute('aria-label', 'Получить ответ');
  send.title = 'Получить ответ';
  send.type = 'submit';
  send.append(icon('arrow'));
  send.disabled = busy;
  actions.append(send);
  form.append(actions);
  question.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing && !event.shiftKey &&
        (event.ctrlKey || event.metaKey || matchMedia('(pointer: fine)').matches)) {
      event.preventDefault();
      if (!event.repeat && !send.disabled) form.requestSubmit();
    }
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (!send.disabled && form.isConnected) askChat(question.value);
  });
  const note = preview ? 'Демонстрация без модели. Чаты и файлы доступны до перезагрузки страницы.' :
    free ? (chat.provider === 'api' ? 'Модель API' : 'При включённой генерации ' + localModel) +
      ' учитывает последние сообщения и фрагменты файлов этого чата. ' +
      'Переписка и текст файлов хранятся на компьютере с ботом до удаления. ' +
      'Для оценок, сроков и поиска по смыслу с E5 выбери «По учёбе».' :
      'Проверяю оценки, сроки и материалы по учебным данным. Для объяснений доступна локальная ' +
      localModel + ', для поиска по смыслу — E5. Этот разговор не попадёт в «Мои чаты».';
  if (turns.length && free) {
    const info = element('details', 'subject chat-info');
    info.append(element('summary', '', 'Память чата и файлы'), element('p', '', note));
    form.append(info);
  } else form.append(element('p', 'subject', note));
  content.append(form);
  if (!turns.length && !item && !course && !chat.files.length && !busy) {
    const examples = element('div', 'student-actions question-examples');
    for (const [label, prompt] of [
      ['Расписание', 'Какая у меня следующая пара?'],
      ['SmartLMS', 'Какие ближайшие дедлайны в SmartLMS?'],
      ['Учебный офис', 'В какие часы принимает учебный офис?'],
      ['Файлы курса', 'Найди материалы по линалу'],
    ]) {
      const example = button(label, () => {
        chatMode = 'study';
        if (conversations.study.turns.at(-1)?.pending) {
          render(true);
          return;
        }
        conversations.study = newChat();
        askChat(prompt);
      });
      examples.append(example);
    }
    content.append(element('p', 'subject', 'Быстрые вопросы по учёбе'), examples);
  }
  content.append(studyStatus());
}

function showTutor({ topics, ai_enabled }) {
  heading('Подготовка');
  const paths = element('div', 'studio-grade-tools');
  paths.append(button('Подготовка к экзамену', () => studio.go('exams'), 'primary'),
    button('Граф знаний', () => studio.go('graph')));
  content.append(paths);
  const form = element('form', 'card student-form');
  const course = input(form, 'Предмет', 'subject');
  const topic = input(form, 'Тема', 'topic');
  course.maxLength = topic.maxLength = 100;
  course.value = routeParams.course || '';
  topic.value = routeParams.topic || '';
  course.required = topic.required = true;
  const response = element('div', 'student-answer');
  response.setAttribute('aria-live', 'polite');
  if (ai_enabled) {
    const excerpt = input(form, 'Выбранный фрагмент курса', 'excerpt', 'textarea');
    const work = input(form, 'Задание и моё решение для разбора', 'work', 'textarea');
    excerpt.maxLength = work.maxLength = 2000;
    form.append(element('p', 'subject', localModel + ' предложит задания по теме или разберёт твоё решение локально. Сверь подсказки с материалом курса.'));
    submit(form, 'Получить задания или разбор', async status => {
      const feedback = !!work.value.trim();
      response.replaceChildren();
      const result = await localAnalysis('/api/tutor', { mode: feedback ? 'feedback' : 'diagnostic',
        subject: course.value, topic: topic.value, excerpt: excerpt.value, work: work.value },
        status, feedback ? 'Qwen3 разбирает решение…' : 'Qwen3 готовит задания…');
      if (form.isConnected) renderAnswer(response, result);
    });
  } else if (!preview) form.append(element('p', 'subject', 'Локальный разбор отключён. Можно записать результат самопроверки.'));
  const mistake = input(form, 'Что нужно повторить', 'mistake', 'textarea');
  const resultText = element('p', 'student-message');
  resultText.setAttribute('role', 'status');
  const outcomes = element('div', 'student-actions');
  for (const [label, result] of [['Освоено', 'ready'], ['Нужна практика', 'practice']]) {
    outcomes.append(button(label, async () => {
      if (!form.reportValidity()) return;
      for (const control of outcomes.children) control.disabled = true;
      try {
        const attempt = await api('/api/tutor', { body: { mode: 'record', result, subject: course.value,
          topic: topic.value, mistake: mistake.value } });
        if (!form.isConnected) return;
        await render();
        if (tab === 'tutor') notice('Попытка записана. Повторить ' + displayDate(attempt.review_on) + '.');
      } catch (error) {
        resultText.textContent = error.message;
        for (const control of outcomes.children) control.disabled = false;
      }
    }));
  }
  form.append(outcomes, resultText);
  content.append(form, response);
  if (topics.length) content.append(element('h2', '', 'Темы для повторения'));
  for (const entry of topics) {
    const card = element('div', 'card');
    card.append(button(`${entry.subject} · ${entry.topic}`, () => {
      course.value = entry.subject; topic.value = entry.topic; mistake.value = entry.mistake;
      topic.focus();
    }), element('p', 'subject', `Повторить ${displayDate(entry.review_on)}`));
    card.append(expandableResult('Журнал попыток', async () => {
      const query = new URLSearchParams({ subject: entry.subject, topic: entry.topic });
      const { attempts } = await api('/api/tutor/attempts?' + query);
      return attempts.map(attempt => renderMathText(element('p', 'student-text'), [
        displayDate(attempt.tried_at), attempt.result === 'ready' ? 'Освоено' : 'Нужна практика',
        attempt.mistake, 'Повторить ' + displayDate(attempt.review_on),
      ].filter(Boolean).join(' · ')));
    }));
    content.append(card);
  }
}

async function render(focus = false) {
  request?.abort();
  const current = new AbortController();
  request = current;
  studio.entered(tab);
  content.classList.toggle('studio-content', !!screens[tab]);
  for (const control of tabs) control.setAttribute('aria-pressed', String(control.dataset.tab === tab));
  content.dataset.view = tab;
  if (screens[tab] || (tab === 'grades' && subject)) telegram?.BackButton?.show();
  else telegram?.BackButton?.hide();
  content.replaceChildren();
  content.setAttribute('aria-busy', 'true');

  let timeout;
  try {
    if (!telegram?.initData) {
      notice('Открой Mini App из личного чата с ботом командой /app.');
      return;
    }
    if (!apiBaseUrl) {
      notice('Адрес локального API ещё не настроен. Данные доступны в чате с ботом.');
      return;
    }
    const paths = { today: '/api/agenda', homework: '/api/homework', inbox: '/api/proposals', tutor: '/api/tutor' };
    const path = tab === 'grades' ? (section ? `/api/grades/${encodeURIComponent(section.id)}` : subject ? null : '/api/grades') : paths[tab];
    let data;
    if (path) {
      notice('Загрузка…');
      timeout = setTimeout(() => current.abort(), 8000);
      data = await api(path, { signal: current.signal });
    }
    if (current !== request) return;
    content.replaceChildren();
    if (screens[tab]) {
      const root = element('section', 'studio-root');
      const ctx = { ...studio, root, api, button, element, icon, preview, params: routeParams,
        signal: current.signal, sourceLink, documentLibrary, renderAnswer, displayDate, localAnalysis, localModel,
        setDirty(value) { if (!current.signal.aborted) studio.setDirty(value); },
        graphNeighbours, renderMarkup, renderMathText, renderPassage, addOfflineControls };
      ctx.reviewAnswer = (...args) => reviewAnswer(ctx, ...args);
      ctx.splitReader = (...args) => splitReader(ctx, ...args);
      const loading = element('p', 'notice', 'Загрузка…');
      content.append(loading, root);
      await screens[tab](ctx);
      loading.remove();
      if (current !== request) return;
      const title = root.querySelector('h1');
      if (title) title.tabIndex = -1;
    } else if (tab === 'homework') showHomework(data);
    else if (tab === 'today') showToday(data);
    else if (tab === 'inbox') showInbox(data);
    else if (tab === 'assistant') showAssistant();
    else if (tab === 'tutor') showTutor(data);
    else showGrades(data);
    if (focus && !content.contains(document.activeElement)) {
      content.querySelector('h1')?.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  } catch (error) {
    if (current !== request) return;
    content.replaceChildren();
    if (error.status === 401) {
      notice('Срок входа истёк. Закрой Mini App и открой её снова из чата.');
    } else if (error.status === 403) {
      notice('Mini App доступна владельцу этого бота.');
    } else if (error.status === 404 && section) {
      notice('Раздел ведомости больше недоступен.', 'К предметам', () => {
        subject = section = null;
        render(true);
      });
    } else if (screens[tab] && error.status) {
      notice(error.message, 'Повторить', () => render());
    } else {
      notice('Локальный бот недоступен. Проверь, что бот и Cloudflare Tunnel запущены.', 'Повторить', () => render());
    }
  } finally {
    clearTimeout(timeout);
    if (current === request) content.setAttribute('aria-busy', 'false');
  }
}

for (const control of tabs) {
  control.addEventListener('click', () => openTab(control.dataset.tab));
}
telegram?.BackButton?.onClick(back);
telegram?.ready();
telegram?.expand();
render();
