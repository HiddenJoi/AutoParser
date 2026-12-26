// Positions live in graph space. Only the camera changes when panning or zooming.
const tau = Math.PI * 2;
const goldenAngle = Math.PI * (3 - Math.sqrt(5));
const clamp = (x, min, max) => Math.min(max, Math.max(min, x));

function seed(nodes) {
  // Start adjacent nodes together so separate components don't become tangled
  // during the first few frames. Use stable ordering instead of fresh random jitter.
  const seen = new Set();
  const clusters = [];
  for (const root of nodes) {
    if (seen.has(root)) continue;
    const queue = [root];
    seen.add(root);
    for (const node of queue) {
      for (const other of node.near) {
        if (!seen.has(other)) { seen.add(other); queue.push(other); }
      }
    }
    clusters.push(queue);
  }
  clusters.sort((a, b) => b.length - a.length);
  const spread = 67 * Math.sqrt(nodes.length / clusters.length);
  clusters.forEach((cluster, i) => {
    const radius = spread * Math.sqrt(i);
    const x = radius * Math.cos(i * goldenAngle);
    const y = radius * Math.sin(i * goldenAngle);
    cluster.forEach((node, j) => {
      node.x = x + 61 * Math.sqrt(j) * Math.cos(j * goldenAngle + i);
      node.y = y + 61 * Math.sqrt(j) * Math.sin(j * goldenAngle + i);
      node.vx = node.vy = 0;
    });
  });
}

// Barnes–Hut: distant groups repel as one mass. The depth limit also handles
// multiple nodes dropped on precisely the same point.
function partition(nodes, depth = 0) {
  let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity, x = 0, y = 0;
  for (const p of nodes) {
    left = Math.min(left, p.x);
    top = Math.min(top, p.y);
    right = Math.max(right, p.x);
    bottom = Math.max(bottom, p.y);
    x += p.x;
    y += p.y;
  }
  const span = Math.max(right - left, bottom - top);
  if (nodes.length <= 6 || depth >= 18 || span < .001) return { nodes };
  const quadrants = [[], [], [], []];
  for (const p of nodes) {
    const i = Number(p.x * 2 > left + right) + 2 * Number(p.y * 2 > top + bottom);
    quadrants[i].push(p);
  }
  return { x: x / nodes.length, y: y / nodes.length, mass: nodes.length, limit: span * span * 2.1,
    children: quadrants.filter(q => q.length).map(q => partition(q, depth + 1)) };
}

function repel(p, tree, force) {
  if (tree.nodes) {
    for (const other of tree.nodes) {
      if (p === other) continue;
      const x = p.x - other.x || (p.id < other.id ? -.01 : .01);
      const y = p.y - other.y;
      const f = force / Math.max(100, x*x + y*y);
      p.vx += x * f;
      p.vy += y * f;
    }
  } else {
    const x = p.x - tree.x, y = p.y - tree.y;
    const d = x*x + y*y;
    if (d > tree.limit) {
      const f = force * tree.mass / Math.max(100, d);
      p.vx += x * f;
      p.vy += y * f;
    } else for (const child of tree.children) repel(p, child, force);
  }
}

function tick(nodes, links, held, aspect, settings, heat) {
  const tree = nodes.length > 100 ? partition(nodes) : { nodes };
  const gravity = settings.center * .00039;
  for (const p of nodes) {
    repel(p, tree, 3.7 * settings.repulsion);
    const weight = p.near.size ? gravity : gravity * 1.22;
    p.vx -= p.x * weight / aspect;
    p.vy -= p.y * weight * aspect;
    const step = settings.steps?.get(p.key);
    if (step) {
      const along = (step.n - (settings.steps.size + 1) / 2) * settings.distance * 1.6;
      p.vx += .28 * ((aspect >= 1 ? along : 0) - p.x);
      p.vy += .28 * ((aspect >= 1 ? 0 : along) - p.y);
    }
  }
  for (const { a, b } of links) {
    const dx = a.x - b.x, dy = a.y - b.y;
    const len = Math.hypot(dx, dy) || .01;
    const strength = .0016 * settings.pull / Math.sqrt(Math.min(a.near.size, b.near.size));
    const f = strength * (1 - settings.distance * 1.20 / len);
    const balance = a.near.size / (a.near.size + b.near.size);
    a.vx -= dx * f * (1 - balance);
    a.vy -= dy * f * (1 - balance);
    b.vx += dx * f * balance;
    b.vy += dy * f * balance;
  }
  for (const p of nodes) {
    if (held === p) { p.vx = p.vy = 0; continue; }
    const limit = 34 * heat;
    p.x += clamp(p.vx *= .61, -limit, limit) * heat;
    p.y += clamp(p.vy *= .61, -limit, limit) * heat;
  }
}

