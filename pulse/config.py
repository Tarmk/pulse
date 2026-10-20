"""Server settings: a TOML file plus PULSE_* environment overrides.

Secrets never have to live in the file: any string value written as "env:NAME" is read from that
environment variable instead (handy for webhook URLs in docker-compose or systemd).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo


@dataclass
class Thresholds:
    cpu_pct: float = 90.0  # sustained 10-minute average
    cpu_clear_pct: float = 80.0
    mem_pct: float = 92.0
    mem_clear_pct: float = 88.0
    disk_warn_pct: float = 85.0
    disk_crit_pct: float = 95.0
    disk_clear_pct: float = 82.0
    disk_full_hours: float = 24.0  # warn when the trend says the disk fills within this window
    cert_warn_days: int = 14
    cert_crit_days: int = 5
    latency_floor_ms: float = 150.0
    latency_factor: float = 3.0  # "laggy" = above max(floor, factor x the 24 h median)
    offline_after_s: int = 90


@dataclass
class AlertSettings:
    grace_s: int = 180  # a condition must stay false this long before it counts as resolved
    daily_cap: int = 20  # notifications per day (resolutions and criticals are never capped)
    quiet_hours: str = ""  # e.g. "01:00-08:00": non-critical notifications wait until it ends
    thresholds: Thresholds = field(default_factory=Thresholds)


@dataclass
class Settings:
    db: str = "pulse.db"
    host: str = "127.0.0.1"
    port: int = 8080
    timezone: str = "UTC"
    title: str = "Pulse"
    public: bool = False  # true = dashboard readable without logging in (ingest still needs tokens)
    password_hash: str = ""  # from `pulse password`; empty + public=false means the UI asks you to set one
    secret: str = ""  # cookie signing key; generated and stored in the DB if empty
    raw_retention_h: int = 48  # per-minute rows
    rollup_retention_d: int = 35  # 10-minute rows
    alerts: AlertSettings = field(default_factory=AlertSettings)
    notify: list[dict] = field(default_factory=list)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def _resolve(v):
    if isinstance(v, str) and v.startswith("env:"):
        return os.environ.get(v[4:], "")
    if isinstance(v, dict):
        return {k: _resolve(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_resolve(x) for x in v]
    return v


def load(path: str | None = None) -> Settings:
    data: dict = {}
    path = path or os.environ.get("PULSE_CONFIG")
    if path and os.path.exists(path):
        with open(path, "rb") as f:
            data = _resolve(tomllib.load(f))

    server = data.get("server", {})
    alerts = data.get("alerts", {})
    th = Thresholds(
        **{k: v for k, v in alerts.get("thresholds", {}).items() if k in Thresholds.__dataclass_fields__}
    )
    al = AlertSettings(
        **{k: v for k, v in alerts.items() if k in AlertSettings.__dataclass_fields__ and k != "thresholds"},
        thresholds=th,
    )
    s = Settings(
        **{
            k: v
            for k, v in server.items()
            if k in Settings.__dataclass_fields__ and k not in ("alerts", "notify")
        },
        alerts=al,
        notify=data.get("notify", []),
    )

    env = os.environ
    s.db = env.get("PULSE_DB", s.db)
    s.host = env.get("PULSE_HOST", s.host)
    s.port = int(env.get("PULSE_PORT", s.port))
    s.timezone = env.get("PULSE_TIMEZONE", s.timezone)
    s.password_hash = env.get("PULSE_PASSWORD_HASH", s.password_hash)
    s.secret = env.get("PULSE_SECRET", s.secret)
    if "PULSE_PUBLIC" in env:
        s.public = env["PULSE_PUBLIC"].lower() in ("1", "true", "yes")
    return s
