"""Verify the worker's trust and confidence decisions with synthetic facts."""

import pytest

from biflok.learning import Candidate, Extraction, confident, disposition, worth_reading


@pytest.mark.parametrize(("trust", "person", "about", "confidence", "sensitivity", "expected"), [
    ("recognized", "alex", "speaker", .8, "normal", ("alex", "person", "active")),
    ("recognized", "alex", "speaker", .79, "normal", ("alex", "person", "pending")),
    ("verified", "alex", "speaker", 1, "private", ("alex", "person", "pending")),
    ("probable", "alex", "speaker", 1, "normal", ("alex", "person", "pending")),
    ("household", None, "speaker", 1, "normal", None),
    ("unknown", None, "household", 1, "normal", ("household", "household", "pending")),
    ("unknown", None, "household", 1, "private", None),
])
def test_candidate_disposition(trust, person, about, confidence, sensitivity, expected):
    candidate = Candidate(content="Fixture", category="fact", confidence=confidence,
                          sensitivity=sensitivity, about=about)
    assert disposition({"person_key": person, "trust": trust}, candidate) == expected


@pytest.mark.parametrize("said", [
    "I'm allergic to nuts.", "We always have dinner at six.", "I really like oat milk in my coffee.",
    "My favourite band is Muse", "Okay, we eat at six on weekdays.", "I hate cilantro.",
])
def test_a_statement_about_oneself_is_read(said):
    assert worth_reading(said)


@pytest.mark.parametrize("said", [
    "Turn on the kitchen light.", "Set a timer for ten minutes.", "Is it cold outside?", "Put cream on the shopping list.",
    "Can I play Dirt Rally on my headset from Steam?", "What can I use instead of buttermilk?", "Okay, turn off my lamp",
    "I add coffee to the shopping list.", "Any rain today?", "I want to hear some jazz",
    "Our wifi password is swordfish.",
])
def test_a_request_or_a_question_is_not(said):
    assert not worth_reading(said)


def test_a_guess_is_dropped():
    item = {"content": "Likes tea", "category": "fact", "sensitivity": "normal", "about": "speaker"}
    kept = confident(Extraction.model_validate({"candidates": [{**item, "confidence": .5}, {**item, "confidence": .7}],
                                                "rules": [{"kind": "like", "text": "tea", "confidence": .6}]}))
    assert [candidate.confidence for candidate in kept.candidates] == [.7] and kept.rules == []
