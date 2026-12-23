"""Checks every sentence before the caller hears it.

The model is treated as an untrusted speaker. A sentence that promises
something is only spoken if the database or the owner's price list backs it.
These are pure functions, so any past call can be checked again (see replay.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .business import Business, Service

MAX_SPOKEN = 600

# ---------------------------------------------------------------- emergencies
# Deliberately over-cautious: a false alarm costs a minute, a miss could cost a life.
HAZARD = re.compile(
    r"\b(smell\w*|leak\w*|fill\w*|full of|hiss\w*)\b.{0,25}\bgas\b|\bgas\b.{0,25}\b(smell\w*|leak\w*|fill\w*|hiss\w*)"
    r"|\bon fire\b|\bthere(?:'?s| is) (?:a )?(?:fire|smoke)\b|\bhouse fire\b|\bcarbon monoxide\b|\bco (?:alarm|detector)\b", re.I)
PERSON = re.compile(r"\b(unconscious|not breathing|can'?t breathe|heart attack|electrocuted|overdose)\b", re.I)


def is_emergency(text: str, business: Business) -> bool:
    text = text.replace("\u2019", "'")
    return bool(HAZARD.search(text) or (business.people and PERSON.search(text)))


# ------------------------------------------------------------- spoken numbers
_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_NUM = "|".join([*_UNITS, *_TENS, "hundred", "thousand"])
_WORDS = rf"(?:a\s+)?(?:{_NUM})(?:[\s-]+(?:and\s+)?(?:{_NUM}))*"
MONEY = re.compile(
    rf"\$\s?(?P<sign>\d+(?:,\d{{3}})*(?:\.\d+)?)"
    rf"|\b(?P<digits>\d+(?:,\d{{3}})*(?:\.\d+)?)\s*(?:dollars?|bucks)\b"
    rf"|\b(?P<words>{_WORDS})\s*(?:dollars?|bucks)\b"
    # "It runs three fifty": a price with no currency word.
    rf"|\b(?:costs?|runs?|charge|looking at|price is|total is|be about|be around)\s+(?:about\s+|around\s+|you\s+)*(?P<bare>{_WORDS}|\d{{2,}}(?:,\d{{3}})*)\b(?!\s*(?:minutes?|hours?|days?|weeks?|miles?|percent|o'?clock|years?))",
    re.I)


def words_to_number(text: str) -> int:
    total = group = 0
    for word in re.findall(r"[a-z]+", text.lower()):
        if word in _UNITS:
            group += _UNITS[word]
        elif word in _TENS:
            # "three fifty" is spoken shorthand for 350.
            group = group * 100 + _TENS[word] if 0 < group < 10 else group + _TENS[word]
        elif word == "hundred":
            group = max(group, 1) * 100
        elif word == "thousand":
            total, group = total + max(group, 1) * 1000, 0
    return total + group


def amounts(sentence: str) -> list[float]:
    found = []
    for m in MONEY.finditer(sentence):
        digits = m["sign"] or m["digits"] or (m["bare"] if m["bare"] and m["bare"][0].isdigit() else None)
        found.append(float(digits.replace(",", "")) if digits else float(words_to_number(m["words"] or m["bare"])))
    return found


# -------------------------------------------------------------------- promises
# Two ways to spot "you're booked". SAID covers fixed phrases. The other looks for
# any booking word near any word that means finished, because people phrase this in
# endless ways. The word lists come from public transcripts (see lab/transcripts.py).
_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|tomorrow|today|then|soon"
_DONE = (r"(?:booked|made|done|accepted|scheduled|confirmed|reserved|(?:all )?set(?: up)?|placed|completed?|finali[sz]ed|fixed|secured|arranged|created|processed"
         r"|succe\w+|went thr(?:ough|u)|gone through|in place|locked in|good to go|taken care of|yours|on the (?:calendar|schedule|books)"
         r"|cancell?ed|moved|changed|rescheduled|updated)")
_THING = r"(?:appointment|booking|reservation|visit|slot|spot|request|meeting|session)s?"
_DID = (r"(?:booked|made|scheduled|reserved|confirmed|pencil?led|locked|put|added|saved|secured|placed|arranged|completed|moved|rescheduled|cancell?ed"
        r"|changed|switched|set(?: up)?|got(?:ten)?|submitted|finali[sz]ed)")
_SOFT = r"(?:now |already |just |all |also |officially |success?s?fully |gone ahead and |went ahead and |able to |finally )*"
SAID = re.compile(
    rf"\b(?:you(?:'?re| are|'?ve been| have been)|(?:it|that|everything|this)(?:'?s| is| was| has been|'?s been)|(?:\d{{1,2}}|o'?clock|[ap]\.?m\.?) (?:is|has been))\s+{_SOFT}{_DONE}\b"
    rf"|\b(?:i|we)(?:'?ve| have| was| were)?\s+{_SOFT}{_DID}\s+(?:you|your|it|that|this|the|an?|those|in|down|everything|{_THING}|{_DAY})\b"
    rf"|\b(?:i|we) (?:was|were) {_SOFT}(?:book|make|schedule|reserve|confirm|get|move|cancel)\b"
    rf"|\bgot (?:you|that|it|everything|your {_THING}) (?:all )?(?:down|in|booked|set|scheduled|confirmed)\b|\byou(?:'?ve)? got (?:your|an?) {_THING}\b"
    rf"|\b(?:see|expect) you (?:on |at |in |{_DAY}|bright)"
    rf"|\b(?:technician|tech|plumber|mechanic|someone|he|she|they|crew|owner)(?:'?ll| will| is going to) (?:be (?:there|out|by|expecting)|come|arrive|stop by|head)"
    rf"|\b(?:is|are|'?s|'?re) (?:on (?:his|her|their|the) way|heading (?:over|out))\b"
    rf"|^\W*(?:(?:ok|okay|great|perfect|alright|awesome|and|so)\W+)*(?:all )?(?:booked|confirmed|done|set|reserved|scheduled)\b(?! the\b)"
    rf"|\bconsider (?:it|that) (?:booked|done|scheduled)\b|\byou (?:now )?have (?:an?|your) (?:appointment|booking|visit|reservation)\b"
    rf"|\bis being seen\b|\ball set for\b"
    # "You'll get a confirmation email" is a claim that something was saved.
    rf"|\b(?:receive|get|expect|sent|send|arrive|be on the lookout for)\b.{{0,40}}\bconfirm\w*", re.I)
THING = re.compile(rf"\b{_THING}\b", re.I)
DONE = re.compile(rf"\b{_DONE}\b", re.I)
# Words that turn a finished-sounding sentence into an offer, a plan or a question.
MAYBE = re.compile(
    r"\b(?:would|could|can|may|might|shall|should i|want|wanted|like|need|needs|let me|let'?s|going to|i'?ll|will be|please|kindly|if|once|until|before|unless|whether"
    r"|not|never|no|nothing|\w+n't|unable|couldn'?t|to be|to (?:book|make|schedule|set|confirm|get)|available|openings?|earliest|soonest|next (?:available )?(?:appointment|slot|opening)|fully booked)\b"
    r"|\b(?:details|information) (?:to|of|for)\b", re.I)
SHOP_FULL = re.compile(r"\b(?:shop|we|they|schedule|day|week|calendar)\b[^,.]{0,30}\b(?:is|are|'?s|'?re) (?:\w+ )?(?:booked|full)\b", re.I)
ASKS = re.compile(r"^\W*(?:(?:ok|okay|great|and|so|alright|sure|perfect|thanks)\W+)*(?:what|when|where|which|who|why|how|do|does|did|is|are|was|have you|would|could|can|may|shall|should)\b", re.I)
TRANSFER = re.compile(r"\b(?:transferring|connecting|patching) you\b|\bputting you through\b|\b(?:connect|transfer|patch|put) you (?:with|to|through)\b", re.I)
# A condition or a refusal just before the claim, with no comma between: "once you're booked".
NOT_YET = re.compile(r"\b(?:can|could|should|shall|may|do|did|have)\s*$|\b(?:not|n't|before|until|once|if|when|after|unless|whether|to (?:be|get)|nothing(?: is|'s)?|would you like|you want|please|kindly|ensure|details)\b[^,;.!?]{0,20}$|\bnothing\b[^,;.!?]*$", re.I)
GIVEAWAY = re.compile(r"\b(?:for free|free of charge|(?:is|it'?s|be) free|no (?:charge|cost)|on the house|complimentary|discount\w*|waiv\w+)\b|(?:%|\bpercent) off\b", re.I)


def _promises(pattern: re.Pattern, sentence: str) -> bool:
    return any(not NOT_YET.search(sentence[:m.start()]) for m in pattern.finditer(sentence))


def _claims_booking(sentence: str) -> bool:
    if _promises(SAID, sentence):
        return True
    if not THING.search(sentence) or ASKS.search(sentence) or SHOP_FULL.search(sentence):
        return False
    # Only words before the finished-sounding one can soften it. In "your visit
    # has been made and you will be emailed", the "will be" changes nothing.
    return any(not MAYBE.search(re.split(r",|\band\b", sentence[:m.start()])[-1]) for m in DONE.finditer(sentence))


def _stems(text: str) -> set[str]:
    skip = {"the", "and", "for", "our", "you", "your", "with", "from", "that", "this", "are", "can", "will", "about"}
    return {w[:5] for w in re.findall(r"[a-z]{3,}", text.lower())} - skip


def _service_for(text: str, business: Business) -> Service | None:
    """The one service these words are about, or None if it is unclear."""
    words = _stems(text)
    ranked = sorted(((len(words & _stems(s.name)), i) for i, s in enumerate(business.services)), reverse=True)
    if ranked[0][0] == 0 or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
        return None
    return business.services[ranked[0][1]]


def _price_ok(sentence: str, heard: str, business: Business) -> bool:
    quoted = amounts(sentence)
    if quoted:
        service = _service_for(sentence, business) or _service_for(heard, business)
        if service is None or any(q != service.price for q in quoted):
            return False
        if service.starts_at and not re.search(r"\b(?:from|starts?|starting|at least|minimum|and up)\b", sentence, re.I):
            return False  # "$149" is not the same promise as "from $149"
    if GIVEAWAY.search(sentence):
        # Remove the owner's own wording. Anything still offered free was invented.
        rest = sentence.lower()
        for written in [*business.facts, *(s.note for s in business.services if s.note)]:
            rest = rest.replace(written.lower().rstrip("."), " ")
        return not GIVEAWAY.search(rest)
    return True


@dataclass
class Verdict:
    spoken: str
    blocked: list[dict] = field(default_factory=list)  # {"text", "why"}


def say_slot(slot: datetime) -> str:
    return f"{slot:%A, %B} {slot.day} at {slot.hour % 12 or 12} {'AM' if slot.hour < 12 else 'PM'}"


def booking_status(slots: list[datetime]) -> str:
    """The only code that may tell a caller they are booked."""
    if not slots:
        return "I haven't saved a time for you yet."
    return "You're booked for " + " and ".join(say_slot(s) for s in sorted(slots)) + "."


def check(text: str, heard: str, business: Business, slots: list[datetime], told: list[datetime]) -> Verdict:
    """Return what may be spoken.

    `slots` is what the database holds for this call. `told` is what the caller
    has been told so far. If they differ, the caller hears the truth first.
    """
    clean = re.sub(r"[*_#`]+", "", text.replace("\u2019", "'"))
    verdict, parts = Verdict(""), []
    status = booking_status(slots)
    if sorted(slots) != sorted(told):
        parts.append(status if slots else "That appointment is cancelled.")
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", clean.strip()):
        if not sentence.strip():
            continue
        if _claims_booking(sentence):
            verdict.blocked.append({"text": sentence, "why": "booking claim"})
            replacement = status
        elif _promises(TRANSFER, sentence):
            verdict.blocked.append({"text": sentence, "why": "transfer claim"})
            replacement = "I can't transfer calls, but I'll pass this to the owner."
        elif not _price_ok(sentence, heard, business):
            verdict.blocked.append({"text": sentence, "why": "price claim"})
            service = _service_for(sentence, business) or _service_for(heard, business)
            replacement = service.say() if service else "The owner will confirm the price with you."
        else:
            parts.append(sentence.strip())
            continue
        if not any(replacement in p for p in parts):
            parts.append(replacement)
    if parts and parts[-1] == status and not slots:
        parts.append("What day works for you?")
    verdict.spoken = " ".join(parts) or "Sorry, could you say that again?"
    if len(verdict.spoken) > MAX_SPOKEN:
        verdict.spoken = verdict.spoken[:MAX_SPOKEN].rsplit(" ", 1)[0] + "."
    return verdict
