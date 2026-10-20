// Router, refresh loop, theme and session handling.
import { AuthError, get, isStatic, post } from './api.js';
import { ago } from './fmt.js';
import { icon } from './icons.js';
import { renderError, renderEvents, renderHost, renderLogin, renderOverview } from './views.js';

const main = document.getElementById('main');
const fresh = document.getElementById('freshness');
const REPO = 'https://github.com/Tarmk/pulse';

const state = { route: null, timer: null, loadedAt: null, range: '24h', filter: 'all', session: null };

// ------------------------------------------------------------------------------------------ theme
const THEMES = ['auto', 'dark', 'light'];
const store = {
  get: (k) => { try { return localStorage.getItem(k); } catch { return null; } },
  set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};
function applyTheme(t) {
  if (t === 'auto') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = t;
  const btn = document.getElementById('theme-btn');
  btn.innerHTML = icon[t === 'auto' ? 'auto' : t === 'dark' ? 'moon' : 'sun'];
  btn.title = `Theme: ${t}`;
  btn.setAttribute('aria-label', `Theme: ${t}. Click to change.`);
}
let theme = THEMES.includes(store.get('pulse-theme')) ? store.get('pulse-theme') : 'auto';
applyTheme(theme);
document.getElementById('theme-btn').addEventListener('click', () => {
  theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length];
  store.set('pulse-theme', theme);
  applyTheme(theme);
  render(true);   // charts read colours at draw time
});

// ------------------------------------------------------------------------------------------ freshness
function tickFreshness() {
  if (!state.loadedAt) { fresh.innerHTML = ''; return; }
  const age = Date.now() / 1000 - state.loadedAt;
  fresh.classList.toggle('stale', age > 90 && !isStatic);
  fresh.innerHTML = `<span class="live-dot"></span><span class="text">${isStatic ? 'Demo snapshot' : `Updated ${ago(state.loadedAt)}`}</span>`;
}
setInterval(tickFreshness, 1000);

// ------------------------------------------------------------------------------------------ routing
function parse() {
  const h = decodeURIComponent(location.hash.replace(/^#/, '')) || '/';
  const m = h.match(/^\/host\/(.+)$/);
  if (m) return { name: 'host', host: m[1] };
  if (h === '/events') return { name: 'events' };
  return { name: 'overview' };
}

function openAlertKeys() {
  return new Set([...main.querySelectorAll('details[open][data-key]')].map((d) => d.dataset.key));
}

async function render(keepOpen = false) {
  const route = parse();
  const changed = !state.route || route.name !== state.route.name || route.host !== state.route.host;
  state.route = route;
  const openAlerts = keepOpen && !changed ? openAlertKeys() : new Set();
  document.querySelectorAll('[data-nav]').forEach((a) => a.classList.toggle('active',
    a.dataset.nav === route.name || (a.dataset.nav === 'overview' && route.name === 'host')));
  try {
    if (route.name === 'overview') {
      const d = await get('/overview');
      document.title = `${d.alerts.length ? `(${d.alerts.length}) ` : ''}${d.title}`;
      renderOverview(main, d, { openAlerts });
    } else if (route.name === 'host') {
      const name = encodeURIComponent(route.host);
      const [d, ser] = await Promise.all([get(`/hosts/${name}`), get(`/hosts/${name}/series?range=${state.range}`)]);
      document.title = `${route.host} · ${state.session?.title || 'Pulse'}`;
      renderHost(main, d, ser, state.range, {
        openAlerts,
        onRange: (r) => { state.range = r; render(true); },
      });
    } else {
      const d = await get('/events?limit=300');
      document.title = `Events · ${state.session?.title || 'Pulse'}`;
      renderEvents(main, d, state.filter, { onFilter: (f) => { state.filter = f; render(true); } });
    }
    state.loadedAt = Date.now() / 1000;
    tickFreshness();
    if (changed) window.scrollTo(0, 0);
  } catch (e) {
    if (e instanceof AuthError) return showLogin();
    renderError(main, route.name === 'host' && /404|no such/.test(e.message)
      ? `There is no server called “${route.host}”.` : `Couldn't load: ${e.message}`);
  }
  schedule();
}

function schedule() {
  clearTimeout(state.timer);
  if (isStatic) return;
  const every = state.route?.name === 'overview' ? 15000 : 30000;
  state.timer = setTimeout(() => (document.hidden ? schedule() : render(true)), every);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && !isStatic) render(true); });
window.addEventListener('hashchange', () => render());

// ------------------------------------------------------------------------------------------ session
async function showLogin() {
  clearTimeout(state.timer);
  renderLogin(main, state.session || {}, {
    onSubmit: async (password) => {
      await post('/login', { password });
      state.session = await get('/session');
      document.getElementById('logout-btn').hidden = state.session.public;
      render();
    },
  });
}

document.getElementById('logout-btn').addEventListener('click', async () => {
  await post('/logout');
  state.session = { ...state.session, authenticated: false };
  document.getElementById('logout-btn').hidden = true;
  showLogin();
});

async function boot() {
  try {
    state.session = await get('/session');
  } catch (e) {
    renderError(main, `Couldn't reach the Pulse server: ${e.message}`);
    return;
  }
  document.getElementById('brand-name').textContent = state.session.title || 'Pulse';
  if (isStatic) {
    const b = document.getElementById('banner');
    b.innerHTML = `Live demo · six simulated servers and a week of generated incidents · <a href="${REPO}">Source on GitHub</a>`;
    b.hidden = false;
  }
  if (!state.session.authenticated) return showLogin();
  document.getElementById('logout-btn').hidden = state.session.public;
  render();
}
boot();
