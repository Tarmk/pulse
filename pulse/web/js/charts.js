// Hand-rolled SVG charts: line/area with crosshair tooltip, sparklines and meters. No libraries.
// Specs: 2px lines, hairline grid, one y-axis, gaps where data is missing, ~10% area wash for a single
// series, end dot with a surface-coloured ring, legend whenever there are two or more series.
import { clock, esc } from './fmt.js';

const NS = 'http://www.w3.org/2000/svg';
// Colours are referenced by slot (k = 1..8) through classes and CSSOM, never inline style attributes,
// so the page works under a strict Content-Security-Policy.
export const slot = (i) => (i % 8) + 1;
const cssColor = (k) => `var(--s${k})`;

function el(name, attrs = {}, parent) {
  const n = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
}

function niceStep(raw) {
  const p = 10 ** Math.floor(Math.log10(raw));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}

export function niceScale(max, ticks = 4) {
  if (!(max > 0)) return { max: 1, step: 0.25 };
  const step = niceStep(max / ticks);
  return { max: Math.ceil(max / step) * step, step };
}

function timeTicks(t0, t1) {
  const span = t1 - t0;
  const steps = [900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800];
  const step = steps.find((s) => span / s <= 6) || 172800;
  const off = new Date(t0 * 1000).getTimezoneOffset() * 60;   // align ticks to local midnight/hours
  const first = Math.ceil((t0 - off) / step) * step + off;
  const out = [];
  for (let t = first; t <= t1; t += step) out.push(t);
  return { ticks: out, daily: step >= 86400 || span > 2 * 86400 };
}

function tickLabel(t, daily) {
  if (!daily) return clock(t);
  const d = new Date(t * 1000);
  return d.toLocaleDateString(undefined, { weekday: 'short' }) + (d.getHours() ? ` ${clock(t)}` : '');
}

const tooltip = () => document.getElementById('tooltip');

export function showTip(html, x, y) {
  const tt = tooltip();
  tt.innerHTML = html;
  tt.hidden = false;
  const r = tt.getBoundingClientRect();
  let left = x + 14;
  let top = y + 14;
  if (left + r.width > window.innerWidth - 8) left = x - r.width - 14;
  if (top + r.height > window.innerHeight - 8) top = y - r.height - 14;
  tt.style.left = `${Math.max(8, left)}px`;
  tt.style.top = `${Math.max(8, top)}px`;
}
export const hideTip = () => { tooltip().hidden = true; };

/**
 * opts: { ts, series: [{name, values, k}], height, max, fmt, thresholds: [{value, label}] }
 * Returns { el, destroy }.
 */
