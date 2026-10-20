// Formatting helpers. Every number on screen goes through here so units stay consistent.

export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/** Escape, then turn `backticks` into <code> (used for fix steps). */
export const codeify = (s) => esc(s).replace(/`([^`]+)`/g, '<code>$1</code>');

export const pct = (v) => (v == null ? '–' : `${Math.round(v)}%`);

export function bits(bps, compact = false) {
  if (bps == null) return '–';
  const units = [['Gbps', 1e9], ['Mbps', 1e6], ['kbps', 1e3]];
  for (const [u, s] of units) {
    if (bps >= s) {
      const v = bps / s;
      const n = v >= 100 || compact ? Math.round(v) : v.toFixed(1);
      return `${n} ${u}`;
    }
  }
  return `${Math.round(bps)} bps`;
}

export function bytes(b) {
  if (b == null) return '–';
  const units = [['TB', 1024 ** 4], ['GB', 1024 ** 3], ['MB', 1024 ** 2], ['KB', 1024]];
  for (const [u, s] of units) if (b >= s) return `${(b / s).toFixed(b / s >= 100 ? 0 : 1)} ${u}`;
  return `${b} B`;
}

export const ms = (v) => (v == null ? '–' : v < 10 ? `${v.toFixed(1)} ms` : `${Math.round(v)} ms`);

export function dur(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  if (s < 86400) {
    const h = Math.floor(s / 3600); const m = Math.round((s % 3600) / 60);
    return m && h < 10 ? `${h} h ${m} min` : `${h} h`;
  }
  const d = Math.floor(s / 86400); const h = Math.round((s % 86400) / 3600);
  return h && d < 3 ? `${d} d ${h} h` : `${d} d`;
}

export const nowS = () => Date.now() / 1000;

export function ago(ts) {
  if (ts == null) return 'never';
  const s = nowS() - ts;
  return s < 10 ? 'just now' : `${dur(s)} ago`;
}

const two = (n) => String(n).padStart(2, '0');
export function clock(ts) {
  const d = new Date(ts * 1000);
  return `${two(d.getHours())}:${two(d.getMinutes())}`;
}

export function dayName(ts) {
  const d = new Date(ts * 1000);
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const diff = Math.round((today - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  return d.toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric' });
}

export function stamp(ts) {
  const d = new Date(ts * 1000);
  return `${d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })}, ${clock(ts)}`;
}
