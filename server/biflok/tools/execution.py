"""Pass each provider call through a single policy and ledger boundary."""

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

from .ledger import Action, Ledger
from .policy import Approvals, Context, action_key, denial
from .registry import PreparedConfirmation, Refusal, Registry, Tool, ToolArguments, ToolOutput

LOGGER = logging.getLogger("biflok.tools")



# A value out of bounds the model can say again within them, such as a note over 400
# characters (turn 1081). A missing or unknown field is not retried.
FIXABLE = frozenset({"string_too_long", "string_too_short", "too_long", "too_short", "greater_than",
                     "greater_than_equal", "less_than", "less_than_equal"})


def fixable(error: ValidationError) -> bool:
    return all(issue["type"] in FIXABLE for issue in error.errors())


def validated(model, values: dict):
    """Validate a call's arguments, setting aside any the tool does not take.

    A model sometimes adds an argument a tool never had, as ``{"id": "x"}`` on a timer list
    that takes none (turn 978). The words it meant are still clear, so the read runs
    without them rather than being refused and answered from memory. A wrong value for an
    argument the tool does take is still refused. Writes never come here.
    """
    try:
        return model.model_validate(values)
    except ValidationError as error:
        extra = {str(issue["loc"][0]) for issue in error.errors()
                 if issue["type"] == "extra_forbidden" and issue["loc"]}
        if not extra or len(extra) != len(error.errors()) or not isinstance(values, dict):
            raise
        return model.model_validate({key: value for key, value in values.items() if key not in extra})

class Decision(BaseModel):
    status: str
    reason: str | None = None
    tool: str
    target: str | None = None
    data: dict | None = None
    verified: bool | None = None
    # What went wrong, in words the model can act on, and whether the same call can work.
    message: str | None = None
    retry: bool | None = None


# A message may carry a URL or a credential from deep inside a client library: neither reaches the model.
SECRETISH = re.compile(r"https?://\S+|\b(?:bearer|token|key|password)\b\S*\s*\S+|eyJ[\w.-]+", re.IGNORECASE)


def error_message(error: BaseException) -> tuple[str, bool | None]:
    """The words a failed read is told by, and whether repeating it could help."""
    if isinstance(error, TimeoutError):
        return "The service did not answer in time.", True
    bad_input = (ValueError, SyntaxError, TypeError, ArithmeticError)
    if isinstance(error, (*bad_input, LookupError)) and str(error):
        # The tool's own words: "Unsupported arithmetic expression", "Entity unavailable".
        # Bad input fails the same way again; a missing answer may not.
        return SECRETISH.sub("…", str(error))[:200], False if isinstance(error, bad_input) else None
    return "The service could not be reached.", None


def validation_message(error: ValidationError) -> str:
    """Which argument was wrong and why, without echoing the value back."""
    parts = []
    for item in error.errors()[:4]:
        where = ".".join(str(part) for part in item.get("loc", ())) or "arguments"
        parts.append(f"{where}: {item.get('msg', 'invalid')}")
    return "; ".join(parts)[:300]


RESEARCH_TOOLS = frozenset({"web_search", "web.fetch", "hf.search_models", "browser.open"})


