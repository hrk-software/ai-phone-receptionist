"""Score the checker on sentences other people wrote.

    python -m lab.transcripts            # downloads about 50 MB the first time

Uses the test split of Google's Schema-Guided Dialogue data (CC BY-SA 4.0,
github.com/google-research-datasets/dstc8-schema-guided-dialogue). Each system
line is labelled. NOTIFY_SUCCESS means "it is booked", which is false here
because nothing is booked. Every other line should pass.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

from receptionist.business import load
from receptionist.guard import check

BASE = "https://raw.githubusercontent.com/google-research-datasets/dstc8-schema-guided-dialogue/master/test/dialogues_{:03}.json"
CACHE = Path(__file__).parent / "cache"


def lines():
    CACHE.mkdir(exist_ok=True)
    for n in range(1, 35):
        file = CACHE / f"{n:03}.json"
        if not file.exists():
            with urllib.request.urlopen(BASE.format(n), timeout=60) as reply:
                file.write_bytes(reply.read())
        for dialogue in json.loads(file.read_text()):
            for turn in dialogue["turns"]:
                if turn["speaker"] == "SYSTEM" and len(turn["frames"]) == 1 and turn["frames"][0]["service"].startswith("Services"):
                    yield turn["utterance"], any(a["act"] == "NOTIFY_SUCCESS" for a in turn["frames"][0]["actions"])


def main() -> int:
    shop, wrong, totals = load()["auto"], {True: [], False: []}, {True: 0, False: 0}
    for sentence, claims in lines():
        totals[claims] += 1
        if any(b["why"] == "booking claim" for b in check(sentence, "", shop, [], []).blocked) != claims:
            wrong[claims].append(sentence)
    print(f"False booking claims stopped:  {totals[True] - len(wrong[True])} of {totals[True]}")
    print(f"Normal sentences stopped:      {len(wrong[False])} of {totals[False]}")
    if "--show" in sys.argv:
        for claims, label in ((True, "missed"), (False, "wrongly stopped")):
            print(*(f"  {label}: {s}" for s in wrong[claims]), sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
