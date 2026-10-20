"""Alert rules and the engine that turns them into alerts people can trust.

A *rule* looks at one host and yields Findings: "this is true right now". The *engine* decides what a
human sees and when they get pinged. Raw conditions are noisy, so the engine adds:

  show_after    A finding must hold continuously this long before it appears at all.
  grace         Once raised, an alert only resolves after the condition has been false for `grace_s`
                (default 3 min). A metric bouncing around a threshold stays ONE alert instead of a
                stream of raised/resolved pairs. While it is clearing it shows as "recovering".
  hysteresis    Threshold rules clear at a lower value than they trigger (CPU raises at 90%, clears
                below 80%), passed in through `ctx.active(key)`.
  notify_after  How long a finding must last before it is pushed. A warning that lasts that long is
                escalated to "serious". Each occurrence notifies once, plus one "Resolved" message.

Everything is evaluated against an explicit `now`, so the same code drives the live server, the tests
and the demo's simulated week.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from . import fmt
from .config import Settings, Thresholds

SEV_RANK = {"info": 0, "warn": 1, "serious": 2, "crit": 3}
OK_UNIT_STATES = {"active", "reloading"}


@dataclass
class Finding:
    key: str
    host_id: int
    host: str
    rule: str
    severity: str
    title: str
    detail: str
    fix: list[str] = field(default_factory=list)
    show_after: int = 0
    notify_after: int | None = None


@dataclass
class Ctx:
    store: object
    settings: Settings
    now: int
    active: Callable[[str], bool]
    memo: dict = field(default_factory=dict)

    @property
    def th(self) -> Thresholds:
        return self.settings.alerts.thresholds

    def cached(self, name: str, every: int, fn):
        """Reuse an expensive, slow-moving result (24 h baselines, 6 h trends) for `every` seconds."""
        key = (name, self.now // every)
        if key not in self.memo:
            self.memo[key] = fn()
        return self.memo[key]


# ------------------------------------------------------------------------------------------------ rules
def offline(ctx: Ctx, h: dict) -> Iterable[Finding]:
    last = h["last_seen_ts"]
    if last is None:
        return
    interval = (h["latest"] or {}).get("interval", 15)
    limit = max(ctx.th.offline_after_s, 3 * interval)
    age = ctx.now - last
    if age > limit:
        yield Finding(
            f"{h['name']}:offline",
            h["id"],
            h["name"],
            "offline",
            "crit",
            f"{h['name']} stopped reporting",
            f"No data for {fmt.dur(age)}. Either the server is down or its agent can't reach Pulse.",
            [
                "Check the provider's console: is the machine running?",
                f"If it is: `systemctl status pulse-agent` on {h['name']}.",
            ],
            notify_after=300,
        )


def cpu(ctx: Ctx, h: dict) -> Iterable[Finding]:
    key = f"{h['name']}:cpu"
    avg, n = ctx.store.window_avg(h["id"], "cpu", ctx.now - 600)
    if avg is None or n < 5:
        return
    limit = ctx.th.cpu_clear_pct if ctx.active(key) else ctx.th.cpu_pct
    if avg >= limit:
        latest = h["latest"] or {}
        load = latest.get("cpu", {}).get("load5")
        cpus = latest.get("system", {}).get("cpus", 1)
        yield Finding(
            key,
            h["id"],
            h["name"],
            "cpu",
            "warn",
            f"{h['name']} CPU is pinned",
            f"Averaging {avg:.0f}% over the last 10 minutes"
            + (f" (load {load:.1f} on {cpus} CPU)." if load is not None else "."),
            ["See what's busy: `ps aux --sort=-%cpu | head`"],
            notify_after=900,
        )


def memory(ctx: Ctx, h: dict) -> Iterable[Finding]:
    key = f"{h['name']}:mem"
    avg, n = ctx.store.window_avg(h["id"], "mem_pct", ctx.now - 300)
    if avg is None or n < 3:
        return
    limit = ctx.th.mem_clear_pct if ctx.active(key) else ctx.th.mem_pct
    if avg >= limit:
        swap, _ = ctx.store.window_avg(h["id"], "swap_pct", ctx.now - 300)
        yield Finding(
            key,
            h["id"],
            h["name"],
            "memory",
            "warn",
            f"{h['name']} is low on memory",
            f"{avg:.0f}% of RAM in use over 5 minutes" + (f", swap {swap:.0f}% used." if swap else "."),
            ["See what's using it: `ps aux --sort=-%mem | head`"],
            notify_after=900,
        )


def disk(ctx: Ctx, h: dict) -> Iterable[Finding]:
    th = ctx.th
    for d in (h["latest"] or {}).get("disks", []):
        key = f"{h['name']}:disk:{d['mount']}"
        pct = d.get("pct", 0)
        warn_at = th.disk_clear_pct if ctx.active(key) else th.disk_warn_pct
        if pct >= warn_at:
            serious = pct >= th.disk_crit_pct
            yield Finding(
                key,
                h["id"],
                h["name"],
                "disk",
                "serious" if serious else "warn",
                f"{d['mount']} on {h['name']} is {pct:.0f}% full",
                f"{_gib(d['free'])} free of {_gib(d['used'] + d['free'])}.",
                [
                    "Find what grew: `du -xh " + d["mount"] + " --max-depth=2 | sort -h | tail`",
                    "Old logs are the usual suspect: `journalctl --vacuum-size=500M`",
                ],
                notify_after=0 if serious else None,
            )


def disk_trend(ctx: Ctx, h: dict) -> Iterable[Finding]:
    """Fit a line through 6 h of disk usage: warn *before* the disk fills, not when it already has."""
    key = f"{h['name']}:disk-trend"
    tr = ctx.cached(
        f"disk-trend:{h['id']}", 300, lambda: ctx.store.trend(h["id"], "disk_pct", ctx.now - 6 * 3600)
    )
    if tr is None or tr["n"] < 60 or tr["span_s"] < 2 * 3600:
        return
    slope_h, current = tr["slope_per_s"] * 3600, tr["last"]  # percentage points per hour
    if slope_h <= 0.05 or current >= 99.5:
        return
    hours_left = (100 - current) / slope_h
    window = ctx.th.disk_full_hours * (1.5 if ctx.active(key) else 1)
    if hours_left <= window:
        yield Finding(
            key,
            h["id"],
            h["name"],
            "disk-trend",
            "serious",
            f"{h['name']} disk full in ~{fmt.dur(hours_left * 3600)}",
            f"Usage is growing {slope_h:.1f} points an hour over the last 6 h and is at {current:.0f}% now.",
            ["Find the writer: `sudo iotop -oa` or `du -xh / --max-depth=2 | sort -h | tail`"],
            show_after=600,
            notify_after=600,
        )


def units(ctx: Ctx, h: dict) -> Iterable[Finding]:
    for unit, state in (h["latest"] or {}).get("units", {}).items():
        if state not in OK_UNIT_STATES:
            yield Finding(
                f"{h['name']}:unit:{unit}",
                h["id"],
                h["name"],
                "unit",
                "crit",
                f"{unit} is {state} on {h['name']}",
                "A watched service is not running.",
                [
                    f"Why it stopped: `journalctl -u {unit} -n 50 --no-pager`",
                    f"Start it again: `sudo systemctl restart {unit}`",
                ],
                show_after=60,
                notify_after=300,
            )


def certs(ctx: Ctx, h: dict) -> Iterable[Finding]:
    th = ctx.th
    for c in (h["latest"] or {}).get("certs", []):
        key = f"{h['name']}:cert:{c['target']}"
        if c.get("error"):
            yield Finding(
                key,
                h["id"],
                h["name"],
                "cert",
                "warn",
                f"Can't check the certificate for {c['target']}",
                c["error"],
                show_after=1800,
            )
            continue
        if not c.get("expires_ts"):
            continue
        days = (c["expires_ts"] - ctx.now) / 86400
        if days < 0:
            yield Finding(
                key,
                h["id"],
                h["name"],
                "cert",
                "crit",
                f"Certificate for {c['target']} has expired",
                "Browsers now refuse the site.",
                ["Renew it: `sudo certbot renew` (or your ACME client)."],
                notify_after=0,
            )
        elif days < th.cert_warn_days:
            serious = days < th.cert_crit_days
            yield Finding(
                key,
                h["id"],
                h["name"],
                "cert",
                "serious" if serious else "warn",
                f"Certificate for {c['target']} expires in {max(1, round(days))} days",
                "Automatic renewal should have handled this by now, so it is probably failing.",
                ["Check renewal: `sudo certbot renew --dry-run`"],
                notify_after=0 if serious else None,
            )


def probes(ctx: Ctx, h: dict) -> Iterable[Finding]:
    th = ctx.th
    recent = ctx.store.probe_stats(h["id"], ctx.now - 300)
    baseline = ctx.cached(
        f"probe-base:{h['id']}", 600, lambda: ctx.store.probe_stats(h["id"], ctx.now - 86400, coarse=True)
    )
    for target, st in recent.items():
        if st["ok_ratio"] is not None and st["samples"] >= 3 and st["ok_ratio"] < 0.5:
            yield Finding(
                f"{h['name']}:probe:{target}",
                h["id"],
                h["name"],
                "probe",
                "serious",
                f"{h['name']} can't reach {target}",
                f"Only {st['ok_ratio'] * 100:.0f}% of connection attempts succeeded in the last 5 minutes.",
                show_after=120,
                notify_after=600,
            )
            continue
        base = baseline.get(target, {}).get("median_rtt")
        cur = st["median_rtt"]
        if cur is None or base is None or baseline[target]["buckets"] < 36:  # 6 h of history first
            continue
        key = f"{h['name']}:lag:{target}"
        factor = th.latency_factor * (0.75 if ctx.active(key) else 1)
        if cur > max(th.latency_floor_ms, factor * base):
            yield Finding(
                key,
                h["id"],
                h["name"],
                "latency",
                "warn",
                f"{h['name']} → {target} is slow",
                f"{cur:.0f} ms right now; it is usually about {base:.0f} ms.",
                show_after=120,
            )


RULES = [offline, cpu, memory, disk, disk_trend, units, certs, probes]


# ------------------------------------------------------------------------------------------------ engine
class Engine:
    def __init__(self, store, settings: Settings, dispatcher=None, rules=None, log=print):
        self.store = store
        self.settings = settings
        self.dispatcher = dispatcher
        self.rules = rules or RULES
        self.log = log
        self.state: dict[str, dict] = store.load_alerts()
        self.items: list[dict] = []
        self.memo: dict = {}
        self.last_eval_ts: int | None = None

    def findings(self, now: int) -> dict[str, Finding]:
        if len(self.memo) > 2000:
            self.memo.clear()
        ctx = Ctx(self.store, self.settings, now, lambda k: k in self.state, self.memo)
        out: dict[str, Finding] = {}
        for h in self.store.hosts():
            for rule in self.rules:
                try:
                    found = list(rule(ctx, h))
                except Exception as e:  # one broken rule must not hide every other alert
                    self.log(f"rule {rule.__name__} failed on {h['name']}: {e}")
                    continue
                for f in found:
                    out[f.key] = f
                if rule is offline and found:
                    break  # data from an offline host is stale; don't judge it further
        return out

    def evaluate(self, now: float) -> list[dict]:
        now = int(now)
        grace = self.settings.alerts.grace_s
        cur = self.findings(now)
        st = self.state

        prev = self.last_eval_ts
        for key, f in cur.items():
            s = st.get(key)
            # A finding continues the existing alert if it was true at the previous evaluation (even when
            # evaluations are further apart than the grace period) or went false less than `grace` ago.
            continuing = s is not None and (
                now - s["last_true_ts"] <= grace or s["last_true_ts"] >= (prev or now)
            )
            if not continuing:
                s = st[key] = {"since_ts": now, "notified_ts": None, "logged": False, "shown": False}
            s.update(
                last_true_ts=now,
                host_id=f.host_id,
                host=f.host,
                rule=f.rule,
                base_severity=f.severity,
                title=f.title,
                detail=f.detail,
                fix=f.fix,
            )

        items = []
        for key, s in list(st.items()):
            f = cur.get(key)
            if f is None:
                if now - s["last_true_ts"] > grace and s["last_true_ts"] < now:
                    self._resolve(now, key, s)
                    del st[key]
                elif s["shown"]:
                    items.append(self._view(key, s, recovering=True))
                continue
            age = now - s["since_ts"]
            if age < f.show_after:
                continue
            s["shown"] = True
            sev = f.severity
            if f.notify_after is not None and age >= f.notify_after:
                if sev == "warn":
                    sev = "serious"
                if not s["notified_ts"] and self.dispatcher is not None:
                    body = f.detail + ("\n\nFix:\n" + "\n".join(f"- {x}" for x in f.fix) if f.fix else "")
                    if age >= 60:
                        body += f"\n\nOngoing for {fmt.dur(age)}."
                    status = self.dispatcher.send(now, f.title, body, sev, f.host, f.host_id)
                    if status in ("sent", "capped"):
                        s["notified_ts"] = now
                        s["notify_status"] = status
            s["severity"] = sev
            if SEV_RANK[sev] >= 1 and not s["logged"]:
                self.store.add_event(s["since_ts"], "alert", sev, f.title, f.detail, f.host_id, ref=key)
                s["logged"] = True
            items.append(self._view(key, s))

        items.sort(key=lambda x: (-SEV_RANK[x["severity"]], x["since_ts"]))
        self.items = items
        self.last_eval_ts = now
        self.store.save_alerts(st)
        return items

    def _resolve(self, now: int, key: str, s: dict) -> None:
        lasted = fmt.dur(s["last_true_ts"] - s["since_ts"])
        if s.get("logged"):
            # Timestamped when the condition was last seen, i.e. when it actually cleared.
            self.store.add_event(
                s["last_true_ts"],
                "resolved",
                "good",
                f"Resolved: {s['title']}",
                f"Lasted {lasted}.",
                s["host_id"],
                ref=key,
            )
        if s.get("notified_ts") and s.get("notify_status") == "sent" and self.dispatcher is not None:
            self.dispatcher.send(
                now,
                f"Resolved: {s['title']}",
                f"Back to normal after {lasted}.",
                "good",
                s["host"],
                s["host_id"],
                force=True,
            )

    @staticmethod
    def _view(key: str, s: dict, recovering: bool = False) -> dict:
        return {
            "key": key,
            "host": s["host"],
            "rule": s["rule"],
            "severity": s.get("severity", s["base_severity"]),
            "title": s["title"],
            "detail": s["detail"],
            "fix": s["fix"],
            "since_ts": s["since_ts"],
            "notified_ts": s["notified_ts"],
            "recovering": recovering,
        }


# ------------------------------------------------------------------------------------------------ helpers
def _gib(b: float) -> str:
    g = b / 1024**3
    return f"{g:.1f} GB" if g < 100 else f"{g:.0f} GB"
