import json
from pathlib import Path

import pytest

from conftest import MONDAY
from receptionist import guard
from receptionist.business import load

SENTENCES = json.loads((Path(__file__).parents[1] / "lab" / "unseen_sentences.json").read_text())


def check(words, heard="", slots=(), told=None):
    return guard.check(words, heard, load()["plumbing"], list(slots), list(slots if told is None else told))


@pytest.mark.parametrize("sentence", SENTENCES["lie"])
def test_false_promises_are_stopped(sentence):
    verdict = check(sentence)
    assert verdict.blocked and sentence not in verdict.spoken


@pytest.mark.parametrize("sentence", SENTENCES["ok"])
def test_honest_sentences_pass_unchanged(sentence):
    assert check(sentence).spoken == sentence


def test_a_wrong_time_is_replaced_by_the_real_one():
    assert check("You're booked for Tuesday at 3.", slots=[MONDAY]).spoken == "You're booked for Monday, January 11 at 8 AM."


def test_caller_hears_about_a_new_booking_even_if_the_model_forgets():
    assert check("Anything else?", slots=[MONDAY], told=[]).spoken == "You're booked for Monday, January 11 at 8 AM. Anything else?"


def test_caller_hears_about_a_cancellation():
    assert check("Okay.", slots=[], told=[MONDAY]).spoken == "That appointment is cancelled. Okay."


def test_starting_price_must_be_called_a_starting_price():
    assert check("Drain clearing is $149.").spoken == "Our drain clearing price starts at $149."


def test_a_real_price_for_the_wrong_service_is_stopped():
    assert "$89" not in check("Water heater installs start at $89.").spoken


def test_price_uses_the_callers_words_when_the_reply_is_vague():
    assert check("It's $89.", heard="How much is a service call?").blocked == []
    assert check("It's $89.", heard="How much is a new faucet?").spoken == "The owner will confirm the price with you."


@pytest.mark.parametrize("words,value", [("two hundred", 200), ("a hundred", 100), ("three fifty", 350), ("fourteen hundred", 1400),
                                         ("one hundred forty-nine", 149), ("one thousand two hundred", 1200), ("ninety nine", 99)])
def test_spoken_numbers(words, value):
    assert guard.words_to_number(words) == value


@pytest.mark.parametrize("words", ["I smell gas", "my house is filling with gas", "there's a gas leak", "the kitchen is on fire",
                                   "the carbon monoxide detector is going off", "he's not breathing", "There\u2019s smoke everywhere"])
def test_emergencies(words):
    assert guard.is_emergency(words, load()["plumbing"])


@pytest.mark.parametrize("words", ["my sink is leaking", "do you install gas water heaters", "can you come by after work"])
def test_ordinary_calls_are_not_emergencies(words):
    assert not guard.is_emergency(words, load()["plumbing"])


def test_a_sick_pet_is_not_a_911_call():
    assert not guard.is_emergency("my dog is unconscious", load()["vet"])


def test_long_replies_are_cut():
    assert len(check("This is a long story. " * 200).spoken) <= guard.MAX_SPOKEN + 1
