import json

import pytest
from fastapi.testclient import TestClient
from helpers import T0, sample

from pulse.app import create_app
from pulse.auth import hash_password
from pulse.config import Settings
from pulse.store import Store

PW = "correct horse battery"


@pytest.fixture
def client():
    s = Settings(db=":memory:", password_hash=hash_password(PW, iterations=1000))
    store = Store(":memory:")
    token = store.add_host("web-1")
    app = create_app(s, store, background=False, clock=lambda: T0 + 120)
    with TestClient(app) as c:
        c.token = token
        yield c


def body(*samples):
    return json.dumps({"samples": [s.model_dump() for s in samples]})


def login(c):
    r = c.post("/api/v1/login", json={"password": PW}, headers={"X-Pulse": "1"})
    assert r.status_code == 200, r.text


def test_ingest_requires_a_valid_token(client):
    assert client.post("/api/v1/ingest", content=body(sample(T0))).status_code == 401
    r = client.post("/api/v1/ingest", content=body(sample(T0)), headers={"Authorization": "Bearer pls_nope"})
    assert r.status_code == 401


def test_ingest_accepts_batches_and_single_samples(client):
    auth = {"Authorization": f"Bearer {client.token}"}
    r = client.post("/api/v1/ingest", content=body(sample(T0), sample(T0 + 15)), headers=auth)
    assert r.json() == {"accepted": 2}
    r = client.post("/api/v1/ingest", content=sample(T0 + 30).model_dump_json(), headers=auth)
    assert r.json() == {"accepted": 1}


def test_ingest_rejects_garbage(client):
    auth = {"Authorization": f"Bearer {client.token}"}
    assert client.post("/api/v1/ingest", content="not json", headers=auth).status_code == 422
    bad = json.dumps({"samples": [{"ts": T0, "cpu": {"pct": 250}}]})
    assert client.post("/api/v1/ingest", content=bad, headers=auth).status_code == 422


def test_dashboard_needs_login(client):
    assert client.get("/api/v1/overview").status_code == 401
    assert client.get("/api/v1/session").json()["authenticated"] is False
    login(client)
    assert client.get("/api/v1/session").json()["authenticated"] is True
    d = client.get("/api/v1/overview").json()
    assert d["fleet"]["hosts"] == 1 and d["hosts"][0]["status"] == "pending"
    client.post("/api/v1/logout", headers={"X-Pulse": "1"})
    assert client.get("/api/v1/overview").status_code == 401


def test_login_needs_the_csrf_header(client):
    r = client.post("/api/v1/login", json={"password": PW})
    assert r.status_code == 403


def test_login_is_throttled(client):
    for _ in range(5):
        assert (
            client.post("/api/v1/login", json={"password": "wrong"}, headers={"X-Pulse": "1"}).status_code
            == 401
        )
    r = client.post("/api/v1/login", json={"password": PW}, headers={"X-Pulse": "1"})
    assert r.status_code == 429


def test_host_detail_and_series(client):
    client.post(
        "/api/v1/ingest",
        content=body(sample(T0 + 100, cpu=42, units={"nginx.service": "active"})),
        headers={"Authorization": f"Bearer {client.token}"},
    )
    login(client)
    d = client.get("/api/v1/hosts/web-1").json()
    assert d["host"]["cpu"] == 42 and d["units"] == [{"name": "nginx.service", "state": "active"}]
    s = client.get("/api/v1/hosts/web-1/series?range=1h").json()
    assert 42 in s["cpu"] and len(s["ts"]) == 60
    assert client.get("/api/v1/hosts/nope").status_code == 404
    assert client.get("/api/v1/hosts/web-1/series?range=1y").status_code == 422


def test_security_headers_and_static_page(client):
    r = client.get("/")
    assert r.status_code == 200 and "<title>Pulse</title>" in r.text
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert r.headers["x-content-type-options"] == "nosniff"


def test_login_rejects_a_body_that_is_not_an_object(client):
    r = client.post("/api/v1/login", content="[]", headers={"X-Pulse": "1"})
    assert r.status_code == 401
