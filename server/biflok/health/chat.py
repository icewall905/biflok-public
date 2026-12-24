"""One Hale chat exchange (HB-19, 04 §4.2/§4.7/§4.8/§4.9, 06 §6.6).

API: ``turn(person, text, images=(), *, state, ...) -> ChatResult`` and
``stream_turn(...) -> AsyncGenerator[str, None]`` (bee-chat SSE events). ``person`` is
a Principal (or a person key string, treated as a verified adult); ``state`` is the app
state; ``open_account``/``transport`` are the test seams matching tools/health.py.
Missing account -> ``HealthChatError``; model timeout/error propagate after the trace;
tool, save and note failures never lose the reply. ``ToolCallRecord.ok`` is the call's
own success; ``verified`` is true only when the executor marked the result verified.
"""
from __future__ import annotations
import asyncio
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
import json
import logging
from time import perf_counter
from typing import Any
from zoneinfo import ZoneInfo
import httpx
from .. import background, llm, model_settings, pipeline, standing_task_settings
from ..conversation import Turn, TurnTrace
from ..hive import bee_console, prompts as hive_prompts, runner
from ..identity import Principal
from ..tools.execution import Budget, Executor
from ..tools.ledger import MemoryLedger, PostgresLedger
from ..tools.media import OpenAccount, Unavailable
from ..tools.registry import Registry, Tool
from . import accounts as health_accounts
from . import context as health_context
from . import guard as health_guard
from . import notes, photos, pii, store as health_store
from .client import HealthHubClient, HealthHubError
from .models import HealthFact, HealthPrinciple, HealthProfile, PersonPrinciple

logger = logging.getLogger(__name__)
HEALTH_BEE_ID, MAX_HISTORY = "health", 3
NOT_CONNECTED = "Connect HealthHub under Accounts first."
DEFAULT_GRANTS = ("health.*", "pantry.*", "web_search", "web.fetch", "notify.decide",
                  "weather", "calendar.agenda", "calendar.search", "recipes.scale",
                  "mcp.tilbud.*")
ID_KEYS = ("entry_id", "id", "workout_id", "plan_id", "period_id", "proposal_id",
           "fact_id", "goal_id", "dispatch_id", "document_id")
FAILED_OUTCOMES = frozenset({"error", "not_connected", "not_available"})
RETRY_TEXT = {
    "machine": "Your last reply was a JSON object instead of words for them.",
    "empty": "Your last reply was empty, so they heard nothing.",
    "leak": ("Your last reply wrote a tool call out as text, so it never ran - nothing happened. "
             "Make the call through the tool interface, never as text in your reply."),
    "failed": "Your last attempt called a tool and it was rejected.",
    "claim": ("Your last reply claimed something was logged, saved, planned or proposed, but no "
              "write succeeded this turn, so nothing was saved. If a change is needed, call the "
              "tool through the tool interface; otherwise tell them honestly it was not saved."),
}
RETRY_SUFFIX = (
    " Nothing was sent to them and nothing was saved. Answer their message above in plain "
    "words. If it needs a tool, call it through the tool interface with every argument the "
    "tool requires, never as text in your reply.")


class HealthChatError(Exception):
    """A safe, user-facing failure before a reply could be produced."""
    def __init__(self, message: str, outcome: str = "error") -> None:
        super().__init__(message)
        self.message, self.outcome = message, outcome


@dataclass(frozen=True)
class ChatPage:
    """The page a message was written on. ``note`` tells the model so; it is not saved.

    ``tools`` replace Hale's tools with the same id. ``only`` keeps just those of the others,
    and ``sections`` just that context, without the rules for logging, training and the rest:
    a page with one job reads a much shorter prompt and answers sooner.
    """
    note: str
    tools: tuple[Tool, ...] = ()
    only: frozenset[str] | None = None
    sections: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ChatResult:
    """What one Hale exchange produced, for the bee page, Matrix and console SSE."""
    text: str
    trace_id: int | None = None
    turn_id: int | None = None
    writes: tuple[str, ...] = ()
    photo_note: str | None = None
    guard: health_guard.GuardResult | None = None
    note: notes.NoteResult | None = None
    retried: bool = False
    outcome: str = "ok"

    @property
    def reply(self) -> str:
        return self.text


