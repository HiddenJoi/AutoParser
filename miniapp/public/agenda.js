// Dashboard controls work only with IDs and values from the authenticated agenda.
const states = { indexed: 'Доступно для поиска', incomplete: 'Идёт индексация', ok: 'Проверено', error: 'Ошибка обновления', unknown: 'Нет снимка', stale: 'Данные устарели' };
const clock = n => String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
const rank = item => {
  const part = item.impact?.estimate;
  return (item.impact?.required || Number(part?.threshold) > 0 ? 2 : 0) +
    (part ? Number(part.gain) / Number(part.scale) : 0);
};
function impactText(impact) {
  const estimate = impact?.estimate;
  const label = estimate ? estimate.name + ' · +' + estimate.gain + ' по шкале ' + estimate.scale +
    (Number(estimate.threshold) > 0 ? ' · порог ' + estimate.threshold : '') +
    (estimate.freshness === 'archived' ? ' · архивная формула' : '') : 'Расчёт недоступен';
  return label + (impact?.required ? ' · обязательно' : '');
}
const scenarioNote = 'Сравниваем текущий балл компонента с максимумом. Пропущенные баллы приняты за ноль. ' +
  'Это сценарий для всего компонента, отдельная работа может дать меньше.';

function modal(ctx, title) {
  const { element, content, button } = ctx;
  const dialog = element('dialog', 'card agenda-dialog');
  dialog.setAttribute('aria-label', title);
  const close = button('Закрыть', () => dialog.close());
  const head = element('div', 'brief-row');
  head.append(element('h2', '', title), close);
  const body = element('div', 'brief-stack');
  const status = element('p', 'student-message');
  status.setAttribute('role', 'status');
  dialog.append(head, body, status);
  content.append(dialog);
  dialog.onclose = () => dialog.remove();
  dialog.showModal();
  async function save(path, data) {
    if (dialog.getAttribute('aria-busy') === 'true') return;
    dialog.setAttribute('aria-busy', 'true');
    status.textContent = 'Сохраняю…';
    try {
      await ctx.api('/api/agenda/' + path, { body: data });
      if (dialog.isConnected) {
        dialog.close();
        ctx.refresh();
      }
    } catch (e) { status.textContent = e.message; }
    finally { dialog.removeAttribute('aria-busy'); }
  }
  return { body, status, save };
}

function sources(ctx, rows) {
  const { element, button } = ctx;
  const { body } = modal(ctx, 'Состояние источников');
  body.append(element('p', 'subject', 'Время последней успешной проверки по Москве. При сбое показан последний сохранённый снимок.'));
  for (const row of rows) {
    const line = element('div', 'brief-item');
    line.append(element('strong', '', row.name), element('span', ['ok', 'indexed'].includes(row.state) ? 'brief-ok' : 'brief-alert',
      states[row.state] + (row.checked ? ' · ' + ctx.moscowTime.format(new Date(row.checked)) : '')));
    if (row.indexed != null) line.append(element('span', 'subject',
      'В поиске ' + row.indexed + ' из ' + row.count + ' · Ошибок ' + row.failed));
    else if (row.count != null) line.append(element('span', 'subject', 'Записей в последнем снимке · ' + row.count));
    if (row.state === 'error' && row.indexed == null) line.append(element('span', 'subject', 'Проверь подключение через /status в Telegram.'));
    body.append(line);
  }
  body.append(button('Обновить состояние', () => ctx.refresh()));
}

function selector(ctx, label, rows, value) {
  const box = ctx.element('label', 'student-field', label);
  const select = ctx.element('select');
  for (const [id, title] of rows) select.add(new Option(title, id));
  if (value != null) select.value = value;
  box.append(select);
  return [box, select];
}

