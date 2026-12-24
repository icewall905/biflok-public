"""Handle confirmation in a separate turn with the same identified caller."""

from dataclasses import dataclass, replace
from time import monotonic

from .tools.execution import Budget
from .tools.policy import Context
from .tools.registry import PreparedConfirmation

TTL = 45
MAX_PENDING = 256
YES = {"yes", "yeah", "yep", "confirm", "ja"}
# "Stop" is not here: within 45 seconds of a question it is far more often "stop the music".
NO = {"no", "nope", "cancel", "nei", "don't", "do not"}
# Words that may follow a yes without making it something else. A bare acknowledgement
# ("yeah, thanks") is not a confirmation and must not delete anything. "Delete it" is
# here because the prompt asks for that much speech: a bare "yes" is often too short for
# the satellite to identify the speaker, so the answer a person gives is two words longer.
POLITE = (" go ahead", " please", " do it", " delete it")
IDENTITY_REQUIRED = "I need to know who is asking before I can delete anything. Ask me again and I'll read it back."
CANCELLED = "Okay, I haven't deleted anything."
EXPIRED = "That confirmation has expired, so nothing was deleted."
REPEAT = "Nothing was deleted. Ask me to delete it again so I can confirm the request."
PROMPT_SUFFIX = " Say yes, delete it, within 45 seconds."
PANTRY_SHOPPING = "pantry.recipe_to_shopping"
SHOPPING_SUFFIX = " Say yes, go ahead, within 45 seconds."
SHOPPING_RETRY = "The shopping list was untouched. Ask again for a fresh confirmation."
DINNER_SET = "health.dinner_set"
DINNER_SUFFIX = " Say yes, do it, within 45 seconds."
DINNER_RETRY = "The family dinner was not changed. Ask again so I can confirm the request."
DINNER_CANCELLED = "Okay, I haven't changed the family dinner."
DINNER_EXPIRED = "That confirmation has expired, so the family dinner was not changed."
DINNER_IDENTITY_REQUIRED = (
    "I need to know who is asking before I can change the family dinner. "
    "Ask me again and I'll read it back."
)
HEALTH_DELETES = frozenset({
    "health.food_delete", "health.saved_food_delete", "health.workout_delete",
    "health.dinner_clear",
})
HEALTH_CONFIRMATIONS = HEALTH_DELETES | {DINNER_SET}
CONFIRMABLE_TOOLS = frozenset({
    "calendar.delete", "reminders.cancel", PANTRY_SHOPPING,
}) | HEALTH_CONFIRMATIONS


@dataclass(frozen=True)
class Pending:
    tool: str
    arguments: dict
    context: Context
    expires: float
    conversation_id: str | None
    prompt: str
    prepared: PreparedConfirmation | None


def location(turn) -> str | None:
    return turn.satellite_id or turn.device_id or turn.conversation_id


def caller(turn) -> tuple | None:
    principal = getattr(turn, "_principal", None)
    if principal is None or principal.trust not in {"recognized", "verified"}:
        return None
    if principal.source in {"agent", "console_lab"}:
        return None
    where = location(turn)
    if where is None:
        return None
    return principal.person_key, principal.source, turn.bridge_id, where, turn.assistant_id


def intent(text: str) -> str | None:
    word = " ".join(text.casefold().replace(",", " ").split()).rstrip(".!?")
    # Trim every polite tail, so "yes, delete it, please" is still a yes.
    trimming = True
    while trimming and word not in YES and word not in NO:
        trimming = False
        for tail in POLITE:
            trimmed = word.removesuffix(tail)
            if trimmed != word:
                word, trimming = trimmed, True
                break
    if word in YES:
        return "yes"
    return "no" if word in NO else None


def previous_reply(turn) -> str | None:
    previous = turn.previous_assistant_reply
    if previous is None and turn.history:
        message = turn.history[-1]
        previous = message.content if message.role == "assistant" else None
    return previous


