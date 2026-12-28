// The list, transcript and model statistics use separate requests. Opening a
// list never fetches the text or attachments of every conversation.
function time(ms) {
  return ms < 1000 ? Math.round(ms) + ' мс' : (ms / 1000).toLocaleString('ru-RU', { maximumFractionDigits: 1 }) + ' с';
}

export function chatHistoryUI({ element, button, api, displayDate, apiModelName, localFailure }) {
  function stats(list, models) {
    list.append(element('p', 'subject', 'Сохранённые ответы с момента включения статистики, включая архив. ' +
      'Время включает очередь. Стоимость рассчитана по токенам и может отличаться от списаний.'));
    for (const model of models) {
      const card = element('section', 'chat-metric');
      const title = model.model === 'search' ? 'Поиск по файлам' :
        model.model === 'qwen3:4b-instruct' ? 'Qwen3 4B Instruct' : apiModelName(model.model);
      const cost = Number.isFinite(model.estimated_usd)
        ? '≈ $' + model.estimated_usd.toLocaleString('ru-RU', { maximumSignificantDigits: 5 }) : '';
      const missing = model.unpriced ? 'Цена неизвестна для ' + model.unpriced + ' из ' + model.replies : '';
      card.append(element('strong', '', title),
        element('span', '', 'Ответов ' + model.replies + ' · В среднем ' + time(model.avg_ms)),
        element('span', '', model.rated ? 'Полезных ' + model.helpful + ' из ' + model.rated + ' оценённых' : 'Пока нет оценок'),
        element('span', '', [cost, missing].filter(Boolean).join(' · ')));
      list.append(card);
    }
  }

  function browse(dialog, signal, current, select) {
    const toolbar = element('div', 'chat-browse');
    const search = element('input');
    search.type = 'search';
    search.maxLength = 160;
    search.placeholder = 'Название, вопрос или ответ';
    search.setAttribute('aria-label', 'Поиск по чатам');
    const list = element('div', 'chat-history');
    const status = element('p', 'student-message');
    status.setAttribute('role', 'status');
    dialog.append(toolbar, status, list);
    let view = 'active', timer, sequence = 0, opening = false;
    const tabs = new Map();
    for (const [mode, label] of [['active', 'Активные'], ['archive', 'Архив'], ['metrics', 'По моделям']]) {
      const tab = button(label, () => {
        view = mode;
        refresh();
      });
      tabs.set(mode, tab);
      toolbar.append(tab);
    }
    toolbar.append(search);
    search.addEventListener('input', () => refresh(true));
    dialog.addEventListener('close', () => clearTimeout(timer), { once: true });

    async function open(id) {
      if (opening) return;
      opening = true;
      status.textContent = 'Открываю переписку…';
      try {
        await select(id);
      } catch (error) {
        status.textContent = localFailure(error);
      } finally {
        opening = false;
      }
    }

    function refresh(delay = false) {
      clearTimeout(timer);
      ++sequence;
      for (const [mode, tab] of tabs) tab.setAttribute('aria-pressed', String(mode === view));
      search.hidden = view === 'metrics';
      list.replaceChildren();
      status.textContent = 'Загружаю…';
      if (delay) timer = setTimeout(() => load(), 250);
      else load();
    }

    async function load(before) {
      const seq = ++sequence;
      const obsolete = () => seq !== sequence || signal.aborted || !dialog.open;
      const params = new URLSearchParams({ q: search.value.trim(), archived: view === 'archive' ? '1' : '0' });
      if (before) params.set('before', before);
      status.textContent = 'Загружаю…';
      try {
        if (view === 'metrics') {
          const { models } = await api('/api/chats/metrics', { signal });
          if (obsolete()) return;
          status.textContent = models.length ? '' : 'Ещё нет статистики.';
          stats(list, models);
          return;
        }
        const page = await api('/api/chats?' + params, { signal });
        if (obsolete()) return;
        status.textContent = page.chats.length || before ? '' : search.value.trim() ? 'Ничего не найдено.' :
          view === 'archive' ? 'Архив пуст.' : 'Пока нет чатов. Отправь сообщение или прикрепи файл.';
        for (const entry of page.chats) {
          const control = button('', () => open(entry.id));
          control.setAttribute('aria-label', entry.title);
          if (entry.id === current) control.setAttribute('aria-current', 'true');
          const info = displayDate(entry.updated_at) + ' · Вопросов ' + entry.turn_count +
            (entry.file_count ? ' · Файлов ' + entry.file_count : '');
          control.append(element('strong', '', entry.title), element('span', 'subject', info));
          list.append(control);
        }
        if (page.before) more('Ещё чаты', page.before);
      } catch (error) {
        if (obsolete()) return;
        status.textContent = localFailure(error);
        more('Повторить', before);
      }
    }

    function more(label, before) {
      const control = button(label, () => {
        control.remove();
        load(before);
      });
      list.append(control);
    }
    refresh();
  }

  function feedback(turn, path) {
    const row = element('div', 'chat-rating');
    const status = element('span', 'subject');
    status.setAttribute('role', 'status');
    const actions = new Map();
    function draw(saving) {
      for (const [rating, control] of actions) {
        control.disabled = saving;
        control.setAttribute('aria-pressed', String(turn.rating === rating));
      }
    }
    for (const [rating, label] of [[1, 'Полезно'], [-1, 'Не помогло']]) {
      const control = button(label, async () => {
        draw(true);
        status.textContent = '';
        try {
          const body = { rating: turn.rating === rating ? null : rating };
          const result = await api(path + '/ratings/' + encodeURIComponent(turn.body.request_id), { body });
          turn.rating = result.rating;
        } catch (error) {
          status.textContent = localFailure(error);
        } finally {
          draw(false);
        }
      });
      actions.set(rating, control);
      row.append(control);
    }
    draw(false);
    row.prepend(element('span', 'subject', time(turn.result.elapsed_ms)));
    row.append(status);
    return row;
  }
  return { browse, feedback };
}
