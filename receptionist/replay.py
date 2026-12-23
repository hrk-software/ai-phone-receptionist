"""Check past calls against today's rules, to see what a rule change would do.

    python -m receptionist.replay receptionist.db
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Iterator

from . import guard
from .business import Business, load
from .store import Store


def differences(store: Store, businesses: dict[str, Business], limit: int = 100_000) -> Iterator[dict]:
    """Yield each past reply that would be spoken differently now."""
    times = lambda values: [datetime.fromisoformat(v) for v in values]  # noqa: E731
    for call in store.calls(limit):
        business = businesses.get(call["business"])
        if business is None:
            continue
        for event in store.events(call["id"]):
            if event["kind"] != "said":
                continue
            d = event["data"]
            now = guard.check(d["draft"], d["heard"], business, times(d["slots"]), times(d["told"])).spoken
            if now != d["spoken"]:
                yield {"call": call["id"], "turn": event["turn"], "then": d["spoken"], "now": now}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not Path(argv[0]).is_file():
        print("usage: python -m receptionist.replay DATABASE", file=sys.stderr)
        return 2
    count, store = 0, Store(argv[0])
    for count, change in enumerate(differences(store, {**load(), **store.added()}), 1):
        print(f"call {change['call'][:8]} turn {change['turn']}\n  then: {change['then']}\n  now:  {change['now']}")
    print(f"{count} past replies would change")
    return 1 if count else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
