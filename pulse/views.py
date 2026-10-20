"""Shapes the JSON the dashboard reads. Kept apart from the HTTP layer so the demo builder can export
exactly the same documents as static files."""

from __future__ import annotations

from .rules import SEV_RANK

RANGES = {"1h": (3600, 60), "24h": (86400, 300), "7d": (7 * 86400, 3600), "30d": (30 * 86400, 14400)}


def thresholds(settings) -> dict:
    th = settings.alerts.thresholds
    return {
        "cpu": [th.cpu_clear_pct, th.cpu_pct],
        "mem": [th.mem_clear_pct, th.mem_pct],
        "disk": [th.disk_warn_pct, th.disk_crit_pct],
    }


def is_online(h: dict, now: int, settings) -> bool:
    if h["last_seen_ts"] is None:
        return False
    interval = (h["latest"] or {}).get("interval", 15)
    return now - h["last_seen_ts"] <= max(settings.alerts.thresholds.offline_after_s, 3 * interval)


def status_of(h: dict, alerts: list[dict], now: int, settings) -> str:
    if h["last_seen_ts"] is None:
        return "pending"
    if not is_online(h, now, settings):
        return "offline"
    worst = max((SEV_RANK[a["severity"]] for a in alerts), default=0)
    return {3: "crit", 2: "serious", 1: "warn"}.get(worst, "ok")


def _cert_days(c: dict, now: int) -> float | None:
    return round((c["expires_ts"] - now) / 86400, 1) if c.get("expires_ts") else None


def host_summary(store, h: dict, alerts: list[dict], now: int, settings) -> dict:
    latest = h["latest"] or {}
    system = latest.get("system", {})
    units = latest.get("units", {})
    certs = [d for c in latest.get("certs", []) if (d := _cert_days(c, now)) is not None]
    spark = store.series(h["id"], now - 3600, now, 60)
    online = is_online(h, now, settings)
    return {
        "name": h["name"],
        "status": status_of(h, alerts, now, settings),
        "online": online,
        "last_seen_ts": h["last_seen_ts"],
        "os": system.get("os"),
        "cpus": system.get("cpus"),
        "boot_ts": system.get("boot_ts"),
        "cpu": latest.get("cpu", {}).get("pct") if online else None,
        "load1": latest.get("cpu", {}).get("load1") if online else None,
        "mem_pct": latest.get("mem_pct") if online else None,
        "disk_pct": latest.get("disk_pct"),
        "rx_bps": latest.get("net", {}).get("rx_bps") if online else None,
        "tx_bps": latest.get("net", {}).get("tx_bps") if online else None,
        "units_total": len(units),
        "units_ok": sum(1 for s in units.values() if s in ("active", "reloading")),
        "cert_min_days": min(certs) if certs else None,
        "alerts": len(alerts),
        "spark": {
            "ts": spark["ts"],
            "cpu": spark["cpu"],
            "net": [
                None if a is None else a + (b or 0)
                for a, b in zip(spark["rx_bps"], spark["tx_bps"], strict=True)
            ],
        },
    }


def overview(store, engine, settings, now: int) -> dict:
    hosts = store.hosts()
    alerts = engine.items
    by_host: dict[str, list[dict]] = {}
    for a in alerts:
        by_host.setdefault(a["host"], []).append(a)
    summaries = [host_summary(store, h, by_host.get(h["name"], []), now, settings) for h in hosts]

    # Fleet view: CPU per host and total traffic over 24 h at 10-minute steps.
    step = 600
    cpu_by_host, net_total, grid = {}, None, None
    for h in hosts:
        s = store.series(h["id"], now - 86400, now, step)
        grid = s["ts"]
        cpu_by_host[h["name"]] = s["cpu"]
        tot = [None if a is None else a + (b or 0) for a, b in zip(s["rx_bps"], s["tx_bps"], strict=True)]
        net_total = (
            tot
            if net_total is None
            else [
                None if a is None and b is None else (a or 0) + (b or 0)
                for a, b in zip(net_total, tot, strict=True)
            ]
        )

    # Incident timeline for the last 7 days: one row per host, open alerts take their live severity.
    since = now - 7 * 86400
    live = {a["key"]: a["severity"] for a in alerts}
    rows: dict[str, list[dict]] = {h["name"]: [] for h in hosts}
    for inc in store.incidents(since):
        if inc["end_ts"] is None:
            inc["severity"] = live.get(inc["ref"], inc["severity"])
        rows.setdefault(inc["host"], []).append(inc)
    timeline = []
    for h in hosts:
        start = max(since, h["created_ts"])
        down = sum(
            min(i["end_ts"] or now, now) - max(i["start_ts"], start)
            for i in rows[h["name"]]
            if i["ref"].endswith(":offline")
        )
        span = max(1, now - start)
        timeline.append(
            {"host": h["name"], "incidents": rows[h["name"]], "uptime": round(100 * (1 - down / span), 2)}
        )

    online = [s for s in summaries if s["online"]]
    sev_counts = {k: 0 for k in SEV_RANK}
    for a in alerts:
        sev_counts[a["severity"]] += 1
    return {
        "generated_ts": now,
        "title": settings.title,
        "thresholds": thresholds(settings),
        "fleet": {
            "hosts": len(summaries),
            "online": len(online),
            "alerts": sev_counts,
            "cpu_avg": round(sum(s["cpu"] for s in online) / len(online), 1) if online else None,
            "rx_bps": sum(s["rx_bps"] or 0 for s in online),
            "tx_bps": sum(s["tx_bps"] or 0 for s in online),
        },
        "hosts": summaries,
        "alerts": alerts,
        "events": store.events(limit=40),
        "fleet_series": {"ts": grid or [], "step": step, "cpu": cpu_by_host, "net": net_total or []},
        "timeline": {"start_ts": since, "end_ts": now, "hosts": timeline},
    }


def host_detail(store, engine, settings, name: str, now: int) -> dict | None:
    h = store.host(name)
    if h is None:
        return None
    alerts = [a for a in engine.items if a["host"] == name]
    latest = h["latest"] or {}
    certs = [{**c, "days": _cert_days(c, now)} for c in latest.get("certs", [])]
    probe_now = {p["target"]: p for p in latest.get("probes", [])}
    stats = store.probe_stats(h["id"], now - 86400)
    probes = [
        {
            "target": t,
            "ok": p.get("ok"),
            "rtt_ms": p.get("rtt_ms"),
            "median_24h": stats.get(t, {}).get("median_rtt"),
            "ok_ratio_24h": stats.get(t, {}).get("ok_ratio"),
        }
        for t, p in probe_now.items()
    ]
    return {
        "generated_ts": now,
        "thresholds": thresholds(settings),
        "host": host_summary(store, h, alerts, now, settings),
        "created_ts": h["created_ts"],
        "system": latest.get("system", {}),
        "agent": latest.get("agent"),
        "interval": latest.get("interval"),
        "load": latest.get("cpu", {}),
        "mem": latest.get("mem", {}),
        "disks": latest.get("disks", []),
        "units": [{"name": u, "state": s} for u, s in sorted(latest.get("units", {}).items())],
        "certs": certs,
        "probes": probes,
        "alerts": alerts,
        "events": store.events(limit=60, host_id=h["id"]),
    }


def series(store, name: str, range_key: str, now: int) -> dict | None:
    h = store.host(name)
    if h is None or range_key not in RANGES:
        return None
    span, step = RANGES[range_key]
    out = store.series(h["id"], now - span, now, step)
    out["range"] = range_key
    out["generated_ts"] = now
    return out
