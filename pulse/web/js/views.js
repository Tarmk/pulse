// Page renderers. Each takes the API document(s) and fills <main>. Charts mount after the HTML is in.
import { chartTable, hideTip, hydrate, lineChart, meter, showTip, slot, sparkline } from './charts.js';
import { ago, bits, bytes, clock, codeify, dayName, dur, esc, ms, nowS, pct, stamp } from './fmt.js';
import { icon, SEV, STATUS } from './icons.js';

const mounted = [];
export function teardown() {
  while (mounted.length) mounted.pop().destroy();
}

const hostLink = (name) => `#/host/${encodeURIComponent(name)}`;
/** "Debian GNU/Linux 12 (bookworm)" -> "Debian 12", "Ubuntu 24.04.1 LTS" -> "Ubuntu 24.04.1". */
const shortOs = (os) => (os || '').replace(' GNU/Linux', '').replace(/\s*\(.*\)\s*$/, '').replace(/ LTS$/, '');
export const sevLabel = (sev) => `<span class="sev ${sev}">${SEV[sev].icon}${SEV[sev].label}</span>`;
export const statusPill = (st) => `<span class="pill st-${st}">${STATUS[st].icon}${STATUS[st].label}</span>`;

// ------------------------------------------------------------------------------------------ alerts
function alertList(alerts, { showHost = true, open = new Set() } = {}) {
  return `<ul class="alerts">${alerts.map((a) => `
    <li class="alert"><details data-key="${esc(a.key)}" ${open.has(a.key) ? 'open' : ''}>
      <summary>
        ${sevLabel(a.severity)}
        <span class="alert-title">${esc(a.title)}</span>
        <span class="alert-meta">
          ${a.recovering ? '<span class="tag">clearing</span>' : ''}
          ${a.notified_ts ? `<span class="row" title="Notification sent ${esc(stamp(a.notified_ts))}">${icon.bell}</span>` : ''}
          <span>for ${dur(nowS() - a.since_ts)}</span>${icon.chevron.replace('<svg', '<svg class="chev"')}
        </span>
      </summary>
      <div class="alert-body">
        <div>${codeify(a.detail)}${showHost ? ` <a href="${hostLink(a.host)}">Open ${esc(a.host)} →</a>` : ''}</div>
        ${a.fix?.length ? `<ol>${a.fix.map((f) => `<li>${codeify(f)}</li>`).join('')}</ol>` : ''}
        <div class="small muted alert-since">Since ${esc(stamp(a.since_ts))}${a.notified_ts ? ` · notified ${esc(clock(a.notified_ts))}` : ''}</div>
      </div>
    </details></li>`).join('')}</ul>`;
}

// ------------------------------------------------------------------------------------------ events
function eventIcon(e) {
  if (e.kind === 'alert') return (SEV[e.severity] || SEV.warn).icon;
  if (e.kind === 'resolved') return icon.resolved;
  if (e.kind === 'notify') return icon.bell;
  return icon.host;
}

function eventRow(e, showHost = true) {
  const kind = e.kind === 'host' ? 'host-kind' : e.kind;
  return `<li class="event ev-${kind} ${esc(e.severity)}">
    <span class="time">${clock(e.ts)}</span>
    <span class="ev-icon">${eventIcon(e)}</span>
    <div><div class="ev-title">${esc(e.title)}</div>${e.detail ? `<div class="ev-detail">${esc(e.detail)}</div>` : ''}</div>
    ${showHost && e.host ? `<a class="ev-host" href="${hostLink(e.host)}">${esc(e.host)}</a>` : '<span></span>'}
  </li>`;
}

function eventsByDay(events, showHost = true) {
  let html = '';
  let day = '';
  for (const e of events) {
    const d = dayName(e.ts);
    if (d !== day) {
      if (day) html += '</ul>';
      html += `<div class="day-head">${esc(d)}</div><ul class="events">`;
      day = d;
    }
    html += eventRow(e, showHost);
  }
  return html ? `${html}</ul>` : '<div class="empty">Nothing has happened yet.</div>';
}