const courseColors = ['#b597eb', '#75b9c9', '#eda677', '#94c9a1', '#d785a5', '#859ce2', '#d5ba68'];
function palette() {
  const css = getComputedStyle(document.documentElement);
  const color = key => css.getPropertyValue('--' + key).trim();
  const light = document.documentElement.dataset.theme === 'light';
  return { text: color('text'), bg: color('background'), accent: color('accent'),
    node: light ? '#676671' : '#c4c3cd', isolated: light ? '#797783' : '#888891',
    edge: light ? '#bcbac4' : '#595961', ai: light ? '#b6a0d4' : '#62526e',
    caption: light ? '#55525c' : '#b4b3bd', ready: light ? '#147758' : '#7ccbad',
    practice: light ? '#865005' : '#e1b572' };
}

export function graphScene(host, ctx, ui, callbacks) {
  const { signal } = ctx;
  const { el, tool, muted, group } = ui;
  const canvas = el('canvas');
  canvas.tabIndex = 0;
  canvas.setAttribute('role', 'group');
  canvas.setAttribute('aria-label', 'Карта связей');
  canvas.setAttribute('aria-description', 'Стрелки для движения, плюс и минус для масштаба. Page Up и Page Down выбирают узел. Пробел открывает свойства, Enter открывает запись.');
  const pen = canvas.getContext('2d');
  const hint = muted('');
  hint.classList.add('lr-hover');
  hint.setAttribute('role', 'status');
  const zoomIn = tool('+', 'Увеличить', () => zoom(1.2));
  const zoomOut = tool('−', 'Уменьшить', () => zoom(1 / 1.2));
  const reset = tool('', 'Вернуть к центру', center);
  reset.append(ctx.icon('focus'));
  const zoomTools = group('zoom', zoomIn, zoomOut, reset);
  host.append(canvas, hint, zoomTools);

  let width = 0, height = 0, dpr = 1, nodes = [], links = [], lookup = new Map(), selected;
  let colors = palette(), frame = 0, heat = 0, autoFit = true, unit = 1;
  let cx = 0, cy = 0, scale = 1, hover = null, keyboard = null, drag = null, pinch = null;
  let settings = {}, labels = [], dirtyLayout = false, courses = new Map(), anchor;
  const pointers = new Map();
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const draw = () => { if (!frame && !signal.aborted) frame = requestAnimationFrame(render); };
  function fit() {
    if (!nodes.length || !width || !height) return;
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (const p of nodes) {
      x0 = Math.min(x0, p.x); x1 = Math.max(x1, p.x);
      y0 = Math.min(y0, p.y); y1 = Math.max(y1, p.y);
    }
    const w = Math.max(width * .62, width - 190);
    const h = Math.max(height * .55, height - 185);
    cx = anchor?.x ?? (x0 + x1) / 2;
    cy = anchor?.y ?? (y0 + y1) / 2;
    unit = Math.min(w / Math.max(1, 2 * (x1 - cx), 2 * (cx - x0)),
      h / Math.max(1, 2 * (y1 - cy), 2 * (cy - y0)), 1.65);
    scale = unit;
  }
  function center() {
    autoFit = true;
    fit();
    draw();
  }
  function zoom(factor, x = width / 2, y = height / 2) {
    autoFit = false;
    const next = clamp(scale * factor, unit * .2, Math.max(unit * 8, 3));
    cx += (x - width / 2) * (1 / scale - 1 / next);
    cy += (y - height / 2) * (1 / scale - 1 / next);
    scale = next;
    hover = null;
    draw();
  }
  function resize() {
    width = Math.max(1, host.clientWidth);
    height = Math.max(1, host.clientHeight);
    dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    pen.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (autoFit) { heat = Math.max(heat, .97); fit(); }
    draw();
  }
  function place(p) {
    p.sx = width / 2 + (p.x - cx) * scale;
    p.sy = height / 2 + (p.y - cy) * scale;
    const radius = 4.3 + Math.min(Math.sqrt(p.near.size) * 2.45, 10.5);
    p.step = settings.steps?.get(p.key);
    p.radius = p.step ? clamp(16 * Math.sqrt(scale), 11, 25) : radius * settings.size / 100 * clamp(Math.sqrt(scale), .24, 2.3);
  }
  function nodeColor(p) {
    if (p.data.kind === 'tag') return colors.ready;
    if (settings.colors === 'course') return courses.get(p.data.course) || colors.node;
    if (settings.colors === 'level' && colors[p.data.mastery]) return colors[p.data.mastery];
    if (settings.colors !== 'mono' && ['topic', 'digest'].includes(p.data.kind)) return colors.accent;
    return p.near.size ? colors.node : colors.isolated;
  }
  function circle(p, radius, color) {
    pen.beginPath();
    pen.arc(p.sx, p.sy, radius, 0, tau);
    pen.fillStyle = color;
    pen.fill();
  }
  function edgeLine(edge, emphasis) {
    const { a, b } = edge;
    if (Math.max(a.sx, b.sx) < 0 || Math.min(a.sx, b.sx) > width ||
        Math.max(a.sy, b.sy) < 0 || Math.min(a.sy, b.sy) > height) return;
    const path = settings.steps && edge.directed;
    if (path) emphasis = true;
    pen.lineWidth = path ? 2.8 : settings.thickness / 100 * (emphasis ? 1.6 : 1);
    pen.strokeStyle = emphasis ? colors.accent : edge.ai ? colors.ai : colors.edge;
    if (edge.ai && (emphasis || settings.steps)) pen.setLineDash([4, 4]);
    pen.beginPath();
    pen.moveTo(a.sx, a.sy);
    pen.lineTo(b.sx, b.sy);
    pen.stroke();
    if (edge.ai && (emphasis || settings.steps)) pen.setLineDash([]);
    if (edge.directed && settings.arrows) {
      const angle = Math.atan2(b.sy - a.sy, b.sx - a.sx);
      const dx = Math.cos(angle), dy = Math.sin(angle);
      const x = b.sx - (b.radius + 3) * dx, y = b.sy - (b.radius + 3) * dy;
      pen.beginPath();
      pen.moveTo(x - dx * 6 + dy * 3, y - dy * 6 - dx * 3);
      pen.lineTo(x, y);
      pen.lineTo(x - dx * 6 - dy * 3, y - dy * 6 + dx * 3);
      pen.stroke();
    }
  }

  // Reserve circles and the best labels first. Never squeeze or wrap a title
  // into another node; zooming in reveals the names omitted at overview scale.
  function captions(visible, focus) {
    labels = [];
    const size = Math.round(clamp(13.5 * scale ** .13, 12, 17) * 2) / 2;
    const font = '450 ' + size.toFixed(1) + 'px "Source Sans 3", "Segoe UI", sans-serif';
    pen.font = font;
    pen.textAlign = 'center';
    pen.textBaseline = 'middle';
    pen.lineJoin = 'round';
    pen.lineWidth = 3.2;
    pen.strokeStyle = colors.bg;
    const cells = new Map();
    function occupy(l, t, r, b, reserve) {
      for (let x = Math.floor(l / 85); x <= Math.floor(r / 85); x++) {
        for (let y = Math.floor(t / 30); y <= Math.floor(b / 30); y++) {
          const key = x * 65536 + y;
          const rows = cells.get(key);
          if (reserve) {
            if (!rows) cells.set(key, [[l, t, r, b]]);
            else rows.push([l, t, r, b]);
          } else if (rows?.some(box => l < box[2] && r > box[0] && t < box[3] && b > box[1])) return true;
        }
      }
      return false;
    }
    for (const p of visible) {
      const r = p.radius + 2;
      occupy(p.sx - r, p.sy - r, p.sx + r, p.sy + r, true);
    }
    const limit = Math.round(Math.min(290, width * .45, (width < 560 ? 112 : 248) * clamp(scale ** .3, .85, 2)));
    const threshold = settings.fade / 150;
    const priority = focus ? [focus, ...focus.near] : [];
    if (settings.steps) priority.push(...visible.filter(node => node.step));
    const first = new Set(priority);
    for (const p of [...priority, ...visible]) {
      const highlighted = p === focus;
      const close = first.has(p);
      if (p.sx < 0 || p.sx > width || p.sy < 0 || p.sy > height || p.labelled) continue;
      p.labelled = true;
      const alpha = close ? 1 : clamp((Math.sqrt(scale) + Math.min(.38, p.near.size * .055) - threshold) * 4, 0, 1);
      if (!alpha || (!close && labels.length > 330)) continue;
      const max = highlighted ? Math.min(width - 18, 360) : limit;
      if (p.font !== font || p.max !== max) {
        p.font = font;
        p.max = max;
        p.label = p.title;
        if (pen.measureText(p.label).width > max) {
          let l = 0, r = p.title.length;
          while (l + 1 < r) {
            const m = (l + r) >> 1;
            if (pen.measureText(p.title.slice(0, m) + '…').width <= max) l = m;
            else r = m;
          }
          p.label = p.title.slice(0, l).trimEnd() + '…';
        }
        p.w = pen.measureText(p.label).width;
      }
      const half = p.w / 2 + 5;
      const x = clamp(p.sx, half + 4, width - half - 4);
      const dy = p.radius + size / 2 + 5;
      for (const y of [p.sy + dy, p.sy - dy]) {
        const rect = [x - half, y - size * .65, x + half, y + size * .65];
        if (rect[1] < 2 || rect[3] > height - 2 || (!highlighted && occupy(...rect, false))) continue;
        occupy(...rect, true);
        labels.push({ p, rect });
        pen.globalAlpha = alpha * (focus && !close ? .22 : 1);
        pen.fillStyle = p.step ? p.step.complete ? colors.ready : colors.accent : highlighted ? colors.accent : close ? colors.text : colors.caption;
        pen.strokeText(p.label, x, y);
        pen.fillText(p.label, x, y);
        break;
      }
    }
    pen.globalAlpha = 1;
  }
  function render() {
    frame = 0;
    if (signal.aborted) return;
    if (heat > 0 && nodes.length) {
      const steps = dirtyLayout ? (nodes.length <= 120 ? 42 : 5) : (nodes.length <= 240 ? 2 : 1);
      const aspect = clamp((width / height) ** .68, .46, 2.1);
      const held = drag?.moved && drag.p ? drag.p : anchor;
      for (let i = 0; i < steps; i++) tick(nodes, links, held, aspect, settings, heat);
      dirtyLayout = false;
      if (autoFit) fit();
      heat *= nodes.length > 500 ? .92 : .95;
      if (heat < .04 || (reduced.matches && !drag && nodes.length <= 120)) heat = 0;
      else draw();
    }
    pen.clearRect(0, 0, width, height);
    const focus = hover || keyboard || lookup.get(selected);
    const name = hover || keyboard ? lrName(hover || keyboard) : '';
    if (hint.textContent !== name) hint.textContent = name;
    const visible = [];
    for (const p of nodes) {
      place(p);
      p.labelled = false;
      if (p.sx > -45 && p.sx < width + 45 && p.sy > -45 && p.sy < height + 45) visible.push(p);
    }
    pen.globalAlpha = focus ? .22 : 1;
    for (const edge of links) if (edge.a !== focus && edge.b !== focus) edgeLine(edge, false);
    pen.globalAlpha = 1;
    if (focus) for (const edge of focus.links) edgeLine(edge, true);
    for (const p of visible) {
      if (focus && !focus.near.has(p) && p !== focus) pen.globalAlpha = .26;
      if (p === focus) {
        pen.globalAlpha = .18;
        circle(p, p.radius + 6, colors.accent);
        pen.globalAlpha = 1;
      }
      if (p.step) {
        const color = p.step.complete ? colors.ready : colors.accent;
        pen.globalAlpha = 1;
        if (p.step.active) {
          circle(p, p.radius + 5, color);
          circle(p, p.radius + 3, colors.bg);
        }
        circle(p, p.radius, color);
        pen.font = '720 ' + Math.round(p.radius * (p.step.n >= 100 ? .75 : 1.12)) + 'px "Source Sans 3", sans-serif';
        pen.textAlign = 'center';
        pen.textBaseline = 'middle';
        pen.fillStyle = colors.bg;
        pen.fillText(p.step.complete ? '✓' : p.step.n, p.sx, p.sy + 1);
      } else circle(p, p.radius, p === focus ? colors.accent : nodeColor(p));
      pen.globalAlpha = 1;
    }
    captions(visible, focus);
    canvas.dataset.zoom = String(Math.round(100 * scale / unit));
  }
  function lrName(p) {
    return p.title + ' · Связей ' + p.near.size + (p.data.kind === 'tag' ? ' · Показать записи' : '');
  }
  function hit(x, y, touch = false) {
    let best, nearest = Infinity;
    for (const p of nodes) {
      const dx = x - p.sx, dy = y - p.sy, d = dx*dx + dy*dy;
      if (d < nearest && d < Math.max(touch ? 20 : 10, p.radius + 4) ** 2) {
        best = p;
        nearest = d;
      }
    }
    if (best) return best;
    return labels.find(({ rect: [l, t, r, b] }) => x >= l && x <= r && y >= t && y <= b)?.p;
  }
  function point(event) {
    const rect = canvas.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }
  function fingers() {
    const [a, b] = pointers.values();
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, len: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)) };
  }
  canvas.addEventListener('wheel', event => {
    event.preventDefault();
    const { x, y } = point(event);
    const delta = event.deltaY * (event.deltaMode ? 22 : 1);
    zoom(Math.exp(clamp(-delta * .0019, -.42, .42)), x, y);
  }, { passive: false });
  canvas.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    keyboard = null;
    const pos = point(event);
    pointers.set(event.pointerId, pos);
    canvas.setPointerCapture(event.pointerId);
    if (pointers.size > 1) {
      pinch = fingers();
      drag = null;
      hover = null;
      return;
    }
    const p = hit(pos.x, pos.y, event.pointerType !== 'mouse');
    drag = { ...pos, p, cx, cy, px: p?.x, py: p?.y, start: event.timeStamp };
    hover = p;
    draw();
  });
  canvas.addEventListener('pointermove', event => {
    const pos = point(event);
    if (pointers.has(event.pointerId)) pointers.set(event.pointerId, pos);
    if (pinch && pointers.size > 1) {
      const next = fingers();
      zoom(next.len / pinch.len, pinch.x, pinch.y);
      cx += (pinch.x - next.x) / scale;
      cy += (pinch.y - next.y) / scale;
      pinch = next;
    } else if (drag && pointers.has(event.pointerId)) {
      const dx = pos.x - drag.x, dy = pos.y - drag.y;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
      drag.moved = true;
      autoFit = false;
      if (drag.p) {
        drag.p.x = drag.px + dx / scale;
        drag.p.y = drag.py + dy / scale;
        heat = .65;
      } else {
        cx = drag.cx - dx / scale;
        cy = drag.cy - dy / scale;
      }
      draw();
    } else if (!pointers.size && event.pointerType === 'mouse') {
      const p = hit(pos.x, pos.y);
      if (hover === p && !keyboard) return;
      hover = p;
      keyboard = null;
      canvas.classList.toggle('lr-hit', !!p);
      draw();
    }
  });
  function release(event) {
    if (!pointers.delete(event.pointerId)) return;
    const clicked = drag;
    if (pointers.size < 2) pinch = null;
    drag = null;
    hover = null;
    draw();
    if (event.type !== 'pointerup' || !clicked || clicked.moved) return;
    if (clicked.p) {
      const inspect = event.shiftKey || event.timeStamp - clicked.start > 470;
      callbacks.select(clicked.p.key, inspect);
    } else callbacks.close();
  }
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) canvas.addEventListener(type, release);
  canvas.addEventListener('pointerleave', () => { if (!drag) { hover = null; draw(); } });
  canvas.addEventListener('contextmenu', event => {
    event.preventDefault();
    const { x, y } = point(event);
    const p = hit(x, y, true);
    if (p) { drag = null; callbacks.select(p.key, true); }
  });
  canvas.addEventListener('blur', () => { keyboard = null; draw(); });
  canvas.addEventListener('keydown', event => {
    const dirs = { ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
    const delta = dirs[event.key];
    if (event.key === '+' || event.key === '=') zoom(1.2);
    else if (event.key === '-') zoom(1 / 1.2);
    else if (event.key === 'Home') center();
    else if (delta) {
      autoFit = false;
      const speed = (event.shiftKey ? 100 : 32) / scale;
      cx -= delta[0] * speed;
      cy -= delta[1] * speed;
    } else if (nodes.length && ['PageDown', 'PageUp'].includes(event.key)) {
      const sign = event.key === 'PageDown' ? 1 : -1;
      const pos = keyboard ? nodes.indexOf(keyboard) + sign : sign > 0 ? 0 : -1;
      keyboard = nodes[(pos + nodes.length) % nodes.length];
      hover = null;
      reveal(keyboard);
    } else if (nodes.length && ['Enter', ' '].includes(event.key)) {
      callbacks.select((keyboard || hover || lookup.get(selected) || nodes[0]).key, event.key === ' ');
    } else return;
    event.preventDefault();
    draw();
  });

  function reveal(p) {
    if (!p) return;
    place(p);
    if (p.sx < 60 || p.sx > width - 65 || p.sy < 70 || p.sy > height - 65) {
      autoFit = false;
      cx = p.x;
      cy = p.y;
    }
  }
  const observer = new ResizeObserver(resize);
  observer.observe(host);
  const theme = new MutationObserver(() => { colors = palette(); draw(); });
  theme.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  document.fonts.ready.then(() => { for (const p of nodes) p.font = null; draw(); });
  signal.addEventListener('abort', () => {
    cancelAnimationFrame(frame);
    observer.disconnect();
    theme.disconnect();
  }, { once: true });
  resize();
  function update(records, edges, active, prefs, paletteOrder, local) {
    selected = active;
    const physics = ['distance', 'repulsion', 'center', 'pull'].some(key => prefs[key] !== settings[key]);
    settings = { ...prefs };
    if (physics) { heat = 1; autoFit = true; }
    courses = new Map(paletteOrder.map((course, i) => [course, courseColors[i % courseColors.length]]));
    const same = anchor?.key === (local ? active || undefined : undefined)
      && records.length === lookup.size && records.every(row => lookup.get(row.key)?.data === row.data)
      && edges.length === links.length && edges.every((link, i) => links[i].source === link);
    if (!same) {
      hover = keyboard = drag = null;
      nodes = records.map(({ data, key }, id) => ({ data, key, id, near: new Set(), links: [],
        title: data.title.replace(/\s+/g, ' ').trim() }));
      lookup = new Map(nodes.map(p => [p.key, p]));
      links = edges.map(source => {
        const a = lookup.get(source.a), b = lookup.get(source.b);
        const link = { a, b, source, ai: !!source.ai, directed: source.directed };
        a.near.add(b);
        b.near.add(a);
        a.links.push(link);
        b.links.push(link);
        return link;
      });
      nodes.sort((a, b) => b.near.size - a.near.size);
      anchor = local ? lookup.get(active) : undefined;
      if (anchor) nodes.unshift(...nodes.splice(nodes.indexOf(anchor), 1));
      seed(nodes);
      if (settings.steps) {
        for (const p of nodes) {
          const step = settings.steps.get(p.key);
          if (!step) continue;
          p.x = (step.n - (settings.steps.size + 1) / 2) * settings.distance * 1.6;
          p.y = 0;
          const refs = [...p.near].filter(row => !settings.steps.has(row.key));
          const angle = p.x < 0 ? Math.PI : 0;
          refs.forEach((ref, i) => {
            const arc = angle + (i - (refs.length - 1) / 2) * tau / (refs.length + 1.4);
            ref.x = p.x + 120 * Math.cos(arc);
            ref.y = p.y + 120 * Math.sin(arc);
          });
        }
      }
      canvas.dataset.nodes = String(nodes.length);
      canvas.dataset.edges = String(links.length);
      canvas.dataset.inferred = String(links.filter(edge => edge.ai).length);
      dirtyLayout = true;
      heat = 1;
      center();
    } else if (active) reveal(lookup.get(selected));
    draw();
  }
  return { update, center, canvas };
}
