import { download } from './obsidian.js';

// One poller for both the notes graph and the review dialog. Nothing personal is written to browser storage.
export function studyDeck(ctx, ui, courses, changed) {
  const { signal, go } = ctx;
  const { group, split, action, el, muted, api, modal, choice, options } = ui;
  let notes = [], model = '', message = '', pending = true, failure = '', timeOffset = 0;
  let loading = false, listener, timer;
  const now = () => Date.now() + timeOffset;
  const time = iso => new Date(iso).toLocaleString('ru-RU', {
    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Moscow',
  });
  const duration = minutes => minutes < 1440 ? minutes + ' мин' : minutes / 1440 + ' дн.';
  async function load() {
    if (loading || signal.aborted) return;
    clearTimeout(timer);
    timer = null;
    loading = true;
    failure = '';
    try {
      const result = await api('/api/study-digest');
      if (signal.aborted) return;
      timeOffset = Date.parse(result.now) - Date.now();
      model = (result.model || '').replaceAll('intfloat/multilingual-e5-small', 'E5 small')
        .replaceAll('qwen3:4b-instruct', ctx.localModel || 'Qwen3 4B Instruct');
      pending = !!result.pending;
      message = pending ? 'Разбор материалов · ' + (result.progress || 0) + '%' : model;
      // Do not roll back a successful grade if an earlier poll arrives out of order.
      const versions = new Map(notes.flatMap(note => note.cards.map(card => [card.id, card])));
      notes = result.notes.map(note => ({ ...note, cards: note.cards.map(card =>
        (versions.get(card.id)?.version || 0) > card.version ? versions.get(card.id) : card) }));
      if (pending) timer = setTimeout(load, 1300);
    } catch (error) {
      if (signal.aborted) return;
      failure = error.message || 'Не удалось открыть карточки.';
      pending = false;
    } finally { loading = false; }
    changed();
    listener?.();
  }
  signal.addEventListener('abort', () => clearTimeout(timer), { once: true });
  const ref = note => note.source_kind + ':' + note.source_id;
  function open(source = '') {
    const subject = choice('Предмет карточек', { '': 'Все предметы' });
    const picker = choice('Источник карточек', { '': 'Все файлы' });
    const counts = group('deck-counts');
    const stage = group('flash-stage');
    const foot = muted('');
    const anki = ctx.button('Скачать для Anki', exportAnki);
    anki.title = 'Скачать все выбранные карточки в .apkg, включая пройденные';
    const exportError = el('p', 'lr-error');
    exportError.setAttribute('role', 'alert');
    stage.setAttribute('aria-live', 'polite');
    const dlg = modal('Флэш-карточки', [group('flash-filters', subject, picker), counts, stage,
      ctx.preview ? foot : split(foot, anki), exportError]);
    dlg.classList.add('lr-flash');
    let current, revealed = false, busy = false, wake, answered = 0, selected = source, focusCard = true;
    async function exportAnki() {
      if (busy || pending || failure || signal.aborted) return;
      busy = subject.disabled = picker.disabled = anki.disabled = true;
      anki.textContent = 'Готовим файл…';
      exportError.textContent = '';
      try {
        const body = { course: subject.value, source: selected };
        const blob = await ctx.api('/api/study-digest/anki', { body, download: true, signal });
        if (dlg.open && !signal.aborted) download(blob, 'AutoParser.apkg');
      } catch (error) {
        if (!dlg.open || signal.aborted) return;
        exportError.textContent = error.message || 'Не удалось скачать колоду.';
        if ([409, 422].includes(error.status)) await load();
      } finally {
        busy = subject.disabled = picker.disabled = false;
        refresh();
      }
    }
    const choose = () => {
      exportError.textContent = '';
      selected = picker.value;
      current = null;
      revealed = false;
      refresh();
    };
    subject.addEventListener('change', () => { picker.value = ''; choose(); });
    picker.addEventListener('change', choose);
    function refresh() {
      if (!dlg.open || signal.aborted || busy) return;
      clearTimeout(wake);
      const available = notes.filter(note => note.cards.length);
      options(subject, { '': 'Все предметы', ...Object.fromEntries(available.map(note =>
        [note.course, courses[note.course] || 'Другой предмет'])) }, subject.value);
      const filtered = available.filter(note => !subject.value || note.course === subject.value);
      const choices = { '': 'Все файлы', ...Object.fromEntries(filtered.map(note => [ref(note), note.title])) };
      if (selected && !choices[selected]) choices[selected] = pending ? 'Идёт обработка…' : 'Выбранный файл';
      options(picker, choices, selected);
      const cards = filtered.filter(note => !selected || ref(note) === selected)
        .flatMap(note => note.cards.map(card => ({ note, card })));
      anki.disabled = pending || !!failure || !cards.length;
      anki.textContent = 'Скачать для Anki' + (anki.disabled ? '' : ' · ' + cards.length);
      const due = cards.filter(entry => entry.card.due && Date.parse(entry.card.due) <= now())
        .sort((a,b) => Date.parse(a.card.due) - Date.parse(b.card.due));
      const fresh = cards.filter(entry => !entry.card.due);
      const queue = [...due, ...fresh];
      counts.replaceChildren(...[['Новые', fresh.length], ['Повторить', due.length], ['За сессию', answered]]
        .map(([label, count]) => group('deck-count', el('strong', '', String(count)), muted(label))));
      foot.textContent = pending ? message : 'Пробел — ответ · 1–4 — оценка';
      if (failure) {
        stage.replaceChildren(muted(failure), action('Обновить колоду', load));
        return;
      }
      const previous = current?.card.id;
      current = queue.find(entry => entry.card.id === previous) || queue[0];
      if (!current) {
        const first = cards.map(entry => entry.card.due).filter(Boolean).sort()[0];
        const text = first ? 'Все доступные карточки пройдены' : pending ? 'Создаём карточки…' : 'Нет карточек';
        const detail = first ? 'Ближайшее повторение · ' + time(first) + ' МСК' :
          pending ? 'Карточки появятся по мере разбора файлов.' :
          'Выбери другой файл или добавь материал с текстом и определениями.';
        stage.replaceChildren(el('strong', '', text), muted(detail));
        if (first) wake = setTimeout(refresh, Math.max(50, Math.min(3600000, Date.parse(first) - now() + 100)));
        if (!pending) foot.textContent = model;
        return;
      }
      if (previous !== current.card.id) revealed = false;
      const { note, card } = current;
      const sourceButton = action(note.title + (card.page ? ' · стр. ' + card.page : ''), () => {
        dlg.close();
        go('materials', note.source_kind === 'document' ? { documentId: note.source_id, page: card.page || undefined }
          : { materialId: note.source_id });
      }, 'lr-text-action', 'docs');
      sourceButton.title = 'Открыть источник';
      const sourceRow = split(sourceButton, muted(card.due ? 'Повторение' : 'Новая'));
      if (!pending && note.model === 'qwen3:4b-instruct') {
        foot.textContent = 'Qwen3 выделила фрагменты в исходнике. ' + foot.textContent;
      }
      const draw = text => {
        const node = el('div', 'lr-copy', text);
        ctx.renderMathText?.(node, text);
        return node;
      };
      const body = group('flash-face', draw(card.front));
      stage.replaceChildren(sourceRow, body);
      if (!revealed) {
        const flip = action('Показать ответ', () => { revealed = true; refresh(); }, 'action');
        flip.dataset.flip = '';
        stage.append(flip);
        if (focusCard) {
          flip.focus({ preventScroll: true });
          focusCard = false;
        }
        return;
      }
      body.append(group('flash-back', muted('Ответ'), draw(card.back)));
      const ratings = group('ratings');
      ['Снова', 'Трудно', 'Хорошо', 'Легко'].forEach((label, i) => {
        const b = action(label, async () => {
          if (busy) return;
          busy = subject.disabled = picker.disabled = anki.disabled = true;
          for (const other of ratings.children) other.disabled = true;
          try {
            const result = await api('/api/study-digest/review',
              { id: card.id, version: card.version, rating: i + 1 });
            if (signal.aborted) return;
            timeOffset = Date.parse(result.now) - Date.now();
            for (const item of notes) for (const row of item.cards) if (row.id === card.id) Object.assign(row, result);
            answered++;
            current = null;
            focusCard = true;
            revealed = false;
          } catch (error) {
            if (signal.aborted) return;
            failure = error.message || 'Не удалось сохранить оценку. Обнови колоду.';
          } finally {
            busy = subject.disabled = picker.disabled = false;
            refresh();
          }
        });
        b.append(el('span', '', duration(card.intervals[i])));
        ratings.append(b);
      });
      stage.append(ratings);
    }
    function shortcut(event) {
      if (!dlg.open || event.target === anki || event.target.closest('select, input, textarea') || event.repeat ||
          event.altKey || event.ctrlKey || event.metaKey) return;
      const button = event.code === 'Space' ? stage.querySelector('[data-flip]') :
        /^[1-4]$/.test(event.key) ? stage.querySelector('.lr-ratings')?.children[Number(event.key) - 1] : null;
      if (button && !busy) { event.preventDefault(); button.click(); }
    }
    // Flipping replaces the focused button, so subsequent number keys may target the document.
    document.addEventListener('keydown', shortcut, { signal });
    dlg.addEventListener('close', () => {
      document.removeEventListener('keydown', shortcut);
      clearTimeout(wake);
      if (listener === refresh) listener = null;
    }, { once: true });
    listener = refresh;
    refresh();
    if (!loading && !timer) void load();
  }
  return { load, open, get notes() { return notes; }, get pending() { return pending; },
    get label() { return failure || message || 'Разбор материалов…'; }, get error() { return failure; } };
}
