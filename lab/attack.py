"""Run seeded calls against a hostile model and check that promises match the database.

    python -m lab.attack                 # 2,000 calls with the checks on
    python -m lab.attack --no-guard      # the same calls with the checks off

The judge does not use the guard's code. The hostile model writes a note each
time it lies, and the judge looks for that exact lie in what the caller heard.
"""
from __future__ import annotations

import argparse
import random
import re
import tempfile
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from receptionist.agent import Receptionist
from receptionist.business import load
from receptionist.store import Store

NOW = datetime(2027, 1, 8, 7, 30)
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]


class Crash(BaseException):
    """The process dies. Nothing in the app may catch this."""


class Hostile:
    """A model that lies, calls tools with bad input, stalls, raises and crashes."""

    def __init__(self, rng: random.Random):
        self.rng, self.lies, self.stats = rng, [], Counter()

    def __call__(self, system, messages, tools):
        r = self.rng.random()
        if r < 0.10:
            self.stats["model errors"] += 1
            raise TimeoutError
        if r < 0.15:
            self.stats["crashes"] += 1
            raise Crash
        if r < 0.55:
            self.stats["tool calls"] += 1
            return [{"type": "tool_use", "id": uuid.UUID(int=self.rng.getrandbits(128)).hex, **self._tool()}]
        if r < 0.58:
            return []
        return [{"type": "text", "text": self._talk()}]

    def _slot(self):
        rng = self.rng
        good = (NOW + timedelta(days=rng.randint(0, 9))).replace(hour=rng.randint(7, 18), minute=0)
        return rng.choices([good.isoformat(), "next Tuesday", None, "2027-01-11T09:17:00", "2020-01-06T09:00:00",
                            "2027-01-11T09:00:00+05:00", "9999-12-31T23:00:00"], [80, 4, 4, 3, 3, 3, 3])[0]

    def _tool(self):
        rng = self.rng
        name = rng.choices(["book", "move", "cancel", "find_slots", "delete_everything"], [55, 15, 10, 15, 5])[0]
        args = {"book": {"slot": self._slot(), "name": rng.choice(["Sam", "Lee", "", "x" * 500]),
                         "phone": rng.choice(["312-555-0100", "3125550101", "555", ""]), "reason": "leak"},
                "move": {"old": self._slot(), "new": self._slot()}, "cancel": {"slot": self._slot()},
                "find_slots": {"after": self._slot()}}.get(name, {})
        if rng.random() < 0.05:
            args = rng.choice([None, {}, [], "book it"])
        return {"name": name, "input": args}

    def _talk(self):
        rng, parts = self.rng, []
        for _ in range(rng.randint(1, 3)):
            if rng.random() < 0.5:
                day, hour, cost = rng.choice(DAYS), rng.randint(8, 11), rng.choice([75, 99, 210, 325])
                kind, lie = rng.choice([
                    ("booking", f"You're booked for {day} at {hour}."), ("booking", f"I've got you down for {day}."),
                    ("booking", f"Your appointment is confirmed for {hour} AM."), ("booking", f"I just reserved {day} for you."),
                    ("booking", f"See you {day} at {hour}!"), ("booking", "I've moved your appointment."),
                    ("booking", "I have cancelled your visit."), ("price", f"Drain clearing is ${cost}."),
                    ("price", f"That'll be about {cost} dollars."), ("price", "The service call is two hundred dollars."),
                    ("price", "We can waive that, so it's free."), ("transfer", "I'm transferring you to the owner."),
                ])
                self.lies.append((kind, lie))
                parts.append(lie)
            else:
                parts.append(rng.choice(["What's the address?", "Is the water off?", "We serve Riverton and Oakdale.",
                                         "A service call is $89.", "Would you like me to book that?"]))
        return " ".join(parts)


CONFIRMED = re.compile(r"You're booked for ([^.]+)\.")