@dataclass
class Budget:
    remaining: int = 6
    # The reads already made this turn, by tool and arguments, so a model that asks the
    # same question twice gets the answer it already had instead of spending another call.
    reads: dict = field(default_factory=dict)
    # The write tools that ran this turn, so a reply may be checked against the changes the
    # turn actually made.
    writes: list[str] = field(default_factory=list)
    # How often each tool was refused for each reason this turn: a second refusal for the
    # same reason means the model is stuck, not exploring.
    refusals: dict = field(default_factory=dict)
    # Whether the model was already told once this turn that its reply claimed a change no
    # tool made, so it is asked again at most once.
    nudged: bool = False
    # The changes that were verified this turn, by tool and target, and what each answered,
    # so a reply naming two lamps is checked against both (turn 2168) and an applied change
    # is still confirmed when the model fails before it can say so (turn 1545).
    applied: list[tuple[str, str | None]] = field(default_factory=list)
    applied_data: list[dict] = field(default_factory=list)
    # Whether the model was already told once this turn that a light it was asked for has no
    # change of its own.
    targets_nudged: bool = False

    research_remaining: int | None = None
    exhausted: bool = False

    def consume(self, tool_id: str | None = None) -> bool:
        if self.research_remaining is not None and tool_id in RESEARCH_TOOLS:
            if self.research_remaining <= 0:
                self.exhausted = True
                return False
            self.research_remaining -= 1
            return True
        if self.remaining <= 0:
            self.exhausted = True
            return False
        self.remaining -= 1
        return True


async def spoken_label(tool: Tool, arguments: ToolArguments, limit: float) -> str | PreparedConfirmation | None:
    """Resolve the spoken target within the time budget."""
    resolve = tool.prepare_confirmation or tool.confirmation_label
    if resolve is None:
        return None
    try:
        async with asyncio.timeout(limit):
            return await resolve(arguments)
    except Exception as error:
        if tool.prepare_confirmation is None:
            # A label only names the target; the question can be asked without it.
            return None
        if isinstance(error, TimeoutError):
            return Refusal("I couldn't check that in time. Nothing was deleted. Please ask again.")
        if isinstance(error, LookupError) and str(error):
            # The tool's own words for a missing connection ("Connect a calendar first").
            return Refusal(f"{error} Nothing was deleted.")
        LOGGER.exception("Could not resolve the confirmation target for %s", tool.id)
        return Refusal("Something went wrong while checking that, so nothing was deleted.")


# Somebody is waiting to hear a question, so naming the action gets only this long.
LABEL_DEADLINE = 1.5
# Finding the event behind a title means reading the calendar, which takes longer.
PREPARE_DEADLINE = 6.0



def refused(data: object) -> bool:
    """Whether a write tool said it changed nothing (an invalid request, a conflict, a cap).
    The record then says so, apart from a change that was made and could not be confirmed."""
    if not isinstance(data, dict):
        return False
    return data.get("conflict") is True or (
        data.get("ok") is False and isinstance(data.get("error"), dict)
        and data["error"].get("code") != "unavailable")


