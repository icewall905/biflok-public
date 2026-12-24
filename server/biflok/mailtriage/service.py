"""The console's actions on one triaged item (MT-15, 03 §3.6, §3.7, §3.9, §3.10).

Every function here is one user action the console (05 §5.1) or the Hive action list (05 §5.3)
asks for, and each reuses the pipeline's own helpers so the console can never do more than the
worker could:

- :func:`correct` records the person's verdict and optional note (03 §3.9): a ``None`` note
  keeps an earlier correction's note, and empty or whitespace-only text clears it. Its optional
  side effect is the allowed ``-FLAGS \\Seen`` write of 06 §6.2, through :func:`mark_unread`.
- :func:`rerun` re-fetches the message, lets the pre-model rules decide again and re-classifies
  with the profile's current criteria and the last eight corrections (03 §3.9–3.10), then stores
  the answer as a **new** ``rerun`` decision. Nothing is applied and nothing acts.
- :func:`apply_decision` copies one stored decision onto the item and runs the act step of 03
  §3.6 for it, honouring the profile's dry run, through the processor's own act path.
- :func:`retry` puts a ``deferred`` or ``retry_wait`` item back in ``new`` with a fresh attempt
  budget (03 §3.7).
- :func:`mark_unread` clears ``\\Seen`` on the one message of an item that Postmaster marked read.
- :func:`test_classify` classifies a UID or raw text for the profile's criteria and answers the
  result; it writes no item, sends no ``STORE``, queues no job and notifies nobody.

Mail is untrusted data (06 §6.1). It reaches the model only through the classifier's prompt and
is never logged: every log line here names ids, UIDs, states and error codes only. No function
sends anything but the single-UID ``STORE`` of ``mail.MailClient``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import mail
from ..hive import prompts
from . import classifier, extract, processor, rules, store, validate
from .models import (
    Classification,
    Decision,
    ExtractedMail,
    Profile,
    TestResult,
    UserVerdict,
)

LOGGER = logging.getLogger(__name__)
MISSING = mail.MISSING


# --- Errors --------------------------------------------------------------------------------


class ServiceError(Exception):
    """A user action was refused; ``message`` is the user-safe text the console answers with."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class GuardError(ServiceError):
    """The item is not in a state this action allows (a wrong action, state or verdict)."""


class Unavailable(ServiceError):
    """The action needs the mailbox (or a model) and it could not be reached; nothing changed."""


class NotFound(ServiceError):
    """The profile or item the caller named does not exist."""


# The user-safe texts of the guards. They name a state, never mail content.
NOT_MARKED_READ = "Only a message Postmaster marked as read can be marked unread."
NOT_RETRYABLE = "Only a message waiting for a retry or given up on can be retried now."
NO_SUCH_DECISION = "That decision does not belong to this message."
NOT_FOUND_ITEM = "That item does not exist."
# 02 §2.2: ``user_note`` holds at most 500 characters.
CORRECTION_NOTE_CHARS = 500
BAD_VERDICT = "The verdict must be important or not_important."
NO_MAILBOX = MISSING
NO_MODEL = "No model is configured for mail triage."
NO_CLASSIFICATION = "The model did not answer with a valid classification."


# --- Reading helpers ------------------------------------------------------------------------


def _stored_mail(row: Any, current: ExtractedMail) -> ExtractedMail:
    """The stored header values, for a message that is gone since the poll read it."""
    return current.model_copy(update={
        "from_addr": current.from_addr or row["from_addr"],
        "from_name": current.from_name or row["from_name"],
        "subject": current.subject or (row["subject"] or ""),
    })


async def _item(engine: AsyncEngine, item_id: int) -> Any:
    """The item row an action works on, or None."""
    async with engine.connect() as connection:
        return (await connection.execute(text("""
            SELECT id, profile_id, uidvalidity, uid, state, attempts, important, action,
                   notification, job_id, subject, from_addr, from_name
            FROM mail_triage_items WHERE id = :id
        """), {"id": item_id})).mappings().first()


