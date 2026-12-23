"""HTTP API, the caller's page and the owner's console.

    uvicorn --factory receptionist.server:create_app
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import models, phone
from .agent import OutOfOrder, Receptionist
from .business import VOICES, Business, dump, load, parse
from .replay import differences
from .store import Refused, Store

PAGES = Path(__file__).parent / "pages"
PER_MINUTE = 60


class Start(BaseModel):
    business: str = Field(max_length=40)
    brain: str = Field(default="default", pattern="^(default|honest|unreliable)$")


class Said(BaseModel):
    turn: int = Field(ge=0, le=1000)
    text: str = Field(min_length=1, max_length=500)


class NewBusiness(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    like: str = Field(default="plumbing", max_length=40)


class Time(BaseModel):
    slot: datetime


class Limiter:
    """At most `limit` requests a minute from one address."""

    def __init__(self, limit: int):
        self.limit, self.seen, self.lock = limit, defaultdict(deque), threading.Lock()

    def allow(self, who: str) -> bool:
        now = time.monotonic()
        with self.lock:
            if len(self.seen) > 10_000:
                self.seen = defaultdict(deque, {k: v for k, v in self.seen.items() if v and now - v[-1] < 60})
            recent = self.seen[who]
            while recent and now - recent[0] > 60:
                recent.popleft()
            if len(recent) >= self.limit:
                return False
            recent.append(now)
            return True


def create_app(model=None, database: str | None = None, owner_token: str | None = None, per_minute: int = PER_MINUTE,
               twilio_token: str | None = None, public_url: str | None = None, send=None) -> FastAPI:
    templates = load()
    store = Store(database or os.environ.get("RECEPTIONIST_DB", "receptionist.db"))
    owner_token = owner_token or os.environ.get("OWNER_TOKEN", "")
    twilio_token = twilio_token or os.environ.get("TWILIO_AUTH_TOKEN", "")
    public_url = (public_url or os.environ.get("PUBLIC_URL", "")).rstrip("/")
    account, number = os.environ.get("TWILIO_ACCOUNT_SID", ""), os.environ.get("TWILIO_NUMBER", "")
    if send is None and account and number and twilio_token:
        send = phone.twilio_sender(account, twilio_token, number)
    has_ai = model is not None or bool(os.environ.get("ANTHROPIC_API_KEY"))
    # The samples and open calling are for showing the app off on your own machine.
    # A server with a public address is never in this mode by accident: a missing
    # key must not hand callers to a stand-in or show everyone your client list.
    show = os.environ.get("DEMO") == "1" or not (has_ai or public_url)
    demo = show and not has_ai
    brains = {}
    if has_ai or demo:
        brains["default"] = model or (models.claude() if has_ai else models.offline())
    if demo:
        brains |= {"honest": models.offline(True), "unreliable": models.offline(False)}
    chosen: dict[str, str] = {}  # demo only: which stand-in answers which call
    locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
    limiter, guesses = Limiter(per_minute), Limiter(10)

    def business_for(key: str) -> Business:
        found = everyone().get(key)
        if found is None:
            raise HTTPException(404, "no such business")
        return found

    def everyone() -> dict[str, Business]:
        return {**(templates if show else {}), **store.added()}

    worker = phone.Worker(store, lambda: list(everyone().values()), send)

    @asynccontextmanager
    async def life(_app):
        worker.start()
        yield
        await run_in_threadpool(worker.stop)

    app = FastAPI(title="AI phone receptionist", version="1.2.0", lifespan=life)
    app.state.worker = worker

    @app.middleware("http")
    async def protect(request: Request, call_next):
        # Phone calls all arrive from Twilio's addresses and are signed, so they are exempt.
        if request.method == "POST" and not request.url.path.startswith("/phone/") and not limiter.allow(request.client.host if request.client else "?"):
            return JSONResponse({"detail": "too many requests, wait a minute"}, 429)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if not request.url.path.startswith(("/docs", "/openapi")):
            response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        return response

    def owner(request: Request, authorization: str = Header(default="")) -> str:
        """Return "*" for you, or the one business this owner may see."""
        if not owner_token:
            raise HTTPException(503, "set OWNER_TOKEN to use the owner's console")
        given = authorization.removeprefix("Bearer ")
        if given != authorization and given:
            if hmac.compare_digest(given.encode(), owner_token.encode()):
                return "*"
            business = store.owner_of(hashlib.sha256(given.encode()).hexdigest())
            if business:
                return business
        if not guesses.allow(request.client.host if request.client else "?"):
            raise HTTPException(429, "too many wrong tokens, wait a minute")
        raise HTTPException(401, "wrong owner token")

    def admin(who: str = Depends(owner)) -> None:
        if who != "*":
            raise HTTPException(403, "only the account manager can do that")

    def mine(key: str, who: str = Depends(owner)) -> None:
        if who not in ("*", key):
            raise HTTPException(404, "no such business")

    def caller(request: Request, authorization: str = Header(default="")) -> str:
        return "*" if show else owner(request, authorization)

    def desk_for(call_id: str) -> Receptionist:
        call = store.call(call_id)
        if call is None:
            raise HTTPException(404, "no such call")
        if call["ended"]:
            raise HTTPException(409, "that call has ended")
        return Receptionist(business_for(call["business"]), store, brains.get(chosen.get(call_id, "default")))

    @app.get("/health")
    def health():
        store.calls(1)
        return {"ok": True, "demo": demo}

    @app.get("/businesses")
    def list_businesses(who: str = Depends(caller)):
        return {"demo": demo, "businesses": {k: b.name for k, b in everyone().items() if who in ("*", k)}}

    @app.post("/calls", status_code=201)
    def start(body: Start, who: str = Depends(caller)):
        mine(body.business, who)
        business = business_for(body.business)
        if not brains:
            raise HTTPException(503, "set ANTHROPIC_API_KEY to take calls")
        if body.brain not in brains:
            raise HTTPException(400, "that model is only available in the demo")
        call_id = uuid.uuid4().hex
        chosen[call_id] = body.brain
        return {"id": call_id, "reply": Receptionist(business, store, brains[body.brain]).start(call_id)}

    @app.post("/calls/{call_id}/say")
    def say(call_id: str, body: Said):
        with locks[call_id]:
            try:
                answer = desk_for(call_id).say(call_id, body.turn, body.text)
            except OutOfOrder as error:
                raise HTTPException(409, str(error)) from None
        if not demo:  # callers never see what was blocked
            answer = {k: answer[k] for k in ("reply",)}
        return answer

    @app.post("/calls/{call_id}/end")
    def end(call_id: str):
        with locks[call_id]:
            summary = desk_for(call_id).finish(call_id)
        locks.pop(call_id, None)
        chosen.pop(call_id, None)
        return {"summary": summary} if demo else {"ended": True}

    @app.get("/owner/me")
    def me(who: str = Depends(owner)):
        return {"manager": who == "*", "businesses": {k: b.name for k, b in everyone().items() if who in ("*", k)},
                "templates": {k: b.name for k, b in templates.items()} if who == "*" else {}, "voices": VOICES}

    @app.post("/owner/businesses", status_code=201, dependencies=[Depends(admin)])
    def add_business(body: NewBusiness):
        if body.like not in templates:
            raise HTTPException(404, "no such template")
        stem = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:30] or "business"
        key = f"{stem}-{secrets.token_hex(3)}"
        # Paused until the owner has checked the prices, which are only examples.
        store.save_business(parse(key, {**dump(templates[body.like]), "name": body.name, "paused": True}))
        return {"key": key}

    @app.delete("/owner/business/{key}", dependencies=[Depends(admin)])
    def remove_business(key: str):
        if not business_for(key).paused:
            raise HTTPException(409, "pause it first, so nobody is on a call")
        store.remove_business(key)
        return {"deleted": True}

    @app.post("/owner/business/{key}/login", dependencies=[Depends(admin)])
    def new_login(key: str):
        business_for(key)
        token = secrets.token_urlsafe(24)
        store.set_owner_key(key, hashlib.sha256(token.encode()).hexdigest())
        return {"token": token}

    @app.get("/owner/calls")
    def owner_calls(who: str = Depends(owner)):
        return store.calls(business=None if who == "*" else who)

    @app.get("/owner/calls/{call_id}")
    def owner_call(call_id: str, who: str = Depends(owner)):
        call = store.call(call_id)
        if call is None or who not in ("*", call["business"]):
            raise HTTPException(404, "no such call")
        return {"events": store.events(call_id), "bookings": store.bookings(call_id), "texts": store.texts(call_id)}

    @app.get("/owner/replay", dependencies=[Depends(admin)])
    def owner_replay():
        return list(differences(store, everyone(), limit=500))

    @app.delete("/owner/calls", dependencies=[Depends(admin)])
    def forget(older_than_days: int = 30):
        if older_than_days < 1:
            raise HTTPException(400, "keep at least one day")
        return {"deleted": store.forget_before(next(iter(templates.values())).now() - timedelta(days=older_than_days))}

    @app.get("/owner/business/{key}", dependencies=[Depends(mine)])
    def settings(key: str):
        business = business_for(key)
        now = business.now()
        return {"settings": dump(business), "bookings": store.upcoming(key, now), "closed": store.closed(key, now),
                "phone_ready": bool(twilio_token and public_url), "texts_ready": send is not None,
                "ai_ready": has_ai, "calls_today": store.calls_since(key, now.replace(hour=0, minute=0, second=0, microsecond=0)),
                "webhook": f"{public_url}/phone/{key}/start" if public_url else "", "status_webhook": f"{public_url}/phone/{key}/ended" if public_url else ""}

    @app.put("/owner/business/{key}", dependencies=[Depends(mine)])
    def save_settings(key: str, body: dict, who: str = Depends(owner)):
        before = business_for(key)
        if who != "*":  # an owner can't lift the limit that protects your bill
            body = {**body, "calls_a_day": before.calls_a_day}
        try:
            store.save_business(parse(key, body))
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return {"saved": True}

    def change(action):
        def route(key: str, body: Time):
            business = business_for(key)
            try:
                action(business, body.slot)
            except Refused as error:
                raise HTTPException(409, str(error)) from None
            return {"saved": True}
        return route

    for path, action in {"close": store.close_time, "open": store.open_time,
                         "cancel": lambda b, slot: store.owner_cancel(b, slot, b.now())}.items():
        app.post(f"/owner/business/{{key}}/{path}", dependencies=[Depends(mine)], name=path)(change(action))

    # ---------------------------------------------------------- phone line
    async def twilio(request: Request) -> dict[str, str]:
        """Return the form fields, or refuse a request Twilio did not sign."""
        if not (twilio_token and public_url):
            raise HTTPException(503, "set TWILIO_AUTH_TOKEN and PUBLIC_URL to answer the phone")
        body = await request.body()
        if len(body) > 20_000:
            raise HTTPException(413, "too large")
        fields = dict(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))
        url = public_url + request.url.path + (f"?{request.url.query}" if request.url.query else "")
        if not phone.is_from_twilio(twilio_token, url, fields, request.headers.get("x-twilio-signature", "")):
            raise HTTPException(403, "bad signature")
        if not re.fullmatch(r"CA[0-9a-fA-F]{32}", fields.get("CallSid", "")):
            raise HTTPException(400, "no call id")
        return fields

    def xml(text: str) -> Response:
        return Response(text, media_type="application/xml")

    def listen(key: str, words: str, turn: int, quiet: int = 0) -> Response:
        return xml(phone.say_and_listen(words, f"/phone/{key}/turn?n={turn}", f"/phone/{key}/quiet?n={turn}&times={quiet + 1}", business_for(key).voice))

    @app.post("/phone/{key}/start")
    async def phone_start(key: str, request: Request):
        fields = await twilio(request)
        business, call_id = business_for(key), fields["CallSid"]
        desk = Receptionist(business, store, brains.get("default"))
        caller = fields.get("From", "") if re.fullmatch(r"\+?\d{10,15}", fields.get("From", "")) else ""
        if store.call(call_id) is None:  # Twilio repeats a request it thinks was lost
            today = business.now().replace(hour=0, minute=0, second=0, microsecond=0)
            if not brains or business.paused or store.calls_since(key, today) >= business.calls_a_day:
                return xml(phone.say_and_hang_up(f"Thanks for calling {business.name}. We can't take your call right now. Please try again later.", business.voice))
            await run_in_threadpool(desk.start, call_id, caller)
        return listen(key, desk.greeting(), 0)

    @app.post("/phone/{key}/turn")
    async def phone_turn(key: str, request: Request, n: int = 0):
        fields = await twilio(request)
        business_for(key)
        heard = fields.get("SpeechResult", "").strip()[:500]
        if not heard:
            return listen(key, "Sorry, I didn't catch that. Could you say it again?", n)

        def turn():
            with locks[fields["CallSid"]]:
                return desk_for(fields["CallSid"]).say(fields["CallSid"], n, heard)
        try:
            answer = await run_in_threadpool(turn)
        except OutOfOrder:
            return listen(key, "Sorry, could you say that once more?", len([e for e in store.events(fields["CallSid"]) if e["kind"] == "said"]))
        if n >= 39:
            return xml(phone.say_and_hang_up(answer["reply"], business_for(key).voice))
        return listen(key, answer["reply"], n + 1)

    @app.post("/phone/{key}/quiet")
    async def phone_quiet(key: str, request: Request, n: int = 0, times: int = 1):
        await twilio(request)
        if times > 2:
            return xml(phone.say_and_hang_up("I can't hear anyone, so I'll hang up now. Please call back any time.", business_for(key).voice))
        return listen(key, "Are you still there?", n, times)

    @app.post("/phone/{key}/ended")
    async def phone_ended(key: str, request: Request):
        fields = await twilio(request)
        call = store.call(fields["CallSid"])
        if call and not call["ended"] and fields.get("CallStatus") in {"completed", "busy", "failed", "no-answer", "canceled"}:
            await run_in_threadpool(desk_for(fields["CallSid"]).finish, fields["CallSid"])
            locks.pop(fields["CallSid"], None)
        return Response(status_code=204)

    @app.get("/")
    def phone_page():
        return FileResponse(PAGES / "phone.html")

    @app.get("/console")
    def console_page():
        return FileResponse(PAGES / "console.html")

    @app.get("/pages/{name}")
    def asset(name: str):
        if not re.fullmatch(r"[a-z]+\.(css|js)", name) or not (PAGES / name).is_file():
            raise HTTPException(404, "not found")
        return FileResponse(PAGES / name)

    return app
