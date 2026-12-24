"""A reply the person talked over: what was said, what was not, and what that means next.

Saying the wake word while a satellite speaks stops the reply and opens a new turn. Home
Assistant tells us nothing about it: a reply still being written ends as a dropped
connection, and one already handed to the speaker just stops playing. So the last reply at
each satellite is kept with the time it started, and the next turn there works out how much
of it can have been heard.
"""

from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic

# Measured on the household's voice: 680 characters in 48.7 seconds.
CHARS_PER_SECOND = 14.0
# The wait between the first words leaving here and the speaker saying them.
SPEAKER_LAG = 0.8
# Wake word, the pause after it and the wait for the transcript, on top of the words themselves.
ASKING_OVERHEAD = 2.0
# Below these the estimate cannot tell an interruption from a quick answer.
MIN_UNHEARD_SECONDS = 3.0
MAX_HEARD_SHARE = 0.8
MAX_AGE = 60.0
MAX_SATELLITES = 256


@dataclass(frozen=True)
class Spoken:
    question: str
    reply: str
    began: float
    # The connection dropped while the reply was still being made, so it was cut for certain.
    dropped: float | None = None


@dataclass(frozen=True)
class Cut:
    question: str
    heard: str
    unheard: str
    # Work was still going on when the person spoke; it finishes by itself.
    unfinished: bool

    def line(self) -> str:
        """What the model is told, next to the request it belongs to."""
        lines = ["The person talked over your previous answer in this room, so it was cut off."]
        lines.append(f"They had asked: {self.question!r}")
        lines.append(f"They heard about this much: {self.heard!r}" if self.heard
                     else "They had not heard any of the answer yet.")
        if self.unheard:
            lines.append(f"They did not hear: {self.unheard!r}")
        if self.unfinished:
            lines.append("Whatever that request started is finishing by itself. Don't start it again.")
        lines.append(
            "Actions the answer reported are done: don't undo or repeat them unless this request asks for it. "
            "Words like \"no\", \"the other one\" or \"I meant\" correct that request. "
            "Answer what they say now. Don't mention being interrupted and don't finish the old answer "
            "unless they ask you to go on.")
        return "<cut_off_reply>\n" + "\n".join(lines) + "\n</cut_off_reply>"


def split_heard(reply: str, seconds: float) -> tuple[str, str]:
    """The reply as far as it can have been spoken, and the rest, broken between words."""
    at = int(max(0.0, seconds) * CHARS_PER_SECOND)
    if at >= len(reply):
        return reply, ""
    at = reply.rfind(" ", 0, at + 1)
    return ("", reply) if at <= 0 else (reply[:at].strip(), reply[at:].strip())


class LastSpoken:
    def __init__(self) -> None:
        self.items: OrderedDict[str, Spoken] = OrderedDict()

    def remember(self, satellite: str | None, question: str, reply: str, began: float | None,
                 *, dropped: bool = False) -> None:
        if not satellite:
            return
        now = monotonic()
        self.items.pop(satellite, None)
        self.items[satellite] = Spoken(" ".join(question.split())[:300], " ".join(reply.split())[:2048],
                                       began if began is not None else now, now if dropped else None)
        while len(self.items) > MAX_SATELLITES:
            self.items.popitem(last=False)

    def take(self, satellite: str | None, text: str) -> Cut | None:
        """The reply this turn talked over, if it did. A reply is judged once."""
        if not satellite or (spoken := self.items.pop(satellite, None)) is None:
            return None
        now = monotonic()
        if spoken.dropped is not None:
            if now - spoken.dropped > MAX_AGE:
                return None
            heard, unheard = split_heard(spoken.reply, spoken.dropped - spoken.began - SPEAKER_LAG)
            return Cut(spoken.question, heard, unheard, True)
        asked = now - ASKING_OVERHEAD - len(text) / CHARS_PER_SECOND
        length = len(spoken.reply) / CHARS_PER_SECOND
        seconds = asked - spoken.began - SPEAKER_LAG
        if seconds > length * MAX_HEARD_SHARE or length - seconds < MIN_UNHEARD_SECONDS:
            return None
        return Cut(spoken.question, *split_heard(spoken.reply, seconds), False)


def last_spoken(state) -> LastSpoken:
    if (found := getattr(state, "last_spoken", None)) is None:
        found = state.last_spoken = LastSpoken()
    return found