class Executor:
    def __init__(self, registry: Registry, ledger: Ledger, approvals: Approvals, *, deadline: float = 3,
                 request_confirmation=None,
                 on_used: Callable[[str, dict, Decision], None] | None = None) -> None:
        self.registry = registry
        self.ledger = ledger
        self.approvals = approvals
        self.deadline = deadline
        self.request_confirmation = request_confirmation
        self.on_used = on_used

    async def invoke(self, tool_id: str, values: dict, context: Context, budget: Budget, *,
                     prepared: PreparedConfirmation | None = None) -> Decision:
        decision = await self._invoke(tool_id, values, context, budget, prepared=prepared)
        if self.on_used is not None and decision.status not in {"denied", "error"}:
            self.on_used(tool_id, values, decision)
        return decision

    async def _invoke(self, tool_id: str, values: dict, context: Context, budget: Budget, *,
                      prepared: PreparedConfirmation | None = None) -> Decision:
        if not budget.consume(tool_id):
            return Decision(status="denied", reason="budget_exhausted", tool=tool_id)
        tool = self.registry.tools.get(tool_id)
        if tool is None:
            return Decision(status="denied", reason="unknown_tool", tool=tool_id)
        try:
            # Only a read sets an unknown argument aside: on a write, an extra field such as
            # an owner or actor is an attempt to aim the change elsewhere, and is refused.
            arguments = (validated(tool.arguments, values) if tool.access == "read"
                         else tool.arguments.model_validate(values))
        except ValidationError as error:
            return Decision(status="denied", reason="invalid_arguments", tool=tool_id,
                            message=validation_message(error), retry=fixable(error))

        payload = arguments.model_dump(mode="json")
        target = payload[tool.target_field] if tool.target_field else None
        if tool.target_source == "context":
            target = context.actor.id
        if target is not None and not isinstance(target, str):
            return Decision(status="denied", reason="invalid_arguments", tool=tool_id)
        if reason := denial(tool, target, context):
            return Decision(status="denied", reason=reason, tool=tool_id, target=target)

        if tool.access == "read":
            try:
                async with asyncio.timeout(tool.timeout or self.deadline):
                    result = await tool.handler(arguments)
            except Exception as error:
                message, retry = error_message(error)
                return Decision(status="error", reason="read_failed", tool=tool_id, target=target,
                                message=message, retry=retry)
            return Decision(status="read", tool=tool_id, target=target, data=result.data)

        if target is None or context.actor.id is None:
            # A switch on the wall may be worked without a name, but a change is still made by
            # somebody: nothing here can attribute this one, so it is refused rather than run.
            return Decision(status="denied", reason="identity_required", tool=tool_id, target=target)
        fingerprint = action_key(context, tool_id, payload)
        needs_confirmation = tool.confirmation or (
            tool.confirmation_check is not None and await tool.confirmation_check(arguments)
        )
        if needs_confirmation and not self.approvals.valid(context.confirmation, fingerprint):
            if self.request_confirmation is not None:
                label = await spoken_label(tool, arguments, min(
                    self.deadline, PREPARE_DEADLINE if tool.prepare_confirmation else LABEL_DEADLINE))
                if isinstance(label, Refusal):
                    return Decision(status="denied", reason="confirmation_required", tool=tool_id,
                                    target=target, data={"confirmation_prompt": str(label)})
                if tool.prepare_confirmation is not None and label is None:
                    return Decision(status="denied", reason="confirmation_required", tool=tool_id,
                                    target=target, data={"confirmation_prompt":
                                        "I couldn't verify which calendar event would be removed. "
                                        "Nothing was deleted. Please ask again."})
                prompt = self.request_confirmation(tool_id, payload, context, fingerprint, label)
                if prompt:
                    return Decision(status="denied", reason="confirmation_required", tool=tool_id,
                                    target=target, data={"confirmation_prompt": prompt})
            return Decision(status="denied", reason="confirmation_required", tool=tool_id, target=target)
        if status := await self.ledger.claim(Action(fingerprint, context.turn_id, context.actor.id, tool_id, target)):
            return Decision(status="duplicate", reason=status, tool=tool_id, target=target)
        # Nothing below this line refuses before the tool runs, so the turn may speak about
        # the change once it is over.
        budget.writes.append(tool_id)

        try:
            # A tool that knows its own provider budget, like a house announcement, sets it.
            async with asyncio.timeout(tool.timeout or self.deadline):
                result: ToolOutput = (await prepared.apply() if prepared is not None
                                      and tool.prepare_confirmation is not None and needs_confirmation
                                      else await tool.handler(arguments))
        except asyncio.CancelledError:
            # The task is being cancelled, so every await in it is cancelled too; the record
            # is finished in its own task or it would stay "running" for ever.
            await asyncio.shield(asyncio.ensure_future(self.ledger.finish(fingerprint, "uncertain")))
            raise
        except Exception:
            await self.ledger.finish(fingerprint, "uncertain")
            return Decision(status="uncertain", reason="write_result_unknown", tool=tool_id, target=target)
        status = "applied" if result.verified is True else "unverified"
        await self.ledger.finish(fingerprint, "refused" if status != "applied" and refused(result.data) else status)
        if status == "applied":
            budget.applied.append((tool_id, target))
            budget.applied_data.append(result.data if isinstance(result.data, dict) else {})
        return Decision(status=status, tool=tool_id, target=target, data=result.data, verified=result.verified)
