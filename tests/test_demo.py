import json

from pulse import demo
from pulse.app import WEB

ANCHOR = 1_790_006_400


def test_demo_replay_produces_the_scripted_incidents():
    store, engine, _settings, _sim, rec = demo.build(ANCHOR, days=2, log=lambda *_: None)
    open_titles = {a["title"] for a in engine.items}
    assert "High CPU usage on worker-1" in open_titles
    assert any(t.startswith("Disk on db-1 projected full in") for t in open_titles)
    events = [e["title"] for e in store.events(limit=500)]
    assert "Resolved: api.service failed on api-1" in events
    assert "Resolved: api-2 is not reporting" in events
    assert "Rebooted" in events
    # the CPU surge on edge-1 hovers around the threshold for 35 minutes: exactly one alert
    assert events.count("High CPU usage on edge-1") == 1
    assert any(m["title"].startswith("Resolved:") for m in rec.sent)


def test_static_export_writes_every_document(tmp_path):
    demo.export_static(tmp_path / "site", WEB, ANCHOR, days=2, log=lambda *_: None)
    site = tmp_path / "site"
    assert 'content="static"' in (site / "index.html").read_text()
    ov = json.loads((site / "demo-data/overview.json").read_text())
    assert ov["fleet"]["hosts"] == 6 and ov["timeline"]["hosts"]
    for name in demo.HOSTS:
        assert (site / f"demo-data/hosts/{name}.json").exists()
        assert (site / f"demo-data/hosts/{name}/series-7d.json").exists()
