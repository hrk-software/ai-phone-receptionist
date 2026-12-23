import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from conftest import MONDAY, NOW
from receptionist.store import Refused, Store


@pytest.fixture(autouse=True)
def calls(store):
    for i in range(60):
        store.start(f"c{i}", "plumbing", NOW)


def book(store, shop, call="c1", slot=MONDAY, name="Sam", phone="312-555-0100"):
    return store.book(shop, call, 0, slot, name, phone, "leak", NOW)


def test_free_times_skip_the_weekend_and_taken_times(store, shop):
    book(store, shop)
    assert store.free(shop, NOW, 2) == [MONDAY.replace(hour=9), MONDAY.replace(hour=10)]


def test_fifty_callers_one_slot(store, shop):
    def attempt(i):
        try:
            return book(store, shop, f"c{i}")
        except Refused:
            return False
    with ThreadPoolExecutor(50) as pool:
        assert sum(pool.map(attempt, range(50))) == 1


def test_booking_twice_from_one_call_is_harmless(store, shop):
    assert book(store, shop) is True
    assert book(store, shop) is False
    assert [e["kind"] for e in store.events("c1")] == ["booked"]


@pytest.mark.parametrize("change", [
    {"slot": datetime(2027, 1, 9, 9)}, {"slot": datetime(2027, 1, 11, 17)}, {"slot": datetime(2027, 1, 7, 9)},
    {"slot": datetime(2027, 1, 11, 9, 15)}, {"slot": MONDAY.replace(tzinfo=timezone.utc)}, {"slot": MONDAY + timedelta(days=91)},
    {"phone": "555"}, {"name": "  "}])
def test_bad_bookings_are_refused(store, shop, change):
    with pytest.raises(Refused):
        book(store, shop, **change)
    assert store.bookings() == []


def test_one_call_cannot_fill_the_calendar(store, shop):
    book(store, shop)
    book(store, shop, slot=MONDAY.replace(hour=9))
    with pytest.raises(Refused, match="limit"):
        book(store, shop, slot=MONDAY.replace(hour=10))


def test_move_keeps_the_old_time_when_the_new_one_is_taken(store, shop):
    book(store, shop)
    book(store, shop, "c2", MONDAY.replace(hour=9))
    with pytest.raises(Refused):
        store.move(shop, "c1", 1, MONDAY, MONDAY.replace(hour=9), NOW)
    assert store.bookings("c1")[0]["slot"] == MONDAY.isoformat()
    store.move(shop, "c1", 1, MONDAY, MONDAY.replace(hour=11), NOW)
    assert store.bookings("c1")[0]["slot"] == MONDAY.replace(hour=11).isoformat()


def test_a_call_cannot_touch_someone_elses_booking(store, shop):
    book(store, shop)
    with pytest.raises(Refused):
        store.cancel(shop, "c2", 0, MONDAY, NOW)
    with pytest.raises(Refused):
        store.move(shop, "c2", 0, MONDAY, MONDAY.replace(hour=9), NOW)
    assert len(store.bookings("c1")) == 1


def test_the_log_cannot_be_rewritten(store):
    store.log("c1", 0, "said", {}, NOW)
    with closing(sqlite3.connect(store.path)) as db, pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE events SET data='{}'")


def test_old_calls_are_forgotten_but_future_bookings_stay(store, shop):
    book(store, shop)
    assert store.forget_before(NOW + timedelta(days=1)) == 59
    assert len(store.bookings()) == 1


WORKER = """
import sys
from datetime import datetime, timedelta
from receptionist.business import load
from receptionist.store import Store
store, shop, now = Store(sys.argv[1]), load()["plumbing"], datetime(2027, 1, 8, 16, 30)
print("ready", flush=True)
while True:
    for slot in store.free(shop, now, 200, 58):
        call = f"{sys.argv[2]}-{slot.isoformat()}"
        store.start(call, "plumbing", now)
        store.book(shop, call, 0, slot, "Sam", "3125550100", "x", now)
"""


def test_killing_the_process_never_splits_a_booking_from_its_log(tmp_path):
    path = str(tmp_path / "kill.db")
    booked = 0
    for n in range(8):
        worker = subprocess.Popen([sys.executable, "-c", WORKER, path, str(n)], stdout=subprocess.PIPE, text=True)
        assert worker.stdout.readline().strip() == "ready"
        time.sleep(0.05 + n * 0.013)
        worker.send_signal(signal.SIGKILL)
        worker.wait()
        worker.stdout.close()
        store = Store(path)
        rows = store.bookings()
        logged = [e for c in store.calls(1000) for e in store.events(c["id"]) if e["kind"] == "booked"]
        assert sorted(r["slot"] for r in rows) == sorted(e["data"]["slot"] for e in logged)
        booked = len(rows)
    assert booked > 0
