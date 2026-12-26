// Read tokens from Marked. Never inject HTML produced by Markdown or by a note.
let parser;
function lexer() {
  if (parser) return parser;
  parser = new window.marked.Marked();
  parser.use({ extensions: [
    {
      name: 'studyMath', level: 'inline',
      start(src) { return src.search(/\$|\\\(|\\\[/); },
      tokenizer(src) {
        const match = /^(?:\$\$([\s\S]{1,2048}?)\$\$|\$([^\n$]{1,2048}?)\$|\\\(([\s\S]{1,2048}?)\\\)|\\\[([\s\S]{1,2048}?)\\\])/.exec(src);
        if (match) return { type: 'studyMath', raw: match[0], text: match.slice(1).find(Boolean),
          display: !!(match[1] || match[4]) };
      },
    },
    {
      name: 'studyLink', level: 'inline',
      start(src) { return src.indexOf('[['); },
      tokenizer(src) {
        const match = /^\[\[([^\[\]\n]{1,180})]]/.exec(src);
        if (match) return { type: 'studyLink', raw: match[0], text: match[1] };
      },
    },
  ] });
  return parser;
}

export function renderMarkup(container, text, lookup) {
  function write(parent, tag, content) {
    const target = document.createElement(tag);
    if (content) target.textContent = content;
    parent.append(target);
    return target;
  }
  function draw(parent, tokens, depth = 0) {
    if (depth > 24) { parent.append('…'); return; }
    for (const token of tokens) {
      const type = token.type;
      if (type === 'space' || type === 'def') continue;
      if (type === 'br' || type === 'hr') { write(parent, type); continue; }
      if (type === 'code' || type === 'codespan') {
        write(type === 'code' ? write(parent, 'pre') : parent, 'code', token.text);
        continue;
      }
      if (type === 'studyLink') {
        const open = lookup?.(token.text);
        if (open) {
          const link = write(parent, 'button', token.text);
          link.type = 'button';
          link.addEventListener('click', open);
        } else write(parent, 'span', token.raw).className = 'md-unresolved';
        continue;
      }
      if (type === 'studyMath') {
        const formula = write(parent, 'span');
        formula.className = token.display ? 'md-display' : 'md-inline';
        try {
          window.katex.render(token.text, formula, { displayMode: token.display, output: 'mathml',
            throwOnError: true, trust: false, strict: 'error', maxSize: 10, maxExpand: 300 });
        } catch { formula.textContent = token.raw; formula.classList.add('md-invalid'); }
        continue;
      }
      if (type === 'list') {
        const list = write(parent, token.ordered ? 'ol' : 'ul');
        if (token.ordered && token.start > 1) list.start = token.start;
        for (const item of token.items) {
          const li = write(list, 'li');
          if (item.task) li.append(item.checked ? '☑ ' : '☐ ');
          draw(li, item.tokens, depth + 1);
        }
        continue;
      }
      if (type === 'table') {
        const wrap = write(parent, 'div');
        wrap.className = 'md-table';
        const table = write(wrap, 'table');
        for (const [i, cells] of [token.header, ...token.rows].entries()) {
          const line = write(table, 'tr');
          for (const cell of cells) draw(write(line, i === 0 ? 'th' : 'td'), cell.tokens, depth + 1);
        }
        continue;
      }
      if (type === 'link') {
        let link = parent;
        try {
          const url = new URL(token.href);
          if (url.protocol === 'https:' && url.hostname && !url.username && !url.password) {
            link = write(parent, 'a');
            link.href = url.href;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
          }
        } catch { /* Invalid and relative links are rendered as ordinary text. */ }
        draw(link, token.tokens, depth + 1);
        continue;
      }
      const tag = ({ heading: 'h' + Math.min(6, token.depth + 1), strong: 'strong', em: 'em',
        del: 'del', blockquote: 'blockquote', paragraph: 'p' })[type];
      const target = tag ? write(parent, tag) : parent;
      if (token.tokens && type !== 'image') draw(target, token.tokens, depth + 1);
      else target.append(document.createTextNode(token.text ?? token.raw ?? ''));
    }
  }
  container.classList.add('desk-markdown');
  container.replaceChildren();
  try { draw(container, lexer().lexer(text)); }
  catch { container.textContent = text; }
}
