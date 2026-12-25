#!/usr/bin/env python3
"""Pulse agent.

Collects system metrics on a Linux host and sends them to a Pulse server. Standard library only
(Python 3.11+), so it can be deployed as a single file.

Samples are queued in memory and sent in batches. While the server is unreachable, up to `buffer`
samples are kept (one hour at the default 15 s interval).

Usage:
    pulse-agent --config /etc/pulse/agent.toml
    pulse-agent --config agent.toml --once    # print one sample and exit
"""

from __future__ import annotations

import argparse
import calendar
import collections
import json
import os
import platform
import random
import signal
import socket
import ssl
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field

__version__ = "0.1.0"
PAYLOAD_VERSION = 1
X509_V_ERR_CERT_HAS_EXPIRED = 10

# Virtual interfaces are skipped to avoid counting container traffic twice.
VIRTUAL_IFACE_PREFIXES = ("lo", "docker", "veth", "br-", "virbr", "cni", "flannel", "tun", "wg")


@dataclass
class Config:
    server: str = "http://127.0.0.1:8080"
    token: str = ""
    name: str = field(default_factory=socket.gethostname)
    interval: int = 15
    buffer: int = 240
    mounts: list[str] = field(default_factory=lambda: ["/"])
    units: list[str] = field(default_factory=list)
    certs: list[str] = field(default_factory=list)  # "example.com" or "example.com:8443"
    probes: list[str] = field(default_factory=list)  # "1.1.1.1:443"
    cert_every: int = 6 * 3600
    timeout: float = 10.0

    @classmethod
    def load(cls, path: str | None) -> Config:
        data: dict = {}
        if path:
            with open(path, "rb") as f:
                data = tomllib.load(f)
        cfg = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__ and k != "token_file"})
        if data.get("token_file"):
            with open(data["token_file"]) as f:
                cfg.token = f.read().strip()
        # Environment variables take precedence over the file.
        cfg.server = os.environ.get("PULSE_SERVER", cfg.server).rstrip("/")
        cfg.token = os.environ.get("PULSE_TOKEN", cfg.token)
        cfg.interval = max(5, int(cfg.interval))
        return cfg


def read_cpu_times(path: str = "/proc/stat") -> tuple[int, int]:
    """Return (idle, total) jiffies from the aggregate `cpu` line."""
    with open(path) as f:
        for line in f:
            if line.startswith("cpu "):
                vals = [int(x) for x in line.split()[1:]]
                # user nice system idle iowait irq softirq steal [guest guest_nice]
                # guest is already counted in user/nice.
                vals = vals[:8]
                idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
                return idle, sum(vals)
    raise ValueError("no cpu line in /proc/stat")


def cpu_percent(prev: tuple[int, int], cur: tuple[int, int]) -> float:
    d_idle, d_total = cur[0] - prev[0], cur[1] - prev[1]
    if d_total <= 0:
        return 0.0
    return round(100.0 * (1 - d_idle / d_total), 1)


def read_loadavg(path: str = "/proc/loadavg") -> tuple[float, float, float]:
    with open(path) as f:
        a, b, c = f.read().split()[:3]
    return float(a), float(b), float(c)


def read_meminfo(path: str = "/proc/meminfo") -> dict[str, int]:
    kb: dict[str, int] = {}
    with open(path) as f:
        for line in f:
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                kb[key] = int(parts[0]) * 1024
    total = kb.get("MemTotal", 0)
    # Use MemAvailable rather than MemFree so page cache isn't counted as used.
    avail = kb.get("MemAvailable", kb.get("MemFree", 0))
    return {
        "total": total,
        "used": max(0, total - avail),
        "swap_total": kb.get("SwapTotal", 0),
        "swap_used": max(0, kb.get("SwapTotal", 0) - kb.get("SwapFree", 0)),
    }


def read_net_totals(path: str = "/proc/net/dev") -> tuple[int, int]:
    rx = tx = 0
    with open(path) as f:
        for line in f.readlines()[2:]:
            name, _, rest = line.partition(":")
            name = name.strip()
            if not name or name.startswith(VIRTUAL_IFACE_PREFIXES):
                continue
            cols = rest.split()
            rx += int(cols[0])
            tx += int(cols[8])
    return rx, tx


def read_uptime(path: str = "/proc/uptime") -> float:
    with open(path) as f:
        return float(f.read().split()[0])


def read_os_release(path: str = "/etc/os-release") -> str:
    try:
        with open(path) as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


