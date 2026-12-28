/* Local measured-data plots. No remote resources or chart dependencies. */
(() => {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const ink = '#253a54', text = '#526783', grid = '#e6edf5';
  const palette = ['#1664d9', '#129184', '#8658c9', '#c57715'];
  const heat = ['342b78', '3063a0', '168a9a', '4ebd9b', 'e6e876'].map(hex =>
    [0, 2, 4].map(i => parseInt(hex.slice(i, i + 2), 16)));
  let sequence = 0;
  const clamp = (value, low, high) => Math.max(low, Math.min(high, value));
  const finite = Number.isFinite;
  function el(parent, name, attrs = {}, value) {
    const node = document.createElementNS(NS, name);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (value !== undefined) node.textContent = value;
    if (parent) parent.appendChild(node);
    return node;
  }
  function caption(g, x, y, value, attrs = {}) {
    return el(g, 'text', {x, y, fill: text, 'text-anchor': 'middle', ...attrs}, value);
  }
  function stroke(g, x1, y1, x2, y2, color, attrs = {}) {
    return el(g, 'line', {x1, x2, y1, y2, stroke: color, ...attrs});
  }
  function pointColor(f) {
    const v = clamp(f, 0, 1) * (heat.length - 1), i = Math.min(heat.length - 2, Math.floor(v));
    const rgb = heat[i].map((n, k) => Math.round(n + (v - i) * (heat[i + 1][k] - n)));
    return 'rgb(' + rgb.join(',') + ')';
  }
  function short(v) {
    if (!v) return '0';
    if (Math.abs(v) < .0001) return v.toExponential(1);
    return (+v.toPrecision(5)).toLocaleString('en-US', {maximumFractionDigits: 7});
  }
  function steps(a, b, count, integers = false) {
    if (b <= a) return [a];
    const target = (b - a) / count, base = 10 ** Math.floor(Math.log10(target));
    const step = Math.max(integers ? 1 : 0,
      base * [1, 2, 2.5, 5, 10].find(k => k * base >= target - 1e-12));
    const ticks = [];
    for (let i = Math.ceil(a / step - 1e-8); i <= b / step + 1e-8 && ticks.length < 30; ++i) {
      const t = +(i * step).toPrecision(10);
      if (!integers || Number.isInteger(t)) ticks.push(t);
    }
    return ticks.length ? ticks : [a, b];
  }
  function axes(svg, box, xs, ys, xName, yName, guides = true) {
    const {l, r, t, b, w, h} = box;
    for (const [x, value] of xs) {
      if (guides) stroke(svg, x, t, x, b, grid);
      caption(svg, x, b + 17, value);
    }
    for (const [y, value] of ys) {
      if (guides) stroke(svg, l, y, r, y, grid);
      caption(svg, l - 7, y + 3.8, value, {'text-anchor': 'end'});
    }
    stroke(svg, l, b, r, b, '#cdd9e7');
    stroke(svg, l, t, l, b, '#cdd9e7');
    caption(svg, (l + r) / 2, h - 5, xName, {fill: ink, 'font-size': 12});
    const mid = (b + t) / 2;
    caption(svg, 12, mid, yName, {fill: ink, 'font-size': 12, transform: 'rotate(-90 12 ' + mid + ')'});
  }
  function tip(parent, w, h, x, y, lines) {
    const g = el(parent, 'g', {'pointer-events': 'none'});
    const bg = el(g, 'rect', {rx: 6, fill: '#102943', opacity: .97});
    const height = 13 + 18 * lines.length;
    let width = 86;
    lines.forEach((line, i) => {
      const t = caption(g, 10, 19 + 18 * i, line, {'font-size': 11.5, 'font-weight': i ? 400 : 600,
        fill: i ? '#e4edf7' : '#ffffff', 'text-anchor': 'start'});
      const len = t.getComputedTextLength();
      width = Math.max(width, Math.ceil(len) + 20);
      if (len > w - 32) {
        t.setAttribute('textLength', w - 32);
        t.setAttribute('lengthAdjust', 'spacingAndGlyphs');
      }
    });
    width = Math.min(width, w - 12);
    bg.setAttribute('width', width);
    bg.setAttribute('height', height);
    const x0 = clamp(x + width + 18 > w ? x - width - 12 : x + 12, 6, w - width - 6);
    const y0 = clamp(y - height / 2, 4, h - height - 4);
    g.setAttribute('transform', 'translate(' + x0 + ' ' + y0 + ')');
  }

  // A single observer serves all views. Drop detached plots, even when a parent
  // replaces its entire page without first asking each chart to unmount.
  const charts = new Map();
  function draw(host) {
    const c = charts.get(host);
    if (!c) return;
    const w = host.clientWidth, h = host.clientHeight;
    if (w < 60 || h < 60 || (w === c.w && h === c.h)) return;
    c.w = w; c.h = h;
    const svg = el(null, 'svg', {width: '100%', height: '100%', viewBox: [0, 0, w, h].join(' '),
      role: 'img', tabindex: 0, 'font-family': 'inherit', 'font-size': 11, 'aria-label': c.title});
    svg.style.display = 'block';
    svg.style.background = '#fff';
    svg.style.fontVariantNumeric = 'tabular-nums';
    host.replaceChildren(svg);
    c.svg = svg;
    c.render(svg, w, h);
  }
  const observer = new ResizeObserver(entries => entries.forEach(({target}) => draw(target)));
  const cleanup = new MutationObserver(() => {
    for (const [host, state] of charts) {
      if (!host.isConnected || (state.svg && state.svg.parentNode !== host)) {
        observer.unobserve(host);
        charts.delete(host);
      }
    }
  });
  cleanup.observe(document.documentElement, {childList: true, subtree: true});
  function mount(host, title, render) {
    if (!host) return;
    charts.set(host, {render, title});
    observer.observe(host);
    draw(host);
  }
  function nearest(x, target) {
    let a = 0, b = x.length - 1;
    while (a < b) {
      const mid = (a + b) >>> 1;
      if (x[mid] < target) a = mid + 1;
      else b = mid;
    }
    return a > 0 && target - x[a - 1] < x[a] - target ? a - 1 : a;
  }
  // Mark visually prominent measured maxima only. No peak fitting or classifier inputs.
  function markPeaks(g, s, X, Y, box) {
    const {x, y, color} = s;
    if (y.length < 30) return;
    const spectrometer = x[0] <= 330 && x.at(-1) >= 3200;
    const smooth = y.map((v, i) => (y[i - 1] + 2 * v + y[i + 1]) / 4);
    const changes = smooth.slice(2, -1).map((v, i) => Math.abs(v - smooth[i + 1])).sort((a,b) => a - b);
    const noise = changes[changes.length >> 1], peaks = [];
    const radius = clamp(Math.round(y.length / 36), 6, 60);
    for (let i = 3; i < y.length - 3; i++) {
      if (!(smooth[i] > smooth[i - 1] && smooth[i] >= smooth[i + 1])) continue;
      const shoulder = Math.max(Math.min(...smooth.slice(Math.max(1, i - radius), i)),
        Math.min(...smooth.slice(i + 1, Math.min(smooth.length - 1, i + radius + 1))));
      const score = smooth[i] - shoulder;
      if (!(score > noise * 10)) continue;
      let p = i;
      for (let j = i - 2; j <= i + 2; j++) if (y[j] > y[p]) p = j;
      if (spectrometer && (x[p] < 330 || x[p] > 3200)) continue;
      peaks.push({score, p});
    }
    const positions = [];
    for (const {p} of peaks.sort((a,b) => b.score - a.score)) {
      const px = X(x[p]), py = Y(y[p]), tx = clamp(px, box.l + 23, box.r - 23);
      if (!finite(py) || positions.some(a => Math.abs(tx - a) < 60)) continue;
      const ty = Math.max(14, py - 20);
      stroke(g, px, py, tx, ty + 3, color, {'stroke-opacity': .65});
      el(g, 'circle', {cx: px, cy: py, r: 3, fill: color, stroke: '#fff', 'stroke-width': 1});
      el(g, 'rect', {x: tx - 24, y: ty - 11, width: 48, height: 15, rx: 3, fill: '#fff', opacity: .92});
      caption(g, tx, ty, x[p].toFixed(1), {fill: ink, 'font-weight': 600});
      positions.push(tx);
      if (positions.length >= (box.w < 420 ? 2 : 3)) break;
    }
  }

  window.linePlot = (host, opts = {}) => {
    const {xlabel = '', ylabel = '', selected, log, fill, peaks} = opts;
    const series = (opts.series || []).map((s, n) => {
      const x = [], y = [];
      for (let i = 0; i < s.x.length && i < s.y.length; i++) {
        if (finite(s.x[i]) && finite(s.y[i]) && (!log || s.y[i] > 0)) {
          x.push(s.x[i]); y.push(s.y[i]);
        }
      }
      const color = /^(#[a-f\d]{3,8}|var\(--[\w-]+\))$/i.test(s.color) ? s.color : palette[n % palette.length];
      return {x, y, color, name: s.name || ylabel};
    }).filter(s => s.x.length);
    mount(host, ylabel + ' by ' + xlabel + '. Use arrow keys to inspect samples.', (svg,w,h) => {
      if (!series.length) return caption(svg, w / 2, h / 2, 'No readings available');
      const first = series[0], allX = series.flatMap(s => s.x), allY = series.flatMap(s => s.y);
      let low = Math.min(...allY), high = Math.max(...allY), start = Math.min(...allX), end = Math.max(...allX);
      if (start === end) {start -= 1; end += 1;}
      if (low === high && !log) {low -= .05 * (Math.abs(low) || 1); high += .05 * (Math.abs(high) || 1);}
      if (log) {
        low = Math.floor(Math.log10(low)); high = Math.ceil(Math.log10(high));
        if (low === high) {low--; high++;}
      } else {
        const padding = (high - low) * .045;
        low = low >= 0 && (fill || low < padding) ? 0 : low - padding;
        high += padding;
      }
      const integral = first.x.length <= 100 && first.x.every(Number.isInteger);
      const xt = steps(start, end, Math.max(2, Math.floor((w - 80) / (integral ? 42 : 68))), integral);
      if (integral && start === 1 && xt[0] > 1 && (xt[0] - 1) * (w - 80) / (end - start) > 23) xt.unshift(1);
      let yt = steps(low, high, Math.max(4, Math.round((h - 52) / 38)), !!log);
      const tickY = y => log ? '1e' + y : (Math.abs(y) >= 1000 ? short(y / 1000) + 'k' : short(y));
      const l = 29 + Math.max(3, ...yt.map(v => tickY(v).length)) * 6;
      const r = w - 20, t = peaks ? 24 : 12, b = h - 42;
      const X = a => l + (a - start) / (end - start) * (r - l);
      const YS = a => b - (a - low) / (high - low) * (b - t);
      const Y = a => YS(log ? Math.log10(a) : a);
      const box = {l,r,t,b,w,h};
      axes(svg, box, xt.map(v => [X(v), short(v)]), yt.map(v => [YS(v), tickY(v)]), xlabel, ylabel);
      if (!log && low < 0 && high > 0) stroke(svg, l, Y(0), r, Y(0), '#c5d1df', {'stroke-dasharray': '4 3'});
      for (const s of series) {
        const path = 'M' + s.x.map((v, i) => X(v).toFixed(2) + ',' + Y(s.y[i]).toFixed(2)).join('L');
        if (fill && s === first) {
          const id = 'raman-fade-' + (++sequence);
          const grad = el(el(svg, 'defs'), 'linearGradient', {id, x1: 0, x2: 0, y1: 0, y2: 1});
          el(grad, 'stop', {offset: '0%', 'stop-color': s.color, 'stop-opacity': .22});
          el(grad, 'stop', {offset: '100%', 'stop-color': s.color, 'stop-opacity': .025});
          const base = log ? b : Y(clamp(0, low, high));
          el(svg, 'path', {d: path + 'L' + X(s.x.at(-1)) + ',' + base + 'L' + X(s.x[0]) + ',' + base + 'Z',
            fill: 'url(#' + id + ')'});
        }
        el(svg, 'path', {d: path, fill: 'none', stroke: s.color, 'stroke-width': s.x.length > 150 ? 1.3 : 2,
          'stroke-linejoin': 'round', 'stroke-linecap': 'round'});
        if (s.x.length <= 45) s.x.forEach((v, i) => el(svg, 'circle', {
          cx: X(v), cy: Y(s.y[i]), r: 2.8, stroke: '#fff', 'stroke-width': 1, fill: s.color}));
      }
      if (peaks) markPeaks(svg, first, X, Y, box);
      if (finite(selected) && selected >= start && selected <= end) {
        stroke(svg, X(selected), t, X(selected), b, '#647e9b', {'stroke-dasharray': '4 4'});
        for (const s of series) {
          const i = nearest(s.x, selected);
          el(svg, 'circle', {cx: X(s.x[i]), cy: Y(s.y[i]), r: 4.3, fill: '#fff', stroke: s.color, 'stroke-width': 2.2});
        }
      }
      const focus = el(svg, 'g', {'pointer-events': 'none'});
      let cursor = nearest(first.x, finite(selected) ? selected : start);
      function inspect(i) {
        cursor = clamp(i, 0, first.x.length - 1);
        const value = first.x[cursor], px = X(value), py = Y(first.y[cursor]);
        focus.replaceChildren();
        stroke(focus, px, t, px, b, '#6d84a4', {'stroke-dasharray': '3 3'});
        stroke(focus, l, py, r, py, '#93a8c0', {'stroke-dasharray': '3 3', opacity: .6});
        const lines = [xlabel + '  ' + short(value)];
        for (const s of series) {
          if (value < s.x[0] || value > s.x.at(-1)) continue;
          const idx = nearest(s.x, value);
          el(focus, 'circle', {cx: X(s.x[idx]), cy: Y(s.y[idx]), r: 4, fill: s.color, stroke: '#fff', 'stroke-width': 1.3});
          lines.push(s.name + '  ' + short(s.y[idx]));
        }
        tip(focus, w, h, px, py, lines);
      }
      el(svg, 'rect', {x: l, y: t, width: r - l, height: b - t, fill: 'transparent', cursor: 'crosshair'})
        .addEventListener('pointermove', event => {
          const pos = (event.clientX - svg.getBoundingClientRect().left) * w / svg.getBoundingClientRect().width;
          inspect(nearest(first.x, start + (pos - l) / (r - l) * (end - start)));
        });
      svg.addEventListener('keydown', e => {
        if (e.key === 'Escape') focus.replaceChildren();
        if (!['Home','End','ArrowLeft','ArrowRight'].includes(e.key)) return;
        e.preventDefault();
        const step = e.shiftKey ? 10 : 1;
        inspect(e.key === 'Home' ? 0 : e.key === 'End' ? first.x.length - 1 : cursor + (e.key === 'ArrowRight' ? step : -step));
      });
      for (const ev of ['blur','pointerleave']) svg.addEventListener(ev, () => focus.replaceChildren());
    });
  };

  window.scanMap = (host, mapping, selectedPointNumber, onPointClick) => {
    const pts = (mapping.points || []).filter(p => [p.x, p.y, p.maximum].every(finite));
    mount(host, 'Maximum detector counts at measured X and Y. Diamonds denote repeat measurements. Use arrow keys and Enter to inspect a point.', (svg,w,h) => {
      if (!pts.length) return caption(svg, w / 2, h / 2, 'No stage coordinates available');
      const range = key => [Math.min(...pts.map(p => p[key])), Math.max(...pts.map(p => p[key]))];
      const [min,max] = range('maximum'), [x0,x1] = range('x'), [y0,y1] = range('y');
      const nx = mapping.nx || (x1 - x0 < .0005 ? 1 : Math.round(Math.sqrt(pts.length)));
      const ny = mapping.ny || (y1 - y0 < .0005 ? 1 : Math.round(pts.length / nx));
      let cw = Math.min((w - 65) / nx, nx === 1 ? 46 : Infinity);
      let ch = Math.min((h - 54) / ny, ny === 1 ? 46 : Infinity);
      // Keep mm at the same scale along X and Y for two-dimensional scans.
      if (nx > 1 && ny > 1 && x1 > x0 && y1 > y0) {
        const dx = (x1-x0)/(nx-1), dy = (y1-y0)/(ny-1);
        const pxPerMm = Math.min(cw/dx, ch/dy);
        cw = Math.max(1, pxPerMm*dx);
        ch = Math.max(1, pxPerMm*dy);
      }
      const l = 49 + (w - 65 - nx * cw) / 2, r = l + cw * nx;
      const t = 8 + (h - 54 - ny * ch) / 2, b = t + ch * ny;
      const X = a => nx === 1 ? (l + r) / 2 : l + cw / 2 + (a - x0) / (x1 - x0 || 1) * (r - l - cw);
      const Y = a => ny === 1 ? (t + b) / 2 : b - ch / 2 - (a - y0) / (y1 - y0 || 1) * (b - t - ch);
      const ticks = (a, z, n, fn, count) => {
        if (n === 1) return [[fn(a), a.toFixed(2)]];
        const marks = Math.abs(fn(z)-fn(a)) < 36 ? [(a+z)/2] : steps(a, z, count);
        return marks.map(v => [fn(v), v.toFixed(z - a < .05 ? 3 : 2)]);
      };
      axes(svg, {l,r,t,b,w,h:b+42}, ticks(x0,x1,nx,X,Math.max(2, Math.floor((r - l) / 39))),
        ticks(y0,y1,ny,Y,Math.max(2, Math.floor((b - t) / 31))), 'X (mm)', 'Y (mm)', false);
      el(svg, 'rect', {x:l, y:t, width:r-l, height:b-t, fill:'#edf2f8'});
      const cells = el(svg, 'g', {cursor: 'pointer'});
      const active = el(svg, 'g', {'pointer-events':'none'});
      const hover = el(svg, 'g', {'pointer-events':'none'});
      let cursor = Math.max(0, pts.findIndex(p => p.point === Number(selectedPointNumber)));
      function mark(group, p, attrs) {
        const x = X(p.x), y = Y(p.y);
        if (p.replacement) {
          const a = Math.max(3, .39 * Math.min(cw,ch));
          return el(group, 'polygon', {points: [[x,y-a],[x+a,y],[x,y+a],[x-a,y]].map(v=>v.join(',')).join(' '),
            stroke:'#fff', 'stroke-width':1, ...attrs});
        }
        return el(group, 'rect', {x:x-cw/2+.25, y:y-ch/2+.25, width:Math.max(.7,cw-.5),
          height:Math.max(.7,ch-.5), rx:Math.min(1.1,cw/10), ...attrs});
      }
      for (const replacement of [false,true]) {
        pts.forEach((p,i) => {
          if (!!p.replacement !== replacement) return;
          mark(cells, p, {'data-idx':i, fill:pointColor(max === min ? .5 : (p.maximum - min) / (max - min))});
        });
      }
      function highlight(group, p) {
        mark(group, p, {fill:'none',stroke:'#10253e','stroke-width':3.4});
        mark(group, p, {fill:'none',stroke:'#fff','stroke-width':1.6});
      }
      function preview(i) {
        cursor = clamp(i,0,pts.length-1);
        const p = pts[cursor];
        hover.replaceChildren();
        highlight(hover,p);
        tip(hover,w,h,X(p.x),Y(p.y),['#'+p.point+(p.replacement?' · Remeasured':''),
          'X '+p.x.toFixed(5)+'  Y '+p.y.toFixed(5)+' mm', p.maximum.toLocaleString('en-US')+' counts']);
      }
      function select(i) {
        const p = pts[i];
        active.replaceChildren();
        highlight(active,p);
        if (typeof onPointClick === 'function') onPointClick(p.point);
      }
      if (pts[cursor].point === Number(selectedPointNumber)) highlight(active, pts[cursor]);
      cells.addEventListener('pointerover', e => {
        if (e.target.hasAttribute('data-idx')) preview(Number(e.target.getAttribute('data-idx')));
      });
      cells.addEventListener('click', e => {
        if (e.target.hasAttribute('data-idx')) select(Number(e.target.getAttribute('data-idx')));
      });
      for (const ev of ['blur','pointerleave']) svg.addEventListener(ev, () => hover.replaceChildren());
      svg.addEventListener('keydown', e => {
        if (e.key === 'Escape') hover.replaceChildren();
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(cursor); return; }
        const step = {ArrowRight:1, ArrowLeft:-1, ArrowUp:nx, ArrowDown:-nx}[e.key];
        if (step) { e.preventDefault(); preview(cursor + step); }
      });
    });
  };
})();