def _error_code(error: BaseException) -> str:
    return error.kind if isinstance(error, HealthHubError) else type(error).__name__


def _result_ref(args: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    parts: list[str] = []
    day = data.get("date") or data.get("day") or args.get("day") or args.get("date")
    if isinstance(day, str) and len(day) == 10 and day[4] == "-" and day[7] == "-":
        parts.append(day)
    if isinstance(meal := args.get("meal"), str) and meal:
        parts.append(meal[:20])
    for key in ID_KEYS:
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            parts.append(f"#{value}"); break
        if isinstance(value, str) and value:
            parts.append(value[:60]); break
    if len(parts) < 2:
        for key in ("name", "title", "activity_type", "action"):
            if isinstance(value := args.get(key), str) and value:
                parts.append(value[:40]); break
    return " ".join(parts)[:120]


def _record(tool_id: str, values: Any, decision: Any) -> health_guard.ToolCallRecord:
    data = decision.data if isinstance(decision.data, Mapping) else {}
    failed = (decision.status in {"denied", "error", "uncertain", "duplicate"}
              or data.get("outcome") in FAILED_OUTCOMES or data.get("ok") is False)
    ok = not failed
    args = dict(values) if isinstance(values, Mapping) else {}
    ref = _result_ref(args, data) if ok else str(data.get("error") or decision.reason or "")[:80]
    if ok and data.get("outcome") == "partial":
        # A bulk clear that left items behind: the guard must not let "cleared it all" stand.
        ref = f"partial {ref}".strip()[:120]
    return health_guard.ToolCallRecord(
        tool_id=tool_id, ok=ok, verified=bool(ok and decision.verified is True),
        args=args, result_ref=ref)


class _RecordingExecutor:
    def __init__(self, inner: Executor, records: list[health_guard.ToolCallRecord]) -> None:
        self.inner, self.records = inner, records

    async def invoke(self, tool_id, values, context, budget, *, prepared=None):
        decision = await self.inner.invoke(tool_id, values, context, budget, prepared=prepared)
        self.records.append(_record(tool_id, values, decision))
        return decision


def _writes(records: Sequence[health_guard.ToolCallRecord]) -> list[str]:
    lines = [f"{r.tool_id} {r.result_ref}".strip() for r in records if r.write_ok]
    return list(dict.fromkeys(lines))


def _saved_models(state: Any) -> Any:
    saved = getattr(state, "model_overrides", None)
    endpoints = getattr(state, "model_role_endpoints", None)
    if saved is None and isinstance(endpoints, Mapping) and endpoints:
        try:
            saved = model_settings.ModelSettings(role_endpoints=dict(endpoints))
        except ValueError:
            saved = None
    return saved


def _now(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.now(UTC)


def _turn_date(payload_date: Any, now: datetime, zone: str) -> date:
    if isinstance(payload_date, str):
        try:
            return date.fromisoformat(payload_date.strip()[:10])
        except ValueError:
            pass
    try:
        return now.astimezone(ZoneInfo(zone)).date()
    except Exception:
        return now.astimezone(ZoneInfo(health_context.DEFAULT_TZ)).date()


async def _metadata(state: Any, person_key: str) -> tuple[
        HealthProfile | None, tuple[tuple[PersonPrinciple, HealthPrinciple], ...],
        tuple[HealthFact, ...]]:
    engine = getattr(state, "db", None)
    if engine is None:
        return None, (), ()
    try:
        profile = await health_store.get_profile(engine, person_key)
        library, active = await health_store.list_principles(engine, person_key)
        by_id = {p.id: p for p in library}
        pairs = tuple((i, by_id[i.principle_id]) for i in active if i.principle_id in by_id)
        facts = list(await health_store.list_facts(engine, person_key, confirmed_only=True))
        partner = profile.partner_person_key if profile is not None else None
        if partner:
            try:
                facts.extend(await health_store.list_facts(
                    engine, partner, viewer_key=person_key, confirmed_only=True))
            except health_store.NotFound:
                pass
        return profile, pairs, tuple(facts)
    except Exception as error:
        logger.warning("Health chat metadata read failed: %s", _error_code(error))
        raise HealthChatError("Your health settings could not be read just now.",
                              "metadata_unavailable") from None


async def _grants(state: Any, given: Sequence[str] | None) -> list[str]:
    if given is not None:
        return list(given)
    engine = getattr(state, "db", None)
    if engine is not None:
        try:
            return list((await bee_console._bee_row(engine, HEALTH_BEE_ID)).get("grants") or [])
        except Exception as error:  # noqa: BLE001 - fall back to the seeded pack
            logger.warning("Health chat bee grants read failed: %s", _error_code(error))
    return list(DEFAULT_GRANTS)


async def _history(client: HealthHubClient) -> list[dict[str, Any]] | None:
    try:
        response = await client.get_chat_turns(limit=MAX_HISTORY)
    except Exception as error:
        logger.warning("Health chat history read failed: %s", _error_code(error))
        return None
    turns = response.get("turns") if isinstance(response, Mapping) else None
    if not isinstance(turns, list):
        return []
    rows = []
    for turn in turns:
        if isinstance(turn, Mapping):
            row = dict(turn)
            row["at"] = row.get("at") or row.get("sent_at") or ""
            rows.append(row)
    return rows


def _previous_note(blocks: Mapping[str, Any]) -> str | None:
    summary = blocks.get("convo_summary")
    value = summary.get("summary") if isinstance(summary, Mapping) else summary
    return str(value).strip() if isinstance(value, str) and value.strip() else None


def _person_name(blocks: Mapping[str, Any]) -> str | None:
    profile = blocks.get("profile")
    name = profile.get("display_name") if isinstance(profile, Mapping) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def _retry_messages(messages: Sequence[Mapping[str, str]], reason: str) -> list[dict[str, str]]:
    out = [dict(message) for message in messages]
    why = RETRY_TEXT.get(reason, "Your last attempt produced nothing usable.")
    out[-1]["content"] = str(out[-1].get("content") or "") + (
        "\n\n(CHECK BEFORE YOU ANSWER: " + why + RETRY_SUFFIX + ")")
    return out


def _event(kind: str, data: Mapping[str, Any]) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def turn(
    person: Principal | str, text: str, images: Sequence[str] = (), *,
    state: Any, now: datetime | str | None = None,
    progress: asyncio.Queue[str] | None = None,
    grants: Sequence[str] | None = None, budget: Mapping[str, Any] | None = None,
    model_role: str = "primary", core_prompt: str | None = None,
    open_account: OpenAccount | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    page: ChatPage | None = None, note_later: bool = False,
) -> ChatResult:
    """One complete Hale exchange; see the module docstring for the API contract.

    ``page`` says where the message was written and what Hale has there. ``note_later`` returns
    the reply first and writes the memory note as background work of the app.
    """
    principal = person if isinstance(person, Principal) else Principal(
        str(person), "verified", "health", kind="adult")
    if not principal.person_key:
        raise HealthChatError("Link this sign-in to a person first.", "not_identified")
    text, pictures = ("" if text is None else str(text).strip()), list(images or ())
    if not text and not pictures:
        raise HealthChatError("Write a message first.", "empty")
    moment, engine = _now(now), getattr(state, "db", None)
    try:
        if open_account is not None:
            account = await open_account()
        elif engine is not None:
            account = await health_accounts.account_for(
                engine, getattr(state, "secret_box", None), principal.person_key, "healthhub")
        else:
            account = None
    except Unavailable as error:
        raise HealthChatError(str(error), "not_connected") from None
    except Exception as error:
        logger.warning("Health chat account read failed: %s", _error_code(error))
        raise HealthChatError(NOT_CONNECTED, "not_connected") from None
    if account is None:
        raise HealthChatError(NOT_CONNECTED, "not_connected")

    def connect() -> HealthHubClient:
        return HealthHubClient(account.url, account.secret, transport=transport)

    try:
        client = connect()
    except ValueError:
        raise HealthChatError(
            "The HealthHub account URL is not usable. Update it under Accounts.",
            "not_connected") from None
    async with client:
        return await _exchange(
            principal, text, pictures, state=state, client=client, now=moment,
            progress=progress, grants=grants, budget=budget, model_role=model_role,
            core_prompt=core_prompt, page=page, note_client=connect if note_later else None)


# The shared model server can keep a request waiting for a minute behind other work, and a
# written chat is worth that wait: a failed answer costs the person more than a slow one.
# The whole turn stays under the 240 s Life Hub's hook gives it (webhooks.py), context included.
CHAT_SECONDS = 210
CHAT_ATTEMPT_SECONDS = 90.0
CHAT_FALLBACK_SECONDS = 30.0
# A note written before the reply only gets what is left of the turn; one written after it
# has nobody waiting.
CHAT_REPLY_BY_SECONDS = 230.0
NOTE_MIN_SECONDS = 5.0
NOTE_LATER_SECONDS = 180.0


def _note_lock(state: Any, person_key: str) -> asyncio.Lock:
    locks = getattr(state, "health_note_locks", None)
    if locks is None:
        locks = state.health_note_locks = {}
    return locks.setdefault(person_key, asyncio.Lock())


def _patient(settings: Any) -> Any:
    """The model settings with a chat's longer wait per attempt; never a shorter one."""
    if settings is None:
        return settings
    return settings.model_copy(update={
        "attempt_timeout": max(float(settings.attempt_timeout), CHAT_ATTEMPT_SECONDS),
        "fallback_attempt_timeout": max(float(llm.fallback_timeout(settings)), CHAT_FALLBACK_SECONDS),
    })


async def _exchange(
    principal: Principal, text: str, pictures: list[str], *, state: Any,
    client: HealthHubClient, now: datetime, progress: asyncio.Queue[str] | None,
    grants: Sequence[str] | None, budget: Mapping[str, Any] | None,
    model_role: str, core_prompt: str | None, page: ChatPage | None = None,
    note_client: Callable[[], HealthHubClient] | None = None,
) -> ChatResult:
    began = perf_counter()
    engine, person_key = getattr(state, "db", None), str(principal.person_key)
    profile, active_principles, facts = await _metadata(state, person_key)
    limits = runner.effective_limits(await standing_task_settings.get(engine), budget, None)
    if not (budget or {}).get("max_seconds"):
        limits = limits.model_copy(update={"max_seconds": max(limits.max_seconds, CHAT_SECONDS)})
    call_settings = _patient(runner.resolve_role_settings(state, model_role)[0])
    saved_models = _saved_models(state)
    turn_obj = Turn(text=text or "See the attached photo.")
    turn_obj._principal, turn_obj._chat_channel, turn_obj._bee_console = principal, True, True
    try:
        payload = await client.context()
    except Exception as error:
        logger.warning("Health chat context read failed: %s", _error_code(error))
        raise HealthChatError("HealthHub could not be read just now.",
                              "context_unavailable") from None
    payload = payload if isinstance(payload, Mapping) else {}
    raw_blocks = payload.get("blocks")
    blocks: dict[str, Any] = dict(raw_blocks) if isinstance(raw_blocks, Mapping) else {}
    history = await _history(client)
    if history is not None:
        blocks["recent_turns"] = history
    profile_block = blocks.get("profile") if isinstance(blocks.get("profile"), Mapping) else {}
    zone = str(profile_block.get("timezone") or health_context.DEFAULT_TZ)
    turn_date = _turn_date(payload.get("date"), now, zone)
    external = (pii.requires_mapping(call_settings)
                or pii.requires_mapping(getattr(state, "settings", None)))
    pii_mapping = pii.mapping_from_context(
        blocks, names=await pii.household_names(engine) if external else (),
        text=text or None) if external else None
    model_client = pii.wrap_client(state.client, pii_mapping) if pii_mapping is not None else state.client
    photo_prompt = await hive_prompts.get(photos.PROMPT_KEY, engine)
    photo_call = photos.model_call(state.client, call_settings, saved_models)
    if pii_mapping is not None:
        photo_call = pii.mapped_model_call(photo_call, pii_mapping, call_settings, saved_models)
    photo_blocks: list[str] = []
    for picture in pictures:
        try:
            out = await photos.analyze_photo(
                picture, client=client, call_model=photo_call, caption=text or None,
                prompt=photo_prompt, person=None)
            photo_blocks.append(out.block)
        except ValueError:
            photo_blocks.append(photos.UNREADABLE_BLOCK)
    photo_note = "\n\n".join(photo_blocks) if photo_blocks else None
    prompts: dict[str, str] = {}
    if engine is not None:
        for key in health_context.RULE_DEFAULTS:
            prompts[key] = await hive_prompts.get(key, engine)
    if page is not None and page.sections is not None:
        prompts = dict.fromkeys(health_context.RULE_DEFAULTS, "")
    assembled = health_context.build_context(
        run_type="chat", blocks=blocks, prompts=prompts or None, core_prompt=core_prompt,
        active_principles=active_principles, facts=facts, subject_key=person_key,
        partner_key=profile.partner_person_key if profile is not None else None,
        user_message=text, photo_block=photo_note or "", today=turn_date.isoformat(),
        timezone=zone, sections=page.sections if page is not None else None)
    base_messages = [dict(message) for message in assembled.messages]
    if page is not None:
        base_messages[-1]["content"] = f"{base_messages[-1].get('content') or ''}\n\n({page.note})"
    available = dict(bee_console._registry(state, turn_obj).tools)
    granted, _ = bee_console.allowed_ids(
        await _grants(state, grants), HEALTH_BEE_ID, available)
    if page is not None:
        available.update((tool.id, tool) for tool in page.tools)
        if page.only is not None:
            granted &= page.only
        granted |= {tool.id for tool in page.tools}
    warmer = getattr(state, "chat_warmer", None)
    if (warmer is not None and page is None and not pii.is_external_backend(call_settings.primary)
            and call_settings.primary == state.settings.primary):
        warmer.used(base_messages[0]["content"],
                    pipeline.schemas(Registry([available[tool_id] for tool_id in sorted(granted)])))

    def runtime_for(records: list[health_guard.ToolCallRecord]) -> pipeline.Runtime:
        tools = [bee_console._wrap(available[tool_id], progress) if progress is not None
                 else available[tool_id] for tool_id in sorted(granted)]
        registry = Registry(tools)
        ledger = PostgresLedger(engine) if engine is not None else MemoryLedger()
        inner = Executor(registry, ledger, state.approvals, deadline=runner.DEADLINE_SECONDS)
        return pipeline.Runtime(
            registry=registry, executor=_RecordingExecutor(inner, records),
            budget=Budget(limits.max_tool_calls),
            rounds=int(getattr(state.settings, "tool_rounds", 4) or 4))

    calls: list[health_guard.ToolCallRecord] = []
    trace = TurnTrace(bool(getattr(state.settings, "trace_retain_messages", False)))
    started = perf_counter()
    outcome, guard_result, retried = "ok", None, False
    try:
        with llm.limit_model_output(limits.max_output_tokens):
            async with asyncio.timeout(limits.max_seconds):
                reply = await pipeline.answer_tool_turn(
                    client=model_client, settings=call_settings,
                    messages=[dict(message) for message in base_messages],
                    runtime=runtime_for(calls), context=pipeline.turn_context(state, turn_obj),
                    trace=trace, response_format=None, thinking=False)
                guard_result = health_guard.guard(reply, calls, turn_date, is_retry=False)
                if guard_result.can_retry and guard_result.retry_reason:
                    retried = True
                    retry_messages = _retry_messages(base_messages, guard_result.retry_reason)
                    try:
                        reply = await pipeline.answer_tool_turn(
                            client=model_client, settings=call_settings, messages=retry_messages,
                            runtime=runtime_for(calls),
                            context=pipeline.turn_context(state, turn_obj), trace=trace,
                            response_format=None, thinking=False)
                    except (llm.ModelError, TimeoutError):
                        reply = ""
                    guard_result = health_guard.guard(reply, calls, turn_date, is_retry=True)
    except TimeoutError:
        outcome = "timeout"
    except llm.ModelError:
        outcome = "model_error"
    trace.record("run", started, outcome)
    final_text = guard_result.text if guard_result is not None else ""
    retain = bool(getattr(state.settings, "trace_retain_messages", False))
    trace_id = await runner.save_trace(
        state, turn_obj, trace, text, final_text, outcome, retain) if engine is not None else None
    if outcome == "timeout":
        raise TimeoutError("Hale ran out of time.")
    if outcome != "ok":
        raise llm.ModelError(outcome)
    writes = _writes(calls)
    run_ref = str(trace_id) if trace_id is not None else str(turn_obj.turn_id)
    sent_at = now.astimezone(UTC).isoformat()
    turn_id: int | None = None
    try:
        saved = await client.save_chat_turn(
            sent_at=sent_at, user_text=text, reply_text=final_text, photo_note=photo_note,
            writes=writes or None, run_ref=run_ref, person=None)
        raw_id = saved.get("id") if isinstance(saved, Mapping) else None
        if isinstance(raw_id, int) and not isinstance(raw_id, bool):
            turn_id = raw_id
    except Exception as error:
        logger.warning("Health chat turn save failed: %s", _error_code(error))
    note_result: notes.NoteResult | None = None
    prior = history if history is not None else (
        blocks.get("recent_turns") if isinstance(blocks.get("recent_turns"), list) else [])
    if turn_id is not None:
        exchange = {"sent_at": sent_at, "user_text": text, "photo_note": photo_note,
                    "reply_text": final_text, "writes": writes or None}
        prompt = await hive_prompts.get(notes.PROMPT_KEY, engine)

        async def take_note(hub: HealthHubClient, seconds: float) -> notes.NoteResult:
            try:
                note_call = notes.model_call(state.client, call_settings, saved_models)
                if pii_mapping is not None:
                    note_call = pii.mapped_model_call(note_call, pii_mapping, call_settings, saved_models)
                async with asyncio.timeout(seconds):
                    result = await notes.take_note(
                        exchange, turn_id=turn_id, client=hub, call_model=note_call,
                        prior_turns=prior, previous_note=_previous_note(blocks), person=None,
                        person_name=_person_name(blocks), now=now, prompt=prompt)
            except Exception as error:  # noqa: BLE001 - a note must never fail the chat turn
                result = notes.NoteResult(
                    note=None, saved=False, turn_id=turn_id, error=type(error).__name__)
            if result.error:
                logger.warning("Health chat note-taker failed: %s", result.error)
            return result

        if note_client is None:
            left = max(NOTE_MIN_SECONDS, CHAT_REPLY_BY_SECONDS - (perf_counter() - began))
            note_result = await take_note(client, left)
        else:
            async def later() -> None:
                # One note at a time per person, in the order of their messages.
                async with _note_lock(state, person_key), note_client() as hub:
                    with llm.in_background():
                        await take_note(hub, NOTE_LATER_SECONDS)

            background.start(state, later())
    return ChatResult(
        text=final_text, trace_id=trace_id, turn_id=turn_id, writes=tuple(writes),
        photo_note=photo_note, guard=guard_result, note=note_result, retried=retried,
        outcome=outcome)


async def stream_turn(
    person: Principal | str, text: str, images: Sequence[str] = (), *, state: Any,
    name: str = "Hale", **kwargs: Any,
) -> AsyncGenerator[str, None]:
    """Run :func:`turn` as the bee-chat SSE stream (same event shape as other bees)."""
    progress: asyncio.Queue[str] = asyncio.Queue()
    task = asyncio.create_task(turn(
        person, text, images, state=state, progress=progress, note_later=True, **kwargs))
    try:
        while not task.done():
            getter = asyncio.ensure_future(progress.get())
            done, _ = await asyncio.wait({task, getter}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                yield _event("delta", {"text": getter.result(), "phase": "progress"})
            else:
                getter.cancel()
        while not progress.empty():
            yield _event("delta", {"text": progress.get_nowait(), "phase": "progress"})
        try:
            result = task.result()
        except HealthChatError as error:
            yield _event("error", {"message": error.message}); return
        except TimeoutError as error:
            yield _event("error", {"message": str(error)}); return
        except llm.ModelError:
            yield _event("error", {"message": f"{name} could not answer just now."}); return
        except Exception as error:  # noqa: BLE001 - safe sentence, class name in the log only
            logger.warning("A health chat turn failed: %s", type(error).__name__)
            yield _event("error", {"message": f"{name} could not answer just now."}); return
        yield _event("delta", {"text": result.text})
        yield _event("done", {"trace_id": result.trace_id, "silent": not result.text})
    finally:
        if not task.done():
            task.cancel()


__all__ = ["ChatResult", "HealthChatError", "HEALTH_BEE_ID", "NOT_CONNECTED",
           "stream_turn", "turn"]