// ------------------------------------------------------------------------------------------ charts
function chartCard(id, title, sub = '') {
  return `<section class="card" aria-labelledby="${id}-t">
    <div class="card-head"><div><h2 id="${id}-t">${esc(title)}</h2>${sub ? `<div class="sub">${esc(sub)}</div>` : ''}</div>
      <div class="chart-tools"><button class="link-btn" type="button" data-table-for="${id}" aria-pressed="false">Table</button></div></div>
    <div id="${id}"></div></section>`;
}

function mountChart(root, id, spec) {
  const host = root.querySelector(`#${id}`);
  if (!host) return;
  const c = lineChart(spec);
  mounted.push(c);
  host.appendChild(c.el);
  const btn = root.querySelector(`[data-table-for="${id}"]`);
  if (!btn) return;
  btn.addEventListener('click', () => {
    const on = btn.getAttribute('aria-pressed') !== 'true';
    btn.setAttribute('aria-pressed', String(on));
    btn.textContent = on ? 'Chart' : 'Table';
    host.innerHTML = '';
    if (on) host.innerHTML = chartTable(spec);
    else host.appendChild(c.el);
  });
}

// ------------------------------------------------------------------------------------------ overview
function hostCard(h, th) {
  const off = !h.online;
  const net = off
    ? `<span>Last report ${esc(ago(h.last_seen_ts))}</span>`
    : `<span class="row">${icon.down.replace('<svg', '<svg width="13" height="13"')} ${bits(h.rx_bps)}</span>
       <span class="row">${icon.up.replace('<svg', '<svg width="13" height="13"')} ${bits(h.tx_bps)}</span>`;
  const svc = h.units_total
    ? (h.units_ok === h.units_total ? `${h.units_ok}/${h.units_total} services up`
      : `<span class="sev crit">${icon.crit}${h.units_total - h.units_ok} service down</span>`)
    : 'no services watched';
  const cert = h.cert_min_days != null ? `TLS ${Math.max(0, Math.floor(h.cert_min_days))} d` : '';
  return `<a class="card host-card ${off ? 'offline' : ''}" href="${hostLink(h.name)}">
    <div class="host-card-head">
      <div><div class="host-name">${esc(h.name)}</div>
        <div class="host-os">${esc(shortOs(h.os))}${h.cpus ? ` · ${h.cpus} CPU` : ''}${h.boot_ts && !off ? ` · up ${dur(nowS() - h.boot_ts)}` : ''}</div></div>
      ${statusPill(h.status)}
    </div>
    <div class="meters">
      <div class="meter-row"><span class="lbl">CPU</span>${meter(h.cpu, th.cpu[0], th.cpu[1])}<span class="val">${pct(h.cpu)}</span></div>
      <div class="meter-row"><span class="lbl">Memory</span>${meter(h.mem_pct, th.mem[0], th.mem[1])}<span class="val">${pct(h.mem_pct)}</span></div>
      <div class="meter-row"><span class="lbl">Disk</span>${meter(h.disk_pct, th.disk[0], th.disk[1])}<span class="val">${pct(h.disk_pct)}</span></div>
    </div>
    ${sparkline(h.spark.cpu, { k: 1, max: 100, height: 30, label: `${h.name} CPU over the last hour` })}
    <div class="host-net">${net}</div>
    <div class="host-foot"><span>${svc}</span><span>${cert}</span></div>
  </a>`;
}

