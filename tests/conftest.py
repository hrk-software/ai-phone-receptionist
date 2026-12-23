from datetime import datetime

import pytest

from receptionist.agent import Receptionist
from receptionist.business import load
from receptionist.store import Store

NOW = datetime(2027, 1, 8, 16, 30)  # a Friday afternoon
MONDAY = datetime(2027, 1, 11, 8)


def text(words):
    return [{"type": "text", "text": words}]


def use(tool, /, **args):
    return [{"type": "tool_use", "id": "t1", "name": tool, "input": args}]


class Script:
    """Stands in for the model and replays fixed answers."""

    def __init__(self, *turns):
        self.turns, self.seen = list(turns), []

    def __call__(self, system, messages, tools):
        self.seen.append((system, list(messages)))
        turn = self.turns.pop(0)
        if isinstance(turn, BaseException):
            raise turn
        return turn


@pytest.fixture(autouse=True)
def showcase(monkeypatch):
    """Most tests use the sample businesses. test_clients.py turns this off."""
    monkeypatch.setenv("DEMO", "1")


@pytest.fixture
def shop():
    return load()["plumbing"]


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "desk.db"))


@pytest.fixture
def desk(shop, store):
    def make(*turns, call="c1"):
        d = Receptionist(shop, store, Script(*turns), clock=lambda: NOW)
        if store.call(call) is None:
            d.start(call)
        return d
    return make
