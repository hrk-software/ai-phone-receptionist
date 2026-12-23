import pytest

from conftest import MONDAY, text, use
from receptionist.agent import OutOfOrder

BOOK = use("book", slot=MONDAY.isoformat(), name="Sam", phone="312-555-0100", reason="drain")
CONFIRMED = "You're booked for Monday, January 11 at 8 AM."


def test_a_whole_call(desk):
    d = desk(text("Drain clearing starts at $149. What's your name and number?"), BOOK, text("Anything else?"), text("Goodbye."))
    assert "$149" in d.say("c1", 0, "How much to clear a drain?")["reply"]
    assert d.say("c1", 1, "Sam, 312-555-0100")["reply"] == CONFIRMED + " Anything else?"
    assert d.say("c1", 2, "No thanks")["reply"] == "Goodbye."  # said once, not on every turn
    assert d.finish("c1") == "New call. Booked Monday, January 11 at 8 AM: Sam, 3125550100, drain."


def test_model_claims_a_booking_it_never_made(desk):
    d = desk(text("You're all booked for Monday!"))
    answer = d.say("c1", 0, "Monday please")
    assert answer["reply"] == "I haven't saved a time for you yet. What day works for you?" and answer["flags"] == ["booking claim"]
    assert "Nothing booked" in d.finish("c1")


def test_timeout_after_booking_still_confirms(desk, store):
    d = desk(BOOK, TimeoutError(), TimeoutError())
    answer = d.say("c1", 0, "Sam, 312-555-0100, Monday")
    assert answer["reply"].startswith(CONFIRMED) and "needs a callback" in answer["flags"]
    assert len(store.bookings()) == 1


def test_crash_after_booking_recovers_in_a_new_process(desk, store):
    with pytest.raises(KeyboardInterrupt):
        desk(BOOK, KeyboardInterrupt()).say("c1", 0, "Monday please")
    fresh = desk(BOOK, text("Anything else?"))
    assert fresh.say("c1", 0, "Monday please")["reply"] == CONFIRMED + " Anything else?"
    assert len(store.bookings()) == 1


def test_resending_a_turn_repeats_the_reply_without_the_model(desk):
    d = desk(text("Hello."))
    first = d.say("c1", 0, "hi")["reply"]
    assert d.say("c1", 0, "hi")["reply"] == first and len(d.model.seen) == 1


def test_turns_out_of_order_are_refused(desk):
    d = desk(text("Hello."))
    with pytest.raises(OutOfOrder):
        d.say("c1", 3, "hi")
    d.say("c1", 0, "hi")
    with pytest.raises(OutOfOrder):
        d.say("c1", 0, "something else")


def test_emergency_never_reaches_the_model(desk):
    d = desk()
    assert "911" in d.say("c1", 0, "my house is filling with gas")["reply"]
    assert d.model.seen == []


@pytest.mark.parametrize("blocks", [None, "text", [{}], [{"type": "text"}], [{"type": "tool_use"}], [3]])
def test_malformed_model_answers_do_not_break_the_call(desk, blocks):
    assert "call you back" in desk(blocks, blocks).say("c1", 0, "hi")["reply"]


@pytest.mark.parametrize("args", [None, [], "x", {}, {"slot": "soon", "name": "a", "phone": "1", "reason": ""}])
def test_malformed_tool_input_is_reported_to_the_model(desk, args):
    d = desk([{"type": "tool_use", "id": "t", "name": "book", "input": args}], text("Sorry?"))
    assert d.say("c1", 0, "hi")["reply"] == "Sorry?"
    assert d.model.seen[1][1][-1]["content"][0]["content"].startswith("error")


def test_endless_tool_calls_stop(desk):
    d = desk(*[use("find_slots", after=MONDAY.isoformat())] * 10)
    assert "call you back" in d.say("c1", 0, "hi")["reply"] and len(d.model.seen) == 4


def test_move_is_announced(desk):
    d = desk(BOOK, text("Okay."), use("move", old=MONDAY.isoformat(), new=MONDAY.replace(hour=10).isoformat()), text("Okay."))
    d.say("c1", 0, "book me")
    assert d.say("c1", 1, "make it 10")["reply"] == "You're booked for Monday, January 11 at 10 AM. Okay."


def test_model_history_has_what_was_heard_not_what_was_drafted(desk):
    d = desk(text("You're booked!"), text("Okay."))
    d.say("c1", 0, "a")
    d.say("c1", 1, "b")
    assert [m["content"] for m in d.model.seen[1][1]] == ["a", "I haven't saved a time for you yet. What day works for you?", "b"]
