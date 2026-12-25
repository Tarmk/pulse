import json
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
from pathlib import Path

import pulse_agent as agent

FIX = Path(__file__).parent / "fixtures"


def test_cpu_percent_from_two_readings():
    a = agent.read_cpu_times(FIX / "proc_stat_1")
    b = agent.read_cpu_times(FIX / "proc_stat_2")
    # busy delta: (1600-1000) + (800-500) = 900; idle delta incl. iowait: (8400-8000) + (600-500) = 500
    assert agent.cpu_percent(a, b) == round(100 * 900 / 1400, 1)


def test_cpu_percent_handles_no_progress():
    a = agent.read_cpu_times(FIX / "proc_stat_1")
    assert agent.cpu_percent(a, a) == 0.0


def test_meminfo_uses_available_not_free():
    m = agent.read_meminfo(FIX / "meminfo")
    assert m["total"] == 8_000_000 * 1024
    assert m["used"] == (8_000_000 - 6_000_000) * 1024  # page cache is not "used"
    assert m["swap_used"] == 500_000 * 1024


def test_net_totals_skip_loopback_and_virtual_interfaces():
    assert agent.read_net_totals(FIX / "net_dev") == (1000 + 300, 2000 + 400)


def test_split_target():
    assert agent.split_target("example.com", 443) == ("example.com", 443)
    assert agent.split_target("example.com:8443", 443) == ("example.com", 8443)
    assert agent.split_target("[::1]:22", 443) == ("::1", 22)
    assert agent.split_target("[2001:db8::1]", 443) == ("2001:db8::1", 443)


class FakeOpener:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.bodies = []

    def __call__(self, req, timeout):
        self.bodies.append(json.loads(req.data))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"{}"

        return R()


def test_shipper_buffers_while_server_is_down_then_flushes_everything():
    cfg = agent.Config(server="http://x", token="t", buffer=10)
    opener = FakeOpener([urllib.error.URLError("down"), None])
    sh = agent.Shipper(cfg, opener=opener)
    sh.add({"ts": 1})
    assert sh.flush(now=0) is False
    sh.add({"ts": 2})
    assert sh.flush(now=1) is False  # still backing off: no request made
    assert len(opener.bodies) == 1
    assert sh.flush(now=10_000) is True  # after the backoff: both samples go in one batch
    assert [s["ts"] for s in opener.bodies[-1]["samples"]] == [1, 2]
    assert not sh.queue and sh.failures == 0


def test_shipper_drops_batches_the_server_will_never_accept():
    cfg = agent.Config(server="http://x", token="bad")
    err = urllib.error.HTTPError("http://x", 401, "unauthorized", {}, None)
    sh = agent.Shipper(cfg, opener=FakeOpener([err]))
    sh.add({"ts": 1})
    sh.flush(now=0)
    assert not sh.queue


def test_buffer_is_bounded():
    sh = agent.Shipper(agent.Config(buffer=3), opener=FakeOpener([]))
    for i in range(10):
        sh.add({"ts": i})
    assert [s["ts"] for s in sh.queue] == [7, 8, 9]  # oldest dropped first


def test_config_env_overrides(tmp_path, monkeypatch):
    p = tmp_path / "agent.toml"
    tok = tmp_path / "token"
    tok.write_text("pls_from_file\n")
    p.write_text(f'server = "http://a/"\ninterval = 1\ntoken_file = "{tok}"\nunits = ["nginx.service"]\n')
    cfg = agent.Config.load(str(p))
    assert cfg.token == "pls_from_file" and cfg.server == "http://a" and cfg.interval == 5
    monkeypatch.setenv("PULSE_TOKEN", "pls_env")
    assert agent.Config.load(str(p)).token == "pls_env"


def make_cert(tmp_path, days):
    """Write a self-signed certificate for localhost; one with `days=0` expires at once."""
    key, csr, crt, ext = (tmp_path / n for n in ("key.pem", "csr.pem", "crt.pem", "ext.cnf"))
    ext.write_text("subjectAltName=DNS:localhost\n")

    def openssl(*args):
        subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)

    openssl(
        "req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost", "-keyout", key, "-out", csr
    )
    openssl("x509", "-req", "-in", csr, "-signkey", key, "-days", days, "-extfile", ext, "-out", crt)
    return crt, key


def check_cert(crt, key, monkeypatch, trusted):
    """Run cert_expiry against a local TLS server that presents `crt`."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(crt, key)
    if trusted:
        real = ssl.create_default_context
        monkeypatch.setattr(agent.ssl, "create_default_context", lambda: real(cafile=crt))
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(5)

        def serve():
            for _ in range(2):
                try:
                    conn, _addr = listener.accept()
                    with server.wrap_socket(conn, server_side=True) as tls:
                        tls.recv(1)
                except OSError:  # the client refused the certificate, or never came back
                    pass

        threading.Thread(target=serve, daemon=True).start()
        return agent.cert_expiry(f"localhost:{listener.getsockname()[1]}", timeout=5)


def test_expired_certificate_reports_its_date(tmp_path, monkeypatch):
    crt, key = make_cert(tmp_path, days=0)
    time.sleep(1.1)
    out = check_cert(crt, key, monkeypatch, trusted=True)
    assert out["error"] is None
    assert abs(out["expires_ts"] - time.time()) < 60


def test_valid_certificate_dates_agree(tmp_path, monkeypatch):
    crt, key = make_cert(tmp_path, days=30)
    out = check_cert(crt, key, monkeypatch, trusted=True)
    assert out["expires_ts"] == agent.der_not_after(ssl.PEM_cert_to_DER_cert(crt.read_text()))


def test_untrusted_certificate_is_an_error(tmp_path, monkeypatch):
    crt, key = make_cert(tmp_path, days=30)
    out = check_cert(crt, key, monkeypatch, trusted=False)
    assert out["expires_ts"] is None and "SSLCertVerificationError" in out["error"]
