"""SQLite storage: appointments, plus an append-only log of every call.

A booking and the log entry that records it commit in one transaction, so a
crash can never leave one without the other.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta

from .business import Business, dump, parse

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls(
  id TEXT PRIMARY KEY, business TEXT NOT NULL, started TEXT NOT NULL, ended TEXT);
CREATE TABLE IF NOT EXISTS bookings(
  business TEXT NOT NULL, slot TEXT NOT NULL, call_id TEXT NOT NULL REFERENCES calls(id),
  name TEXT NOT NULL, phone TEXT NOT NULL, reason TEXT NOT NULL,
  PRIMARY KEY(business, slot));
CREATE INDEX IF NOT EXISTS bookings_by_call ON bookings(call_id);
CREATE TABLE IF NOT EXISTS events(
  call_id TEXT NOT NULL REFERENCES calls(id), seq INTEGER NOT NULL, turn INTEGER NOT NULL,
  kind TEXT NOT NULL, data TEXT NOT NULL, at TEXT NOT NULL,
  PRIMARY KEY(call_id, seq));
CREATE TABLE IF NOT EXISTS settings(business TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS owner_keys(business TEXT PRIMARY KEY, hash TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS closed(business TEXT NOT NULL, slot TEXT NOT NULL, PRIMARY KEY(business, slot));
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, who TEXT NOT NULL, phone TEXT NOT NULL, body TEXT NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0, sent INTEGER NOT NULL DEFAULT 0, error TEXT,
  UNIQUE(call_id, who));
CREATE TRIGGER IF NOT EXISTS events_never_change BEFORE UPDATE ON events
  BEGIN SELECT RAISE(ABORT, 'the call log is append-only'); END;
"""
MAX_BOOKINGS_PER_CALL = 2


class Refused(ValueError):
    """The calendar said no. The message is safe to show the model."""