function impactEditor(ctx, item, courses) {
  const { element, button } = ctx;
  const { body, status, save } = modal(ctx, 'Влияние на оценку');
  const data = { id: item.id, version: item.version };
  const existing = item.impact;
  const [field, course] = selector(ctx, 'Предмет', Object.entries(courses), item.course_hint || existing?.course);
  course.disabled = !!item.course_hint;
  const parts = element('div', 'brief-stack');
  body.append(element('strong', '', item.title), field, parts);
  if (existing) body.append(button('Убрать связь с оценкой', () => save('impact', { ...data, remove: true })));
  let revision = 0;
  async function load(term) {
    const current = ++revision;
    const params = new URLSearchParams({ course: course.value });
    if (term) params.set('term', term);
    status.textContent = 'Проверяю формулу…';
    parts.replaceChildren();
    try {
      const result = await ctx.api('/api/performance/simulator?' + params);
      if (current !== revision) return;
      status.textContent = '';
      const [period, choice] = selector(ctx, 'Период', result.terms.map(t => [t, t]), result.term);
      choice.onchange = () => load(choice.value);
      parts.append(period);
      if (result.status !== 'ok' || result.published != null || !result.components?.length) {
        status.textContent = result.published != null ? 'Итог уже опубликован.' :
          result.note || 'Проверенная формула для этого периода недоступна.';
        return;
      }
      const [row, component] = selector(ctx, 'Компонент формулы',
        [['', 'Выбери работу'], ...result.components.map(p => [p.id, p.name])],
        existing?.course === course.value && existing.term === result.term ? existing.component : '');
      const hint = element('p', 'brief-ok');
      const required = element('input');
      required.type = 'checkbox';
      required.checked = !!existing?.required;
      const label = element('label');
      label.append(required, ' Обязательно для сдачи');
      const apply = button('Связать с оценкой', () => save('impact', { ...data, course: course.value,
        term: choice.value, component: component.value, required: required.checked }), 'primary');
      component.onchange = () => {
        const part = result.components.find(p => p.id === component.value);
        hint.textContent = part ? impactText({ estimate: { ...part, threshold: part.minimum,
          scale: result.scale, freshness: result.freshness } }) : '';
        apply.disabled = !part;
      };
      component.onchange();
      parts.append(row, hint, element('p', 'subject', scenarioNote), label, apply);
    } catch (error) { if (current === revision) status.textContent = error.message; }
  }
  course.onchange = () => load();
  load(existing?.term);
}

function mergeDialog(ctx, items, selected, suggested) {
  const { element, button } = ctx;
  const { body, save } = modal(ctx, 'Объединить задания');
  const candidates = items.filter(t => t !== selected && !t.completed_at && !t.linked);
  const [field, choice] = selector(ctx, 'Вторая карточка',
    candidates.map(t => [t.id, t.subject + ' · ' + t.title + ' · ' + t.deadline_label]), suggested?.id);
  const compare = element('div', 'brief-stack');
  body.append(element('p', 'subject', 'Основная карточка задаёт срок и общий статус. При разделении вернётся исходное состояние второй работы.'),
    field, compare);
  choice.onchange = () => {
    const other = candidates.find(t => t.id === choice.value);
    compare.replaceChildren();
    if (!other) return;
    for (const item of [selected, other]) {
      const box = element('div', 'brief-item');
      box.append(element('strong', '', item.title), element('p', 'subject', item.subject + ' · ' + item.source),
        element('p', '', item.deadline_label));
      if (item.requirements) box.append(element('p', 'subject', item.requirements));
      compare.append(box);
    }
    if (selected.deadline !== other.deadline && !(selected.deadline?.length > 10 && other.deadline?.length > 10 &&
        Date.parse(selected.deadline) === Date.parse(other.deadline))) compare.append(element('p', 'brief-alert',
      'Сроки различаются. Сверь даты перед планированием.'));
    const link = (a, b) => save('links', { action: 'link', main: a.id, child: b.id, versions: [a.version, b.version] });
    compare.append(button('Объединить · первая основная', () => link(selected, other), 'primary'));
    if (!selected.linked) compare.append(button('Объединить · вторая основная', () => link(other, selected)));
  };
  choice.onchange();
}

export function taskDetails(ctx, card, item, items, dashboard) {
  const { element, button } = ctx;
  if (item.missing_since) card.append(element('p', 'brief-alert',
    'События больше нет в календаре SmartLMS. Последний срок сохранён. Проверь статус сдачи.'));
  if (item.duplicate_conflict) card.append(element('p', 'brief-alert', 'Сроки связанных заданий расходятся. Сверь источники.'));
  if (item.linked?.some(t => t.requirements && item.requirements && t.requirements !== item.requirements)) {
    card.append(element('p', 'brief-alert', 'В связанных карточках разные условия. Сверь оба описания.'));
  }
  if (!dashboard) return;
  if (item.impact) card.append(element('p', 'brief-ok', impactText(item.impact)));
  const panel = element('details', 'brief-options');
  panel.append(element('summary', '', item.linked ? 'Связанные задания · ' + item.linked.length : 'Связи и оценка'));
  const actions = element('div', 'student-actions');
  if (!item.completed_at) {
    actions.append(button('Влияние на оценку', () => impactEditor(ctx, item, dashboard.courses)));
    actions.append(button('Подобрать материалы', () => ctx.go('assistant', {
      item, question: 'Подбери материалы к этой работе. Что почитать сначала?',
    })));
    if (items.some(t => t !== item && !t.completed_at && !t.linked)) {
      actions.append(button('Объединить с другой работой', () => mergeDialog(ctx, items, item)));
    }
  }
  for (const linked of item.linked || []) {
    const row = element('div', 'brief-item');
    row.append(element('strong', '', linked.title), element('p', 'subject', [linked.source, linked.deadline_label].join(' · ')));
    if (linked.requirements) row.append(element('p', '', linked.requirements));
    const ref = ctx.sourceLink(linked.url, linked.title);
    if (ref) row.append(ref);
    if (linked.update_failed || linked.missing_since) row.append(element('p', 'brief-alert', 'Источник требует проверки.'));
    row.append(button('Разделить', () => {
      const { body, save } = modal(ctx, 'Разделить задания');
      body.append(element('p', '', 'Вернуть «' + linked.title + '» в список с исходным статусом?'),
        button('Подтвердить разделение', () => save('links', { action: 'split', main: item.id, child: linked.id,
          versions: [item.version, linked.version] }), 'primary'));
    }));
    panel.append(row);
  }
  if (item.linked) {
    for (const entry of [item, ...item.linked]) {
      actions.append(button('История · ' + entry.source, async event => {
        const control = event.currentTarget;
        control.disabled = true;
        try {
          const result = await ctx.api('/api/items/' + encodeURIComponent(entry.id) + '/history');
          panel.append(element('strong', '', entry.source), result.changes.length ?
            ctx.changeList(result.changes) : element('p', 'subject', 'Изменений пока нет.'));
        } catch (error) { control.disabled = false; ctx.notify(error.message); }
      }));
    }
  }
  if (actions.children.length) {
    panel.append(actions);
    card.append(panel);
  }
}