def was_asked(turn) -> bool:
    """Whether the last thing Biflok said here was a delete or dinner confirmation question."""
    previous = previous_reply(turn)
    return bool(previous) and previous.rstrip().endswith((
        PROMPT_SUFFIX.strip(), SHOPPING_SUFFIX.strip(), DINNER_SUFFIX.strip()))


def repeat_prompt(turn) -> str:
    previous = previous_reply(turn) or ""
    if previous.rstrip().endswith(SHOPPING_SUFFIX.strip()):
        return SHOPPING_RETRY
    if previous.rstrip().endswith(DINNER_SUFFIX.strip()):
        return DINNER_RETRY
    return REPEAT


def same_place(key: tuple, turn) -> bool:
    """Whether a pending key waits at the bridge, place and assistant this turn came from."""
    return key[2:] == (turn.bridge_id, location(turn), turn.assistant_id)


def standing(pending: dict, turn) -> tuple[tuple, Pending] | None:
    """The one question still standing at the place an unnamed voice answered.

    A bare "yes" is often too short for the satellite to identify the speaker, so an answer
    from nobody at the place the question was asked is bound to the entry's own context: a
    person asked for this, and this is that person's question. Two questions waiting at one
    satellite cannot be told apart from the answer, so neither is confirmed.
    """
    if not getattr(turn, "_confirm_same_place", True):
        return None
    now = monotonic()
    waiting = [(key, entry) for key, entry in pending.items()
               if same_place(key, turn) and entry.expires > now]
    return waiting[0] if len(waiting) == 1 and waiting[0][1].tool != PANTRY_SHOPPING else None


def awaiting_identity(pending: dict, turn) -> str | None:
    """A yes from an unidentified speaker at a place that is still waiting on a decision."""
    principal = getattr(turn, "_principal", None)
    if principal is None or principal.source in {"agent", "console_lab"}:
        return None
    if intent(turn.text) != "yes":
        return None
    now = monotonic()
    for key, entry in pending.items():
        if same_place(key, turn) and entry.expires > now:
            if entry.tool == PANTRY_SHOPPING:
                return "I need the person who requested the shopping changes to confirm."
            if entry.tool == DINNER_SET:
                return DINNER_IDENTITY_REQUIRED
            return IDENTITY_REQUIRED
    return None


def _spoken(value) -> str:
    return " ".join(str(value).split())


def health_prompt(tool: str, arguments: dict) -> str | None:
    """The question for a health write that changes shared or deleted data."""
    if tool == "health.food_delete":
        target = arguments.get("entry_id", arguments.get("id"))
        if not isinstance(target, int) or isinstance(target, bool):
            return None
        return f"Delete food log entry {target}?{PROMPT_SUFFIX}"
    if tool == "health.saved_food_delete":
        name = arguments.get("name")
        if not isinstance(name, str) or not _spoken(name):
            return None
        return f"Delete the saved food {_spoken(name)}?{PROMPT_SUFFIX}"
    if tool == "health.workout_delete":
        target = arguments.get("workout_id", arguments.get("id"))
        if not isinstance(target, int) or isinstance(target, bool):
            return None
        return f"Delete workout {target}?{PROMPT_SUFFIX}"
    if tool == "health.dinner_clear":
        day = arguments.get("day")
        if not isinstance(day, str) or not _spoken(day):
            return None
        return f"Delete the family dinner on {_spoken(day)}?{PROMPT_SUFFIX}"
    if tool == DINNER_SET:
        day, name = arguments.get("day"), arguments.get("name")
        if not isinstance(day, str) or not _spoken(day) \
                or not isinstance(name, str) or not _spoken(name):
            return None
        return f"Replace the family dinner on {_spoken(day)} with {_spoken(name)}?{DINNER_SUFFIX}"
    return None


def _data(decision) -> dict:
    data = getattr(decision, "data", None)
    return data if isinstance(data, dict) else {}


def _applied(decision) -> bool:
    return getattr(decision, "status", None) == "applied"