// Seven days of incidents, one track per server. Each bar is one alert occurrence from raise to resolve.
const RANK = { info: 0, warn: 1, serious: 2, crit: 3 };
function timelineCard(tl) {
  const span = tl.end_ts - tl.start_ts;
  const pos = (t) => Math.min(100, Math.max(0, ((t - tl.start_ts) / span) * 100));
  const ticks = [];
  const d0 = new Date(tl.start_ts * 1000);
  d0.setHours(24, 0, 0, 0);
  for (let t = d0 / 1000; t < tl.end_ts - 3600 * 3; t += 86400) ticks.push(t);
  const rows = tl.hosts.map((r) => {
    const segs = [...r.incidents].sort((a, b) => RANK[a.severity] - RANK[b.severity]).map((i) => {
      const end = i.end_ts ?? tl.end_ts;
      const l = pos(i.start_ts);
      const w = Math.max(0.35, pos(end) - l);
      const tip = `<div class="tt-time">${esc(stamp(i.start_ts))}</div><div class="sev ${i.severity}">${SEV[i.severity].icon}${SEV[i.severity].label}</div>`
        + `<div>${esc(i.title)}</div><div class="muted">${i.end_ts ? `lasted ${dur(i.end_ts - i.start_ts)}` : `ongoing for ${dur(nowS() - i.start_ts)}`}</div>`;
      return `<span class="tl-seg ${i.severity} ${i.end_ts ? '' : 'open'}" data-l="${l.toFixed(2)}" data-w="${w.toFixed(2)}" data-tip="${esc(tip)}" tabindex="0" aria-label="${esc(`${SEV[i.severity].label}: ${i.title}`)}"></span>`;
    }).join('');
    return `<div class="tl-row"><a class="tl-name" href="${hostLink(r.host)}">${esc(r.host)}</a>
      <div class="tl-track">${segs}</div><span class="tl-up" title="Share of the week the agent was reporting">${r.uptime >= 99.995 ? '100' : r.uptime.toFixed(2)}% up</span></div>`;
  }).join('');
  const all = tl.hosts.flatMap((r) => r.incidents);
  const total = all.length;
  const closed = all.filter((i) => i.end_ts).map((i) => i.end_ts - i.start_ts).sort((a, b) => a - b);
  const median = closed.length ? closed[Math.floor((closed.length - 1) / 2)] : null;
  const fleetUp = tl.hosts.length ? tl.hosts.reduce((a, r) => a + r.uptime, 0) / tl.hosts.length : 100;
  const stats = [
    ['Alerts raised', String(total)],
    ['Still open', String(all.length - closed.length)],
    ['Median time to recover', median == null ? '–' : dur(median)],
    ['Fleet availability', `${fleetUp >= 99.995 ? '100' : fleetUp.toFixed(2)}%`],
  ];
  return `<section class="card" aria-labelledby="tl-t">
    <div class="card-head"><div><h2 id="tl-t">Incidents, last 7 days</h2><div class="sub">${total} alerts across ${tl.hosts.length} servers · hover a bar for details</div></div>
      <div class="legend tl-legend">${['crit', 'serious', 'warn'].map((k) => `<span class="sev ${k}">${SEV[k].icon}${SEV[k].label}</span>`).join('')}</div></div>
    <div class="tl">${rows}
      <div class="tl-row tl-axis-row"><span></span><div class="tl-axis">${ticks.map((t) => `<span data-l="${pos(t).toFixed(2)}">${new Date(t * 1000).toLocaleDateString(undefined, { weekday: 'short' })}</span>`).join('')}</div><span></span></div>
    </div>
    <div class="tl-stats">${stats.map(([k, v]) => `<div><div class="tile-label">${k}</div><div class="tl-stat">${v}</div></div>`).join('')}</div></section>`;
}

function bindTips(root) {
  const show = (seg) => {
    const r = seg.getBoundingClientRect();
    showTip(seg.dataset.tip, r.left + r.width / 2, r.bottom);
  };
  root.querySelectorAll('.tl-seg').forEach((seg) => {
    seg.addEventListener('pointerenter', () => show(seg));
    seg.addEventListener('pointerleave', hideTip);
    seg.addEventListener('focus', () => show(seg));
    seg.addEventListener('blur', hideTip);
  });
}

function fleetAverage(fs) {
  const names = Object.keys(fs.cpu);
  return fs.ts.map((_, i) => {
    const vals = names.map((n) => fs.cpu[n][i]).filter((v) => v != null);
    return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
  });
}

