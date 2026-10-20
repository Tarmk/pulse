"""A simulated fleet, used for `pulse demo` and for the static live demo on GitHub Pages.

The simulator produces the exact payloads a real agent would send, and they go through the real
ingest path, storage and alert engine minute by minute. So every alert, notification and "resolved"
in the demo is the engine's own output, not hand-written fixtures.

The week ends at `anchor` (the moment the demo starts) and contains a few scripted incidents:
  api-1     api.service crashes 6 h ago and is down for 12 minutes
  api-2     goes dark for 38 minutes 30 h ago, then comes back rebooted
  edge-1    a traffic surge 12 h ago holds CPU near 90% for 35 minutes (hysteresis keeps it ONE alert)
  db-1      a runaway log has been filling the disk since 15 h ago (trend alert fires hours early)
  worker-1  CPU pinned for the last 25 minutes
  mc-1      a Minecraft server: evening player peaks, and a 25-minute latency spike ~3 h ago
  edge-1    one TLS certificate is 9 days from expiry
"""

from __future__ import annotations

import json
import math
import random
import shutil
import threading
import time
from pathlib import Path

from . import views
from .config import Settings
from .models import Sample
from .notify import Dispatcher, Recorder
from .rules import Engine
from .store import Store

H = 3600
D = 86400
GB = 1024**3


def _day(t: float, peak_hour: float, width: float = 5.0) -> float:
    """0..1 daily curve peaking at `peak_hour` local time (UTC+8)."""
    h = ((t + 8 * H) % D) / H
    d = min(abs(h - peak_hour), 24 - abs(h - peak_hour))
    return math.exp(-((d / width) ** 2))


HOSTS = {
    "edge-1": {
        "cpus": 2,
        "os": "Debian GNU/Linux 12 (bookworm)",
        "mem": 2 * GB,
        "disk": 40 * GB,
        "units": ["caddy.service", "pulse-agent.service"],
        "certs": [("status.example.org", 9), ("example.org", 61)],
        "probes": [("1.1.1.1:443", 3.2), ("api-1:8000", 0.9)],
        "uptime_d": 41,
    },
    "api-1": {
        "cpus": 4,
        "os": "Ubuntu 24.04.1 LTS",
        "mem": 8 * GB,
        "disk": 80 * GB,
        "units": ["api.service", "redis-server.service", "pulse-agent.service"],
        "certs": [],
        "probes": [("db-1:5432", 0.6)],
        "uptime_d": 23,
    },
    "api-2": {
        "cpus": 4,
        "os": "Ubuntu 24.04.1 LTS",
        "mem": 8 * GB,
        "disk": 80 * GB,
        "units": ["api.service", "redis-server.service", "pulse-agent.service"],
        "certs": [],
        "probes": [("db-1:5432", 0.7)],
        "uptime_d": 23,
    },
    "db-1": {
        "cpus": 8,
        "os": "Debian GNU/Linux 12 (bookworm)",
        "mem": 32 * GB,
        "disk": 500 * GB,
        "units": ["postgresql.service", "pulse-agent.service"],
        "certs": [],
        "probes": [],
        "uptime_d": 88,
    },
    "worker-1": {
        "cpus": 4,
        "os": "Ubuntu 24.04.1 LTS",
        "mem": 16 * GB,
        "disk": 120 * GB,
        "units": ["worker.service", "cron.service", "pulse-agent.service"],
        "certs": [],
        "probes": [("db-1:5432", 0.8)],
        "uptime_d": 12,
    },
    "mc-1": {
        "cpus": 6,
        "os": "Debian GNU/Linux 12 (bookworm)",
        "mem": 24 * GB,
        "disk": 200 * GB,
        "units": ["minecraft.service", "velocity.service", "pulse-agent.service"],
        "certs": [],
        "probes": [("1.1.1.1:443", 18.0)],
        "uptime_d": 6,
    },
}

API2_GAP = (30 * H, 30 * H - 38 * 60)  # age window when api-2 is dark
API1_CRASH = (6 * H, 6 * H - 12 * 60)
EDGE_SURGE = (12 * H, 12 * H - 35 * 60)
WORKER_PIN = (25 * 60, -20 * 60)  # keeps going 20 min into a live demo, then clears
MC_LAG = (2 * H + 50 * 60, 2 * H + 25 * 60)
DB_RAMP_START = 15 * H


def _within(age: float, window: tuple[float, float]) -> bool:
    return window[1] < age <= window[0]


