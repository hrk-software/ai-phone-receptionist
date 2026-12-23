import urllib.parse
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import MONDAY, NOW, Script, text, use
from receptionist import phone
from receptionist.business import Business, dump, load, parse
from receptionist.server import create_app
from receptionist.store import Refused, Store

URL, TOKEN, SID = "https://desk.example.com", "twilio-secret", "CA" + "0" * 32
OWNER = {"Authorization": "Bearer key"}


class Line:
    """Makes signed requests the way Twilio does."""

    def __init__(self, path, *turns, send=None):
        self.app = create_app(Script(*turns), path, "key", twilio_token=TOKEN, public_url=URL, send=send)
        self.web, self.store = TestClient(self.app), Store(path)

    def post(self, path, signed=True, **fields):
        fields = {"CallSid": SID, "From": "+13125550100", **fields}
        sign = phone.signature(TOKEN, URL + path, fields) if signed else "bad"
        return self.web.post(path, content=urllib.parse.urlencode(fields),
                             headers={"X-Twilio-Signature": sign, "Content-Type": "application/x-www-form-urlencoded"})


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(Business, "now", lambda self: NOW)
    return str(tmp_path / "p.db")


def test_signature_matches_twilios_published_example():
    fields = {"CallSid": "CA1234567890ABCDE", "Caller": "+14158675310", "Digits": "1234", "From": "+14158675310", "To": "+18005551212"}
    assert phone.signature("12345", "https://example.com/myapp.php?foo=1&bar=2", fields) == "L/OH5YylLD5NRKLltdqwSvS0BnU="


def test_a_booked_phone_call_texts_the_owner(path):
    sent = []
    line = Line(path, use("book", slot=MONDAY.isoformat(), name="Sam", phone="3125550100", reason="drain"), text("Anything else?"),
                send=lambda to, body: sent.append((to, body)))
    line.web.put("/owner/business/plumbing", json={**dump(load()["plumbing"]), "owner_phone": "(312) 555-0199"}, headers=OWNER)
    first = line.post("/phone/plumbing/start")
    assert "Clearwater Plumbing" in first.text and 'action="/phone/plumbing/turn?n=0"' in first.text
    said = line.post("/phone/plumbing/turn?n=0", SpeechResult="Monday at 8 for a drain")
    assert "You're booked for Monday, January 11 at 8 AM. Anything else?" in said.text and "n=1" in said.text
    assert "3125550100" in line.app.state.worker.store.events(SID)[0]["data"]["phone"]
    assert line.post("/phone/plumbing/ended", CallStatus="completed").status_code == 204
    line.post("/phone/plumbing/ended", CallStatus="completed")  # Twilio can repeat this
    line.app.state.worker.tick()
    line.app.state.worker.tick()
    assert len(sent) == 1 and sent[0][0] == "3125550199" and "Booked Monday, January 11 at 8 AM: Sam" in sent[0][1]


def test_unsigned_requests_are_refused(path):
    line = Line(path)
    for route in ("start", "turn", "quiet", "ended"):
        assert line.post(f"/phone/plumbing/{route}", signed=False).status_code == 403
    assert line.store.calls() == []


def test_a_repeated_request_changes_nothing(path):
    line = Line(path, text("Hello."))
    assert line.post("/phone/plumbing/start").text == line.post("/phone/plumbing/start").text
    a = line.post("/phone/plumbing/turn?n=0", SpeechResult="hi")
    assert line.post("/phone/plumbing/turn?n=0", SpeechResult="hi").text == a.text


def test_silence_and_unclear_speech(path):
    line = Line(path)
    line.post("/phone/plumbing/start")
    assert "didn't catch that" in line.post("/phone/plumbing/turn?n=0", SpeechResult="").text
    assert "still there" in line.post("/phone/plumbing/quiet?n=0&times=1").text
    assert "<Hangup/>" in line.post("/phone/plumbing/quiet?n=0&times=3").text