def health_delete_message(entry: Pending, decision) -> str:
    """What to say after a confirmed health delete or dinner clear ran."""
    failed = "I couldn't confirm that anything was deleted."
    data, args = _data(decision), entry.arguments
    if not _applied(decision):
        return failed
    if entry.tool == "health.food_delete":
        deleted = data.get("deleted")
        if not deleted:
            return failed
        target = deleted.get("id") if isinstance(deleted, dict) else None
        if not isinstance(target, int) or isinstance(target, bool):
            target = args.get("entry_id", args.get("id"))
        return f"Deleted food log entry {target}." if target is not None else "Deleted the food log entry."
    if entry.tool == "health.saved_food_delete":
        if not data.get("deleted"):
            return failed
        name = data.get("display_name") or data.get("name") or args.get("name")
        spoken = _spoken(name) if name is not None else ""
        return f"Deleted the saved food {spoken}." if spoken else "Deleted the saved food."
    if entry.tool == "health.workout_delete":
        deleted = data.get("deleted")
        if not deleted:
            return failed
        target = deleted.get("id") if isinstance(deleted, dict) else None
        if not isinstance(target, int) or isinstance(target, bool):
            target = args.get("workout_id", args.get("id"))
        return f"Deleted workout {target}." if target is not None else "Deleted the workout."
    cleared = data.get("cleared")
    if not cleared:
        return failed
    day = args.get("day")
    if isinstance(cleared, list) and cleared and isinstance(cleared[0], dict) \
            and cleared[0].get("date"):
        day = cleared[0]["date"]
    spoken = _spoken(day) if day is not None else ""
    return f"Cleared the family dinner on {spoken}." if spoken else "Cleared the family dinner."


def dinner_set_message(entry: Pending, decision) -> str:
    """What to say after a confirmed replacement of the shared family dinner ran."""
    failed = "I couldn't confirm the family dinner was changed."
    if not _applied(decision):
        return failed
    data, args = _data(decision), entry.arguments
    day = data.get("date") or args.get("day")
    name = data.get("recipe_name") or data.get("name") or args.get("name")
    spoken_day = _spoken(day) if day is not None else ""
    spoken_name = _spoken(name) if name is not None else ""
    if spoken_day and spoken_name:
        return f"Set the family dinner on {spoken_day} to {spoken_name}."
    return "Set the family dinner."


def proposal(state, turn):
    key = caller(turn)
    if key is None or not hasattr(state, "tool_confirmations"):
        return None

    def remember(tool, arguments, context, fingerprint, label=None):
        prepared = label if isinstance(label, PreparedConfirmation) else None
        if tool not in CONFIRMABLE_TOOLS:
            return None
        # Either argument shape is a real request; a title only becomes a deletion once
        # the event behind it has been resolved, which is what `prepared` carries.
        if tool == "calendar.delete" and not arguments.get("uid") and prepared is None:
            return None
        if tool == "reminders.cancel" and not arguments.get("id"):
            return None
        pending = state.tool_confirmations
        now = monotonic()
        for expired in [item for item, entry in pending.items() if entry.expires <= now]:
            del pending[expired]
        if len(pending) >= MAX_PENDING and key not in pending:
            # A full table refuses this proposal rather than dropping somebody's live one.
            return None
        target = prepared.label if prepared else label if label is not None else (
            "that calendar event" if tool == "calendar.delete" else "that reminder")
        if tool == PANTRY_SHOPPING:
            count = len(arguments["ingredient_ids"])
            ingredients = "ingredient" if count == 1 else "ingredients"
            prompt = f"Add {count} selected {ingredients} to PantryNanny's shopping list?{SHOPPING_SUFFIX}"
        elif tool in HEALTH_CONFIRMATIONS:
            prompt = health_prompt(tool, arguments)
            if prompt is None:
                return None
        else:
            prompt = f"Delete {target}?{PROMPT_SUFFIX}"
        previous = pending.get(key)
        if previous is not None and previous.context.turn_id == context.turn_id:
            return previous.prompt if (previous.tool, previous.arguments) == (tool, arguments) else None
        pending[key] = Pending(
            tool, arguments, replace(context, confirmation=state.approvals.issue(fingerprint, ttl=TTL)),
            now + TTL, turn.conversation_id, prompt, prepared,
        )
        return prompt

    return remember