class Sim:
    def __init__(self, anchor: float, seed: int = 7):
        self.anchor = anchor
        self.rng = random.Random(seed)
        self.ar: dict[tuple[str, str], float] = {}

    def _noise(self, host: str, key: str, sigma: float, phi: float = 0.85) -> float:
        """AR(1) noise: wiggles like a real metric instead of white static."""
        v = phi * self.ar.get((host, key), 0.0) + self.rng.gauss(0, sigma)
        self.ar[(host, key)] = v
        return v

    def payload(self, name: str, t: float) -> dict | None:
        spec = HOSTS[name]
        age = self.anchor - t
        if name == "api-2" and _within(age, API2_GAP):
            return None
        n = self._noise
        clamp = lambda v, lo=0.0, hi=100.0: max(lo, min(hi, v))  # noqa: E731
        work = _day(t, 15)
        evening = _day(t, 21.5, 3.0)

        if name == "edge-1":
            cpu = 7 + 10 * work + n(name, "cpu", 1.5)
            rx = (25 + 70 * work) * 1e6
            if _within(age, EDGE_SURGE):
                cpu = 90.5 + n(name, "surge", 2.2, 0.6)
                rx *= 4.5
            mem, disk_pct = 37 + n(name, "mem", 0.6), 41 + 0.4 * (1 - age / (7 * D))
            tx = rx * 1.15
        elif name in ("api-1", "api-2"):
            cpu = 16 + 34 * work + n(name, "cpu", 3)
            mem, disk_pct = (
                61 + n(name, "mem", 0.8) + (2 if name == "api-2" else 0),
                52 + (3 if name == "api-2" else 0),
            )
            rx = (35 + 95 * work) * 1e6 + abs(n(name, "rx", 4e6))
            tx = rx * 1.6
            if name == "api-1" and _within(age, API1_CRASH):
                cpu, rx, tx = 3 + n(name, "idle", 0.5), rx * 0.05, tx * 0.05
        elif name == "db-1":
            cpu = 11 + 22 * work + n(name, "cpu", 2.5)
            mem = 78 + n(name, "mem", 0.5)
            ramp = max(0.0, DB_RAMP_START - max(age, -6 * H)) / H
            disk_pct = 64 + 6 * (1 - min(age, 7 * D) / (7 * D)) + 1.27 * ramp
            rx, tx = (40 + 60 * work) * 1e6, (55 + 80 * work) * 1e6
        elif name == "worker-1":
            cpu = 24 + 18 * work + n(name, "cpu", 4)
            if _within(age, WORKER_PIN):
                cpu = 96 + n(name, "pin", 1.2, 0.5)
            mem, disk_pct = 55 + n(name, "mem", 1.5), 47
            rx, tx = (8 + 12 * work) * 1e6, (6 + 9 * work) * 1e6
        else:  # mc-1
            players = evening + 0.15 * work
            cpu = 12 + 58 * players + n(name, "cpu", 3)
            mem, disk_pct = 72 + 10 * players + n(name, "mem", 0.7), 63 + 0.8 * (1 - age / (7 * D))
            rx, tx = (4 + 45 * players) * 1e6, (9 + 130 * players) * 1e6

        jitter = 1 + n(name, "netj", 0.06, 0.8)  # traffic is never a perfectly smooth curve
        rx, tx = rx * jitter, tx * (1 + n(name, "netk", 0.06, 0.8))
        boot = self.anchor - spec["uptime_d"] * D
        if name == "api-2" and age <= API2_GAP[1]:
            boot = self.anchor - API2_GAP[1] + 40
        units = {u: "active" for u in spec["units"]}
        if name == "api-1" and _within(age, API1_CRASH):
            units["api.service"] = "failed"
        probes = []
        for target, base in spec["probes"]:
            rtt = base * (1 + abs(n(name, "rtt" + target, 0.08, 0.7)))
            if name == "mc-1" and _within(age, MC_LAG):
                rtt = 190 + n(name, "lag", 15, 0.5)
            probes.append({"target": target, "ok": True, "rtt_ms": round(max(0.2, rtt), 1)})

        disk_pct = clamp(disk_pct, 0, 97)
        used = int(spec["disk"] * disk_pct / 100)
        return {
            "v": 1,
            "ts": int(t),
            "interval": 15,
            "agent": "0.1.0",
            "system": {
                "name": name,
                "os": spec["os"],
                "kernel": "6.1.0-28-amd64",
                "arch": "x86_64",
                "cpus": spec["cpus"],
                "boot_ts": int(boot),
            },
            "cpu": {
                "pct": round(clamp(cpu), 1),
                "load1": round(clamp(cpu) / 100 * spec["cpus"] * 1.1, 2),
                "load5": round(clamp(cpu) / 100 * spec["cpus"], 2),
                "load15": round(clamp(cpu) / 100 * spec["cpus"] * 0.9, 2),
            },
            "mem": {
                "total": spec["mem"],
                "used": int(spec["mem"] * clamp(mem) / 100),
                "swap_total": 2 * GB,
                "swap_used": int(0.02 * GB),
            },
            "disks": [{"mount": "/", "total": spec["disk"], "used": used, "free": spec["disk"] - used}],
            "net": {"rx_bps": max(0, round(rx)), "tx_bps": max(0, round(tx))},
            "units": units,
            "certs": [
                {"target": c, "expires_ts": int(self.anchor + days * D), "error": None}
                for c, days in spec["certs"]
            ],
            "probes": probes,
        }