export function renderOverview(main, d, { openAlerts } = {}) {
  teardown();
  const f = d.fleet;
  const n = d.alerts.length;
  const hasCrit = d.alerts.some((a) => a.severity === 'crit');
  const offline = d.hosts.filter((h) => !h.online && h.status !== 'pending');
  const verdictCls = n === 0 ? 'ok' : hasCrit ? 'crit' : 'bad';
  const verdictIcon = n === 0 ? icon.ok : hasCrit ? icon.crit : icon.serious;
  const title = n === 0
    ? `All ${f.hosts} servers are healthy`
    : `${n} ${n === 1 ? 'thing needs' : 'things need'} attention`;
  const sevCounts = ['crit', 'serious', 'warn', 'info']
    .filter((s) => f.alerts[s]).map((s) => `${f.alerts[s]} ${SEV[s].label.toLowerCase()}`).join(' · ');
  const avg = fleetAverage(d.fleet_series);

  main.innerHTML = `<div class="stack">
    <section class="card verdict ${verdictCls}" aria-live="polite">
      <div class="verdict-icon">${verdictIcon}</div>
      <div class="verdict-body">
        <div class="verdict-title">${esc(title)}</div>
        <div class="verdict-sub">${f.online} of ${f.hosts} servers reporting${offline.length ? ` · ${offline.map((h) => esc(h.name)).join(', ')} offline` : ''} · rules checked ${esc(ago(d.generated_ts))}</div>
        ${n ? alertList(d.alerts, { open: openAlerts }) : ''}
      </div>
    </section>

    <div class="grid-4">
      <section class="card tile"><div class="tile-label">Servers reporting</div>
        <div class="tile-value">${f.online}<small>/ ${f.hosts}</small></div>
        <div class="host-dots" aria-hidden="true">${d.hosts.map((h) => `<a class="hd st-${h.status}" href="${hostLink(h.name)}" title="${esc(`${h.name}: ${STATUS[h.status].label}`)}" tabindex="-1"></a>`).join('')}</div>
        <div class="tile-foot">${offline.length ? `${offline.length} offline` : 'All agents checking in'}</div></section>
      <section class="card tile"><div class="tile-label">Active alerts</div>
        <div class="tile-value">${n}</div>
        <div class="sev-bar" aria-hidden="true">${n ? ['crit', 'serious', 'warn', 'info'].filter((k) => f.alerts[k])
    .map((k) => `<span class="${k}" data-w="${((100 * f.alerts[k]) / n).toFixed(1)}"></span>`).join('') : '<span class="none" data-w="100"></span>'}</div>
        <div class="tile-foot">${sevCounts || 'Nothing open'}</div></section>
      <section class="card tile"><div class="tile-label">Average CPU</div>
        <div class="tile-value">${pct(f.cpu_avg)}</div>
        ${sparkline(avg, { k: 1, max: 100, height: 28, label: 'Average CPU over 24 hours' })}
        <div class="tile-foot">across ${f.online} servers, last 24 h</div></section>
      <section class="card tile"><div class="tile-label">Network right now</div>
        <div class="tile-value">${bits(f.rx_bps + f.tx_bps)}</div>
        ${sparkline(d.fleet_series.net, { k: 1, height: 28, label: 'Total network over 24 hours' })}
        <div class="tile-foot"><span>↓ ${bits(f.rx_bps)}</span><span>↑ ${bits(f.tx_bps)}</span></div></section>
    </div>

    <div class="section-head"><h2>Servers</h2><span class="hint">${d.hosts.length} monitored</span></div>
    <div class="grid-3">${d.hosts.map((h) => hostCard(h, d.thresholds)).join('') || '<div class="empty">No servers yet. Add one with <code>pulse host add NAME</code>.</div>'}</div>

    <div class="split">
      ${timelineCard(d.timeline)}
      <section class="card"><div class="card-head"><h2>Recent events</h2><a class="small muted" href="#/events">All events →</a></div>
        <ul class="events">${d.events.slice(0, 8).map((e) => eventRow(e)).join('') || '<li class="empty">Quiet so far.</li>'}</ul></section>
    </div>
  </div>`;
  hydrate(main);
  bindTips(main);
}

