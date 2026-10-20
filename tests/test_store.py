from helpers import T0, feed, sample

from pulse.store import RAW_STEP


def test_samples_in_one_minute_are_averaged(store, host):
    store.ingest(
        host["id"], [sample(T0 + 5, cpu=10), sample(T0 + 20, cpu=30), sample(T0 + 50, cpu=50)], now=T0 + 60
    )
    s = store.series(host["id"], T0, T0 + 60, 60)
    assert s["cpu"] == [30.0]
    assert s["cpu_max"] == [50.0]


def test_series_leaves_gaps_where_there_is_no_data(store, host):
    feed(store, host["id"], T0, T0 + 300, cpu=20)
    feed(store, host["id"], T0 + 600, T0 + 900, cpu=40)
    s = store.series(host["id"], T0, T0 + 900, 300)
    assert s["cpu"] == [20.0, None, 40.0]
    assert len(s["ts"]) == 3


def test_future_timestamps_are_clamped(store, host):
    store.ingest(host["id"], [sample(T0 + 10_000)], now=T0)
    assert store.host("web-1")["last_seen_ts"] == T0


def test_tokens_are_stored_hashed_and_can_be_rotated(store, host):
    token = store.rotate_token("web-1")
    assert store.host_by_token(token)["name"] == "web-1"
    raw = store.db.execute("SELECT token_hash FROM hosts").fetchone()[0]
    assert token not in raw
    store.rotate_token("web-1")
    assert store.host_by_token(token) is None


def test_reboot_and_first_contact_events(store, host):
    store.ingest(host["id"], [sample(T0, boot_ts=T0 - 1000)], now=T0)
    store.ingest(host["id"], [sample(T0 + 60, boot_ts=T0 - 1000)], now=T0 + 60)
    store.ingest(host["id"], [sample(T0 + 600, boot_ts=T0 + 500)], now=T0 + 600)
    assert [e["title"] for e in store.events()] == ["Rebooted", "Started reporting"]


def test_trend_is_a_least_squares_fit(store, host):
    feed(store, host["id"], T0, T0 + 3 * 3600, disk_pct=lambda t: 50 + (t - T0) / 3600 * 2)  # +2 points/h
    tr = store.trend(host["id"], "disk_pct", T0)
    assert abs(tr["slope_per_s"] * 3600 - 2.0) < 0.01
    assert tr["n"] == 3 * 3600 // RAW_STEP


def test_probe_rtt_ignores_failed_attempts(store, host):
    ok = {"target": "db:5432", "ok": True, "rtt_ms": 10}
    bad = {"target": "db:5432", "ok": False, "rtt_ms": None}
    store.ingest(
        host["id"],
        [
            sample(T0, probes=[ok]),
            sample(T0 + 15, probes=[bad]),
            sample(T0 + 30, probes=[{**ok, "rtt_ms": 20}]),
        ],
        now=T0 + 60,
    )
    st = store.probe_stats(host["id"], T0)["db:5432"]
    assert st["median_rtt"] == 15.0
    assert abs(st["ok_ratio"] - 2 / 3) < 1e-9


def test_retention_keeps_rollups_longer_than_raw(store, host):
    feed(store, host["id"], T0, T0 + 600, cpu=10)
    store.retention(T0 + 3 * 86400, raw_h=48, rollup_d=35)
    assert store.db.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM rollup").fetchone()[0] == 1


def test_remove_host_deletes_history(store, host):
    feed(store, host["id"], T0, T0 + 120)
    assert store.remove_host("web-1")
    assert store.db.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 0
    assert store.host("web-1") is None
