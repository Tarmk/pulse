from helpers import T0

from pulse.notify import Dispatcher, Notifier


class Flaky(Notifier):
    def __init__(self, kind, failures):
        self.kind = kind
        self.failures = failures
        self.attempts = 0

    def send(self, title, body, severity, host):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise OSError("unreachable")


def dispatch(store, settings, *notifiers):
    d = Dispatcher(
        list(notifiers), store, settings, sync=True, log=lambda *_: None, retry_delays=(0.001, 0.001)
    )
    d.send(T0, "Disk full", "", "crit")
    return [e["title"] for e in store.events()]


def test_failed_channel_is_retried_without_repeating_the_others(store, settings):
    ok, flaky = Flaky("webhook", 0), Flaky("Discord", 1)
    titles = dispatch(store, settings, ok, flaky)
    assert (ok.attempts, flaky.attempts) == (1, 2)
    assert sorted(titles) == ["Sent to Discord: Disk full", "Sent to webhook: Disk full"]


def test_channel_that_stays_down_is_recorded(store, settings):
    dead = Flaky("Discord", 99)
    titles = dispatch(store, settings, dead)
    assert dead.attempts == 3
    assert titles == ["Couldn't reach Discord"]