async def respond(state, turn) -> str | None:
    pending = getattr(state, "tool_confirmations", {})
    key = caller(turn)
    if key is None:
        principal = getattr(turn, "_principal", None)
        if principal is None or principal.source in {"agent", "console_lab"}:
            return None
        # A speaker nobody recognised may answer the question this place was asked, because
        # a bare "yes" is too short for the satellite to name the voice that said it.
        if (found := standing(pending, turn)) is not None:
            return await answered(state, turn, *found)
        # Otherwise it may be told the question is standing, but may not take it away from
        # the person who asked.
        if reply := awaiting_identity(pending, turn):
            return reply
        return repeat_prompt(turn) if intent(turn.text) == "yes" and was_asked(turn) else None
    entry = pending.get(key)
    if entry is None:
        # A yes to a question nothing is waiting on any more must not reach the model, which
        # would cheerfully say "done" about a deletion that never ran.
        return repeat_prompt(turn) if intent(turn.text) == "yes" and was_asked(turn) else None
    return await answered(state, turn, key, entry)


async def answered(state, turn, key: tuple, entry: Pending) -> str | None:
    """Take the answer to one standing question: cancel it, or run what it asked for."""
    said = intent(turn.text)
    pending = state.tool_confirmations
    if entry.expires <= monotonic():
        del pending[key]
        # Only an answer to the question gets an answer; other turns carry on normally.
        if entry.tool == PANTRY_SHOPPING:
            return SHOPPING_RETRY if said else None
        if entry.tool == DINNER_SET:
            return DINNER_EXPIRED if said else None
        return EXPIRED if said else None
    if said is None:
        # The person moved on, so the question is no longer the last thing said.
        del pending[key]
        return None
    previous = turn.previous_assistant_reply
    if not (turn.satellite_id or turn.device_id) and previous is None and turn.history:
        message = turn.history[-1]
        previous = message.content if message.role == "assistant" else None
    # A spoken hold update or a background report may come before the question in the same
    # reply, so the question only has to be how the reply ended.
    if previous is not None and not previous.rstrip().endswith(entry.prompt.strip()):
        # What the room heard is not what was asked. Keep the question standing, so the
        # person can still answer it, and say why nothing happened.
        if entry.tool == PANTRY_SHOPPING:
            return SHOPPING_RETRY if said == "yes" else None
        if entry.tool == DINNER_SET:
            return DINNER_RETRY if said == "yes" else None
        return REPEAT if said == "yes" else None
    del pending[key]
    if said == "no":
        if entry.tool == PANTRY_SHOPPING:
            return "Okay, the shopping list was untouched."
        if entry.tool == DINNER_SET:
            return DINNER_CANCELLED
        return CANCELLED
    from . import pipeline

    runtime = pipeline.runtime_for(state, turn)
    # The entry's own actor, not this turn's: the change was asked for by the person it was
    # asked of, and the approval is signed for that actor whatever voice said yes.
    context = replace(
        pipeline.turn_context(state, turn), turn_id=entry.context.turn_id,
        confirmation=entry.context.confirmation, actor=entry.context.actor,
        allow_writes=entry.context.allow_writes,
    )
    decision = await runtime.executor.invoke(entry.tool, entry.arguments, context, Budget(), prepared=entry.prepared)
    if entry.tool == PANTRY_SHOPPING:
        return (decision.data or {}).get("echo") or "I couldn't verify the shopping-list change."
    if entry.tool in HEALTH_DELETES:
        return health_delete_message(entry, decision)
    if entry.tool == DINNER_SET:
        return dinner_set_message(entry, decision)
    return (decision.data or {}).get("echo") or "I couldn't confirm that anything was deleted."
