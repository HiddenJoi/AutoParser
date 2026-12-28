export function renderGrades(data, ctx) {
  const { element, content, button, heading, notice, studio, openTab, chartCard, chartBars,
    back, moscowTime, input, submit, sourceLink, api, subject, section, select } = ctx;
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
          select(chosen, chosen.sections.length === 1 ? chosen.sections[0] : null);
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
        select(subject, chosen);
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

  showGrades(data);
}
