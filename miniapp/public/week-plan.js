export function openWeekPlan(ctx) {
  const { element, content, button, input, submit, api, studio, moscowDate, calendarDay, moscowTime,
    chartCard, chartBars, icon } = ctx;
  let dialog = content.querySelector('dialog.student-plan');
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
      `${item.title} · ${item.reason || (item.remaining == null ? 'укажи длительность' : `не помещается ${item.remaining} мин`)}`));
    if (!result.blocks.length && !result.unplanned.length) output.append(element('p', '', 'Открытых заданий нет.'));
  });
  dialog.append(form, output, button('Закрыть', () => dialog.close()));
  content.append(dialog);
  dialog.showModal();
}
