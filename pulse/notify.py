"""Where alerts go: Discord, any JSON webhook, or WeChat through ServerChan (Server酱).

The Dispatcher in front of them owns the "don't be annoying" policy:
  - quiet hours: non-critical messages wait until the quiet window ends (the engine simply retries);
  - a daily cap: past it, non-critical messages are dropped and the drop is logged as an event;
  - criticals and "resolved" messages always go through.
"""

from __future__ import annotations

import datetime
import json
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable

SEV_COLOR = {"info": 0x2A78D6, "warn": 0xFAB219, "serious": 0xEC835A, "crit": 0xD03B3B, "good": 0x0CA30C}


def _post(url: str, data: bytes, content_type: str, timeout: float = 10) -> None:
    req = urllib.request.Request(
        url, data=data, method="POST", headers={"Content-Type": content_type, "User-Agent": "pulse"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        r.read()


class Notifier:
    kind = "notifier"

    def send(self, title: str, body: str, severity: str, host: str | None) -> None:
        raise NotImplementedError


class Discord(Notifier):
    kind = "Discord"

    def __init__(self, url: str):
        self.url = url

    def send(self, title, body, severity, host):
        embed = {"title": title[:256], "description": body[:3900], "color": SEV_COLOR.get(severity, 0)}
        if host:
            embed["footer"] = {"text": host}
        _post(self.url, json.dumps({"embeds": [embed]}).encode(), "application/json")


class Webhook(Notifier):
    kind = "webhook"

    def __init__(self, url: str):
        self.url = url

    def send(self, title, body, severity, host):
        payload = {"title": title, "body": body, "severity": severity, "host": host}
        _post(self.url, json.dumps(payload).encode(), "application/json")


class ServerChan(Notifier):
    """WeChat push via https://sct.ftqq.com. Titles are cut at 32 characters by the service."""

    kind = "WeChat"

    def __init__(self, key: str):
        self.url = key if key.startswith("http") else f"https://sctapi.ftqq.com/{key}.send"

    def send(self, title, body, severity, host):
        data = urllib.parse.urlencode({"title": title[:32], "desp": f"**{title}**\n\n{body}"}).encode()
        _post(self.url, data, "application/x-www-form-urlencoded")


class Recorder(Notifier):
    """Keeps messages in memory. Used by tests and by the demo, which never sends anything."""

    kind = "Discord"

    def __init__(self, label: str = "Discord"):
        self.kind = label
        self.sent: list[dict] = []

    def send(self, title, body, severity, host):
        self.sent.append({"title": title, "body": body, "severity": severity, "host": host})


def build(cfgs: list[dict]) -> list[Notifier]:
    out: list[Notifier] = []
    for c in cfgs:
        t, target = c.get("type"), c.get("url") or c.get("key") or ""
        if not target:
            continue  # e.g. "env:DISCORD_URL" with the variable unset: skip quietly
        if t == "discord":
            out.append(Discord(target))
        elif t == "webhook":
            out.append(Webhook(target))
        elif t in ("serverchan", "wechat"):
            out.append(ServerChan(target))
        else:
            raise ValueError(f"unknown notifier type {t!r}")
    return out


def in_quiet_hours(spec: str, t: datetime.time) -> bool:
    if not spec:
        return False
    a, b = (datetime.time.fromisoformat(x.strip()) for x in spec.split("-"))
    return a <= t < b if a <= b else (t >= a or t < b)  # handles windows that cross midnight


class Dispatcher:
    def __init__(
        self,
        notifiers: list[Notifier],
        store,
        settings,
        sync: bool = False,
        log: Callable[[str], None] = print,
    ):
        self.notifiers = notifiers
        self.store = store
        self.settings = settings
        self.sync = sync
        self.log = log

    @property
    def enabled(self) -> bool:
        return bool(self.notifiers)

    def send(
        self,
        now: float,
        title: str,
        body: str,
        severity: str,
        host: str | None = None,
        host_id: int | None = None,
        force: bool = False,
    ) -> str:
        """Returns "sent", "quiet" (try again later), "capped" (dropped for today) or "off"."""
        if not self.notifiers:
            return "off"
        local = datetime.datetime.fromtimestamp(now, self.settings.tz)
        urgent = force or severity == "crit"
        if not urgent and in_quiet_hours(self.settings.alerts.quiet_hours, local.time()):
            return "quiet"
        day = local.date().isoformat()
        counts = self.store.get("notify_count", {})
        n = counts.get(day, 0)
        if not urgent and n >= self.settings.alerts.daily_cap:
            self.store.add_event(
                now, "notify", "info", f"Not sent (daily limit reached): {title}", "", host_id
            )
            return "capped"
        self.store.put("notify_count", {day: n + 1})

        def go():
            ok, failed = [], []
            for nt in self.notifiers:
                try:
                    nt.send(title, body, severity, host)
                    ok.append(nt.kind)
                except Exception as e:  # a dead webhook must never break the alert loop
                    failed.append(nt.kind)
                    self.log(f"notify via {nt.kind} failed: {e}")
            if ok:
                self.store.add_event(now, "notify", "info", f"Sent to {', '.join(ok)}: {title}", "", host_id)
            if failed:
                self.store.add_event(
                    now, "notify", "warn", f"Couldn't reach {', '.join(failed)}", title, host_id
                )

        if self.sync:
            go()
        else:
            threading.Thread(target=go, daemon=True).start()
        return "sent"