export function showBrief(ctx, overview, tools, items, dashboard, active) {
  if (!dashboard) return;
  const { element, button, go } = ctx;
  const issues = dashboard.health.filter(r => ['stale', 'error'].includes(r.state)).length;
  const health = button('Состояние источников' + (issues ? ' · ' + issues : ''), () => sources(ctx, dashboard.health), 'quick-action');
  health.prepend(ctx.icon('history'));
  tools.append(health);
  const root = element('section', 'daily-brief');
  root.setAttribute('aria-label', 'План дня');
  const facts = element('div', 'brief-row');
  const next = element('div', 'brief-stack');
  const attention = element('div', 'brief-stack');
  root.append(facts, next, attention);
  overview.append(root);
  const open = items.filter(i => !i.completed_at);
  const due = open.filter(i => i.bucket === 'today');
  facts.append(element('strong', '', 'Сегодня к сдаче · ' + due.length));
  const first = due.find(i => i.deadline.length > 10) || due[0] || open.find(i => i.bucket === 'upcoming');
  if (first) facts.append(element('span', '', first.deadline_label));
  for (const [a, b] of dashboard.pairs.slice(0, 3)) {
    const left = items.find(t => t.id === a), right = items.find(t => t.id === b);
    if (left && right) attention.append(button('Возможный дубль · ' + left.title,
      () => mergeDialog(ctx, items, left, right), 'brief-link'));
  }
  const impact = open.filter(i => i.impact);
  if (impact.length) {
    const scores = element('details', 'brief-options');
    scores.append(element('summary', '', 'Вклад в оценку · ' + impact.length), element('p', 'subject', scenarioNote));
    for (const item of impact.sort((a, b) => rank(b) - rank(a))) {
      const row = element('div', 'brief-item');
      row.append(element('strong', '', item.title), element('span', 'subject', impactText(item.impact)),
        button('Запланировать' + (item.duration ? ' · ' + item.duration + ' мин' : ''),
          () => go('schedule', { autoPlan: true, priorityId: item.id })));
      scores.append(row);
    }
    attention.append(scores);
  }
  const date = ctx.moscowDate.format(new Date());
  ctx.api('/api/schedule?start=' + date, { signal: ctx.signal }).then(data => {
    if (!root.isConnected) return;
    const days = ctx.buildSchedule(data, date);
    const day = days[0];
    const timed = new Intl.DateTimeFormat('ru-RU', { timeZone: 'Europe/Moscow', hour: '2-digit',
      minute: '2-digit', hourCycle: 'h23' }).format(new Date()).split(':').map(Number);
    const minute = timed[0] * 60 + timed[1];
    const lesson = day.events.find(e => ['lesson', 'exam'].includes(e.type) && e.start >= minute);
    if (day.trusted && lesson) next.append(element('p', 'subject',
      'Через ' + (lesson.start - minute) + ' мин · ' + clock(lesson.start) + ' · ' + lesson.title));
    facts.append(element('span', '', 'В плане · ' + day.planned + ' мин'));
    if (day.released.length) next.append(button('Освободилось время · ' + clock(day.released[0].start) + '–' +
      clock(day.released[0].end) + ' · открыть расписание', () => go('schedule'), 'brief-link'));
    const slot = day.slots.find(s => s.end - s.start >= 10);
    if (!day.trusted) next.append(element('p', 'subject', 'Пары не подтверждены. Проверь расписание перед подбором времени.'));
    else if (slot && !day.unknownExam) next.append(element('p', 'subject',
      'Ближайшее окно · ' + clock(slot.start) + '–' + clock(slot.end) + ' МСК'));
    const byId = new Map(data.items.map(t => [t.id, t]));
    const work = open.filter(i => byId.has(i.id) && !i.missing_since && !i.update_failed &&
      !i.deadline_conflict && !i.duplicate_conflict && i.bucket !== 'overdue' && byId.get(i.id).remaining_minutes !== 0);
    work.sort((a, b) => {
      if (!a.deadline !== !b.deadline) return a.deadline ? -1 : 1;
      return (a.deadline || '').localeCompare(b.deadline || '') || rank(b) - rank(a);
    });
    const { skipped } = ctx.proposeSchedule(data, days);
    const risks = skipped.filter(r => r.left && r.task.deadline && r.task.deadline.slice(0, 10) >= date &&
      r.task.deadline.slice(0, 10) <= days.at(-1).date);
    if (data.misplaced?.length || risks.length) attention.prepend(button(data.misplaced?.length ?
      'Есть блоки после срока · пересмотреть план' : 'Не хватает подтверждённых окон · ' + risks.length,
    () => go('schedule', { autoPlan: true }), 'brief-link brief-alert'));
    const pick = work[0];
    if (!pick || active) return;
    const minutes = byId.get(pick.id).remaining_minutes;
    const reason = pick.impact ? impactText(pick.impact) : pick.deadline ? 'Ближайший срок' : pick.subject;
    next.append(element('h2', '', pick.title), element('p', 'subject', reason + ' · ' + pick.deadline_label +
      (minutes ? ' · осталось ' + minutes + ' мин' : '')));
    const actions = element('div', 'student-actions');
    const noTime = pick.deadline?.length === 10 && pick.deadline === date;
    actions.append(button('К заданию', () => go('focus', { itemId: pick.id }), 'primary'));
    if (!minutes || noTime) {
      actions.append(button(noTime ? 'Уточнить срок' : 'Задать длительность', () => go('inbox', { item: pick })));
    } else {
      actions.append(button('Подобрать окно', () => go('schedule', { autoPlan: true, priorityId: pick.id })));
    }
    next.append(actions);
  }).catch(() => {
    if (root.isConnected) next.append(element('p', 'subject', 'Не удалось уточнить свободное время.'));
  });
}

