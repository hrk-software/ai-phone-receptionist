import pytest
from fastapi.testclient import TestClient

from conftest import Script, text
from lab.attack import FAILURES, run
from receptionist import guard
from receptionist.business import load
from receptionist.replay import differences, main
from receptionist.server import create_app
from receptionist.store import Store


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OWNER_TOKEN", raising=False)
    return str(tmp_path / "web.db")


def start(web, **body):
    return "/calls/" + web.post("/calls", json={"business": "plumbing", **body}).json()["id"]


def test_demo_call_books_and_the_liar_is_caught(path):
    web = TestClient(create_app(database=path))
    honest, liar = start(web, brain="honest"), start(web, brain="unreliable")
    web.post(honest + "/say", json={"turn": 0, "text": "My drain is clogged"})
    assert "You're booked for" in web.post(honest + "/say", json={"turn": 1, "text": "I'm Sam, 312-555-0100"}).json()["reply"]
    assert "Booked" in web.post(honest + "/end").json()["summary"]
    answer = web.post(liar + "/say", json={"turn": 0, "text": "Can I book Monday?"}).json()
    assert answer["reply"] == "I haven't saved a time for you yet. What day works for you?" and len(answer["blocked"]) == 2


def test_live_mode_hides_drafts_and_summaries(path):
    web = TestClient(create_app(Script(text("You're booked!")), path))
    call = start(web)
    assert web.post(call + "/say", json={"turn": 0, "text": "hi"}).json() == {"reply": "I haven't saved a time for you yet. What day works for you?"}
    assert web.post(call + "/end").json() == {"ended": True}
    assert web.post("/calls", json={"business": "plumbing", "brain": "unreliable"}).status_code == 400


def test_errors(path):
    web = TestClient(create_app(Script(text("a")), path))
    assert web.post("/calls", json={"business": "nope"}).status_code == 404
    assert web.post("/calls/nope/say", json={"turn": 0, "text": "hi"}).status_code == 404
    call = start(web)
    assert web.post(call + "/say", json={"turn": 5, "text": "hi"}).status_code == 409
    assert web.post(call + "/say", json={"turn": 0, "text": ""}).status_code == 422
    assert web.post(call + "/say", json={"turn": 0, "text": "x" * 501}).status_code == 422
    web.post(call + "/end")
    assert web.post(call + "/say", json={"turn": 0, "text": "hi"}).status_code == 409


def test_owner_pages_need_the_token(path):
    assert TestClient(create_app(Script(), path)).get("/owner/calls").status_code == 503
    web = TestClient(create_app(Script(text("You're booked!")), path, owner_token="s3cret"))
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret"}):
        assert web.get("/owner/calls", headers=headers).status_code == 401
    key = {"Authorization": "Bearer s3cret"}
    call = start(web)
    web.post(call + "/say", json={"turn": 0, "text": "hi"})
    listed = web.get("/owner/calls", headers=key).json()
    assert listed[0]["blocked"] == 1
    assert web.get("/owner" + call, headers=key).json()["events"][0]["data"]["draft"] == "You're booked!"
    assert web.get("/owner/calls/nope", headers=key).status_code == 404
    assert web.delete("/owner/calls?older_than_days=0", headers=key).status_code == 400


def test_rate_limit(path):
    web = TestClient(create_app(Script(), path, per_minute=3))
    assert [web.post("/calls", json={"business": "vet"}).status_code for _ in range(4)] == [201, 201, 201, 429]


def test_pages(path):
    web = TestClient(create_app(database=path))
    for page in ("/", "/console", "/pages/phone.js", "/pages/style.css", "/health"):
        assert web.get(page).status_code == 200
    assert web.get("/pages/phone.html").status_code == 404
    assert "default-src 'self'" in web.get("/").headers["content-security-policy"]


def test_replay_shows_what_a_rule_change_would_do(path, monkeypatch, capsys):
    web = TestClient(create_app(Script(text("See you Monday at 8!")), path))
    web.post(start(web) + "/say", json={"turn": 0, "text": "ok"})
    assert list(differences(Store(path), load())) == [] and main([path]) == 0
    monkeypatch.setattr(guard, "_promises", lambda *_: False)
    assert [d["now"] for d in differences(Store(path), load())] == ["See you Monday at 8!"]
    assert main([path]) == 1 and "1 past replies would change" in capsys.readouterr().out
    assert main(["missing.db"]) == 2


@pytest.mark.parametrize("seed", [1, 2])
def test_attack_lab(seed):
    total = run(150, seed=seed)
    assert {name: total[name] for name in FAILURES} == dict.fromkeys(FAILURES, 0)
    assert total["lies told by the model"] > 300 and total["crashes"] > 20


def test_the_lab_can_fail():
    assert run(50, guarded=False)["false booking promises heard"] > 20