def disk_usage(mounts: list[str]) -> list[dict]:
    out = []
    for m in mounts:
        try:
            st = os.statvfs(m)
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize
        # f_bavail excludes blocks reserved for root.
        free = st.f_bavail * st.f_frsize
        used = total - st.f_bfree * st.f_frsize
        out.append({"mount": m, "total": total, "used": used, "free": free})
    return out


def unit_states(units: list[str]) -> dict[str, str]:
    if not units:
        return {}
    try:
        res = subprocess.run(["systemctl", "is-active", *units], capture_output=True, text=True, timeout=5)
        states = res.stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return {u: "unknown" for u in units}
    return {u: (states[i] if i < len(states) else "unknown") for i, u in enumerate(units)}


def split_target(target: str, default_port: int) -> tuple[str, int]:
    host, sep, port = target.rpartition(":")
    if sep and port.isdigit() and "]" not in port:
        return host.strip("[]"), int(port)
    return target.strip("[]"), default_port


def _der_items(der: bytes) -> list[tuple[int, bytes]]:
    """Split DER content into its top-level (tag, value) pairs."""
    out, i = [], 0
    while i < len(der):
        tag, length = der[i], der[i + 1]
        i += 2
        if length & 0x80:  # long form: the low bits give the number of length bytes
            size = length & 0x7F
            length = int.from_bytes(der[i : i + size], "big")
            i += size
        out.append((tag, der[i : i + length]))
        i += length
    return out


def der_not_after(der: bytes) -> int:
    """Read the notAfter time from a DER certificate.

    The ssl module only decodes certificates it has verified, so an expired one has to be read here.
    """
    tbs = _der_items(_der_items(_der_items(der)[0][1])[0][1])
    if tbs[0][0] == 0xA0:  # optional version field
        tbs = tbs[1:]
    # serial, signature algorithm, issuer, validity
    tag, value = _der_items(tbs[3][1])[1]
    text = value.decode("ascii")
    if tag == 0x17:  # UTCTime has a two-digit year; 50 and above means 19xx (RFC 5280)
        text = ("19" if int(text[:2]) >= 50 else "20") + text
    return calendar.timegm(time.strptime(text, "%Y%m%d%H%M%SZ"))


def _unverified_expiry(host: str, port: int, timeout: float) -> int:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with (
        socket.create_connection((host, port), timeout=timeout) as sock,
        ctx.wrap_socket(sock, server_hostname=host) as tls,
    ):
        return der_not_after(tls.getpeercert(binary_form=True))


def cert_expiry(target: str, timeout: float = 8.0) -> dict:
    host, port = split_target(target, 443)
    out: dict = {"target": target, "expires_ts": None, "error": None}
    try:
        ctx = ssl.create_default_context()
        with (
            socket.create_connection((host, port), timeout=timeout) as sock,
            ctx.wrap_socket(sock, server_hostname=host) as tls,
        ):
            cert = tls.getpeercert()
        out["expires_ts"] = int(ssl.cert_time_to_seconds(cert["notAfter"]))
    except ssl.SSLCertVerificationError as e:
        out["error"] = f"{type(e).__name__}: {e}"
        if e.verify_code == X509_V_ERR_CERT_HAS_EXPIRED:
            # Report the date, so the server raises "expired" instead of "check failed".
            try:
                expires = _unverified_expiry(host, port, timeout)
            except (OSError, ValueError, IndexError):
                return out
            if expires < time.time():  # otherwise an intermediate expired, not this certificate
                out.update(expires_ts=expires, error=None)
    except (OSError, ssl.SSLError, KeyError, ValueError) as e:
        out["error"] = type(e).__name__ + (f": {e}" if str(e) else "")
    return out


def tcp_probe(target: str, timeout: float = 3.0) -> dict:
    """Measure TCP connect time (no root needed, unlike ICMP)."""
    host, port = split_target(target, 443)
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
        return {"target": target, "ok": True, "rtt_ms": round((time.perf_counter() - t0) * 1000, 1)}
    except OSError as e:
        return {"target": target, "ok": False, "rtt_ms": None, "error": type(e).__name__}