async def _item_or_fail(engine: AsyncEngine, item_id: int) -> Any:
    row = await _item(engine, item_id)
    if row is None:
        raise NotFound(NOT_FOUND_ITEM)
    return row


async def _profile_or_fail(engine: AsyncEngine, profile_id: int) -> Profile:
    profile = await store.get_profile(engine, profile_id)
    if profile is None:  # pragma: no cover - items cascade with their profile
        raise NotFound("That profile does not exist.")
    return profile


async def open_mailbox(state: Any, profile: Profile) -> mail.MailClient | None:
    """The profile's IMAP client, through the processor's own opener (injected client or saved)."""
    return await processor._open(state, profile)


# --- Correct (03 §3.9) ---------------------------------------------------------------------


async def correct(
    state: Any, item_id: int, verdict: UserVerdict, note: str | None = None, *,
    mark_unread: bool = False,
) -> None:
    """Record the person's verdict on a done item, optionally re-marking its message unread.

    ``verdict`` is ``important`` or ``not_important``. The note follows one rule: ``None`` keeps
    an earlier correction's note, non-blank text replaces it (clipped to the column's 500
    characters), and empty or whitespace-only text clears it. ``mark_unread`` acts only on a
    *dismissed* item Postmaster marked read (``action='marked_read'`` and not important), through
    the single ``-FLAGS \\Seen`` write of 03 §3.9.2. A ``corrected`` event is recorded without
    the note (only the verdict), so no mail text reaches the trail.
    """
    if verdict not in ("important", "not_important"):
        raise GuardError(BAD_VERDICT)
    row = await _item_or_fail(state.db, item_id)
    if mark_unread and (row["important"] or row["action"] != "marked_read"):
        raise GuardError(NOT_MARKED_READ)
    text = None if note is None else note.strip()
    await store.add_correction(
        state.db, item_id, verdict,
        text[:CORRECTION_NOTE_CHARS] if text else None,
        clear_note=text == "",
    )
    await store.add_event(state.db, int(row["profile_id"]), item_id, "corrected",
                          {"verdict": verdict})
    if mark_unread:
        await mark_unread_item(state, await _profile_or_fail(state.db, row["profile_id"]), row)


async def mark_unread(state: Any, item_id: int) -> None:
    """Re-mark one item's message unread (05 §5.1): only a dismissed, marked-read item.

    An item Postmaster marked read (``action='marked_read'``) that it did not judge important
    qualifies; anything else is refused, so an important message is never quietly un-read.
    """
    row = await _item_or_fail(state.db, item_id)
    if row["important"] or row["action"] != "marked_read":
        raise GuardError(NOT_MARKED_READ)
    await mark_unread_item(state, await _profile_or_fail(state.db, row["profile_id"]), row)


async def mark_unread_item(state: Any, profile: Profile, row: Any) -> None:
    """Send the one ``-FLAGS \\Seen`` of 06 §6.2 on this row's message and record it."""
    client = await _client(state, profile)
    uid, uidvalidity = int(row["uid"]), int(row["uidvalidity"])
    try:
        await client.mark_unseen(uid, uidvalidity)
    except mail.MailboxChanged:
        raise Unavailable(mail.MAILBOX_CHANGED) from None
    except LookupError as error:
        raise Unavailable(processor.safe_error(error)) from None
    await store.add_event(state.db, profile.id, int(row["id"]), "marked_unread", {"uid": uid})
    LOGGER.info("Mail triage marked a message unread", extra={
        "profile_id": profile.id, "item_id": int(row["id"]), "uid": uid})


async def _client(state: Any, profile: Profile) -> mail.MailClient:
    """The mailbox, or :class:`Unavailable` when the person has none to reach."""
    try:
        client = await open_mailbox(state, profile)
    except LookupError as error:
        raise Unavailable(processor.safe_error(error)) from None
    if client is None:
        raise Unavailable(NO_MAILBOX)
    return client


