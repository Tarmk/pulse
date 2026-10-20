"""Ingest payload schema (what an agent sends). Validation happens here, before anything touches the DB."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_LIST = 64


class _M(BaseModel):
    model_config = ConfigDict(extra="ignore")


class System(_M):
    name: str = Field("", max_length=128)
    os: str = Field("", max_length=128)
    kernel: str = Field("", max_length=128)
    arch: str = Field("", max_length=32)
    cpus: int = Field(1, ge=1, le=4096)
    boot_ts: int = 0


class Cpu(_M):
    pct: float = Field(0, ge=0, le=100)
    load1: float = Field(0, ge=0)
    load5: float = Field(0, ge=0)
    load15: float = Field(0, ge=0)


class Mem(_M):
    total: int = Field(0, ge=0)
    used: int = Field(0, ge=0)
    swap_total: int = Field(0, ge=0)
    swap_used: int = Field(0, ge=0)


class Disk(_M):
    mount: str = Field(max_length=256)
    total: int = Field(ge=0)
    used: int = Field(ge=0)
    free: int = Field(ge=0)

    @property
    def pct(self) -> float:
        # Same formula as `df`: used / (used + available to non-root).
        denom = self.used + self.free
        return round(100.0 * self.used / denom, 1) if denom else 0.0


class Net(_M):
    rx_bps: float = Field(0, ge=0)
    tx_bps: float = Field(0, ge=0)


class Cert(_M):
    target: str = Field(max_length=256)
    expires_ts: int | None = None
    error: str | None = Field(None, max_length=256)


class Probe(_M):
    target: str = Field(max_length=256)
    ok: bool = False
    rtt_ms: float | None = Field(None, ge=0)
    error: str | None = Field(None, max_length=128)


class Sample(_M):
    v: int = 1
    ts: int
    interval: int = Field(15, ge=1, le=3600)
    agent: str = Field("", max_length=32)
    system: System = System()
    cpu: Cpu = Cpu()
    mem: Mem = Mem()
    disks: list[Disk] = Field(default_factory=list, max_length=MAX_LIST)
    net: Net = Net()
    units: dict[str, str] = Field(default_factory=dict)
    certs: list[Cert] = Field(default_factory=list, max_length=MAX_LIST)
    probes: list[Probe] = Field(default_factory=list, max_length=MAX_LIST)

    @field_validator("units")
    @classmethod
    def _units(cls, v: dict[str, str]) -> dict[str, str]:
        if len(v) > MAX_LIST:
            raise ValueError("too many units")
        return {k[:128]: s[:32] for k, s in v.items()}

    @property
    def mem_pct(self) -> float:
        return round(100.0 * self.mem.used / self.mem.total, 1) if self.mem.total else 0.0

    @property
    def disk_pct(self) -> float:
        """The fullest watched mount: that's the one that will cause the outage."""
        return max((d.pct for d in self.disks), default=0.0)


class Batch(_M):
    samples: list[Sample] = Field(min_length=1, max_length=500)
