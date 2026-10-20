"""Small formatting helpers shared by alert text and notifications."""

from __future__ import annotations


def dur(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return f"{s} s" if s < 60 else "1 min"
    if s < 3600:
        return f"{round(s / 60)} min"
    if s < 86400:
        h, m = divmod(round(s / 60), 60)
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(round(s / 3600), 24)
    return f"{d} d {h} h" if h else f"{d} d"


def bits(bps: float | None) -> str:
    if bps is None:
        return "–"
    for unit, scale in (("Gbps", 1e9), ("Mbps", 1e6), ("kbps", 1e3)):
        if bps >= scale:
            v = bps / scale
            return f"{v:.1f} {unit}" if v < 100 else f"{v:.0f} {unit}"
    return f"{bps:.0f} bps"


def pct(v: float | None) -> str:
    return "–" if v is None else f"{v:.0f}%"