# --- Rerun (03 §3.10) ----------------------------------------------------------------------


async def rerun(state: Any, item_id: int) -> Decision:
    """Re-fetch and re-classify one item into a new, unapplied ``rerun`` decision (03 §3.10).

    Nothing acts: no ``STORE``, no alert. The profile's rules run first as in the pipeline; a
    ``not_important`` rule decides without the model, an ``important`` one asks it only for the
    alert text. An unreachable mailbox or a model that cannot answer raises
    :class:`Unavailable` and stores no decision, so a stored decision is always a real one.
    """
    row = await _item_or_fail(state.db, item_id)
    profile = await _profile_or_fail(state.db, row["profile_id"])
    client = await _client(state, profile)
    uid = int(row["uid"])
    try:
        raw = await client.fetch_raw(uid)
    except LookupError as error:
        raise Unavailable(processor.safe_error(error)) from None
    extracted = (_stored_mail(row, ExtractedMail()) if raw is None
                 else extract.extract(raw, profile.max_body_chars))

    decision, result, trail = await _decide(state, profile, extracted)
    if decision is None:
        raise Unavailable(NO_CLASSIFICATION)
    decision_id = await store.add_decision(state.db, item_id, decision, kind="rerun",
                                           applied=False)
    for kind, detail in trail:
        await store.add_event(state.db, profile.id, item_id, kind, detail)
    await store.add_event(state.db, profile.id, item_id, "rerun_requested", {
        "decision_id": decision_id, "kind": "rerun", "important": decision.important,
        "confidence": decision.confidence, "category": decision.category,
        "decided_by": decision.decided_by,
        "model": decision.model_name or getattr(result, "model_name", None)})
    stored = await store.get_decision(state.db, item_id, decision_id)
    if stored is None:  # pragma: no cover - just written in this call
        raise NotFound(NO_SUCH_DECISION)
    LOGGER.info("Mail triage re-ran a message", extra={
        "profile_id": profile.id, "item_id": item_id, "decision_id": decision_id})
    return stored


async def _decide(
    state: Any, profile: Profile, extracted: ExtractedMail,
) -> tuple[Classification | None, Any | None, list[tuple[str, dict[str, Any]]]]:
    """The decision for ``extracted`` and the trail of how it was reached (03 §3.4–3.5).

    The first matching rule decides. A ``not_important`` rule needs no model; an ``important``
    one asks the model only for its alert text and keeps the rule's verdict when the model
    cannot answer (a template alert is used instead); ``ask_model`` leaves the verdict to the
    model. The events are returned, not written, so a caller that stores no decision writes none.
    """
    events: list[tuple[str, dict[str, Any]]] = []
    hit = rules.evaluate(profile.rules, extracted) if profile.rules else None
    if hit is not None:
        index, then = hit
        events.append(("rule_matched", {"rule": index, "then": then}))
        reason = rules.match_reason(profile.rules[index])
        if then == "not_important":
            return Classification(
                important=False, confidence=processor.RULE_CONFIDENCE,
                category=processor.RULE_CATEGORY, reason=reason, notification="",
                decided_by=f"rule:{index}",
            ), None, events
        if then == "important":
            result = await _classify(state, profile, extracted)
            _model_event(events, result)
            alert = ""
            if result.classification is not None:
                alert = result.classification.notification
            if not alert.strip():
                template = await prompts.get(validate.UNCERTAIN_ALERT_KEY, state.db)
                alert = validate.render_alert(template, extracted)[:validate.NOTIFICATION_CHARS]
            decision = Classification(
                important=True, confidence=processor.RULE_CONFIDENCE,
                category=processor.RULE_CATEGORY, reason=reason, notification=alert,
                decided_by=f"rule:{index}",
                model_name=result.model_name,
            )
            return decision, result, events
        # ``ask_model``: the match is recorded and the model decides.

    result = await _classify(state, profile, extracted)
    _model_event(events, result)
    return result.classification, result, events