export function lineChart(opts) {
  const wrap = document.createElement('div');
  wrap.className = 'chart';
  const { ts, series } = opts;
  const height = opts.height || 180;
  const fmt = opts.fmt || ((v) => String(v));

  if (series.length >= 2) {
    const lg = document.createElement('div');
    lg.className = 'legend';
    lg.innerHTML = series.map((s) => `<span><i class="k${s.k}"></i>${esc(s.name)}</span>`).join('');
    wrap.appendChild(lg);
  }
  const holder = document.createElement('div');
  wrap.appendChild(holder);

  let lastW = 0;
  const render = () => {
    const W = Math.round(holder.clientWidth);
    if (!W || W === lastW) return;
    lastW = W;
    holder.innerHTML = '';
    const all = series.flatMap((s) => s.values).filter((v) => v != null);
    const dataMax = all.length ? Math.max(...all) : 0;
    const { max, step } = opts.max != null ? { max: opts.max, step: opts.max / 4 } : niceScale(dataMax * 1.08 || 1);
    const yLabels = [];
    for (let v = 0; v <= max + 1e-9; v += step) yLabels.push(v);
    const left = Math.max(...yLabels.map((v) => fmt(v).length)) * 6.4 + 10;
    const m = { l: left, r: 10, t: 8, b: 22 };
    const iw = W - m.l - m.r;
    const ih = height - m.t - m.b;
    const t0 = ts[0];
    const t1 = ts[ts.length - 1] || t0 + 1;
    const x = (t) => m.l + ((t - t0) / (t1 - t0 || 1)) * iw;
    const y = (v) => m.t + ih - (Math.min(v, max) / max) * ih;

    const svg = el('svg', { viewBox: `0 0 ${W} ${height}`, height, role: 'img',
      'aria-label': opts.label || series.map((s) => s.name).join(', ') });
    for (const v of yLabels) {
      el('line', { class: v === 0 ? 'baseline' : 'gridline', x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }, svg);
      const tl = el('text', { class: 'tick', x: m.l - 8, y: y(v) + 3.5, 'text-anchor': 'end' }, svg);
      tl.textContent = fmt(v);
    }
    const { ticks, daily } = timeTicks(t0, t1);
    for (const t of ticks) {
      const tx = el('text', { class: 'tick', x: x(t), y: height - 5, 'text-anchor': 'middle' }, svg);
      tx.textContent = tickLabel(t, daily);
    }
    for (const th of opts.thresholds || []) {
      if (th.value > max) continue;
      el('line', { class: 'threshold', x1: m.l, x2: W - m.r, y1: y(th.value), y2: y(th.value) }, svg);
      const lt = el('text', { class: 'threshold-label', x: W - m.r, y: y(th.value) - 4, 'text-anchor': 'end' }, svg);
      lt.textContent = th.label;
    }

    series.forEach((s) => {
      let d = '';
      let area = '';
      let seg = [];
      const flush = () => {
        if (seg.length) {
          d += `M${seg.map(([a, b]) => `${a.toFixed(1)},${b.toFixed(1)}`).join('L')}`;
          if (series.length === 1) {
            area += `M${seg[0][0].toFixed(1)},${y(0)}L${seg.map(([a, b]) => `${a.toFixed(1)},${b.toFixed(1)}`).join('L')}L${seg[seg.length - 1][0].toFixed(1)},${y(0)}Z`;
          }
        }
        seg = [];
      };
      s.values.forEach((v, i) => { if (v == null) flush(); else seg.push([x(ts[i]), y(v)]); });
      flush();
      if (area) el('path', { class: 'area', d: area, 'fill-opacity': 0.1 }, svg).style.fill = cssColor(s.k);
      el('path', { class: 'line', d }, svg).style.stroke = cssColor(s.k);
      for (let i = s.values.length - 1; i >= 0; i--) {
        if (s.values[i] != null) {
          el('circle', { class: 'end-dot', cx: x(ts[i]), cy: y(s.values[i]), r: 4 }, svg).style.fill = cssColor(s.k);
          break;
        }
      }
    });

    // Hover layer: crosshair + one dot per series + tooltip with every value at that moment.
    const cross = el('line', { class: 'cross', y1: m.t, y2: m.t + ih, visibility: 'hidden' }, svg);
    const dots = series.map((s) => {
      const c = el('circle', { class: 'hover-dot', r: 4.5, visibility: 'hidden' }, svg);
      c.style.fill = cssColor(s.k);
      return c;
    });
    const hit = el('rect', { x: m.l, y: 0, width: iw, height, fill: 'transparent' }, svg);
    const move = (ev) => {
      const r = svg.getBoundingClientRect();
      const px = ((ev.clientX - r.left) / r.width) * W;
      const t = t0 + ((px - m.l) / iw) * (t1 - t0);
      let i = 0;
      let best = Infinity;
      ts.forEach((tt, j) => { const dd = Math.abs(tt - t); if (dd < best) { best = dd; i = j; } });
      cross.setAttribute('x1', x(ts[i]));
      cross.setAttribute('x2', x(ts[i]));
      cross.setAttribute('visibility', 'visible');
      series.forEach((s, k) => {
        const v = s.values[i];
        dots[k].setAttribute('visibility', v == null ? 'hidden' : 'visible');
        if (v != null) { dots[k].setAttribute('cx', x(ts[i])); dots[k].setAttribute('cy', y(v)); }
      });
      const rows = series
        .map((s) => ({ s, v: s.values[i] }))
        .sort((a, b) => (series.length > 2 ? (b.v ?? -1) - (a.v ?? -1) : 0))
        .map(({ s, v }) => `<div class="tt-row"><i class="k${s.k}"></i><span>${esc(s.name)}</span><b>${v == null ? 'no data' : fmt(v, true)}</b></div>`)
        .join('');
      showTip(`<div class="tt-time">${tickLabel(ts[i], (t1 - t0) > 2 * 86400)}</div>${rows}`, ev.clientX, ev.clientY);
    };
    const leave = () => {
      cross.setAttribute('visibility', 'hidden');
      dots.forEach((d) => d.setAttribute('visibility', 'hidden'));
      hideTip();
    };
    hit.addEventListener('pointermove', move);
    hit.addEventListener('pointerleave', leave);
    holder.appendChild(svg);
  };

  const ro = new ResizeObserver(render);
  ro.observe(holder);
  requestAnimationFrame(render);
  return { el: wrap, destroy: () => ro.disconnect() };
}

