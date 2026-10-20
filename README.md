# Pulse

**Small, self-hosted monitoring for a handful of Linux servers.** Each server runs a tiny agent that has no dependencies. One small server stores the history in SQLite and decides when something is actually wrong. A fast dashboard shows it all, and alerts reach Discord, a webhook or WeChat.

[![CI](https://github.com/Tarmk/pulse/actions/workflows/ci.yml/badge.svg)](https://github.com/Tarmk/pulse/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-2a78d6)
![License: MIT](https://img.shields.io/badge/license-MIT-2a78d6)

**[Open the live demo →](https://tarmk.github.io/pulse/)** It shows six simulated servers and a week of incidents. All of them were produced by the real alert engine, not drawn by hand.

![Pulse overview in dark mode](docs/screenshots/overview-dark.png)

## Why

If you run a few VPSes, a game server or a side project, you want to know when a disk is about to fill, a service died or a box went dark. You don't want to run Prometheus, Grafana and Alertmanager to find out. You also don't want to be pinged forty times while a CPU graph wobbles around a threshold.

Pulse is the middle ground:

- **One file per server.** The agent is under 400 lines of standard-library Python. Copy it over and run it.
- **One small service in the middle.** It is built on FastAPI and SQLite and uses about 50 MB of RAM.
- **Alerts you can trust.** They are delayed, debounced and deduplicated, and they come with the fix steps written out.

## Features

- **Agent** (Python 3.11+, standard library only):
  - **Metrics:** CPU, load, memory, swap, disks, network throughput.
  - **Health:** systemd unit state, TLS certificate expiry, TCP latency to chosen targets.
  - **Offline buffering:** it keeps up to an hour of samples while the server is unreachable and sends them all when it comes back. Nothing is lost.
- **Storage:** per-minute data for 48 hours and 10-minute rollups for 35 days, in one SQLite file with WAL. Samples that arrive late merge into the right buckets.
- **Alert engine** with flap protection (details in [Alerts that don't cry wolf](#alerts-that-dont-cry-wolf)). Rules:

  | Rule | Fires when | Severity |
  |---|---|---|
  | `offline` | no report for max(90 s, 3 × the agent interval) | critical |
  | `cpu` | the 10-minute average is ≥ 90%; it clears below 80% | warning → serious |
  | `memory` | the 5-minute average is ≥ 92% | warning → serious |
  | `disk` | a mount is ≥ 85% full (≥ 95% is serious) | warning / serious |
  | `disk-trend` | a least-squares fit over 6 h says the disk fills within 24 h | serious |
  | `unit` | a watched systemd unit is not `active` | critical |
  | `cert` | a certificate expires within 14 days (serious under 5), or has expired | warning / serious / critical |
  | `probe` | under 50% of TCP connects succeed for 5 minutes | serious |
  | `latency` | the median RTT is above max(150 ms, 3 × the 24 h median) | warning |

- **Notifications:** Discord, any JSON webhook, and WeChat through Server酱. Quiet hours and a daily cap apply; criticals and "resolved" messages always get through.
- **Dashboard:**
  - **Overview:** a one-line verdict, a card per server, a 7-day incident timeline with availability.
  - **Server pages:** charts for 1 h / 24 h / 7 d.
  - **Events log.**
  - **Design:** dark and light themes, phone-friendly. Every chart has a table view.
  - **No frameworks:** no build step and no third-party JavaScript.
- **Security:**
  - Each host has its own token, stored only as a hash.
  - The dashboard has a PBKDF2 password, signed `SameSite=Strict` session cookies, a CSRF header check and login throttling.
  - A strict Content-Security-Policy is in place, with no inline scripts or styles.

| Server page (light) | Phone |
|---|---|
| <img src="docs/screenshots/host-light.png" alt="Server detail page in light mode" width="560"> | <img src="docs/screenshots/mobile-dark.png" alt="Overview on a phone" width="230"> |

## Quick start

### Try it in 30 seconds

```sh
pip install git+https://github.com/Tarmk/pulse
pulse demo            # http://127.0.0.1:8080, a simulated fleet that keeps reporting live
```

or `docker compose --profile demo up demo`.

### Monitor real servers

**1. Server.** Put it on any box, behind HTTPS.

```sh
pip install git+https://github.com/Tarmk/pulse
cp pulse.example.toml /etc/pulse/pulse.toml
pulse password                     # paste the hash into password_hash
pulse -c /etc/pulse/pulse.toml serve
```

The Docker equivalent is `docker compose up -d` with `pulse.toml` next to `docker-compose.yml`. [`deploy/`](deploy) has a systemd unit and a Caddy config for automatic TLS.

**2. Register a host.** This prints a token, once.

```sh
pulse -c /etc/pulse/pulse.toml host add web-1
```

**3. Agent.** Install it on each server you want to watch.

```sh
curl -fsSLO https://raw.githubusercontent.com/Tarmk/pulse/main/agent/install.sh
less install.sh                    # read before running anything as root
sudo sh install.sh https://pulse.example.com web-1
```

Then list the units, certificates and probes to watch in `/etc/pulse/agent.toml` ([example](agent/agent.example.toml)). To check what the agent sees on its own, run it once:

```sh
python3 agent/pulse_agent.py --once
```

## How it works

```mermaid
flowchart LR
    subgraph each server
      A["pulse-agent<br/>/proc · statvfs · systemctl<br/>TLS + TCP checks"]
    end
    A -- "POST /api/v1/ingest<br/>batched JSON, bearer token" --> I
    subgraph Pulse server
      I[ingest + validation] --> S[("SQLite<br/>1-min + 10-min buckets")]
      S --> E["alert engine<br/>every 30 s"]
      E --> S
      E --> N["notifier<br/>quiet hours · daily cap"]
      S --> API[read API]
    end
    N --> D[Discord / webhook / WeChat]
    API --> UI[dashboard]
```

**Agents push; the server never pulls.** Servers behind NAT or a firewall only need outbound HTTPS. A host that stops reporting is itself the signal: the `offline` rule.

**Two resolutions, written together.**
- Every sample updates a running average in its 1-minute bucket and its 10-minute bucket at once, with a count `n` per bucket.
- 24-hour charts read minutes; 7-day charts read the rollup.
- Retention is just a `DELETE` on each table with a different cutoff.
- No background compaction job is needed, and a batch that arrives an hour late lands in the right place.

**The disk forecast is computed inside SQLite.**
- `disk-trend` fits a straight line through six hours of disk usage.
- `SUM(x)`, `SUM(y)`, `SUM(xy)` and `SUM(x²)` in one query give the slope directly.
- If the line crosses 100% within a day, you hear about it before the disk is full, not after.

### Alerts that don't cry wolf

A raw threshold is noisy. A CPU sitting at 89–91% for an hour would raise and resolve an alert every few minutes. The engine puts four guards between a rule and your phone:

| Guard | What it does | Default |
|---|---|---|
| `show_after` | The condition must hold continuously before it appears at all. | 0–10 min per rule |
| **Grace period** | A raised alert only resolves after the condition has been clear for this long. While clearing, it shows as *clearing*. | 3 min |
| **Hysteresis** | Threshold rules clear lower than they trigger: 90% to raise, 80% to clear. | per rule |
| `notify_after` | How long before anyone is pinged. A warning that lasts that long escalates to *serious*. Each occurrence notifies once, plus one "Resolved". | 5–15 min per rule |

The demo includes exactly this case. A traffic surge holds `edge-1` around 90% CPU for 35 minutes, and the event log shows **one** alert, **one** notification and **one** resolution. There's a test for it too: `test_flapping_cpu_is_one_alert_not_a_stream`.

All evaluation takes an explicit `now`. That lets the same engine drive three things:

- the live server;
- the tests, which simulate days in milliseconds;
- the demo, which replays a week minute by minute through the real ingest path.

## API

Interactive docs are served at `/api/docs`.

| Method | Path | Auth | |
|---|---|---|---|
| `POST` | `/api/v1/ingest` | host token | One sample or `{"samples": [...]}`, up to 500 per batch |
| `GET` | `/api/v1/overview` | session | Fleet summary, open alerts, timeline, recent events |
| `GET` | `/api/v1/hosts/{name}` | session | One server: system facts, units, certs, probes, alerts, events |
| `GET` | `/api/v1/hosts/{name}/series?range=1h\|24h\|7d\|30d` | session | Metric series on a regular grid; gaps are `null` |
| `GET` | `/api/v1/events` | session | Event log |
| `GET` | `/api/v1/health` | none | Liveness, for container health checks |

## Development

```sh
pip install -e ".[dev]"
pytest                               # unit + API tests; the browser test runs if Playwright is installed
ruff check . && ruff format --check .
pulse demo --export site/            # the static live demo (what GitHub Pages serves)
```

CI runs lint, tests on Python 3.11–3.13, and a Playwright pass over the dashboard at desktop and phone widths. It also runs a real end-to-end check on a GitHub runner (agent → server → API) and a Docker build with a health check. The live demo is rebuilt every day, so its data always looks current.

## Design decisions

- **SQLite, not a time-series database.** A few servers at 15-second resolution is a few thousand rows an hour. One file is easy to back up and needs nothing else running.
- **A standard-library agent.** It installs on any distribution with Python, has no dependency conflicts, and is short enough to read before you run it as a service.
- **Plain JavaScript and hand-written SVG charts.** The whole dashboard is about 20 KB gzipped, needs no build, and works under a strict Content-Security-Policy. Colours come from one palette, chosen separately for light and dark and checked for colour-blind separation. Status always carries an icon and a word, never colour alone.

## Limitations

- **Linux only.** The agent reads `/proc`.
- **One dashboard password.** There are no user accounts or roles.
- **Not built for large fleets.** It's comfortable up to a few dozen hosts. Past that, use Prometheus.
- **Coarse latency.** It is TCP connect time, not ICMP, so it needs a port that answers.
- **Fixed rules.** Rules are code with configurable thresholds, not a query language.

## License

MIT
