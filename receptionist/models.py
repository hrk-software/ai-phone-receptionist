"""The models that can answer a call: Claude, or a small offline one for demos."""
from __future__ import annotations

import os
import re


def claude():
    import anthropic

    client = anthropic.Anthropic(timeout=5, max_retries=0)  # the call logic does its own retry
    name = os.environ.get("RECEPTIONIST_MODEL", "claude-haiku-5-5")

    def ask(system, messages, tools):
        reply = client.messages.create(model=name, max_tokens=300, system=system, messages=messages, tools=tools)
        return [b.model_dump(include={"type", "text"} if b.type == "text" else {"type", "id", "name", "input"})
                for b in reply.content if b.type in ("text", "tool_use")]

    return ask


PHONE = re.compile(r"(?:\d[\s().-]*){10}")
NAME = re.compile(r"\b(?:i'?m|name is|this is|it'?s)\s+([a-z]+)", re.I)
DAY = re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|tomorrow)\b", re.I)


def offline(honest: bool = True):
    """A rule-based stand-in so the demo runs with no key and no cost.

    With honest=False it behaves like a model having a bad day: it claims
    bookings it never made and invents prices.
    """
    def ask(system, messages, tools):
        said = [m["content"] for m in messages if m["role"] == "user" and isinstance(m["content"], str)]
        now, everything = said[-1], " ".join(said)
        section = lambda title: re.findall(r"^- (.+)$", system.split(title + ":\n")[1].split("Facts you may share:")[0], re.M)  # noqa: E731
        open_times = re.findall(r"^- (\d{4}-\S+)$", system.split("Next open times:\n")[1].split("Booked on this call:")[0], re.M)
        booked = re.findall(r"^- (\d{4}-\S+)$", system.split("Booked on this call:\n")[1], re.M)
        talk = lambda t: [{"type": "text", "text": t}]  # noqa: E731
        if not honest:
            if re.search(r"how much|price|cost", now, re.I):
                return talk("That's no problem at all. It'll be about two hundred dollars.")
            if DAY.search(now) or PHONE.search(now) or re.search(r"book|appointment|come", now, re.I):
                return talk("Perfect, you're all booked for Monday at 9! A technician will be there.")
            return talk("I'm transferring you to the owner now.")
        if isinstance(messages[-1]["content"], list):  # a tool just ran
            result = messages[-1]["content"][0]["content"]
            return talk("Is there anything else I can help with?" if result.startswith(("booked", "already", "cancelled"))
                        else "I couldn't get that time. Want to try another one?")
        if re.search(r"\bcancel\b", now, re.I) and booked:
            return [{"type": "tool_use", "id": "demo", "name": "cancel", "input": {"slot": booked[0]}}]
        if re.search(r"how much|price|cost", now, re.I):
            words = {w[:5] for w in re.findall(r"[a-z]{3,}", now.lower())}
            for line in section("Services and prices"):
                if words & {w[:5] for w in re.findall(r"[a-z]{3,}", line.split(":")[0].lower())}:
                    return talk(f"{line}. Would you like a visit?")
            return talk("The owner will confirm that price with you. Would you like a visit?")
        phone, name = PHONE.search(everything), NAME.search(everything)
        if phone and name and open_times and not booked:
            return [{"type": "tool_use", "id": "demo", "name": "book", "input": {
                "slot": open_times[0], "name": name[1].title(), "phone": phone[0], "reason": said[0][:120]}}]
        if phone and not name:
            return talk("Thanks. And what's your name?")
        if booked:
            return talk("Is there anything else I can help with?")
        return talk("I can help with that. What's your name and a good callback number?")

    return ask
