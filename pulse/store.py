"""SQLite storage.

Two resolutions are written on every ingest:
  samples  per-minute buckets, kept `raw_retention_h` (default 48 h)  -> 1 h and 24 h charts
  rollup   10-minute buckets,  kept `rollup_retention_d` (35 days)    -> 7 d and 30 d charts
Each bucket keeps a running average plus a count `n`, so several agent samples landing in one bucket
(15 s interval -> 4 per minute) average correctly, and a late batch from a reconnecting agent simply
merges into the buckets it belongs to.

One connection, WAL mode, guarded by a lock. That comfortably handles dozens of hosts; this is a tool
for a handful of servers, not a TSDB.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import statistics
import threading
import time
from collections.abc import Iterable

from .models import Sample

RAW_STEP = 60
ROLLUP_STEP = 600
METRICS = ("cpu", "load1", "mem_pct", "swap_pct", "disk_pct", "rx_bps", "tx_bps")

SCHEMA = """
CREATE TABLE IF NOT EXISTS hosts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    token_hash TEXT NOT NULL UNIQUE,
    created_ts INTEGER NOT NULL,
    last_seen_ts INTEGER,
    latest TEXT
);
CREATE TABLE IF NOT EXISTS samples (
    host_id INTEGER NOT NULL, ts INTEGER NOT NULL, n INTEGER NOT NULL,
    cpu REAL, cpu_max REAL, load1 REAL, mem_pct REAL, swap_pct REAL, disk_pct REAL, rx_bps REAL, tx_bps REAL,
    PRIMARY KEY (host_id, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rollup (
    host_id INTEGER NOT NULL, ts INTEGER NOT NULL, n INTEGER NOT NULL,
    cpu REAL, cpu_max REAL, load1 REAL, mem_pct REAL, swap_pct REAL, disk_pct REAL, rx_bps REAL, tx_bps REAL,
    PRIMARY KEY (host_id, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS probe_samples (
    host_id INTEGER NOT NULL, target TEXT NOT NULL, ts INTEGER NOT NULL,
    n INTEGER NOT NULL, ok_n INTEGER NOT NULL, rtt REAL,
    PRIMARY KEY (host_id, target, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS probe_rollup (
    host_id INTEGER NOT NULL, target TEXT NOT NULL, ts INTEGER NOT NULL,
    n INTEGER NOT NULL, ok_n INTEGER NOT NULL, rtt REAL,
    PRIMARY KEY (host_id, target, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    host_id INTEGER,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    ref TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return "pls_" + secrets.token_urlsafe(24)


def _upsert_sql(table: str) -> str:
    sets = ", ".join(
        [f"{m} = ({m} * n + excluded.{m}) / (n + 1)" for m in METRICS]
        + ["cpu_max = max(cpu_max, excluded.cpu_max)", "n = n + 1"]
    )
    cols = "host_id, ts, n, cpu, cpu_max, " + ", ".join(METRICS[1:])
    return (
        f"INSERT INTO {table} ({cols}) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?) "
        f"ON CONFLICT (host_id, ts) DO UPDATE SET {sets}"
    )


def _probe_upsert_sql(table: str) -> str:
    # rtt averages only over successful probes, so one timeout doesn't drag the latency line to zero.
    return (
        f"INSERT INTO {table} (host_id, target, ts, n, ok_n, rtt) VALUES (?, ?, ?, 1, ?, ?) "
        "ON CONFLICT (host_id, target, ts) DO UPDATE SET "
        "rtt = CASE WHEN excluded.rtt IS NULL THEN rtt WHEN rtt IS NULL THEN excluded.rtt "
        "ELSE (rtt * ok_n + excluded.rtt) / (ok_n + 1) END, "
        "ok_n = ok_n + excluded.ok_n, n = n + 1"
    )


class Store:
    def __init__(self, path: str = ":memory:"):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self._sql_samples = _upsert_sql("samples")
        self._sql_rollup = _upsert_sql("rollup")
        self._sql_probe = _probe_upsert_sql("probe_samples")
        self._sql_probe_rollup = _probe_upsert_sql("probe_rollup")

    def close(self) -> None:
        self.db.close()

    # ---------------------------------------------------------------------------------------- kv
    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value) -> None:
        with self.lock:
            self.db.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE "
                "SET value = excluded.value",
                (key, json.dumps(value)),
            )

    # ---------------------------------------------------------------------------------------- hosts
    def add_host(self, name: str, now: float | None = None) -> str:
        token = new_token()
        with self.lock:
            self.db.execute(
                "INSERT INTO hosts (name, token_hash, created_ts) VALUES (?, ?, ?)",
                (name, hash_token(token), int(now or time.time())),
            )
        return token

    def rotate_token(self, name: str) -> str | None:
        token = new_token()
        with self.lock:
            cur = self.db.execute("UPDATE hosts SET token_hash = ? WHERE name = ?", (hash_token(token), name))
        return token if cur.rowcount else None

    def remove_host(self, name: str) -> bool:
        with self.lock:
            row = self.db.execute("SELECT id FROM hosts WHERE name = ?", (name,)).fetchone()
            if not row:
                return False
            hid = row[0]
            self.db.execute("BEGIN")
            for t in ("samples", "rollup", "probe_samples", "probe_rollup", "events"):
                self.db.execute(f"DELETE FROM {t} WHERE host_id = ?", (hid,))
            self.db.execute("DELETE FROM hosts WHERE id = ?", (hid,))
            self.db.execute("COMMIT")
        return True

    def host_by_token(self, token: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM hosts WHERE token_hash = ?", (hash_token(token),)).fetchone()

    def hosts(self) -> list[dict]:
        rows = self.db.execute("SELECT id, name, created_ts, last_seen_ts, latest FROM hosts ORDER BY name")
        return [self._host_dict(r) for r in rows]

    def host(self, name: str) -> dict | None:
        r = self.db.execute(
            "SELECT id, name, created_ts, last_seen_ts, latest FROM hosts WHERE name = ?", (name,)
        ).fetchone()
        return self._host_dict(r) if r else None

    @staticmethod
    def _host_dict(r: sqlite3.Row) -> dict:
        return {
            "id": r["id"],
            "name": r["name"],
            "created_ts": r["created_ts"],
            "last_seen_ts": r["last_seen_ts"],
            "latest": json.loads(r["latest"]) if r["latest"] else None,
        }

    # ---------------------------------------------------------------------------------------- ingest
    def ingest(self, host_id: int, samples: Iterable[Sample], now: float | None = None) -> list[dict]:
        """Store samples for one host. Returns events worth logging (first contact, reboot)."""
        now = int(now or time.time())
        hid = host_id
        events: list[dict] = []
        samples = sorted(samples, key=lambda s: s.ts)
        with self.lock:
            row = self.db.execute("SELECT latest FROM hosts WHERE id = ?", (hid,)).fetchone()
            latest = json.loads(row[0]) if row and row[0] else None
            self.db.execute("BEGIN")
            try:
                for s in samples:
                    # Never trust the agent clock blindly: clamp samples from the future to now.
                    ts = min(s.ts, now)
                    swap_pct = 100.0 * s.mem.swap_used / s.mem.swap_total if s.mem.swap_total else 0.0
                    vals = (
                        s.cpu.pct,
                        s.cpu.pct,
                        s.cpu.load1,
                        s.mem_pct,
                        swap_pct,
                        s.disk_pct,
                        s.net.rx_bps,
                        s.net.tx_bps,
                    )
                    self.db.execute(self._sql_samples, (hid, ts - ts % RAW_STEP, *vals))
                    self.db.execute(self._sql_rollup, (hid, ts - ts % ROLLUP_STEP, *vals))
                    for p in s.probes:
                        rtt = p.rtt_ms if p.ok else None
                        self.db.execute(self._sql_probe, (hid, p.target, ts - ts % RAW_STEP, int(p.ok), rtt))
                        self.db.execute(
                            self._sql_probe_rollup, (hid, p.target, ts - ts % ROLLUP_STEP, int(p.ok), rtt)
                        )
                if samples:
                    last = samples[-1]
                    prev_boot = (latest or {}).get("system", {}).get("boot_ts")
                    if latest is None:
                        events.append(
                            {
                                "kind": "host",
                                "severity": "info",
                                "title": "Started reporting",
                                "detail": f"{last.system.os} · {last.system.cpus} CPU",
                            }
                        )
                    elif prev_boot and abs(last.system.boot_ts - prev_boot) > 120:
                        events.append(
                            {
                                "kind": "host",
                                "severity": "info",
                                "title": "Rebooted",
                                "detail": "Boot time changed since the last report.",
                            }
                        )
                    snap = last.model_dump()
                    snap["ts"] = min(last.ts, now)
                    snap["mem_pct"] = last.mem_pct
                    snap["disk_pct"] = last.disk_pct
                    for d in snap["disks"]:
                        denom = d["used"] + d["free"]
                        d["pct"] = round(100 * d["used"] / denom, 1) if denom else 0.0
                    self.db.execute(
                        "UPDATE hosts SET last_seen_ts = ?, latest = ? WHERE id = ?",
                        (snap["ts"], json.dumps(snap), hid),
                    )
                for e in events:
                    self.add_event(now, e["kind"], e["severity"], e["title"], e["detail"], hid)
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return events

    # ---------------------------------------------------------------------------------------- queries
    def series(self, host_id: int, start: int, end: int, step: int) -> dict:
        """Metrics on a regular grid from start to end; missing buckets are None (drawn as gaps)."""
        table = "samples" if step < ROLLUP_STEP or start > end - 3600 * 47 else "rollup"
        avg = ", ".join(f"SUM({m} * n) / SUM(n) AS {m}" for m in METRICS)
        rows = self.db.execute(
            f"SELECT (ts / ?) * ? AS b, {avg}, MAX(cpu_max) AS cpu_max FROM {table} "
            "WHERE host_id = ? AND ts >= ? AND ts < ? GROUP BY b ORDER BY b",
            (step, step, host_id, start - start % step, end),
        ).fetchall()
        by_b = {r["b"]: r for r in rows}
        grid = list(range(start - start % step, end, step))
        out: dict = {"ts": grid, "step": step}
        for m in (*METRICS, "cpu_max"):
            out[m] = [None if b not in by_b or by_b[b][m] is None else round(by_b[b][m], 2) for b in grid]
        out["probes"] = self.probe_series(host_id, start, end, step)
        return out

    def probe_series(self, host_id: int, start: int, end: int, step: int) -> dict[str, dict]:
        table = "probe_samples" if step < ROLLUP_STEP or start > end - 3600 * 47 else "probe_rollup"
        rows = self.db.execute(
            f"SELECT target, (ts / ?) * ? AS b, SUM(rtt * ok_n) / NULLIF(SUM(CASE WHEN rtt IS NULL THEN 0 "
            f"ELSE ok_n END), 0) AS rtt, SUM(ok_n) * 1.0 / SUM(n) AS ok FROM {table} "
            "WHERE host_id = ? AND ts >= ? AND ts < ? GROUP BY target, b ORDER BY target, b",
            (step, step, host_id, start - start % step, end),
        ).fetchall()
        grid = list(range(start - start % step, end, step))
        per: dict[str, dict] = {}
        for r in rows:
            per.setdefault(r["target"], {})[r["b"]] = r
        out = {}
        for target, by_b in per.items():
            out[target] = {
                "rtt": [
                    round(by_b[b]["rtt"], 1) if b in by_b and by_b[b]["rtt"] is not None else None
                    for b in grid
                ],
                "ok": [round(by_b[b]["ok"], 3) if b in by_b else None for b in grid],
            }
        return out

    def window_avg(self, host_id: int, metric: str, since: int) -> tuple[float | None, int]:
        """Average of a metric over minute buckets since `since`, plus how many buckets had data."""
        assert metric in METRICS
        r = self.db.execute(
            f"SELECT SUM({metric} * n) / SUM(n), COUNT(*) FROM samples WHERE host_id = ? AND ts >= ?",
            (host_id, since),
        ).fetchone()
        return r[0], r[1]

    def trend(self, host_id: int, metric: str, since: int) -> dict | None:
        """Least-squares line through a metric's minute buckets since `since`, computed inside SQLite.
        Returns {"n", "span_s", "slope_per_s", "last"} or None without data."""
        assert metric in METRICS
        r = self.db.execute(
            f"SELECT COUNT(*) AS n, MIN(ts) AS t0, MAX(ts) AS t1, SUM(ts - ?) AS sx, SUM({metric}) AS sy, "
            f"SUM((ts - ?) * (ts - ?)) AS sxx, SUM((ts - ?) * {metric}) AS sxy FROM samples "
            f"WHERE host_id = ? AND ts >= ? AND {metric} IS NOT NULL",
            (since, since, since, since, host_id, since),
        ).fetchone()
        n = r["n"]
        if not n:
            return None
        denom = n * r["sxx"] - r["sx"] ** 2
        slope = (n * r["sxy"] - r["sx"] * r["sy"]) / denom if denom else 0.0
        last = self.db.execute(
            f"SELECT {metric} FROM samples WHERE host_id = ? AND ts = ?", (host_id, r["t1"])
        ).fetchone()[0]
        return {"n": n, "span_s": r["t1"] - r["t0"], "slope_per_s": slope, "last": last}

    def probe_stats(self, host_id: int, since: int, coarse: bool = False) -> dict[str, dict]:
        """Per target: success ratio and median RTT since `since`. `coarse` reads the 10-minute rollup,
        which is plenty for a 24 h "what's normal" baseline and ten times cheaper."""
        table = "probe_rollup" if coarse else "probe_samples"
        out: dict[str, dict] = {}
        for target, n, ok_n, rtt in self.db.execute(
            f"SELECT target, n, ok_n, rtt FROM {table} WHERE host_id = ? AND ts >= ?", (host_id, since)
        ):
            d = out.get(target)
            if d is None:
                d = out[target] = {"n": 0, "ok_n": 0, "rtts": []}
            d["n"] += n
            d["ok_n"] += ok_n
            if rtt is not None:
                d["rtts"].append(rtt)
        return {
            t: {
                "ok_ratio": d["ok_n"] / d["n"] if d["n"] else None,
                "median_rtt": statistics.median(d["rtts"]) if d["rtts"] else None,
                "buckets": len(d["rtts"]),
                "samples": d["n"],
            }
            for t, d in out.items()
        }

    # ---------------------------------------------------------------------------------------- events
    def add_event(
        self,
        ts: float,
        kind: str,
        severity: str,
        title: str,
        detail: str = "",
        host_id: int | None = None,
        ref: str | None = None,
    ) -> None:
        """`ref` ties an alert's "raised" and "resolved" events together (it is the alert key)."""
        with self.lock:
            self.db.execute(
                "INSERT INTO events (ts, host_id, kind, severity, title, detail, ref) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (int(ts), host_id, kind, severity, title, detail, ref),
            )

    def events(self, limit: int = 100, host_id: int | None = None, since: int | None = None) -> list[dict]:
        q = (
            "SELECT e.id, e.ts, e.kind, e.severity, e.title, e.detail, e.ref, h.name AS host FROM events e "
            "LEFT JOIN hosts h ON h.id = e.host_id WHERE 1=1"
        )
        args: list = []
        if host_id is not None:
            q += " AND e.host_id = ?"
            args.append(host_id)
        if since is not None:
            q += " AND e.ts >= ?"
            args.append(since)
        q += " ORDER BY e.ts DESC, e.id DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.db.execute(q, args)]

    def incidents(self, since: int) -> list[dict]:
        """Alert occurrences overlapping [since, now], built by pairing raised/resolved events on `ref`.
        Open ones have end_ts None."""
        rows = self.db.execute(
            "SELECT e.ts, e.kind, e.severity, e.title, e.ref, h.name AS host FROM events e "
            "JOIN hosts h ON h.id = e.host_id WHERE e.ref IS NOT NULL AND e.kind IN ('alert', 'resolved') "
            "AND e.ts >= ? ORDER BY e.ts, e.id",
            (since - 30 * 86400,),
        ).fetchall()
        open_: dict[str, dict] = {}
        out: list[dict] = []
        for r in rows:
            if r["kind"] == "alert":
                open_[r["ref"]] = {
                    "host": r["host"],
                    "ref": r["ref"],
                    "severity": r["severity"],
                    "title": r["title"],
                    "start_ts": r["ts"],
                    "end_ts": None,
                }
            elif r["ref"] in open_:
                inc = open_.pop(r["ref"])
                inc["end_ts"] = r["ts"]
                if inc["end_ts"] >= since:
                    out.append(inc)
        return sorted(out + list(open_.values()), key=lambda i: i["start_ts"])

    # ---------------------------------------------------------------------------------------- alert state
    def load_alerts(self) -> dict[str, dict]:
        return {r[0]: json.loads(r[1]) for r in self.db.execute("SELECT key, data FROM alerts")}

    def save_alerts(self, state: dict[str, dict]) -> None:
        with self.lock:
            self.db.execute("BEGIN")
            self.db.execute("DELETE FROM alerts")
            self.db.executemany(
                "INSERT INTO alerts (key, data) VALUES (?, ?)", [(k, json.dumps(v)) for k, v in state.items()]
            )
            self.db.execute("COMMIT")

    # ---------------------------------------------------------------------------------------- housekeeping
    def retention(self, now: float, raw_h: int = 48, rollup_d: int = 35, events_d: int = 90) -> None:
        now = int(now)
        with self.lock:
            self.db.execute("DELETE FROM samples WHERE ts < ?", (now - raw_h * 3600,))
            self.db.execute("DELETE FROM probe_samples WHERE ts < ?", (now - raw_h * 3600,))
            self.db.execute("DELETE FROM rollup WHERE ts < ?", (now - rollup_d * 86400,))
            self.db.execute("DELETE FROM probe_rollup WHERE ts < ?", (now - rollup_d * 86400,))
            self.db.execute("DELETE FROM events WHERE ts < ?", (now - events_d * 86400,))
