# Architecture

```mermaid
flowchart LR
    A[pulse-agent] -- "HTTPS POST /api/v1/ingest" --> B[Ingest]
    B --> C[(SQLite)]
    C --> D[Alert engine]
    D --> C
    D --> E[Notifications]
    C --> F[Read API]
    F --> G[Dashboard]
```

Agents push data to the server; the server never connects to the hosts. Hosts behind NAT only need outbound HTTPS, and a host that stops sending data is reported by the `offline` rule.

## Code layout

| Path | Contents |
|---|---|
| `agent/pulse_agent.py` | The agent: reads `/proc`, `statvfs` and `systemctl`, checks certificates and TCP latency, buffers and sends samples |
| `pulse/models.py` | Pydantic models for agent payloads |
| `pulse/store.py` | SQLite schema, ingest, queries and retention |
| `pulse/rules.py` | Alert rules and the alert engine |
| `pulse/notify.py` | Notification channels and the dispatcher |
| `pulse/app.py` | FastAPI application, authentication and security headers |
| `pulse/auth.py` | Password hashing, session cookies, login throttling |
| `pulse/views.py` | JSON documents returned to the dashboard |
| `pulse/demo.py` | Simulated hosts for the demo and the static export |
| `pulse/web/` | Dashboard (HTML, CSS and JavaScript, no build step) |

## Storage

Each sample is written to two tables:

- `samples`: 1-minute buckets, kept for 48 hours, used for the 1 h and 24 h charts
- `rollup`: 10-minute buckets, kept for 35 days, used for the 7 d and 30 d charts

Buckets hold a running average and a sample count, so several samples in the same minute and late batches from a reconnecting agent are merged correctly. Retention is a `DELETE` per table with a different cutoff; no separate compaction job is needed.

SQLite runs in WAL mode with a single shared connection. This is enough for the intended scale (tens of hosts reporting every 15 seconds).

## Security

- Each host has its own API token. Only a SHA-256 hash is stored.
- The dashboard password is hashed with PBKDF2-SHA256. Sessions use HMAC-signed cookies with `SameSite=Strict`.
- Login requests must include an `X-Pulse` header, which cross-site requests cannot set without a CORS preflight.
- Failed logins are throttled per IP address.
- The Content-Security-Policy disallows inline scripts and styles. Chart colours are applied through CSS classes for this reason.

## Demo

`pulse/demo.py` generates a week of data for six hosts and feeds it through the normal ingest path and alert engine, minute by minute. `pulse demo` serves this with live updates. `pulse demo --export DIR` writes the dashboard and JSON snapshots of the API responses to `DIR`; the dashboard detects the static build and shifts timestamps so relative times stay current. The GitHub Pages workflow rebuilds the export daily.
