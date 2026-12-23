"""What matters once other people's businesses run on it: who sees what, and what it can cost."""
import sqlite3
from contextlib import closing

import pytest

from conftest import NOW, Script, text
from receptionist.admin import backup, problems
from receptionist.business import Business, dump, load
from receptionist.server import create_app
from receptionist.store import Store
from test_phone import Line

ME = {"Authorization": "Bearer key"}


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.delenv("DEMO")
    monkeypatch.setattr(Business, "now", lambda self: NOW)
    return str(tmp_path / "c.db")


def client(line, name, **settings):
    """Add a business the way the console does and return its key and its owner's login."""
    key = line.web.post("/owner/businesses", json={"name": name, "like": "plumbing"}, headers=ME).json()["key"]
    raw = line.web.get(f"/owner/business/{key}", headers=ME).json()["settings"]
    line.web.put(f"/owner/business/{key}", json={**raw, "paused": False, **settings}, headers=ME)
    token = line.web.post(f"/owner/business/{key}/login", headers=ME).json()["token"]
    return key, {"Authorization": f"Bearer {token}"}


def test_nothing_is_public_with_real_clients(path):
    line = Line(path)
    client(line, "Bob's Plumbing")
    assert line.web.get("/businesses").status_code == 401
    assert line.web.post("/calls", json={"business": "plumbing"}).status_code == 401
    assert "plumbing" not in line.web.get("/businesses", headers=ME).json()["businesses"]  # samples are gone


def test_a_new_client_starts_paused(path):
    line = Line(path)
    key = line.web.post("/owner/businesses", json={"name": "Bob's Plumbing & Drain!"}, headers=ME).json()["key"]
    assert key.startswith("bob-s-plumbing-drain-")
    assert "can't take your call" in line.post(f"/phone/{key}/start").text
    assert line.store.calls() == []


def test_owners_only_see_their_own_business(path):
    line = Line(path, text("Hello."))
    a, a_login = client(line, "Alpha")
    b, b_login = client(line, "Beta")
    line.post(f"/phone/{a}/start")
    call = line.store.calls()[0]["id"]
    assert line.web.get("/owner/me", headers=a_login).json()["businesses"] == {a: "Alpha"}
    assert len(line.web.get("/owner/calls", headers=a_login).json()) == 1
    assert line.web.get("/owner/calls", headers=b_login).json() == []
    assert line.web.get(f"/owner/calls/{call}", headers=b_login).status_code == 404
    raw = dump(load()["plumbing"])
    for method, route, body in [("GET", "", None), ("PUT", "", raw), ("POST", "/close", {"slot": NOW.isoformat()}), ("POST", "/cancel", {"slot": NOW.isoformat()})]:
        assert line.web.request(method, f"/owner/business/{a}{route}", json=body, headers=b_login).status_code == 404
    assert line.web.post("/calls", json={"business": a}, headers=b_login).status_code == 404


def test_owners_cannot_do_the_managers_jobs(path):
    line = Line(path)
    a, login = client(line, "Alpha")
    assert line.web.post("/owner/businesses", json={"name": "x"}, headers=login).status_code == 403
    assert line.web.post(f"/owner/business/{a}/login", headers=login).status_code == 403
    assert line.web.delete(f"/owner/business/{a}", headers=login).status_code == 403
    assert line.web.delete("/owner/calls", headers=login).status_code == 403
    assert line.web.get("/owner/replay", headers=login).status_code == 403
    raw = line.web.get(f"/owner/business/{a}", headers=login).json()["settings"]
    line.web.put(f"/owner/business/{a}", json={**raw, "calls_a_day": 9999, "town": "Milton"}, headers=login)
    saved = line.store.added()[a]
    assert saved.calls_a_day == 100 and saved.town == "Milton"


def test_a_new_login_replaces_the_old_one_and_is_not_stored(path):
    line = Line(path)
    a, old = client(line, "Alpha")
    new = line.web.post(f"/owner/business/{a}/login", headers=ME).json()["token"]
    assert line.web.get("/owner/me", headers=old).status_code == 401
    assert line.web.get("/owner/me", headers={"Authorization": f"Bearer {new}"}).status_code == 200
    with closing(sqlite3.connect(path)) as db:
        assert new not in str(db.execute("SELECT * FROM owner_keys").fetchall())


