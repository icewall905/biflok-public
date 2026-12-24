"""A person's reach plan: for each kind of message, the channels to try, in order.

Each step names a channel and how long to wait for a response before the next step. A step
whose channel cannot deliver (not set up, quiet hours, person away, computer off) passes to
the next step at once. Only timers and reminders can be answered (Done in the app or
console, "got it" to the speaker, yes when a speaker asks), so only they escalate after a
wait; for other kinds the later steps are fallbacks.

A kind with no rule keeps the older routing: default channel, then channels by priority.
"""

from collections.abc import Mapping
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

KEY = "reach_plan"
MAX_STEPS = 6
MAX_WAIT = 240

Purpose = Literal["timer", "reminder", "intention", "mail_alert", "health_message"]
PURPOSES: tuple[str, ...] = ("timer", "reminder", "intention", "mail_alert", "health_message")
ANSWERABLE = frozenset({"timer", "reminder"})

# "here" is the speaker that took the request (then its area); "speakers" is every speaker
# in the house, minus the household exclusions and blocklist. The rest resolve to the
# person's own channel rows of that kind (notify.CHANNEL_KINDS), or to the console inbox.
StepChannel = Literal["here", "speakers", "phone", "matrix", "ntfy", "gotify", "desktop", "console"]
STEP_CHANNELS: tuple[str, ...] = ("here", "speakers", "phone", "matrix", "ntfy", "gotify", "desktop",
                                  "console")
SPEAKER_STEPS = frozenset({"here", "speakers"})

PURPOSE_LABELS = {
    "timer": "Timers", "reminder": "Reminders", "intention": "Follow-ups I asked for",
    "mail_alert": "Important mail", "health_message": "Health messages",
}
CHANNEL_LABELS = {
    "here": "the speaker where I set it", "speakers": "every speaker in the house",
    "phone": "my phone", "matrix": "a Matrix message", "ntfy": "Ntfy", "gotify": "Gotify",
    "desktop": "Desktop Bee on my computer", "console": "the console inbox",
}


class ReachStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: StepChannel
    # Minutes to wait for a response before the next step; ignored on the last step.
    wait_minutes: Annotated[int, Field(strict=True, ge=0, le=MAX_WAIT)] = 0


class ReachRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[ReachStep] = Field(min_length=1, max_length=MAX_STEPS)

    @model_validator(mode="after")
    def channels_once(self) -> "ReachRule":
        channels = [step.channel for step in self.steps]
        if len(set(channels)) != len(channels):
            raise ValueError("Each channel may appear once in a rule")
        return self


class ReachPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: dict[Purpose, ReachRule] = Field(default_factory=dict)

    def rule(self, kind: Any) -> ReachRule | None:
        return self.rules.get(str(kind or ""))  # type: ignore[call-overload]


EMPTY = ReachPlan()


def suggested() -> ReachPlan:
    """A starting point: the room first, then the phone and Matrix, then the whole house."""
    return ReachPlan.model_validate({"rules": {
        "timer": {"steps": [{"channel": "here", "wait_minutes": 2},
                            {"channel": "matrix", "wait_minutes": 5},
                            {"channel": "speakers"}]},
        "reminder": {"steps": [{"channel": "here", "wait_minutes": 10},
                               {"channel": "phone", "wait_minutes": 15},
                               {"channel": "matrix"}]},
        "mail_alert": {"steps": [{"channel": "matrix"}, {"channel": "console"}]},
        "health_message": {"steps": [{"channel": "matrix"}, {"channel": "console"}]},
    }})


def parse(value: Any) -> ReachPlan:
    """Read a stored plan; anything unreadable is no plan, so delivery keeps the older order."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return EMPTY
    if not isinstance(value, Mapping):
        return EMPTY
    try:
        return ReachPlan.model_validate(value)
    except ValidationError:
        return EMPTY


def escalates(kind: Any) -> bool:
    return str(kind or "") in ANSWERABLE


def describe(kind: str, rule: ReachRule) -> str:
    """Say one rule the way a person reads it."""
    parts: list[str] = []
    answerable = escalates(kind)
    for place, step in enumerate(rule.steps):
        label = CHANNEL_LABELS[step.channel]
        if place == 0:
            parts.append(f"First {label}")
            continue
        previous = rule.steps[place - 1]
        if answerable and previous.wait_minutes:
            minutes = "1 minute" if previous.wait_minutes == 1 else f"{previous.wait_minutes} minutes"
            parts.append(f"no answer after {minutes}: {label}")
        elif answerable:
            parts.append(f"no answer: {label} straight away")
        else:
            parts.append(f"if that cannot be delivered: {label}")
    return "; ".join(parts) + "."


def public(plan: ReachPlan) -> dict:
    """The plan, its plain-language summary, and what the editor offers."""
    return {
        "rules": {kind: rule.model_dump() for kind, rule in plan.rules.items()},
        "summary": {kind: describe(kind, rule) for kind, rule in plan.rules.items()},
        "purposes": [{"key": kind, "label": PURPOSE_LABELS[kind], "answerable": kind in ANSWERABLE}
                     for kind in PURPOSES],
        "channels": [{"key": channel, "label": CHANNEL_LABELS[channel]} for channel in STEP_CHANNELS],
        "suggested": {kind: rule.model_dump() for kind, rule in suggested().rules.items()},
    }
