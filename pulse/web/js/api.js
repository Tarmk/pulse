// Talks to the Pulse API, or (on the static demo) to JSON snapshots exported by `pulse demo --export`.
// Snapshots are time-shifted on load so a demo built days ago still reads "3 min ago", not "4 days ago".

const MODE = document.querySelector('meta[name="pulse-mode"]')?.content || 'live';
export const isStatic = MODE === 'static';

export class AuthError extends Error {}

let shift = 0;
let shiftReady = null;

function shiftTimes(v, key = '') {
  if (Array.isArray(v)) {
    if (key === 'ts') return v.map((x) => (typeof x === 'number' ? x + shift : x));
    return v.map((x) => shiftTimes(x));
  }
  if (v && typeof v === 'object') {
    const out = {};
    for (const [k, x] of Object.entries(v)) out[k] = shiftTimes(x, k);
    return out;
  }
  if (typeof v === 'number' && (key === 'ts' || key.endsWith('_ts'))) return v + shift;
  return v;
}

function staticPath(path) {
  const [p, q = ''] = path.split('?');
  const params = new URLSearchParams(q);
  if (p === '/session') return 'demo-data/session.json';
  if (p === '/overview') return 'demo-data/overview.json';
  if (p === '/events') return 'demo-data/events.json';
  let m = p.match(/^\/hosts\/([^/]+)\/series$/);
  if (m) return `demo-data/hosts/${m[1]}/series-${params.get('range') || '24h'}.json`;
  m = p.match(/^\/hosts\/([^/]+)$/);
  if (m) return `demo-data/hosts/${m[1]}.json`;
  throw new Error(`no static data for ${p}`);
}

async function fetchJSON(url, init) {
  const r = await fetch(url, init);
  if (r.status === 401) throw new AuthError('login required');
  let body = null;
  try { body = await r.json(); } catch { /* empty or not JSON */ }
  if (!r.ok) throw new Error(body?.error || `HTTP ${r.status}`);
  return body;
}

export async function get(path) {
  if (!isStatic) {
    return fetchJSON(`/api/v1${path}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
  }
  if (!shiftReady) {
    shiftReady = fetchJSON('demo-data/overview.json').then((o) => {
      shift = Math.floor(Date.now() / 1000) - o.generated_ts;
    });
  }
  await shiftReady;
  return shiftTimes(await fetchJSON(staticPath(path)));
}

export async function post(path, body) {
  if (isStatic) return { ok: true };
  return fetchJSON(`/api/v1${path}`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Pulse': '1' },
    body: JSON.stringify(body || {}),
  });
}