/** Table view of the same data (accessibility + exact numbers). Keeps at most ~48 rows. */
export function chartTable({ ts, series, fmt }) {
  const every = Math.max(1, Math.ceil(ts.length / 48));
  const rows = [];
  for (let i = ts.length - 1; i >= 0; i -= every) {
    rows.push(`<tr><td>${tickLabel(ts[i], (ts[ts.length - 1] - ts[0]) > 2 * 86400)}</td>${series
      .map((s) => `<td class="num">${s.values[i] == null ? '–' : fmt(s.values[i], true)}</td>`).join('')}</tr>`);
  }
  return `<div class="table-scroll"><table class="data-table"><thead><tr><th>Time</th>${series
    .map((s) => `<th class="num">${esc(s.name)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
}

/** Sparkline as an SVG string: area wash + 2px line, scaled to fill its box. */
export function sparkline(values, { k = 1, height = 34, max = null, label = '' } = {}) {
  const W = 200;
  const vals = values || [];
  const nums = vals.filter((v) => v != null);
  if (nums.length < 2) return `<svg class="spark" viewBox="0 0 ${W} ${height}" height="${height}" width="100%" aria-hidden="true"></svg>`;
  const top = max ?? (Math.max(...nums) * 1.1 || 1);
  const x = (i) => (i / (vals.length - 1)) * W;
  const y = (v) => height - 2 - (Math.min(v, top) / top) * (height - 4);
  let d = '';
  let area = '';
  let seg = [];
  const flush = () => {
    if (seg.length > 1) {
      const pts = seg.map(([a, b]) => `${a.toFixed(1)},${b.toFixed(1)}`).join('L');
      d += `M${pts}`;
      area += `M${seg[0][0].toFixed(1)},${height}L${pts}L${seg[seg.length - 1][0].toFixed(1)},${height}Z`;
    }
    seg = [];
  };
  vals.forEach((v, i) => { if (v == null) flush(); else seg.push([x(i), y(v)]); });
  flush();
  return `<svg class="spark k${k}" viewBox="0 0 ${W} ${height}" preserveAspectRatio="none" height="${height}" width="100%" role="img" aria-label="${esc(label)}">
    <path class="s-area" d="${area}"/>
    <path class="s-line" d="${d}" vector-effect="non-scaling-stroke"/></svg>`;
}

/** Usage meter: blue normally, amber from `warn`, red from `crit`. */
export function meter(v, warn = 85, crit = 95) {
  if (v == null) return '<div class="meter" aria-hidden="true"></div>';
  const cls = v >= crit ? 'crit' : v >= warn ? 'warn' : '';
  return `<div class="meter ${cls}" role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(v)}"><span data-w="${Math.max(1.5, Math.min(100, v)).toFixed(1)}"></span></div>`;
}

/** Apply sizes that HTML strings can't carry under the CSP (no inline style attributes). */
export function hydrate(root) {
  root.querySelectorAll('[data-w]').forEach((n) => { n.style.width = `${n.dataset.w}%`; });
  root.querySelectorAll('[data-l]').forEach((n) => { n.style.left = `${n.dataset.l}%`; });
}