class Store:
    def __init__(self, path: str):
        self.path = path
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self, write: bool = False):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")  # take the write lock before reading
            yield db
            if write:
                db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    # ------------------------------------------------------------ call log
    def start(self, call_id: str, business: str, now: datetime) -> None:
        with self._db(write=True) as db:
            db.execute("INSERT INTO calls VALUES(?,?,?,NULL)", (call_id, business, now.isoformat()))

    def end(self, call_id: str, now: datetime, texts: list[tuple[str, str, str]] = ()) -> None:
        """End a call and queue its texts in one step, so a crash can't lose them or send them twice."""
        with self._db(write=True) as db:
            if db.execute("UPDATE calls SET ended=? WHERE id=? AND ended IS NULL", (now.isoformat(), call_id)).rowcount:
                db.executemany("INSERT OR IGNORE INTO outbox(call_id, who, phone, body) VALUES(?,?,?,?)",
                               [(call_id, who, phone, body) for who, phone, body in texts])

    def abandoned(self, business: str, before: datetime) -> list[str]:
        """Calls still open whose last activity is old: the caller hung up and nobody told us."""
        with self._db() as db:
            return [r[0] for r in db.execute("""SELECT c.id FROM calls c WHERE c.ended IS NULL AND c.business=? AND
                COALESCE((SELECT MAX(at) FROM events e WHERE e.call_id=c.id), c.started) < ?""", (business, before.isoformat()))]

    def log(self, call_id: str, turn: int, kind: str, data: dict, now: datetime) -> None:
        with self._db(write=True) as db:
            self._append(db, call_id, turn, kind, data, now)

    @staticmethod
    def _append(db, call_id, turn, kind, data, now):
        db.execute("INSERT INTO events SELECT ?, COALESCE(MAX(seq),0)+1, ?, ?, ?, ? FROM events WHERE call_id=?",
                   (call_id, turn, kind, json.dumps(data), now.isoformat(), call_id))

    def call(self, call_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
            return dict(row) if row else None

    def events(self, call_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM events WHERE call_id=? ORDER BY seq", (call_id,)).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def calls(self, limit: int = 50, business: str | None = None) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute("""
                SELECT c.*, (SELECT COUNT(*) FROM bookings b WHERE b.call_id=c.id) AS bookings,
                  (SELECT COALESCE(SUM(json_array_length(data,'$.blocked')),0) FROM events e
                    WHERE e.call_id=c.id AND e.kind='said') AS blocked
                FROM calls c WHERE ?1 IS NULL OR c.business=?1 ORDER BY c.started DESC, c.rowid DESC LIMIT ?2""", (business, limit))]

    def calls_since(self, business: str, since: datetime) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM calls WHERE business=? AND started>=?", (business, since.isoformat())).fetchone()[0]

    def forget_before(self, cutoff: datetime) -> int:
        """Delete old call logs, which hold names and phone numbers. Future bookings stay."""
        with self._db(write=True) as db:
            old = [r[0] for r in db.execute("""SELECT id FROM calls WHERE started < ? AND id NOT IN
                (SELECT call_id FROM bookings WHERE slot >= ?)""", (cutoff.isoformat(), cutoff.isoformat()))]
            for call_id in old:
                for table, column in (("events", "call_id"), ("outbox", "call_id"), ("bookings", "call_id"), ("calls", "id")):
                    db.execute(f"DELETE FROM {table} WHERE {column}=?", (call_id,))
        return len(old)

    # ------------------------------------------------------------ calendar
    def bookings(self, call_id: str | None = None) -> list[dict]:
        with self._db() as db:
            where, args = ("WHERE call_id=?", (call_id,)) if call_id else ("", ())
            return [dict(r) for r in db.execute(f"SELECT * FROM bookings {where} ORDER BY slot", args)]

    def free(self, business: Business, after: datetime, limit: int = 3, days: int = 14) -> list[datetime]:
        slot = after.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        end = slot + timedelta(days=days)
        with self._db() as db:
            span = (business.key, slot.isoformat(), end.isoformat())
            taken = {r[0] for table in ("bookings", "closed")
                     for r in db.execute(f"SELECT slot FROM {table} WHERE business=? AND slot BETWEEN ? AND ?", span)}
        found = []
        while slot < end and len(found) < limit:
            if business.is_open(slot) and slot.isoformat() not in taken:
                found.append(slot)
            slot += timedelta(hours=1)
        return found

    def book(self, business: Business, call_id: str, turn: int, slot: datetime, name: str, phone: str,
             reason: str, now: datetime) -> bool:
        """Book a slot. Returns False if this same call already holds it, so a retry is harmless."""
        name, reason = name.strip()[:80], reason.strip()[:200]
        digits = "".join(c for c in phone if c.isdigit())
        if not name:
            raise Refused("a name is required")
        if len(digits) not in (10, 11):
            raise Refused("a 10-digit callback number is required")
        self._check_slot(business, slot, now)
        with self._db(write=True) as db:
            holder = db.execute("SELECT call_id FROM bookings WHERE business=? AND slot=?", (business.key, slot.isoformat())).fetchone()
            if holder:
                if holder["call_id"] == call_id:
                    return False
                raise Refused("that time is taken")
            self._not_closed(db, business, slot)
            if db.execute("SELECT COUNT(*) FROM bookings WHERE call_id=?", (call_id,)).fetchone()[0] >= MAX_BOOKINGS_PER_CALL:
                raise Refused("this call has reached its booking limit")
            db.execute("INSERT INTO bookings VALUES(?,?,?,?,?,?)", (business.key, slot.isoformat(), call_id, name, digits, reason))
            self._append(db, call_id, turn, "booked", {"slot": slot.isoformat(), "name": name}, now)
        return True

    def move(self, business: Business, call_id: str, turn: int, old: datetime, new: datetime, now: datetime) -> None:
        """Change this call's own booking in one step, so the old time is never lost to a failed change."""
        self._check_slot(business, new, now)
        with self._db(write=True) as db:
            self._not_closed(db, business, new)
            try:
                changed = db.execute("UPDATE bookings SET slot=? WHERE business=? AND slot=? AND call_id=?",
                                     (new.isoformat(), business.key, old.isoformat(), call_id)).rowcount
            except sqlite3.IntegrityError:
                raise Refused("that time is taken") from None
            if not changed:
                raise Refused("this call has no booking at the old time")
            self._append(db, call_id, turn, "moved", {"from": old.isoformat(), "to": new.isoformat()}, now)

    def cancel(self, business: Business, call_id: str, turn: int, slot: datetime, now: datetime) -> None:
        with self._db(write=True) as db:
            if not db.execute("DELETE FROM bookings WHERE business=? AND slot=? AND call_id=?",
                              (business.key, slot.isoformat(), call_id)).rowcount:
                raise Refused("this call has no booking at that time")
            self._append(db, call_id, turn, "cancelled", {"slot": slot.isoformat()}, now)

    @staticmethod
    def _not_closed(db, business: Business, slot: datetime) -> None:
        if db.execute("SELECT 1 FROM closed WHERE business=? AND slot=?", (business.key, slot.isoformat())).fetchone():
            raise Refused("the owner is not taking appointments then")

    @staticmethod
    def _check_slot(business: Business, slot: datetime, now: datetime) -> None:
        if slot.tzinfo is not None:
            raise Refused("use local time without a UTC offset")
        if slot <= now or not business.is_open(slot):
            raise Refused("that time is in the past or outside opening hours")
        if slot > now + timedelta(days=60):
            raise Refused("that is more than 60 days away")

    # ------------------------------------------------------- owner's controls
    def business(self, default: Business) -> Business:
        with self._db() as db:
            row = db.execute("SELECT data FROM settings WHERE business=?", (default.key,)).fetchone()
        return parse(default.key, json.loads(row["data"])) if row else default

    def added(self) -> dict[str, Business]:
        """Every business saved here, including ones that did not come with the app."""
        with self._db() as db:
            return {r["business"]: parse(r["business"], json.loads(r["data"])) for r in db.execute("SELECT * FROM settings ORDER BY rowid")}

    def remove_business(self, key: str) -> None:
        """Delete a client and everything held about their callers."""
        with self._db(write=True) as db:
            for table in ("events", "outbox"):
                db.execute(f"DELETE FROM {table} WHERE call_id IN (SELECT id FROM calls WHERE business=?)", (key,))
            for table in ("bookings", "calls", "closed", "owner_keys", "settings"):
                db.execute(f"DELETE FROM {table} WHERE business=?", (key,))

    def set_owner_key(self, business: str, digest: str) -> None:
        with self._db(write=True) as db:
            db.execute("INSERT INTO owner_keys VALUES(?,?) ON CONFLICT(business) DO UPDATE SET hash=excluded.hash", (business, digest))

    def owner_of(self, digest: str) -> str | None:
        with self._db() as db:
            row = db.execute("SELECT business FROM owner_keys WHERE hash=?", (digest,)).fetchone()
            return row["business"] if row else None

    def save_business(self, business: Business) -> None:
        with self._db(write=True) as db:
            db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(business) DO UPDATE SET data=excluded.data",
                       (business.key, json.dumps(dump(business))))

    def upcoming(self, business: str, now: datetime) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM bookings WHERE business=? AND slot>=? ORDER BY slot", (business, now.isoformat()))]

    def closed(self, business: str, now: datetime) -> list[str]:
        with self._db() as db:
            return [r[0] for r in db.execute("SELECT slot FROM closed WHERE business=? AND slot>=? ORDER BY slot", (business, now.isoformat()))]

    def close_time(self, business: Business, slot: datetime) -> None:
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM bookings WHERE business=? AND slot=?", (business.key, slot.isoformat())).fetchone():
                raise Refused("someone is booked then; cancel that booking first")
            db.execute("INSERT OR IGNORE INTO closed VALUES(?,?)", (business.key, slot.isoformat()))

    def open_time(self, business: Business, slot: datetime) -> None:
        with self._db(write=True) as db:
            db.execute("DELETE FROM closed WHERE business=? AND slot=?", (business.key, slot.isoformat()))

    def owner_cancel(self, business: Business, slot: datetime, now: datetime) -> None:
        with self._db() as db:
            row = db.execute("SELECT call_id FROM bookings WHERE business=? AND slot=?", (business.key, slot.isoformat())).fetchone()
        if row is None:
            raise Refused("nothing is booked at that time")
        self.cancel(business, row["call_id"], -1, slot, now)

    # -------------------------------------------------------------- texts
    def due_texts(self, now: float, limit: int = 20) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM outbox WHERE sent=0 AND tries<6 AND next_try<=? ORDER BY id LIMIT ?", (now, limit))]

    def queue_text(self, call_id: str, who: str, phone: str, body: str) -> None:
        with self._db(write=True) as db:
            db.execute("INSERT OR IGNORE INTO outbox(call_id, who, phone, body) VALUES(?,?,?,?)", (call_id, who, phone, body))

    def text_sent(self, text_id: int) -> None:
        with self._db(write=True) as db:
            db.execute("UPDATE outbox SET sent=1, error=NULL WHERE id=?", (text_id,))

    def text_failed(self, text_id: int, error: str, next_try: float) -> None:
        with self._db(write=True) as db:
            db.execute("UPDATE outbox SET tries=tries+1, error=?, next_try=? WHERE id=?", (error, next_try, text_id))

    def texts(self, call_id: str) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute("SELECT who, body, sent, tries, error FROM outbox WHERE call_id=?", (call_id,))]
