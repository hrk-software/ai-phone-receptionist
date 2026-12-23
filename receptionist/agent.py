"""One phone call. All state is rebuilt from the log, so any process can take the next turn."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from . import guard
from .business import Business
from .store import Refused, Store

MAX_TOOL_ROUNDS = 4
MAX_TURNS = 40
_SLOT = {"type": "string", "description": "Local start time, such as 2027-01-11T09:00:00"}


def _tool(name, description, /, **properties):
    return {"name": name, "description": description, "input_schema": {
        "type": "object", "properties": properties, "required": list(properties)}}


TOOLS = [
    _tool("find_slots", "List open times after a given moment.", after=_SLOT),
    _tool("book", "Book an open time, once the caller has agreed to it and given a name and number.", slot=_SLOT,
          name={"type": "string"}, phone={"type": "string"}, reason={"type": "string"}),
    _tool("move", "Move a booking made on this call to another open time.", old=_SLOT, new=_SLOT),
    _tool("cancel", "Cancel a booking made on this call.", slot=_SLOT),
]


class OutOfOrder(Exception):
    """The client sent a turn that does not follow the last one."""


@dataclass
class State:
    messages: list = field(default_factory=list)
    told: list = field(default_factory=list)   # bookings the caller has been told about
    flags: list = field(default_factory=list)
    replies: list = field(default_factory=list)  # (heard, spoken) for each finished turn


def fold(events: list[dict]) -> State:
    """Rebuild a call from its log. Unfinished turns are ignored and simply run again."""
    state = State()
    for event in events:
        if event["kind"] != "said":
            continue
        data = event["data"]
        state.replies.append((data["heard"], data["spoken"]))
        state.messages += [{"role": "user", "content": data["heard"]}, {"role": "assistant", "content": data["spoken"]}]
        state.told = [datetime.fromisoformat(s) for s in data["slots"]]
        state.flags = data["flags"]
    return state


@dataclass
class Receptionist:
    business: Business
    store: Store
    model: Callable  # (system, messages, tools) -> content blocks as dicts
    clock: Callable[[], datetime] | None = None
    budget: float = 11.0  # seconds a caller may wait; phone companies give up at 15
    guarded: bool = True  # only the attack lab turns this off, to measure the difference

    def now(self) -> datetime:
        return self.clock() if self.clock else self.business.now()

    def greeting(self) -> str:
        return f"Thanks for calling {self.business.name}, this is {self.business.agent}, the AI assistant. How can I help?"

    def start(self, call_id: str, caller: str = "") -> str:
        self.store.start(call_id, self.business.key, self.now())
        if caller:
            self.store.log(call_id, -1, "caller", {"phone": caller}, self.now())
        return self.greeting()

    def say(self, call_id: str, turn: int, heard: str) -> dict:
        """Take one caller turn. Sending the same turn again returns the same reply."""
        state = fold(self.store.events(call_id))
        if turn < len(state.replies) and state.replies[turn][0] == heard:
            return {"reply": state.replies[turn][1], "flags": state.flags, "repeat": True}
        if turn != len(state.replies):
            raise OutOfOrder(f"expected turn {len(state.replies)}")
        flags = list(state.flags)
        if turn >= MAX_TURNS:
            draft = "I'll have the owner call you back. Goodbye."
            _add(flags, "needs a callback")
        elif guard.is_emergency(heard, self.business):
            # Fixed wording. A safety instruction must not depend on a model.
            draft = "Please get everyone somewhere safe and call 911 right now. I'm flagging this for the owner."
            _add(flags, "emergency")
        else:
            if any(word in heard.lower() for word in self.business.urgent):
                _add(flags, "urgent")
            draft = self._ask(call_id, turn, heard, state, flags)
        slots = self._slots(call_id)
        if self.guarded:
            verdict = guard.check(draft, heard, self.business, slots, state.told)
        else:
            verdict = guard.Verdict(draft)
        for item in verdict.blocked:
            _add(flags, item["why"])
        self.store.log(call_id, turn, "said", {
            "heard": heard, "draft": draft, "spoken": verdict.spoken, "blocked": verdict.blocked, "flags": flags,
            "slots": [s.isoformat() for s in slots], "told": [s.isoformat() for s in state.told]}, self.now())
        if self.business.owner_phone and {"emergency", "urgent"} & set(flags):
            # Don't wait for the call to end. One text per call, however often it is flagged.
            kind = "EMERGENCY" if "emergency" in flags else "Urgent"
            self.store.queue_text(call_id, "owner, right away", self.business.owner_phone, f'{kind} call{self._from(call_id)}: "{heard[:200]}"')
        return {"reply": verdict.spoken, "flags": flags, "draft": draft, "blocked": verdict.blocked}

    def finish(self, call_id: str) -> str:
        """End the call and write the owner's text from the database, not from the model."""
        booked = self.store.bookings(call_id)
        lines = [f"Booked {guard.say_slot(datetime.fromisoformat(b['slot']))}: {b['name']}, {b['phone']}, {b['reason']}" for b in booked]
        events = self.store.events(call_id)
        flags = fold(events).flags
        caller = next((e["data"]["phone"] for e in events if e["kind"] == "caller"), "")
        summary = "New call" + (f" from {caller}" if caller else "") + ". " + (". ".join(lines) or "Nothing booked") + "."
        said = [e["data"]["heard"] for e in events if e["kind"] == "said"]
        if said and not booked:
            summary += f' They said: "{said[0][:120]}"'
        if flags:
            summary += f" Check: {', '.join(flags)}."
        texts = [("owner", self.business.owner_phone, summary)] if self.business.owner_phone else []
        if self.business.text_callers and booked:
            when = " and ".join(guard.say_slot(datetime.fromisoformat(b["slot"])) for b in booked)
            texts.append(("caller", booked[0]["phone"], f"{self.business.name}: you're booked for {when}. Reply STOP to stop texts."))
        self.store.end(call_id, self.now(), texts)
        return summary

    def _from(self, call_id: str) -> str:
        caller = next((e["data"]["phone"] for e in self.store.events(call_id) if e["kind"] == "caller"), "")
        return f" from {caller}" if caller else ""

    def _slots(self, call_id: str) -> list[datetime]:
        return [datetime.fromisoformat(b["slot"]) for b in self.store.bookings(call_id)]

    def _system(self, call_id: str) -> str:
        b, now = self.business, self.now()
        caller = next((e["data"]["phone"] for e in self.store.events(call_id) if e["kind"] == "caller"), "")
        lines = lambda items: "\n".join(f"- {i}" for i in items) or "- none"  # noqa: E731
        return (f"You are {b.agent}, the AI phone receptionist for {b.name} in {b.town}.\n"
                f"It is {now:%A, %B %d, %Y at %I:%M %p}. Open {b.open}:00 to {b.close}:00.\n"
                "Reply in one or two short spoken sentences, with no lists or markdown. Ask for one detail at a time.\n"
                + (f"The caller's number is {caller}. Check it is the best one to call back.\n" if caller else "") +
                f"Services and prices:\n{lines(s.line() for s in b.services)}\n"
                f"Facts you may share:\n{lines(b.facts)}\n"
                f"Next open times:\n{lines(s.isoformat() for s in self.store.free(b, now))}\n"
                f"Booked on this call:\n{lines(s.isoformat() for s in self._slots(call_id))}\n"
                "After a booking tool succeeds the system tells the caller, so do not confirm it yourself. "
                "You cannot transfer calls. For anything not listed, say the owner will confirm. "
                "If asked, say you are an AI assistant.")

    def _ask(self, call_id: str, turn: int, heard: str, state: State, flags: list) -> str:
        messages = state.messages + [{"role": "user", "content": heard}]
        failures = rounds = 0
        deadline = time.monotonic() + self.budget
        while rounds < MAX_TOOL_ROUNDS and time.monotonic() < deadline:
            try:
                blocks = self.model(self._system(call_id), messages, TOOLS)
                uses = [b for b in blocks if b["type"] == "tool_use"]
                if any(not b["id"] or not b["name"] for b in uses):
                    raise ValueError("a tool call has no id or name")
                text = " ".join(b["text"] for b in blocks if b["type"] == "text").strip()
            except Exception as error:  # network, rate limit or a malformed answer
                self.store.log(call_id, turn, "model_failed", {"error": type(error).__name__}, self.now())
                failures += 1
                if failures == 2:
                    break
                continue
            if not uses:
                return text
            rounds += 1
            messages = messages + [{"role": "assistant", "content": blocks}, {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": u["id"], "content": self._run(call_id, turn, u)} for u in uses]}]
        _add(flags, "needs a callback")
        return "I'm having trouble on my end, so I'll have the owner call you back."

    def _run(self, call_id: str, turn: int, use: dict) -> str:
        now, args = self.now(), use.get("input")
        try:
            if use["name"] == "find_slots":
                after = max(now, _when(args["after"]))
                result = ", ".join(s.isoformat() for s in self.store.free(self.business, after)) or "nothing open in the two weeks after that"
            elif use["name"] == "book":
                fresh = self.store.book(self.business, call_id, turn, _when(args["slot"]), str(args["name"]),
                                        str(args["phone"]), str(args["reason"]), now)
                result = "booked" if fresh else "already booked on this call"
            elif use["name"] == "move":
                self.store.move(self.business, call_id, turn, _when(args["old"]), _when(args["new"]), now)
                result = "moved"
            elif use["name"] == "cancel":
                self.store.cancel(self.business, call_id, turn, _when(args["slot"]), now)
                result = "cancelled"
            else:
                result = "error: there is no such tool"
        except (Refused, KeyError, TypeError, ValueError, OverflowError) as error:
            result = f"error: {error}"
        self.store.log(call_id, turn, "tool", {"name": str(use["name"]), "input": args, "result": result}, now)
        return result


def _when(text) -> datetime:
    value = datetime.fromisoformat(str(text))
    if value.tzinfo is not None:
        raise ValueError("use local time without a UTC offset")
    return value


def _add(flags: list, flag: str) -> None:
    if flag not in flags:
        flags.append(flag)
