"""The few seconds a satellite keeps listening after an answer, without the wake word.

Home Assistant does not say whether the wake word opened a turn. A satellite that is listening
again needs none, so the window is remembered here, and the words that arrive in it have to
be meant for the assistant before anything answers them. The satellite's own firmware closes
the window when nobody speaks.
"""

import re
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic

from .cutoff import CHARS_PER_SECOND

# Firmware waits this long for somebody to start speaking: after an answer, after a question.
ANSWER_SECONDS = 5.0
QUESTION_SECONDS = 8.0
# From the reply leaving here to the speaker saying it, and from the last word to a transcript.
SLACK_SECONDS = 5.0
# An answer can be half spoken before the wake word cuts in; nothing is heard that early.
EARLIEST_SHARE = 0.6
MAX_SATELLITES = 256

CLOSING = re.compile(
    r"(?:(?:no|nope|ok|okay|great|perfect|alright|all right|thanks|thank you)[,.! ]+)*"
    r"(?:that(?:'s| is| was|'ll be| will be) (?:all|it|everything)(?: for now)?|nothing(?: else)?|"
    r"no,? (?:thanks|thank you)|(?:i'm|i am|we're|we are) (?:good|done|all set|fine)|"
    r"(?:good ?)?bye|good ?night)"
    r"(?:[, ]+(?:thanks|thank you|mycroft|biflok|bob|archer|mate|buddy))*[.! ]*", re.I)
# What starts sound in the room: the open microphone would hear the song, not the person.
STARTS_SOUND = re.compile(
    r"\b(?:play|resume|unpause|music|songs?|spotify|playlist|radio|podcast|tv|television|movie|film|plex)\b", re.I)


@dataclass(frozen=True)
class Window:
    opened: float
    spoken: float
    question: bool


class Windows:
    def __init__(self) -> None:
        self.items: OrderedDict[str, Window] = OrderedDict()

    def open(self, satellite: str, reply: str, began: float | None) -> None:
        """The satellite listens again once it has said ``reply``, which it began at ``began``."""
        reply = reply.strip()
        self.items.pop(satellite, None)
        self.items[satellite] = Window(began if began is not None else monotonic(),
                                       len(reply) / CHARS_PER_SECOND, reply.endswith("?"))
        while len(self.items) > MAX_SATELLITES:
            self.items.popitem(last=False)

    def take(self, satellite: str | None, text: str) -> Window | None:
        """The window these words were heard in; None when the wake word came first."""
        if not satellite or (window := self.items.pop(satellite, None)) is None:
            return None
        age = monotonic() - window.opened
        listening = QUESTION_SECONDS if window.question else ANSWER_SECONDS
        latest = window.spoken + listening + len(text) / CHARS_PER_SECOND + SLACK_SECONDS
        return window if window.spoken * EARLIEST_SHARE <= age <= latest else None


def windows(state) -> Windows:
    if (found := getattr(state, "followup_windows", None)) is None:
        found = state.followup_windows = Windows()
    return found
