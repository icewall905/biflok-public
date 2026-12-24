"""Model tools whose memory and preference ownership is bound by the caller."""

import json
import re
from datetime import timedelta
from time import perf_counter
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator, model_validator
from sqlalchemy import text

from .. import identity, lists, personal_memory, timeparse
from ..memory import MemoryStore
from ..rules import MAXIMUM_TEXT, NewRule, RuleStore, bounded, confirmation
from .registry import Tool, ToolArguments, ToolOutput

PERSONAL_TOOL_IDS = frozenset({
    "memory.remember", "memory.forget", "memory.recall", "preferences.set", "profile.update",
})

Entry = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
TIMES = frozenset({"morning_time", "evening_time", "night_time"})
FORMALITY = frozenset({"casual", "neutral", "formal"})
CHANNELS = frozenset({"phone", "speaker", "matrix", "console", "desktop"})
AFFIRMATIVE = frozenset({"true", "yes", "on"})
NEGATIVE = frozenset({"false", "no", "off"})
CLOCK = re.compile(r"([01]?[0-9]|2[0-3]):([0-5][0-9])")


def clock(value: str) -> str | None:
    """Read a spoken or typed time of day as HH:MM."""
    match = CLOCK.fullmatch(value.strip())
    return f"{int(match[1]):02d}:{match[2]}" if match else None


UNTIL_HELP = ("Only for something true for a while: when it stops being true, as a date "
              "(2027-01-05) or words such as \"January\", \"end of March\", \"Friday\" or \"next week\". "
              "Leave it out for anything that stays true.")
UNTIL_ERROR = "Give until as a date such as 2027-01-05 or words such as January, Friday or next week"


def readable_until(value: str | None) -> str | None:
    """Refuse an end the parser cannot read, so the model hears why and can say it again."""
    if value is not None and timeparse.resolve_until(value) is None:
        raise ValueError(UNTIL_ERROR)
    return value


class Fact(ToolArguments):
    content: Entry
    until: str | None = Field(default=None, max_length=60, description=UNTIL_HELP)

    @field_validator("until")
    @classmethod
    def readable(cls, value: str | None) -> str | None:
        return readable_until(value)


SCOPE_HELP = ("person (the default) for something about the speaker themselves. household for a fact "
              "about the home, the family as a whole, or how things are done or celebrated here, such as "
              "a correction of a general or cultural fact (\"in Denmark Christmas is on the 24th\").")


class HouseholdFact(Fact):
    """What an adult may save: their own fact, or one the whole household shares."""

    scope: Literal["person", "household"] = Field(default="person", description=SCOPE_HELP)


class Search(ToolArguments):
    query: Entry


class ProfileRule(ToolArguments):
    """A standing instruction about the speaker, in their own words."""

    kind: Literal["style", "like", "dislike", "do", "dont", "fact_about_me"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAXIMUM_TEXT)]
    until: str | None = Field(default=None, max_length=60, description=UNTIL_HELP)

    @field_validator("until")
    @classmethod
    def readable(cls, value: str | None) -> str | None:
        return readable_until(value)


