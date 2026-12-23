"""What the owner configures: hours, services, prices and facts."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


VOICES = {"Polly.Joanna-Neural": "Joanna", "Polly.Matthew-Neural": "Matthew"}


@dataclass(frozen=True)
class Service:
    name: str
    price: int | None  # whole dollars; None means quoted later
    starts_at: bool = False
    note: str = ""

    def line(self) -> str:
        if self.price is None:
            return f"{self.name}: {self.note or 'the owner will quote it'}"
        text = f"{self.name}: {'starts at ' if self.starts_at else ''}${self.price:,}"
        return f"{text}, {self.note}" if self.note else text

    def say(self) -> str:
        """The price as a spoken sentence."""
        name = self.name.lower()
        if self.price is None:
            return f"Our {name} price is {self.note}." if self.note else f"The owner will quote {name} for you."
        text = f"Our {name} price {'starts at' if self.starts_at else 'is'} ${self.price:,}"
        return f"{text}{' ' if self.note.startswith('per ') else ', '}{self.note}." if self.note else text + "."


@dataclass(frozen=True)
class Business:
    key: str
    name: str
    town: str
    agent: str
    timezone: str
    days: tuple[int, ...]
    open: int
    close: int
    services: tuple[Service, ...]
    facts: tuple[str, ...]
    urgent: tuple[str, ...]
    people: bool = True  # False for a vet: an unconscious dog is not a 911 call
    owner_phone: str = ""  # gets a text after each call
    text_callers: bool = False  # text the caller their booking; ask for consent first
    paused: bool = False  # callers hear a short message and nothing is booked
    calls_a_day: int = 100  # a ceiling on what one client can cost you
    voice: str = "Polly.Joanna-Neural"

    def now(self) -> datetime:
        """Local wall-clock time. Appointments are stored in the shop's own time."""
        return datetime.now(ZoneInfo(self.timezone)).replace(tzinfo=None)

    def is_open(self, slot: datetime) -> bool:
        on_the_hour = slot.minute == slot.second == slot.microsecond == 0
        return on_the_hour and slot.weekday() in self.days and self.open <= slot.hour < self.close


def _text(value, name: str, most: int, blank: bool = False) -> str:
    if not isinstance(value, str) or len(value) > most or not (blank or value.strip()):
        raise ValueError(f"{name} must be {'at most' if blank else '1 to'} {most} characters")
    return value.strip()


def parse(key: str, raw: dict) -> Business:
    """Build a business from untrusted settings, or raise ValueError with a readable reason."""
    try:
        days = tuple(sorted({int(d) for d in raw["days"]}))
        opens, closes = int(raw["open"]), int(raw["close"])
        if not days or not all(0 <= d <= 6 for d in days):
            raise ValueError("choose at least one open day")
        if not 0 <= opens < closes <= 24:
            raise ValueError("closing time must be after opening time")
        ZoneInfo(str(raw["timezone"]))
        services = []
        for s in raw["services"]:
            price = s.get("price")
            if price is not None and (isinstance(price, bool) or not isinstance(price, int) or not 0 <= price <= 1_000_000):
                raise ValueError("a price must be in whole dollars, or left empty")
            services.append(Service(_text(s["name"], "a service name", 60), price, bool(s.get("starts_at")), _text(s.get("note", ""), "a price note", 120, True)))
        if not 1 <= len(services) <= 40:
            raise ValueError("list 1 to 40 services")
        phone = "".join(c for c in str(raw.get("owner_phone", "")) if c.isdigit())
        if phone and len(phone) not in (10, 11):
            raise ValueError("the owner's phone must have 10 digits")
        facts, urgent = list(raw["facts"]), list(raw["urgent"])
        if len(facts) > 40 or len(urgent) > 40:
            raise ValueError("list at most 40 facts and 40 urgent words")
        limit, voice = raw.get("calls_a_day", 100), raw.get("voice", "Polly.Joanna-Neural")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10_000:
            raise ValueError("calls a day must be between 1 and 10,000")
        if voice not in VOICES:
            raise ValueError("choose one of the listed voices")
        return Business(
            key, _text(raw["name"], "the business name", 80), _text(raw["town"], "the town", 80), _text(raw["agent"], "the receptionist's name", 40),
            str(raw["timezone"]), days, opens, closes, tuple(services), tuple(_text(f, "a fact", 200) for f in facts),
            tuple(_text(u, "an urgent word", 60).lower() for u in urgent), bool(raw.get("people", True)), phone, bool(raw.get("text_callers")),
            bool(raw.get("paused")), limit, voice)
    except ZoneInfoNotFoundError:
        raise ValueError("that time zone does not exist") from None
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"the settings are incomplete ({error})") from None


def load(path: Path = Path(__file__).with_name("business.json")) -> dict[str, Business]:
    return {key: parse(key, raw) for key, raw in json.loads(path.read_text()).items()}


def dump(business: Business) -> dict:
    raw = asdict(business)
    raw.pop("key")
    return raw