def _model_event(events: list[tuple[str, dict[str, Any]]], result: Any) -> None:
    """The ``model_called``/``model_invalid`` trail entries: ids and safe error codes only."""
    if result is None:
        return
    if result.model_role is not None or result.model_name is not None or result.latency_ms is not None:
        detail = {"role": result.model_role, "model": result.model_name,
                  "latency_ms": result.latency_ms}
        if result.error is not None:
            detail["error"] = result.error
        events.append(("model_called", detail))
    if result.raw_if_invalid is not None:
        events.append(("model_invalid", {"role": result.model_role, "error": result.error}))


async def _classify(state: Any, profile: Profile, extracted: ExtractedMail) -> Any:
    """One classifier call with the profile's latest corrections (03 §3.9)."""
    corrections = await processor._corrections(state.db, profile.id)
    return await classifier.classify(state, profile, extracted, corrections=corrections)


# --- Apply a stored decision (03 §3.6) -----------------------------------------------------


async def apply_decision(state: Any, item_id: int, decision: Decision) -> None:
    """Copy ``decision`` onto the item and act on it, honouring the profile's dry run.

    The item's decision fields become the stored decision's, the decision is marked applied and
    only then does the act step of 03 §3.6 run, through the processor's own path: a dry run
    writes and sends nothing, ``not_important`` marks the message read, ``important`` queues one
    alert. Every other stored decision of the item is left applied as it was. A failed act keeps
    the decision on the item and puts it in ``retry_wait`` for phase ``act`` (03 §3.7), so the
    worker's own retry finishes it.
    """
    row = await _item_or_fail(state.db, item_id)
    stored = await store.get_decision(state.db, item_id, decision.id)
    if stored is None:
        raise GuardError(NO_SUCH_DECISION)
    profile = await _profile_or_fail(state.db, row["profile_id"])
    # Open the mailbox before copying. If it cannot be had, the decision is still copied onto the
    # item (the person's choice is kept), then an act retry is scheduled below so the worker
    # finishes it once the mailbox is reachable; the caller hears it was not acted on yet.
    try:
        client: mail.MailClient | None = await _client(state, profile)
    except Unavailable:
        client = None
    await store.save_classification(state.db, item_id, stored, state="classified")
    await store.mark_decision_applied(state.db, item_id, decision.id)
    await store.add_event(state.db, profile.id, item_id, "classified", {
        "decision_id": decision.id, "applied": True, "important": stored.important,
        "confidence": stored.confidence, "category": stored.category,
        "decided_by": stored.decided_by, "model": stored.model_name})

    live = await _item(state.db, item_id)
    if live is None:  # pragma: no cover
        return
    if client is None:
        # ``processor._act`` verifies the folder on its dry-run and dismissal paths, but its
        # important path queues the alert without a client. A missing mailbox must never let an
        # important decision slip through, so the act retry is scheduled here for every branch.
        await _schedule_act_retry(state, item_id, profile, live, mail.MISSING)
        raise Unavailable(NO_MAILBOX)
    try:
        await processor._act(state, state.db, client, profile, live)
    except processor._Retry as failure:
        await _schedule_act_retry(state, item_id, profile, live, failure.message,
                                  phase=failure.phase)
        raise Unavailable(failure.message) from None
    LOGGER.info("Mail triage applied a stored decision", extra={
        "profile_id": profile.id, "item_id": item_id, "decision_id": decision.id})


async def _schedule_act_retry(state: Any, item_id: int, profile: Profile, live: Any, error: str, *,
                              phase: str = "act") -> None:
    """Put an applied decision that could not act into ``retry_wait`` for the worker (03 §3.7)."""
    await store.schedule_retry(state.db, item_id, phase, _retry_due(profile), error)
    await store.add_event(state.db, profile.id, item_id, "retry_scheduled", {
        "attempt": int(live["attempts"] or 0), "max_attempts": profile.max_attempts,
        "phase": phase, "error": error})


