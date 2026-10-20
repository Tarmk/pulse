// Tiny inline icon set (16px grid, stroked with currentColor). Shapes differ per severity on purpose,
// so status never relies on colour alone.
const svg = (body, fill = false) =>
  `<svg viewBox="0 0 16 16" fill="${fill ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;

export const icon = {
  ok: svg('<circle cx="8" cy="8" r="6.2"/><path d="M5.3 8.2l1.8 1.8 3.6-3.8"/>'),
  info: svg('<circle cx="8" cy="8" r="6.2"/><path d="M8 7.2v3.6M8 5.1v.1"/>'),
  warn: svg('<path d="M8 1.8l6.2 6.2L8 14.2 1.8 8z"/><path d="M8 5.6v3M8 10.6v.1"/>'),
  serious: svg('<path d="M8 2.2l6.3 11H1.7z"/><path d="M8 6.4v3M8 11.2v.1"/>'),
  crit: svg('<path d="M5.4 1.8h5.2l3.6 3.6v5.2l-3.6 3.6H5.4l-3.6-3.6V5.4z"/><path d="M6 6l4 4M10 6l-4 4"/>'),
  offline: svg('<circle cx="8" cy="8" r="6.2" stroke-dasharray="2.4 2.2"/><path d="M8 5v3.5"/>'),
  pending: svg('<circle cx="8" cy="8" r="6.2"/><path d="M8 4.8V8l2.2 1.4"/>'),
  resolved: svg('<circle cx="8" cy="8" r="6.2"/><path d="M5.3 8.2l1.8 1.8 3.6-3.8"/>'),
  bell: svg('<path d="M4 11V7.5a4 4 0 018 0V11l1.2 1.4H2.8z"/><path d="M6.6 14h2.8"/>'),
  host: svg('<rect x="2" y="2.5" width="12" height="4.5" rx="1.2"/><rect x="2" y="9" width="12" height="4.5" rx="1.2"/><path d="M4.6 4.75h.1M4.6 11.25h.1"/>'),
  chevron: svg('<path d="M6 3.5L10.5 8 6 12.5"/>'),
  back: svg('<path d="M10 3.5L5.5 8l4.5 4.5"/>'),
  down: svg('<path d="M8 3v10M4 9l4 4 4-4"/>'),
  up: svg('<path d="M8 13V3M4 7l4-4 4 4"/>'),
  sun: svg('<circle cx="8" cy="8" r="3"/><path d="M8 1v1.6M8 13.4V15M1 8h1.6M13.4 8H15M3 3l1.1 1.1M11.9 11.9L13 13M3 13l1.1-1.1M11.9 4.1L13 3"/>'),
  moon: svg('<path d="M13.5 9.6A5.7 5.7 0 016.4 2.5 5.7 5.7 0 1013.5 9.6z"/>'),
  auto: svg('<circle cx="8" cy="8" r="6.2"/><path d="M8 1.8v12.4" /><path d="M8 1.8a6.2 6.2 0 010 12.4z" fill="currentColor"/>'),
};

export const SEV = {
  crit: { label: 'Critical', icon: icon.crit },
  serious: { label: 'Serious', icon: icon.serious },
  warn: { label: 'Warning', icon: icon.warn },
  info: { label: 'Info', icon: icon.info },
  good: { label: 'Resolved', icon: icon.ok },
};

export const STATUS = {
  ok: { label: 'Healthy', icon: icon.ok },
  warn: { label: 'Warning', icon: icon.warn },
  serious: { label: 'Serious', icon: icon.serious },
  crit: { label: 'Critical', icon: icon.crit },
  offline: { label: 'Offline', icon: icon.offline },
  pending: { label: 'Waiting', icon: icon.pending },
};