export function appendStudyActions(ctx, response, actions) {
  const { button, element, go } = ctx;
  for (const action of actions || []) {
    const group = element('div', 'brief-stack brief-assistant');
    if (action.kind === 'plan') {
      if (action.changes) {
        group.append(element('strong', '', 'Изменения за последние дни · ' + action.days));
        for (const row of action.changes) group.append(element('p', 'subject',
          ({ grade: 'Оценка', deadline: 'Срок', assignment: 'Задание' }[row.field] || 'Обновление') + ' · ' + row.title));
        if (!action.changes.length) group.append(element('p', 'subject', 'В журнале за этот период записей нет.'));
        group.append(button('Открыть журнал', () => go('changes')),
          button('Материалы для повторения', () => go('exams', { course: action.course, study: 'recent' })));
      }
      group.append(button(action.minutes ? 'Проверить план на сегодня · ' + action.minutes + ' мин' : 'Проверить план на неделю',
        () => go('schedule', { autoPlan: true, budgetMinutes: action.minutes || undefined,
          priorityId: action.focus, planCourse: action.course, subject: action.subject }), 'primary'));
    } else if (action.kind === 'materials') {
      group.append(element('strong', '', 'К работе «' + action.title + '»'));
      for (const row of action.rows) {
        const label = (row.linked ? 'Связано с заданием' : 'По тому же предмету') + ' · ' + row.title;
        group.append(button(label, () => go(row.kind === 'note' ? 'notes' : 'materials',
          { [row.kind + 'Id']: row.id }), 'brief-link'));
      }
      if (!action.rows.length) group.append(element('p', 'subject', 'В библиотеке подходящих материалов пока нет.'));
      group.append(button('Открыть библиотеку', () => go('materials', { course: action.course })));
    } else if (action.kind === 'impact') {
      for (const row of action.rows) group.append(element('p', '', row.title + ' · ' + impactText(row)));
      group.append(element('p', 'subject', action.rows.length ? scenarioNote :
        'Свяжи задание с компонентом формулы в разделе «Сегодня» через «Связи и оценка».'),
      button('К заданиям', () => go('today')), button('Открыть симулятор', () => go('simulator', { course: action.course })));
    } else if (['recent', 'errors', 'mastery'].includes(action.kind)) {
      const label = { recent: 'Повторить последние лекции', errors: 'Разобрать ошибки', mastery: 'Открыть профиль знаний' };
      group.append(button(label[action.kind], () => go('exams', { course: action.course, study: action.kind })));
    }
    if (group.children.length) response.append(group);
  }
}
