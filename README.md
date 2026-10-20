# Pulse

[![CI](https://github.com/Tarmk/pulse/actions/workflows/ci.yml/badge.svg)](https://github.com/Tarmk/pulse/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-blue)

Lightweight, self-hosted monitoring for small groups of Linux servers.

Pulse has two parts: an agent that runs on each host, and a server that stores metrics in SQLite, evaluates alert rules and serves a web dashboard. The agent is a single Python file with no dependencies.

**Demo:** https://tarmk.github.io/pulse/ (simulated data)

![Dashboard](docs/screenshots/overview-dark.png)

## Features

- Collects CPU, load, memory, disk, network, systemd unit status, TLS certificate expiry and TCP latency
- Agent buffers data while the server is unreachable and sends it when the connection returns
- 1-minute resolution for 48 hours, 10-minute rollups for 35 days
- Alert rules with hysteresis and a resolve delay, so values that fluctuate around a threshold don't produce repeated alerts
- Disk usage forecast (alerts when a disk is projected to fill within 24 hours)
- Notifications through Discord, a generic webhook, or ServerChan (WeChat), with quiet hours and a daily limit
- Dashboard with host overview, per-host charts, a 7-day incident timeline and an event log
- Per-host API tokens and a password-protected dashboard

| Host details | Mobile |
|---|---|
| <img src="docs/screenshots/host-light.png" alt="Host details page" width="560"> | <img src="docs/screenshots/mobile-dark.png" alt="Overview on mobile" width="230"> |

## Getting started

### Run the demo

```sh
pip install git+https://github.com/Tarmk/pulse
pulse demo
```

Then open http://127.0.0.1:8080. With Docker: `docker compose --profile demo up demo`.

### Install the server

```sh
pip install git+https://github.com/Tarmk/pulse
cp pulse.example.toml /etc/pulse/pulse.toml
pulse password                                  # copy the hash into password_hash
pulse -c /etc/pulse/pulse.toml serve
```

A Docker Compose file, a systemd unit and a Caddy example are included (see [`deploy/`](deploy)). Run the server behind a reverse proxy with TLS.

### Add a host

Create a token for the host on the server:

```sh
pulse -c /etc/pulse/pulse.toml host add web-1
```

Then install the agent on the host:

```sh
curl -fsSLO https://raw.githubusercontent.com/Tarmk/pulse/main/agent/install.sh
sudo sh install.sh https://pulse.example.com web-1
```

The installer asks for the token and sets up a `pulse-agent` systemd service. Edit `/etc/pulse/agent.toml` to choose which units, certificates and probes to check (see [`agent.example.toml`](agent/agent.example.toml)).

To see what the agent collects without sending anything:

```sh
python3 agent/pulse_agent.py --once
```

## Configuration

The server is configured with a TOML file. See [`pulse.example.toml`](pulse.example.toml) for all options. Any setting under `[server]` can also be set with an environment variable (`PULSE_DB`, `PULSE_PORT`, `PULSE_PASSWORD_HASH`, ...), and values written as `"env:NAME"` are read from the environment, which keeps webhook URLs out of the file.

## Alert rules

| Rule | Condition | Severity |
|---|---|---|
| `offline` | No data for 90 s (or 3 agent intervals) | critical |
| `cpu` | 10-minute average ≥ 90%, clears below 80% | warning |
| `memory` | 5-minute average ≥ 92%, clears below 88% | warning |
| `disk` | Mount ≥ 85% full (serious at 95%) | warning / serious |
| `disk-trend` | Linear trend over 6 h reaches 100% within 24 h | serious |
| `unit` | Watched systemd unit not active | critical |
| `cert` | Certificate expires within 14 days (serious within 5, critical once expired) | warning to critical |
| `probe` | Fewer than 50% of TCP connections succeed over 5 minutes | serious |
| `latency` | Median RTT above max(150 ms, 3× the 24 h median) | warning |

Thresholds are configurable. Warnings that last past their notification delay are escalated to serious. See [docs/alerting.md](docs/alerting.md) for how alerts are raised, delayed and resolved.

## API

Interactive API docs are available at `/api/docs`.

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/api/v1/ingest` | Host token | Submit a sample or a batch (`{"samples": [...]}`) |
| `GET` | `/api/v1/overview` | Session | Hosts, active alerts, incident timeline, recent events |
| `GET` | `/api/v1/hosts/{name}` | Session | Host details |
| `GET` | `/api/v1/hosts/{name}/series?range=1h` | Session | Time series (`1h`, `24h`, `7d`, `30d`) |
| `GET` | `/api/v1/events` | Session | Event log |
| `GET` | `/api/v1/health` | None | Health check |

## Development

```sh
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check .
```

The browser tests in `tests/test_ui.py` need Playwright (`pip install playwright && playwright install chromium`). `pulse demo --export site/` builds the static demo that is deployed to GitHub Pages.

See [docs/architecture.md](docs/architecture.md) for an overview of the code.

## Limitations

- The agent supports Linux only.
- The dashboard has a single shared password; there are no user accounts.
- Latency checks use TCP connect time, not ICMP.
- Designed for tens of hosts, not hundreds.

## License

[MIT](LICENSE)