// ------------------------------------------------------------------------------------------ host page
export function renderHost(main, d, ser, range, { onRange, openAlerts } = {}) {
  teardown();
  const h = d.host;
  const sys = d.system || {};
  const facts = [
    ['OS', sys.os], ['Kernel', sys.kernel], ['CPU', sys.cpus && `${sys.cpus} cores`],
    ['Memory', d.mem?.total && bytes(d.mem.total)],
    ['Up', sys.boot_ts && h.online && dur(nowS() - sys.boot_ts)],
    ['Last report', ago(h.last_seen_ts)], ['Agent', d.agent && `v${d.agent} every ${d.interval} s`],
  ].filter(([, v]) => v);
  const th = d.thresholds;
  const unitRows = d.units.map((u) => `<span class="k mono">${esc(u.name)}</span>${
    u.state === 'active' ? `<span class="sev good">${icon.ok}running</span>` : `<span class="sev crit">${icon.crit}${esc(u.state)}</span>`}`).join('');
  const certRows = d.certs.map((c) => `<span class="k">${esc(c.target)}</span>${
    c.error ? `<span class="sev warn">${icon.warn}error</span>`
      : `<span class="${c.days < 14 ? 'sev warn' : 'ink2'}" title="${esc(stamp(c.expires_ts))}">${c.days < 14 ? icon.warn : ''}${Math.floor(c.days)} days</span>`}`).join('');
  const diskRows = d.disks.map((x) => `<div class="meter-row"><span class="lbl mono">${esc(x.mount)}</span>${meter(x.pct, th.disk[0], th.disk[1])}<span class="val">${pct(x.pct)}</span></div>
    <div class="small muted">${bytes(x.free)} free of ${bytes(x.used + x.free)}</div>`).join('');
  const probeRows = d.probes.map((p) => `<span class="k mono">${esc(p.target)}</span><span class="ink2">${p.ok ? ms(p.rtt_ms) : '<span class="sev crit">failed</span>'} <span class="muted small">usually ${ms(p.median_24h)}</span></span>`).join('');

  main.innerHTML = `<div class="stack">
    <a class="back" href="#/">${icon.back.replace('<svg', '<svg width="14" height="14"')} All servers</a>
    <div class="host-hero">
      <div><h1>${esc(h.name)} ${statusPill(h.status)}</h1>
        <div class="facts">${facts.map(([k, v]) => `<span><b>${k}</b>${esc(v)}</span>`).join('')}</div></div>
      <div class="seg" role="group" aria-label="Time range">${['1h', '24h', '7d'].map((r) => `<button type="button" data-range="${r}" aria-pressed="${r === range}">${r}</button>`).join('')}</div>
    </div>
    ${d.alerts.length ? `<section class="card"><div class="card-head"><h2>Open alerts</h2></div>${alertList(d.alerts, { showHost: false, open: openAlerts })}</section>` : ''}
    <div class="grid-2">
      ${chartCard('c-cpu', 'CPU', `% busy · alert at ${th.cpu[1]}%`)}
      ${chartCard('c-mem', 'Memory', `% in use · alert at ${th.mem[1]}%`)}
      ${chartCard('c-net', 'Network', 'bits per second')}
      ${chartCard('c-disk', 'Disk', 'fullest mount, % used')}
      ${Object.keys(ser.probes || {}).length ? chartCard('c-lat', 'Latency', 'TCP connect time') : ''}
    </div>
    <div class="grid-3">
      <section class="card"><div class="card-head"><h2>Services</h2><span class="sub">systemd</span></div>
        <div class="kv">${unitRows || '<span class="muted">None watched</span>'}</div></section>
      <section class="card"><div class="card-head"><h2>Disks</h2></div><div class="meters">${diskRows || '<span class="muted">No mounts</span>'}</div>
        ${certRows ? `<div class="card-head mt"><h2>Certificates</h2></div><div class="kv">${certRows}</div>` : ''}</section>
      <section class="card"><div class="card-head"><h2>Reachability</h2><span class="sub">from this server</span></div>
        <div class="kv">${probeRows || '<span class="muted">No probes configured</span>'}</div></section>
    </div>
    <section class="card"><div class="card-head"><h2>Events</h2></div>${eventsByDay(d.events, false)}</section>
  </div>`;
  hydrate(main);
  main.querySelectorAll('[data-range]').forEach((b) => b.addEventListener('click', () => onRange?.(b.dataset.range)));

  const base = { ts: ser.ts, height: 180 };
  mountChart(main, 'c-cpu', { ...base, series: [{ name: 'CPU', values: ser.cpu, k: 1 }], max: 100, fmt: (v) => pct(v),
    thresholds: [{ value: th.cpu[1], label: `${th.cpu[1]}%` }] });
  mountChart(main, 'c-mem', { ...base, series: [{ name: 'Memory', values: ser.mem_pct, k: 1 }], max: 100, fmt: (v) => pct(v),
    thresholds: [{ value: th.mem[1], label: `${th.mem[1]}%` }] });
  mountChart(main, 'c-net', { ...base, series: [{ name: 'Received', values: ser.rx_bps, k: 1 }, { name: 'Sent', values: ser.tx_bps, k: 2 }],
    fmt: (v, full) => bits(v, !full) });
  mountChart(main, 'c-disk', { ...base, series: [{ name: 'Disk', values: ser.disk_pct, k: 1 }], max: 100, fmt: (v) => pct(v),
    thresholds: [{ value: th.disk[0], label: `${th.disk[0]}%` }] });
  const probes = Object.entries(ser.probes || {});
  if (probes.length) {
    mountChart(main, 'c-lat', { ...base, series: probes.map(([t, p], i) => ({ name: t, values: p.rtt, k: slot(i) })),
      fmt: (v) => ms(v) });
  }
}