def test_the_daily_limit_stops_new_calls_but_not_ones_in_progress(path):
    line = Line(path, text("Hello."))
    a, _ = client(line, "Alpha", calls_a_day=1)
    line.post(f"/phone/{a}/start")
    assert "can't take your call" in line.post(f"/phone/{a}/start", CallSid="CA" + "1" * 32).text
    assert "Alpha" in line.post(f"/phone/{a}/start").text  # a repeat of the first request still works
    assert "Hello." in line.post(f"/phone/{a}/turn?n=0", SpeechResult="hi").text


@pytest.mark.parametrize("words,kind", [("my kitchen is flooding", "Urgent"), ("I smell gas", "EMERGENCY")])
def test_urgent_calls_text_the_owner_straight_away_and_once(path, words, kind):
    sent = []
    line = Line(path, text("What's the address?"), text("Okay."), send=lambda to, body: sent.append(body))
    a, _ = client(line, "Alpha", owner_phone="3125550199")
    line.post(f"/phone/{a}/start")
    line.post(f"/phone/{a}/turn?n=0", SpeechResult=words)
    line.app.state.worker.tick()
    line.post(f"/phone/{a}/turn?n=1", SpeechResult=words + " hurry")
    line.app.state.worker.tick()
    assert sent == [f'{kind} call from +14695550100: "{words}"'.replace("469", "312")]


def test_removing_a_client_removes_their_callers(path):
    line = Line(path, text("Hello."))
    a, login = client(line, "Alpha")
    b, _ = client(line, "Beta")
    line.post(f"/phone/{a}/start")
    line.post(f"/phone/{a}/turn?n=0", SpeechResult="my name is Sam")
    assert line.web.delete(f"/owner/business/{a}", headers=ME).status_code == 409
    raw = line.web.get(f"/owner/business/{a}", headers=ME).json()["settings"]
    line.web.put(f"/owner/business/{a}", json={**raw, "paused": True}, headers=ME)
    assert line.web.delete(f"/owner/business/{a}", headers=ME).status_code == 200
    assert line.store.calls() == [] and list(line.store.added()) == [b]
    assert line.web.get("/owner/me", headers=login).status_code == 401


def test_live_server_without_clients_still_starts(path):
    assert create_app(Script(), path, "key").state.worker.tick() is None


def test_backup_is_a_working_copy(path, tmp_path):
    line = Line(path)
    a, _ = client(line, "Alpha")
    backup(path, str(tmp_path / "copy.db"))
    assert list(Store(str(tmp_path / "copy.db")).added()) == [a]
    with pytest.raises(SystemExit):
        backup("missing.db", str(tmp_path / "x.db"))


def test_doctor(tmp_path):
    good = {"OWNER_TOKEN": "x" * 20, "ANTHROPIC_API_KEY": "k", "PUBLIC_URL": "https://a.b", "TWILIO_ACCOUNT_SID": "s", "TWILIO_AUTH_TOKEN": "t",
            "TWILIO_NUMBER": "+13125550100", "RECEPTIONIST_DB": str(tmp_path / "d.db")}
    assert problems(good) == []
    for bad in ({"OWNER_TOKEN": "change-me"}, {"ANTHROPIC_API_KEY": ""}, {"DEMO": "1"}, {"PUBLIC_URL": "http://a.b"}, {"TWILIO_NUMBER": "3125550100"}):
        assert len(problems({**good, **bad})) == 1


def test_a_public_server_without_an_ai_key_never_falls_back_to_the_demo(path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    line = Line(path)
    from fastapi.testclient import TestClient
    line.app = create_app(None, path, "key", twilio_token="twilio-secret", public_url="https://desk.example.com")
    line.web = TestClient(line.app)
    a, _ = client(line, "Alpha")
    assert line.web.get("/businesses").status_code == 401
    assert line.web.get("/health").json() == {"ok": True, "demo": False}
    assert "can't take your call" in line.post(f"/phone/{a}/start").text
    assert line.web.post("/calls", json={"business": a}, headers=ME).status_code == 503
    assert line.web.get(f"/owner/business/{a}", headers=ME).json()["ai_ready"] is False


def test_the_demo_still_works_on_your_own_machine(path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    from fastapi.testclient import TestClient
    assert TestClient(create_app(database=path)).get("/businesses").json()["demo"] is True