class Preference(ToolArguments):
    key: Literal["language", "reply_length", "tone", "units", "wake_greeting", "morning_time",
                 "evening_time", "night_time", "assistant_name", "formality", "emoji",
                 "default_channel", "brief_sections", "default_list"]
    value: Entry

    @model_validator(mode="after")
    def valid_value(self):
        if self.key == "reply_length" and self.value not in {"short", "normal", "detailed"}:
            raise ValueError("Choose short, normal or detailed")
        if self.key == "units" and self.value not in {"metric", "imperial", "standard"}:
            raise ValueError("Choose metric, imperial or standard")
        if self.key == "language" and len(self.value) > 35:
            raise ValueError("Language code is too long")
        if self.key in TIMES and clock(self.value) is None:
            raise ValueError("Say the time as HH:MM")
        if self.key == "assistant_name" and len(self.value) > 128:
            raise ValueError("That name is too long")
        if self.key == "formality" and self.value.lower() not in FORMALITY:
            raise ValueError("Choose casual, neutral or formal")
        if self.key == "emoji" and self.value.lower() not in AFFIRMATIVE | NEGATIVE:
            raise ValueError("Say yes or no about emoji")
        if self.key == "default_channel" and self.value.lower() not in CHANNELS:
            raise ValueError("Choose phone, speaker, matrix or console")
        if self.key == "brief_sections" and not self.sections:
            raise ValueError("Name at least one brief section")
        if self.key == "default_list" and not lists.is_list_name(self.value):
            raise ValueError("Name a Home Assistant list as todo.<name>, or say shopping or tasks")
        return self

    @property
    def sections(self) -> list[str]:
        return [part.strip() for part in self.value.split(",") if part.strip()]

    @property
    def stored(self) -> str | bool | list[str]:
        """Return the value as the preference table holds it."""
        match self.key:
            case "morning_time" | "evening_time" | "night_time":
                return clock(self.value) or self.value
            case "formality" | "default_channel":
                return self.value.lower()
            case "emoji":
                return self.value.lower() in AFFIRMATIVE
            case "brief_sections":
                return self.sections
            case _:
                return self.value


async def save_preference(state, turn, preference: Preference) -> ToolOutput:
    person = turn._principal.person_key
    async with state.db.begin() as connection:
        found = await connection.scalar(text("""
            UPDATE people SET updated_at = clock_timestamp()
            WHERE key = :person AND enabled RETURNING key
        """), {"person": person})
        if found is None:
            return ToolOutput({"saved": False}, verified=False)
        await connection.execute(text("""
            INSERT INTO person_preferences (person_key, key, value, source, confidence, source_turn_id)
            VALUES (:person, :key, CAST(:value AS jsonb), 'explicit', 1, :turn)
            ON CONFLICT (person_key, key) DO UPDATE SET value = excluded.value, source = 'explicit',
                confidence = 1, source_turn_id = excluded.source_turn_id, updated_at = clock_timestamp()
        """), {"person": person, "key": preference.key, "value": json.dumps(preference.stored),
                "turn": turn.turn_id})
    return ToolOutput({"saved": True, "key": preference.key}, verified=True)