// ------------------------------------------------------------------------------------------ events page
const FILTERS = [['all', 'All'], ['alert', 'Alerts'], ['resolved', 'Resolved'], ['notify', 'Notifications'], ['host', 'Servers']];

export function renderEvents(main, d, filter, { onFilter } = {}) {
  teardown();
  const events = filter === 'all' ? d.events : d.events.filter((e) => e.kind === filter);
  main.innerHTML = `<div class="stack">
    <div class="host-hero"><div><h1>Events</h1><div class="facts"><span>Alerts, recoveries, notifications and server changes, newest first</span></div></div>
      <div class="chips" role="group" aria-label="Filter events">${FILTERS.map(([k, label]) => `<button class="chip" type="button" data-filter="${k}" aria-pressed="${k === filter}">${label}</button>`).join('')}</div></div>
    <section class="card">${eventsByDay(events)}</section></div>`;
  main.querySelectorAll('[data-filter]').forEach((b) => b.addEventListener('click', () => onFilter?.(b.dataset.filter)));
}

// ------------------------------------------------------------------------------------------ login
export function renderLogin(main, session, { onSubmit } = {}) {
  teardown();
  const noPw = !session.password_set;
  main.innerHTML = `<section class="card login">
    <h1>Sign in to ${esc(session.title || 'Pulse')}</h1>
    ${noPw
      ? '<p class="ink2">No password is set yet. On the server run <code>pulse password</code>, put the hash in your config as <code>password_hash</code>, and restart.</p>'
      : `<form id="login-form"><label class="small ink2" for="pw">Password</label>
          <input id="pw" type="password" autocomplete="current-password" required autofocus>
          <button class="btn-primary" type="submit">Sign in</button><div class="error" id="login-err" role="alert"></div></form>`}
  </section>`;
  const form = main.querySelector('#login-form');
  form?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const err = main.querySelector('#login-err');
    err.textContent = '';
    try { await onSubmit(main.querySelector('#pw').value); } catch (e) { err.textContent = e.message; }
  });
}

export function renderError(main, message) {
  teardown();
  main.innerHTML = `<div class="empty">${esc(message)}</div>`;
}
