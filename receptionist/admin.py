"""Jobs for whoever runs the server.

    python -m receptionist.admin doctor           check the setup
    python -m receptionist.admin backup FILE      copy the database while it is running
"""
from __future__ import annotations

import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def problems(env) -> list[str]:
    found = []
    token = env.get("OWNER_TOKEN", "")
    if len(token) < 16 or token == "change-me":
        found.append("OWNER_TOKEN must be a secret of at least 16 characters")
    if not env.get("ANTHROPIC_API_KEY"):
        found.append("ANTHROPIC_API_KEY is missing, so callers hear that you can't take their call")
    if env.get("DEMO") == "1":
        found.append("DEMO=1 lets anyone start calls; remove it")
    url = env.get("PUBLIC_URL", "")
    if not url.startswith("https://"):
        found.append("PUBLIC_URL must be your https:// address")
    for name in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_NUMBER"):
        if not env.get(name):
            found.append(f"{name} is missing")
    if env.get("TWILIO_NUMBER") and not env["TWILIO_NUMBER"].startswith("+"):
        found.append("TWILIO_NUMBER must start with +, such as +13125550100")
    folder = Path(env.get("RECEPTIONIST_DB", "receptionist.db")).resolve().parent
    if not os.access(folder, os.W_OK):
        found.append(f"the database folder {folder} is not writable")
    return found


def backup(source: str, target: str) -> None:
    if not Path(source).is_file():
        raise SystemExit(f"no database at {source}")
    with closing(sqlite3.connect(source)) as a, closing(sqlite3.connect(target)) as b:
        a.backup(b)


def main(argv: list[str]) -> int:
    if argv == ["doctor"]:
        found = problems(os.environ)
        print("\n".join(f"- {p}" for p in found) or "Ready to take calls.")
        return 1 if found else 0
    if len(argv) == 2 and argv[0] == "backup":
        backup(os.environ.get("RECEPTIONIST_DB", "receptionist.db"), argv[1])
        print(f"saved {argv[1]}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
