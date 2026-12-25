from helpers import T0, feed

from pulse.notify import Dispatcher, Recorder
from pulse.rules import Engine


def run(engine, store, host_id, start, end, step=60, **kw):
    """Feed samples and evaluate the engine once per step, like the live loop does."""
    for t in range(start, end, step):
        feed(store, host_id, t, t + 1, **kw)
        engine.evaluate(t)


def kinds(store):
    return [(e["kind"], e["title"]) for e in reversed(store.events())]


def test_offline_alert_notifies_and_resolves(store, host, engine, recorder):
    run(engine, store, host["id"], T0, T0 + 600)
    # agent goes quiet for 20 minutes
    for t in range(T0 + 600, T0 + 1800, 60):
        engine.evaluate(t)
    assert [a["rule"] for a in engine.items] == ["offline"]
    assert engine.items[0]["severity"] == "crit"
    assert [m["title"] for m in recorder.sent] == ["web-1 is not reporting"]
    # it comes back; after the grace period the alert resolves and a "Resolved" message goes out
    run(engine, store, host["id"], T0 + 1800, T0 + 2400)
    assert engine.items == []
    assert recorder.sent[-1]["title"] == "Resolved: web-1 is not reporting"
    assert ("resolved", "Resolved: web-1 is not reporting") in kinds(store)


def test_flapping_cpu_is_one_alert_not_a_stream(store, host, engine):
    # 30 minutes hot, then the 10-minute average wobbles around the threshold for an hour
    run(engine, store, host["id"], T0, T0 + 1800, cpu=97)
    run(engine, store, host["id"], T0 + 1800, T0 + 5400, cpu=lambda t: 95 if (t // 300) % 2 else 84)
    alerts = [k for k in kinds(store) if k[0] == "alert"]
    assert len(alerts) == 1
    assert not [k for k in kinds(store) if k[0] == "resolved"]
    assert engine.items and engine.items[0]["rule"] == "cpu"


def test_hysteresis_holds_until_below_clear_threshold(store, host, engine):
    run(engine, store, host["id"], T0, T0 + 1200, cpu=95)
    assert engine.items
    run(engine, store, host["id"], T0 + 1200, T0 + 2400, cpu=85)  # below 90 but above the 80 clear line
    assert engine.items, "should still be raised at 85%"
    run(engine, store, host["id"], T0 + 2400, T0 + 3600, cpu=40)
    assert engine.items == []


def test_show_after_hides_short_blips(store, host, engine):
    feed(store, host["id"], T0, T0 + 1, units={"api.service": "failed"})
    engine.evaluate(T0)
    assert engine.items == []  # 60 s show delay for unit failures
    feed(store, host["id"], T0 + 30, T0 + 31, units={"api.service": "active"})
    engine.evaluate(T0 + 30)
    for t in range(T0 + 60, T0 + 600, 60):
        feed(store, host["id"], t, t + 1, units={"api.service": "active"})
        engine.evaluate(t)
    assert engine.items == []
    assert not [k for k in kinds(store) if k[0] == "alert"]


def test_warning_escalates_and_notifies_after_its_delay(store, host, engine, recorder):
    run(engine, store, host["id"], T0, T0 + 600, cpu=97)
    assert engine.items[0]["severity"] == "warn" and not recorder.sent
    run(engine, store, host["id"], T0 + 600, T0 + 1800, cpu=97)
    assert engine.items[0]["severity"] == "serious"
    assert len(recorder.sent) == 1


def test_disk_trend_warns_before_the_disk_is_full(store, host, engine):
    run(engine, store, host["id"], T0, T0 + 4 * 3600, disk_pct=lambda t: 60 + (t - T0) / 3600 * 3)
    titles = [a["title"] for a in engine.items]
    assert any("projected full in" in t for t in titles), titles
    assert all("% full" not in t for t in titles)  # still at 72%: no usage alert yet, only the forecast


def test_quiet_hours_delay_non_critical_messages(store, host, settings):
    settings.alerts.quiet_hours = "00:00-08:00"
    rec = Recorder()
    eng = Engine(store, settings, Dispatcher([rec], store, settings, sync=True), log=lambda *_: None)
    night = T0 - (T0 % 86400) + 2 * 3600  # 02:00 UTC
    run(eng, store, host["id"], night, night + 1800, cpu=97)
    assert eng.items[0]["severity"] == "serious" and rec.sent == []
    morning = night + 6 * 3600  # 08:00
    run(eng, store, host["id"], night + 1800, morning + 120, cpu=97)
    assert [m["title"] for m in rec.sent] == ["High CPU usage on web-1"]


def test_daily_cap_drops_extra_warnings_but_never_criticals(store, settings):
    settings.alerts.daily_cap = 0
    rec = Recorder()
    d = Dispatcher([rec], store, settings, sync=True)
    assert d.send(T0, "warn thing", "", "serious") == "capped"
    assert d.send(T0, "crit thing", "", "crit") == "sent"
    assert [m["title"] for m in rec.sent] == ["crit thing"]


def test_alert_state_survives_a_restart(store, host, settings, engine):
    run(engine, store, host["id"], T0, T0 + 1200, cpu=97)
    since = engine.items[0]["since_ts"]
    fresh = Engine(store, settings, None, log=lambda *_: None)
    run(fresh, store, host["id"], T0 + 1200, T0 + 1260, cpu=97)
    assert fresh.items[0]["since_ts"] == since


def test_a_broken_rule_does_not_hide_other_alerts(store, host, settings):
    def boom(ctx, h):
        raise RuntimeError("bug")
        yield

    from pulse.rules import offline

    eng = Engine(store, settings, None, rules=[boom, offline], log=lambda *_: None)
    feed(store, host["id"], T0, T0 + 60)
    eng.evaluate(T0 + 3600)
    assert [a["rule"] for a in eng.items] == ["offline"]


def test_removed_host_is_forgotten_not_resolved(store, host, engine, recorder):
    feed(store, host["id"], T0, T0 + 120, disk_pct=97)
    engine.evaluate(T0 + 120)
    assert len(recorder.sent) == 1
    store.remove_host("web-1")
    assert engine.evaluate(T0 + 600) == []
    assert len(recorder.sent) == 1 and store.events() == []