class Collector:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.prev_cpu = read_cpu_times()
        self.prev_net = read_net_totals()
        self.prev_t = time.monotonic()
        self.certs: list[dict] = []
        self.certs_at = 0.0
        self.os_name = read_os_release()

    def sample(self) -> dict:
        now_mono = time.monotonic()
        dt = max(now_mono - self.prev_t, 1e-6)
        cpu = read_cpu_times()
        net = read_net_totals()
        rx_rate = max(0, net[0] - self.prev_net[0]) / dt
        tx_rate = max(0, net[1] - self.prev_net[1]) / dt
        pct = cpu_percent(self.prev_cpu, cpu)
        self.prev_cpu, self.prev_net, self.prev_t = cpu, net, now_mono

        if self.cfg.certs and time.time() - self.certs_at > self.cfg.cert_every:
            self.certs = [cert_expiry(c) for c in self.cfg.certs]
            self.certs_at = time.time()

        uptime = read_uptime()
        l1, l5, l15 = read_loadavg()
        return {
            "v": PAYLOAD_VERSION,
            "ts": int(time.time()),
            "interval": self.cfg.interval,
            "agent": __version__,
            "system": {
                "name": self.cfg.name,
                "os": self.os_name,
                "kernel": platform.release(),
                "arch": platform.machine(),
                "cpus": os.cpu_count() or 1,
                "boot_ts": int(time.time() - uptime),
            },
            "cpu": {"pct": pct, "load1": l1, "load5": l5, "load15": l15},
            "mem": read_meminfo(),
            "disks": disk_usage(self.cfg.mounts),
            "net": {
                "rx_bps": round(rx_rate * 8),
                "tx_bps": round(tx_rate * 8),
                "rx_total": net[0],
                "tx_total": net[1],
            },
            "units": unit_states(self.cfg.units),
            "certs": self.certs,
            "probes": [tcp_probe(p) for p in self.cfg.probes],
        }


class Shipper:
    """Buffers samples and sends them in batches, retrying with backoff."""

    def __init__(self, cfg: Config, opener=urllib.request.urlopen):
        self.cfg = cfg
        self.queue: collections.deque[dict] = collections.deque(maxlen=cfg.buffer)
        self.opener = opener
        self.failures = 0
        self.next_try = 0.0

    def add(self, sample: dict) -> None:
        self.queue.append(sample)

    def flush(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if not self.queue or now < self.next_try:
            return False
        batch = list(self.queue)[:100]
        body = json.dumps({"samples": batch}).encode()
        req = urllib.request.Request(
            self.cfg.server + "/api/v1/ingest",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.cfg.token}",
                "User-Agent": f"pulse-agent/{__version__}",
            },
        )
        try:
            with self.opener(req, timeout=self.cfg.timeout) as resp:
                resp.read()
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403, 413, 422):
                # Not retryable.
                log(f"server rejected batch ({e.code}); dropping {len(batch)} samples")
                for _ in batch:
                    self.queue.popleft()
                return False
            return self._backoff(now, f"HTTP {e.code}")
        except (urllib.error.URLError, OSError) as e:
            return self._backoff(now, str(getattr(e, "reason", e)))
        for _ in batch:
            self.queue.popleft()
        if self.failures:
            log(f"server reachable again, sent {len(batch)} buffered samples")
        self.failures = 0
        self.next_try = 0.0
        return True

    def _backoff(self, now: float, why: str) -> bool:
        self.failures += 1
        # 5 s, 10 s, 20 s, ... up to 5 min, with jitter.
        delay = min(300, 5 * 2 ** (self.failures - 1)) * random.uniform(0.8, 1.2)
        self.next_try = now + delay
        log(f"push failed ({why}); {len(self.queue)} queued, retry in {delay:.0f}s")
        return False


def log(msg: str) -> None:
    print(f"pulse-agent: {msg}", file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Pulse monitoring agent")
    p.add_argument("--config", "-c", default=os.environ.get("PULSE_AGENT_CONFIG"))
    p.add_argument("--once", action="store_true", help="print one sample as JSON and exit")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)

    cfg = Config.load(args.config)
    collector = Collector(cfg)
    if args.once:
        time.sleep(1)
        print(json.dumps(collector.sample(), indent=2))
        return 0
    if not cfg.token:
        log("no token: set PULSE_TOKEN or token_file in the config (create one with `pulse host add NAME`)")
        return 2

    shipper = Shipper(cfg)
    stop = False

    def _stop(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log(f"reporting to {cfg.server} every {cfg.interval}s as {cfg.name!r}")
    next_at = time.monotonic() + cfg.interval
    while not stop:
        time.sleep(max(0.0, min(1.0, next_at - time.monotonic())))
        if time.monotonic() < next_at:
            continue
        # If collecting took longer than the interval (slow probes), skip ahead instead of catching up.
        next_at = max(next_at + cfg.interval, time.monotonic())
        try:
            shipper.add(collector.sample())
        except Exception as e:
            log(f"collect failed: {e}")
        shipper.flush()
    log("stopping")
    return 0


if __name__ == "__main__":
    sys.exit(main())
