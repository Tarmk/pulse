import pytest
from helpers import T0

from pulse.config import Settings
from pulse.notify import Dispatcher, Recorder
from pulse.rules import Engine
from pulse.store import Store


@pytest.fixture
def settings():
    return Settings(db=":memory:", timezone="UTC")


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture
def host(store):
    store.add_host("web-1", now=T0 - 86400)
    return store.host("web-1")


@pytest.fixture
def recorder():
    return Recorder()


@pytest.fixture
def engine(store, settings, recorder):
    return Engine(store, settings, Dispatcher([recorder], store, settings, sync=True), log=lambda *_: None)