def _retry_due(profile: Profile) -> datetime:
    """When the worker should retry an act that failed here (03 §3.7)."""
    return datetime.now(UTC) + timedelta(seconds=profile.retry_seconds)


# --- Retry (03 §3.7) -----------------------------------------------------------------------


async def retry(state: Any, item_id: int) -> None:
    """Put one ``deferred`` or ``retry_wait`` item back in ``new`` with a fresh budget (03 §3.7).

    Anything else is refused: a ``new`` or ``processing`` item is already the worker's, and a
    ``done`` or ``skipped`` item needs a re-run or an apply, not a retry.
    """
    row = await _item_or_fail(state.db, item_id)
    if row["state"] not in ("deferred", "retry_wait"):
        raise GuardError(NOT_RETRYABLE)
    if not await store.reset_item(state.db, item_id):
        raise GuardError(NOT_RETRYABLE)
    await store.add_event(state.db, int(row["profile_id"]), item_id, "retry_scheduled", {
        "attempt": 0, "retried": True})
    LOGGER.info("Mail triage retried an item on request", extra={
        "profile_id": int(row["profile_id"]), "item_id": item_id})


# --- Test classify (05 §5.1) ---------------------------------------------------------------


async def test_classify(
    state: Any, profile: Profile, *, uid: int | None = None, raw: Any = None,
) -> TestResult:
    """Classify one message for the profile's criteria without touching the mailbox or the DB.

    ``uid`` fetches the message with ``BODY.PEEK[]`` (never setting ``\\Seen``); ``raw`` is
    ``{from, subject, body}``. No item row, decision or event is written, no job is queued and
    nothing is mailed; the answer is the validated classification and the model that gave it.
    """
    extracted = await _test_mail(state, profile, uid=uid, raw=raw)
    corrections = await processor._corrections(state.db, profile.id)
    result = await classifier.classify(state, profile, extracted, corrections=corrections)
    if result.classification is None:
        raise Unavailable(_model_error(result.error))
    LOGGER.info("Mail triage classified a test message", extra={
        "profile_id": profile.id, "model": result.model_name})
    return TestResult(
        classification=result.classification, model_role=result.model_role,
        model_name=result.model_name, latency_ms=result.latency_ms,
        tokens_in=result.tokens_in, tokens_out=result.tokens_out,
    )


async def _test_mail(
    state: Any, profile: Profile, *, uid: int | None = None, raw: Any = None,
) -> ExtractedMail:
    """The message to classify: the named UID read with a PEEK, or the raw text as given."""
    if uid is not None:
        client = await _client(state, profile)
        try:
            source = await client.fetch_raw(int(uid))
        except LookupError as error:
            raise Unavailable(processor.safe_error(error)) from None
        if source is None:
            raise Unavailable("That message is not in the mailbox.")
        return extract.extract(source, profile.max_body_chars)
    if not isinstance(raw, dict) or not (raw.get("from") or raw.get("body") or raw.get("subject")):
        raise GuardError("Name a message UID or raw text to test.")
    sender, from_addr = store._address(raw.get("from"))
    body = str(raw.get("body") or "")
    return ExtractedMail(
        from_addr=from_addr, from_name=sender, subject=str(raw.get("subject") or ""),
        text=body[:profile.max_body_chars], body_source="text_plain" if body.strip() else "none",
    )


def _model_error(reason: str | None) -> str:
    """The classifier's failure in words for the console; the raw reason is not repeated."""
    if reason in ("no_endpoint", "no_client"):
        return NO_MODEL
    return NO_CLASSIFICATION


__all__ = [
    "GuardError",
    "NotFound",
    "ServiceError",
    "Unavailable",
    "apply_decision",
    "correct",
    "mark_unread",
    "open_mailbox",
    "rerun",
    "retry",
    "test_classify",
]