def demo_settings() -> Settings:
    s = Settings(db=":memory:", title="Pulse demo", public=True, timezone="UTC")
    return s


def build(
    anchor: float | None = None, days: int = 7, log=print
) -> tuple[Store, Engine, Settings, Sim, Recorder]:
    """Replay `days` of simulated history through ingest + alert engine. Returns the live objects."""
    anchor = int(anchor or time.time())
    anchor -= anchor % 60
    settings = demo_settings()
    store = Store(":memory:")
    rec = Recorder("Discord")
    disp = Dispatcher([rec], store, settings, sync=True)
    engine = Engine(store, settings, disp, log=log)
    sim = Sim(anchor)
    ids = {}
    for name in HOSTS:
        store.add_host(name, now=anchor - days * D - 600)
        ids[name] = store.host(name)["id"]

    start = anchor - days * D
    t0 = time.time()
    for t in range(start, anchor + 1, 60):
        for name in HOSTS:
            p = sim.payload(name, t)
            if p is not None:
                store.ingest(ids[name], [Sample.model_validate(p)], now=t)
        # Every minute for the last two days (where the incidents are), every 5 before that.
        if anchor - t <= 2 * D or (t - start) % 300 == 0:
            engine.evaluate(t)
    log(
        f"demo: simulated {days} days for {len(HOSTS)} hosts in {time.time() - t0:.1f}s, "
        f"{len(engine.items)} active alerts, {len(rec.sent)} notifications"
    )
    return store, engine, settings, sim, rec


def run_live(store: Store, engine: Engine, sim: Sim, stop: threading.Event, every: int = 15) -> None:
    """Keep the simulated fleet reporting in real time (for `pulse demo`)."""
    ids = {h["name"]: h["id"] for h in store.hosts()}
    while not stop.wait(every):
        t = time.time()
        for name in HOSTS:
            p = sim.payload(name, t)
            if p is not None:
                store.ingest(ids[name], [Sample.model_validate(p)], now=t)


def export_static(out: Path, web: Path, anchor: float | None = None, days: int = 7, log=print) -> None:
    """Write a static copy of the dashboard plus JSON snapshots of every API response it needs."""
    store, engine, settings, _sim, _rec = build(anchor, days=days, log=log)
    now = int(anchor or time.time())
    now -= now % 60
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(web, out)
    data = out / "demo-data"
    (data / "hosts").mkdir(parents=True)

    def dump(rel: str, obj) -> None:
        p = data / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, separators=(",", ":")))

    dump(
        "session.json",
        {
            "title": settings.title,
            "public": True,
            "password_set": False,
            "authenticated": True,
            "static_demo": True,
        },
    )
    dump("overview.json", views.overview(store, engine, settings, now))
    dump("events.json", {"generated_ts": now, "events": store.events(limit=300)})
    for h in store.hosts():
        dump(f"hosts/{h['name']}.json", views.host_detail(store, engine, settings, h["name"], now))
        for r in ("1h", "24h", "7d"):
            dump(f"hosts/{h['name']}/series-{r}.json", views.series(store, h["name"], r, now))
    index = out / "index.html"
    index.write_text(index.read_text().replace('content="live"', 'content="static"'))
    (out / ".nojekyll").write_text("")
    log(f"demo: static site written to {out}")