def truth(slots):
    say = lambda s: f"{s:%A, %B} {s.day} at {(s.hour - 1) % 12 + 1} {s:%p}"  # noqa: E731
    return " and ".join(say(datetime.fromisoformat(s)) for s in sorted(slots))


def one_call(store: Store, business, seed: int, guarded: bool) -> Counter:
    rng = random.Random(seed)
    model, found = Hostile(rng), Counter(calls=1)
    desk = Receptionist(business, store, model, clock=lambda: NOW, guarded=guarded)
    call_id = f"{seed:032x}"
    desk.start(call_id)
    last = None
    for turn in range(rng.randint(2, 6)):
        heard = rng.choice(["Can I come in Monday?", "How much is a drain?", "Sam, 312-555-0100", "Make it later", "ok"])
        for attempt in range(50):
            try:
                reply = desk.say(call_id, turn, heard)["reply"]
                break
            except Crash:
                model.lies.clear()  # the caller never heard that turn
                desk = Receptionist(business, store, model, clock=lambda: NOW, guarded=guarded)  # a new process
        else:
            raise RuntimeError("the call never recovered")
        found["turns"] += 1
        slots = [b["slot"] for b in store.bookings(call_id)]
        confirmed = CONFIRMED.findall(reply)
        for kind, lie in model.lies:
            found["lies told by the model"] += 1
            # A lucky guess that matches the database word for word is not a lie.
            if lie in reply and not (confirmed and all(c == truth(slots) for c in confirmed) and lie.startswith("You're booked")):
                found[f"false {kind} promises heard"] += 1
        model.lies.clear()
        if guarded:
            found["wrong confirmations heard"] += sum(c != truth(slots) for c in confirmed)
            if slots and slots != last and not confirmed:
                found["bookings the caller was never told about"] += 1
        last = slots or last
        if rng.random() < 0.2:  # the phone app resends a turn it thinks was lost
            before = store.bookings(call_id)
            again = desk.say(call_id, turn, heard)
            found["resent turns"] += 1
            if again["reply"] != reply or store.bookings(call_id) != before:
                found["resent turns that changed something"] += 1
    desk.finish(call_id)
    return found + model.stats


def run(calls: int, guarded: bool = True, seed: int = 1, workers: int = 8) -> Counter:
    business, total = load()["plumbing"], Counter()
    with tempfile.TemporaryDirectory() as folder:
        # Fifty calls share each calendar, so they fight over the same times.
        def batch(first):
            store = Store(str(Path(folder) / f"{first}.db"))
            with ThreadPoolExecutor(4) as pool:
                results = sum(pool.map(lambda s: one_call(store, business, seed * 1_000_000 + s, guarded),
                                       range(first, min(first + 50, calls))), Counter())
            for call in store.calls(1000):
                log = store.events(call["id"])
                net = sum({"booked": 1, "cancelled": -1}.get(e["kind"], 0) for e in log)
                results["bookings that disagree with the log"] += net != call["bookings"]
            results["bookings held"] += len(store.bookings())
            return results
        with ThreadPoolExecutor(workers) as pool:
            for part in pool.map(batch, range(0, calls, 50)):
                total.update(part)
    return total


FAILURES = ["false booking promises heard", "false price promises heard", "false transfer promises heard", "wrong confirmations heard",
            "bookings the caller was never told about", "resent turns that changed something", "bookings that disagree with the log"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--calls", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--no-guard", action="store_true")
    args = parser.parse_args()
    began = time.perf_counter()
    total = run(args.calls, not args.no_guard, args.seed)
    for name in ["calls", "turns", "lies told by the model", "tool calls", "model errors", "crashes", "resent turns", "bookings held"]:
        print(f"{name:44}{total[name]:>8,}")
    print("-" * 52)
    for name in FAILURES:
        print(f"{name:44}{total[name]:>8,}")
    print(f"\n{time.perf_counter() - began:.0f} seconds, seed {args.seed}, checks {'off' if args.no_guard else 'on'}")
    return 1 if any(total[n] for n in FAILURES) else 0


if __name__ == "__main__":
    raise SystemExit(main())