def test_speech_cannot_inject_phone_commands(path):
    line = Line(path, text("You said <Dial>900</Dial> & more"))
    line.post("/phone/plumbing/start")
    assert "<Dial>" not in line.post("/phone/plumbing/turn?n=0", SpeechResult="x").text


def test_failed_texts_are_retried_with_a_growing_wait(path):
    tries = []

    def broken(to, body):
        tries.append(to)
        raise RuntimeError("Twilio answered 503")
    line = Line(path, text("Bye."), send=broken)
    store = line.app.state.worker.store
    store.start("c", "plumbing", NOW)
    store.end("c", NOW, [("owner", "3125550199", "hello")])
    for now in (0, 30, 61, 100, 200, 10_000, 20_000, 30_000, 40_000):
        line.app.state.worker.tick(now=now)
    assert len(tries) == 6 and "503" in store.texts("c")[0]["error"]


def test_a_vanished_caller_still_gets_reported(path):
    line = Line(path)
    line.store.save_business(parse("plumbing", {**dump(load()["plumbing"]), "owner_phone": "3125550199"}))
    line.store.start("old", "plumbing", NOW - timedelta(minutes=20))
    line.store.start("new", "plumbing", NOW)
    line.app.state.worker.tick()
    assert line.store.call("old")["ended"] and not line.store.call("new")["ended"]
    assert "Nothing booked" in line.store.texts("old")[0]["body"]


def test_owner_can_change_prices_and_the_next_reply_obeys(path):
    line = Line(path, text("A service call is $120, waived if we do the repair."), text("A service call is $89."))
    raw = dump(load()["plumbing"])
    raw["services"][0]["price"] = 120
    assert line.web.put("/owner/business/plumbing", json=raw, headers=OWNER).status_code == 200
    line.post("/phone/plumbing/start")
    assert "$120" in line.post("/phone/plumbing/turn?n=0", SpeechResult="price of a service call").text
    assert "$89" not in line.post("/phone/plumbing/turn?n=1", SpeechResult="are you sure").text


@pytest.mark.parametrize("change", [{"days": []}, {"days": [9]}, {"open": 18}, {"timezone": "Mars/Base"}, {"services": []}, {"name": " "},
                                    {"owner_phone": "12"}, {"services": [{"name": "x", "price": -1}]}, {"services": [{"name": "x", "price": 9.5}]},
                                    {"facts": ["x" * 201]}, {"facts": None}, {"services": ["x"]}])
def test_bad_settings_are_refused_and_nothing_is_saved(path, change):
    line = Line(path)
    raw = {**dump(load()["plumbing"]), **change}
    assert line.web.put("/owner/business/plumbing", json=raw, headers=OWNER).status_code == 422
    assert line.store.business(load()["plumbing"]) == load()["plumbing"]


def test_blocked_times_cannot_be_booked(path):
    line, shop = Line(path), load()["plumbing"]
    route = "/owner/business/plumbing/"
    assert line.web.post(route + "close", json={"slot": MONDAY.isoformat()}, headers=OWNER).status_code == 200
    line.store.start("c", "plumbing", NOW)
    with pytest.raises(Refused):
        line.store.book(shop, "c", 0, MONDAY, "Sam", "3125550100", "x", NOW)
    assert line.store.free(shop, NOW, 1) == [datetime(2027, 1, 11, 9)]
    line.web.post(route + "open", json={"slot": MONDAY.isoformat()}, headers=OWNER)
    assert line.store.book(shop, "c", 0, MONDAY, "Sam", "3125550100", "x", NOW)
    assert line.web.post(route + "close", json={"slot": MONDAY.isoformat()}, headers=OWNER).status_code == 409
    assert line.web.post(route + "cancel", json={"slot": MONDAY.isoformat()}, headers=OWNER).status_code == 200
    assert line.web.post(route + "cancel", json={"slot": MONDAY.isoformat()}, headers=OWNER).status_code == 409


def test_guessing_the_owner_token_is_slowed(path):
    web = Line(path).web
    codes = [web.get("/owner/calls", headers={"Authorization": f"Bearer {i}"}).status_code for i in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429] * 2
