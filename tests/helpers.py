"""Test helpers: build agent samples and feed them into a store."""

from pulse.models import Sample

GB = 1024**3
T0 = 1_790_000_000 - (1_790_000_000 % 3600)  # a fixed, hour-aligned "now" so tests are deterministic


def sample(
    ts,
    cpu=10.0,
    mem_pct=40.0,
    disk_pct=50.0,
    units=None,
    probes=None,
    certs=None,
    boot_ts=None,
    rx=1e6,
    tx=2e6,
    interval=15,
):
    used = int(100 * GB * disk_pct / 100)
    return Sample.model_validate(
        {
            "ts": ts,
            "interval": interval,
            "system": {"name": "h", "os": "Debian 12", "cpus": 2, "boot_ts": boot_ts or T0 - 86400 * 10},
            "cpu": {"pct": cpu, "load1": 0.5, "load5": 0.5, "load15": 0.5},
            "mem": {"total": 8 * GB, "used": int(8 * GB * mem_pct / 100), "swap_total": 0, "swap_used": 0},
            "disks": [{"mount": "/", "total": 100 * GB, "used": used, "free": 100 * GB - used}],
            "net": {"rx_bps": rx, "tx_bps": tx},
            "units": units or {},
            "probes": probes or [],
            "certs": certs or [],
        }
    )


def feed(store, host_id, start, end, step=60, **kw):
    """Ingest one sample every `step` seconds in [start, end). kw values may be callables of ts."""
    for t in range(start, end, step):
        args = {k: (v(t) if callable(v) else v) for k, v in kw.items()}
        store.ingest(host_id, [sample(t, **args)], now=t)