def personal_tools(state, turn, trace) -> list[Tool]:
    principal = getattr(turn, "_principal", None)
    if principal is None or principal.kind not in {"adult", "child"} or not principal.allows("memory"):
        return []
    roles = frozenset({"adult", "child"})

    async def zone() -> str:
        settings = await identity.person_settings(state, principal.person_key)
        return (settings.timezone if settings is not None else None) or "UTC"

    async def ending(phrase: str | None):
        return timeparse.resolve_until(phrase, await zone()) if phrase else None

    async def remember(arguments: Fact) -> ToolOutput:
        if getattr(arguments, "scope", "person") == "household":
            result = await personal_memory.remember_household(
                turn, state, trace, arguments.content, until=await ending(arguments.until))
            return ToolOutput({"message": result, "echo": result},
                              verified=result in personal_memory.DEFINITE)
        request = turn.model_copy(update={"text": f"Remember {arguments.content}"})
        result = await personal_memory.reply(request, state, trace, until=await ending(arguments.until))
        return ToolOutput({"message": result, "echo": result},
                          verified=result in personal_memory.DEFINITE)

    async def forget(arguments: Fact) -> ToolOutput:
        request = turn.model_copy(update={"text": f"Forget {arguments.content}"})
        result = await personal_memory.reply(request, state, trace)
        return ToolOutput({"message": result, "echo": result},
                          verified=result in personal_memory.DEFINITE)

    async def recall(arguments: Search) -> ToolOutput:
        started = perf_counter()
        memories = await MemoryStore(state.db).relevant_for(principal, arguments.query, 5)
        trace.record("memory.recall", started)
        trace.diagnostic("memory.recall", memory_ids=[memory.id for memory in memories])
        return ToolOutput({"memories": [memory.content for memory in memories]}, verified=True)

    async def preference(arguments: Preference) -> ToolOutput:
        return await save_preference(state, turn, arguments)

    async def profile(arguments: ProfileRule) -> ToolOutput:
        # The owner is the turn's principal, read from the resolved identity: a model
        # may say what the rule is, never whose rule it is.
        data = NewRule(
            person_key=principal.person_key, kind=arguments.kind, text=arguments.text,
            source="explicit", confidence=1, status="active", source_turn_id=None,
        )
        # The person's timezone is read only for a rule that ends: most rules hold for good.
        local = None
        if arguments.until or timeparse.derive_until(data.text) is not None:
            local = await zone()
            data = bounded(data.model_copy(update={"valid_until": await ending(arguments.until)}), local)
        rule = await RuleStore(state.db).create(data)
        message = confirmation(rule.kind, rule.text)
        if rule.valid_until is not None:
            # Said as the last day it holds: "until 2027-01-05" is "through 5 January".
            last = rule.valid_until.astimezone(timeparse.ZoneInfo(local or "UTC")) - timedelta(microseconds=1)
            message += f" That holds through {last:%-d %B %Y}."
        return ToolOutput({"rule": rule.model_dump(mode="json"), "message": message}, verified=True)

    # Only an adult may save a memory the whole household shares; a child is never offered the scope.
    adult = principal.kind == "adult"
    remembering = ("Save a fact the speaker explicitly asks you to remember, or a correction they make "
                   "to something you said. A fact about the home, the family or how things are done "
                   "here is household scope, not the speaker's own." if adult else
                   "Save a fact the speaker explicitly asks you to remember.")
    return [
        Tool("memory.remember", remembering, HouseholdFact if adult else Fact, remember, "write",
             roles, target_source="context", keywords=("remember", "memorize", "keep in mind", "make a note",
                                                        "note that", "keep a note", "remember this",
                                                        "keep this", "note down", "jot down", "store this")),
        Tool("memory.forget", "Forget an exact fact at the speaker's request.", Fact, forget, "write",
             roles, target_source="context", keywords=("forget", "forget about", "erase", "wipe",
                                                        "remove memory", "delete the memory",
                                                        "delete that memory", "delete this memory",
                                                        "remove that memory", "drop that memory",
                                                        "that memory", "the memory about",
                                                        "memory about", "no longer remember")),
        Tool("memory.recall", "Find relevant personal and household facts.", Search, recall, "read",
             roles, target_source="context", keywords=("recall", "what do you know", "what do you remember",
                                                        "what did i tell you", "what have i told you",
                                                        "do you remember", "what do you know about",
                                                        "remind me what", "look up my memory", "my notes")),
        Tool("preferences.set", "Save an explicit request to change reply length, language, tone, greeting, units, "
             "default hours, the assistant's name, formality, emoji, default channel, brief sections or the "
             "default household list.",
             Preference, preference, "write", roles, target_source="context",
             keywords=("prefer", "i'd prefer", "i would prefer", "rather have", "stop calling me",
                       "from now on", "always use", "default to", "set my preference", "always answer")),
        Tool("profile.update", "Remember an explicit standing instruction about the speaker: how to "
             "answer them, what they like or dislike, a task to keep doing, or a fact about the speaker "
             "themselves (fact_about_me), never a general, cultural or world fact or one about the "
             "household; save those with memory.remember instead. For a "
             "like or dislike, text is only the thing itself, e.g. \"pizza\", not a sentence. Something "
             "true only for a while (\"no shifts until January\") gets until, and is forgotten then.",
             ProfileRule, profile, "write", roles, target_source="context",
             keywords=("from now on", "i like", "i love", "i hate", "call me", "answer shorter",
                       "keep answers short", "answer in", "no emojis", "without emojis", "i always",
                       "i never", "my name is", "address me as", "call me by")),
    ]
