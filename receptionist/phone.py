"""Twilio: answering a real phone line and sending texts. No SDK needed."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from typing import Callable
from xml.sax.saxutils import escape, quoteattr

from .agent import Receptionist
from .business import Business
from .store import Store

log = logging.getLogger("receptionist")


def signature(token: str, url: str, fields: dict[str, str]) -> str:
    """Twilio signs the full URL followed by every field, in name order."""
    data = url + "".join(k + fields[k] for k in sorted(fields))
    return base64.b64encode(hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()).decode()


def is_from_twilio(token: str, url: str, fields: dict[str, str], given: str) -> bool:
    return hmac.compare_digest(signature(token, url, fields).encode(), given.encode())


def say_and_listen(words: str, action: str, silent: str, voice: str) -> str:
    """Speak, then wait for the caller. `silent` is where the call goes if nobody talks."""
    return (f'<?xml version="1.0" encoding="UTF-8"?><Response>'
            f'<Gather input="speech" speechTimeout="auto" action={quoteattr(action)} method="POST"><Say voice={quoteattr(voice)}>{escape(words)}</Say></Gather>'
            f'<Redirect method="POST">{escape(silent)}</Redirect></Response>')


def say_and_hang_up(words: str, voice: str) -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?><Response><Say voice={quoteattr(voice)}>{escape(words)}</Say><Hangup/></Response>'


def twilio_sender(account: str, token: str, number: str) -> Callable[[str, str], None]:
    def send(to: str, body: str) -> None:
        to = "+" + (to if len(to) == 11 else "1" + to)
        request = urllib.request.Request(
            f"https://api.twilio.com/2010-04-01/Accounts/{account}/Messages.json",
            urllib.parse.urlencode({"To": to, "From": number, "Body": body[:1500]}).encode(),
            {"Authorization": "Basic " + base64.b64encode(f"{account}:{token}".encode()).decode()})
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                json.load(reply)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"Twilio answered {error.code}") from None
    return send


class Worker:
    """Sends queued texts and ends calls whose caller vanished."""

    def __init__(self, store: Store, businesses: Callable[[], list[Business]], send: Callable[[str, str], None] | None):
        self.store, self.businesses, self.send = store, businesses, send
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for business in self.businesses():
            for call_id in self.store.abandoned(business.key, business.now() - timedelta(minutes=15)):
                Receptionist(business, self.store, model=None).finish(call_id)
        if self.send is None:
            return
        for text in self.store.due_texts(now):
            try:
                self.send(text["phone"], text["body"])
            except Exception as error:
                # 1, 2, 4, 8, 16 minutes. A crash between sending and saving can repeat a text.
                self.store.text_failed(text["id"], str(error)[:200], now + 60 * 2 ** text["tries"])
            else:
                self.store.text_sent(text["id"])

    def start(self) -> None:
        def loop():
            while not self._stop.wait(5):
                try:
                    self.tick()
                except Exception:
                    log.exception("background work failed")
        self._thread = threading.Thread(target=loop, daemon=True, name="receptionist-worker")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=12)
