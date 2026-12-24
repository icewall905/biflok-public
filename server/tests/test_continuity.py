from unittest.mock import patch

from biflok.continuity import Continuity
from biflok.conversation import Turn
from biflok.identity import Principal


def turn(person, device, trust="recognized"):
    value = Turn(text="Check the oven", device_id=device)
    value._principal = Principal(person, trust, "speaker_id")
    return value


def test_history_follows_the_recognized_person_and_expires():
    history = Continuity()
    with patch("biflok.continuity.monotonic", return_value=100):
        history.remember(turn("a", "office"), "The oven is off.")
        history.remember(turn("b", "office", "probable"), "Private answer.")
        assert history.history(turn("a", "kitchen"), 2)[-1]["content"] == "The oven is off."
        assert history.history(turn("a", "kitchen", "probable"), 2) == []
        assert history.history(turn("b", "kitchen"), 2) == []
    with patch("biflok.continuity.monotonic", return_value=701):
        assert history.history(turn("a", "kitchen"), 2) == []
    history.forget("a")
    assert not history.entries
