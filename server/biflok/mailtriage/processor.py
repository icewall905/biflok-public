"""One queued message through claim, extract, rules, classify, act and notify (MT-14, 03 §3.2–3.7).

:func:`process` is the state machine of 03 §3.2–3.6 for one ``mail_triage_items`` row:

- **claim** the row (``store.claim``, the statement of 03 §3.2); a row someone else holds is left.
- **fetch** the whole message with ``BODY.PEEK[]`` (above the 25 MB cap only its header and the
  start of its body, 03 §3.3.1); a message that vanished is ``skipped``
  (``message_gone``), one another client read is ``skipped`` (``already_read``) when the profile
  asks to skip read mail. Neither reaches the model.
- **extract** the text and the link hosts, store them, and fetch the pictures when the profile
  wants them (a picture failure never fails the message).
- **rules** run before the model (03 §3.4): the first match decides, ``important`` still asks the
  model only for the alert text, ``not_important`` asks it nothing, ``ask_model`` goes on.
- **classify** through ``classifier.classify`` (the role chain of MT-11) and store the decision.
- **act** (03 §3.6): a dry run only records; ``not_important`` is marked read; ``important``
  queues one alert and is marked read only after the alert was delivered, through
  :func:`refresh_alerts` when ``mark_important_read`` is on (default, n8n parity). A failed
  attempt is retried with ``retry_phase`` so an act or notify retry never classifies again
  (03 §3.7); after ``max_attempts`` the item is ``deferred``, stays unread and the person hears
  once through a ``failure`` alert.

Every IMAP write is the single ``UID STORE <uid> +FLAGS.SILENT (\\Seen)`` of
``mail.MailClient.mark_seen``, after the folder's UIDVALIDITY was re-checked. No other command is
sent, and no mail text ever reaches the log or an event detail (06 §6.1, §6.4).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import mail
from ..hive import prompts
from . import classifier, extract, images, notifier, rules, store, validate
from .models import (
    EXCERPT_CHARS,
    Action,
    Classification,
    ExtractedMail,
    Profile,
    RetryPhase,
    SkipReason,
)

LOGGER = logging.getLogger(__name__)

# 03 §3.4: what a rule hit stores besides the canned reason ``rules.match_reason`` gives.
RULE_CATEGORY = "other"
RULE_CONFIDENCE = 1.0
# 04 §4.7: one "needs manual review" alert per message, rendered from the registry template.
FAILURE_KEY = "mailtriage.failure_alert"
# 03 §3.6: default true (n8n parity): an important message is left unread until its alert went out.
MARK_IMPORTANT_READ_DEFAULT = True


class _Retry(Exception):
    """A failed step that must be retried in the phase that failed (03 §3.7)."""

    def __init__(self, phase: RetryPhase, message: str) -> None:
        super().__init__(message)
        self.phase = phase
        self.message = message


# --- Reading one item ---------------------------------------------------------------------------


async def _read(engine: AsyncEngine, item_id: int) -> Any:
    """The item's row, as one step needs it."""
    async with engine.connect() as connection:
        return (await connection.execute(text("""
            SELECT id, profile_id, uidvalidity, uid, state, attempts, retry_phase, important,
                   notification, subject, from_addr, from_name, job_id, action
            FROM mail_triage_items WHERE id = :id
        """), {"id": item_id})).mappings().first()


async def _event(engine: AsyncEngine, profile_id: int, item_id: int | None, kind: str,
                 detail: dict[str, Any] | None = None) -> None:
    await store.add_event(engine, profile_id, item_id, kind, detail or {})


def safe_error(error: BaseException) -> str:
    """The user-safe words ``mail.py`` gives for an IMAP refusal, or a neutral line."""
    if isinstance(error, LookupError) and str(error):
        return str(error)
    return "Biflok could not finish this message; it will try again."


async def _open(state: Any, profile: Profile) -> mail.MailClient | None:
    """The profile's IMAP client: an explicitly injected one, or the account's saved mailbox.

    The account is read through :func:`mail.account_by_id` with ``state.secret_box``, so the
    password never leaves ``SecretBox``. ``None`` means this person has no usable mailbox to
    work with; the attempt waits rather than being reported against the message.
    """
    injected = getattr(state, "mail_client", None)
    if injected is None:
        injected = getattr(state, "mailbox", None)
    if injected is not None:
        if isinstance(injected, mail.MailClient):
            return injected
        opened = injected() if callable(injected) else injected
        if hasattr(opened, "__await__"):
            opened = await opened
        return opened
    if profile.account_id is None:
        return None
    box = getattr(state, "secret_box", None)
    account = await mail.account_by_id(state.db, box, profile.account_id)
    # The profile's chosen folder is the one this pipeline reads and flags.
    return mail.MailClient(account._replace(folder=profile.folder))


async def _corrections(engine: AsyncEngine, profile_id: int) -> list[dict[str, Any]]:
    """The owner's latest verdicts for the few-shot block (03 §3.9)."""
    try:
        return await store.recent_corrections(engine, profile_id)
    except Exception:
        LOGGER.warning("Mail triage could not read corrections", exc_info=True,
                       extra={"profile_id": profile_id})
        return []


# --- The state machine (03 §3.2–3.7) -----------------------------------------------------------


async def process(state: Any, item_id: int) -> None:
    """Move one item through the pipeline until it is done, skipped, waiting or deferred."""
    engine: AsyncEngine = state.db
    if not await store.claim(engine, item_id):
        return
    item = await _read(engine, item_id)
    if item is None:  # pragma: no cover - claimed in this transaction a moment ago
        return
    profile = await store.get_profile(engine, item["profile_id"])
    if profile is None:  # pragma: no cover - the profile cascades with its items
        return
    attempts = int(item["attempts"] or 0)
    phase = item["retry_phase"]
    await _event(engine, profile.id, item_id, "claimed", {"attempt": attempts, "phase": phase})
    LOGGER.info("Mail triage claimed an item", extra={
        "profile_id": profile.id, "item_id": item_id, "uid": item["uid"], "phase": phase})

    try:
        if phase == "notify":
            # The decision and alert were already established; queue the alert again (the
            # notifier's idempotency key returns the job if the first try actually stored it).
            await _act(state, engine, None, profile, item)
            return
        client = await _open(state, profile)
        if client is None:
            raise _Retry(phase if phase in ("act", "classify") else "classify", mail.MISSING)
        if phase == "act":
            # The decision is sound; only acting on it failed last time (03 §3.6).
            await _act(state, engine, client, profile, item)
            return
        await _attempt(state, engine, client, profile, item)
    except _Retry as failure:
        LOGGER.warning("Mail triage could not process an item", extra={
            "profile_id": profile.id, "item_id": item_id, "uid": item["uid"],
            "phase": failure.phase, "error": failure.message})
        await _failed(state, engine, profile, item_id, item, failure.phase, failure.message)
    except Exception as error:  # noqa: BLE001 - every failure is a recorded attempt failure
        message = safe_error(error)
        retry_phase: RetryPhase = phase if phase in ("classify", "act", "notify") else "classify"
        LOGGER.warning("Mail triage could not process an item", extra={
            "profile_id": profile.id, "item_id": item_id, "uid": item["uid"],
            "phase": retry_phase, "error": message, "kind": type(error).__name__})
        await _failed(state, engine, profile, item_id, item, retry_phase, message)


async def _attempt(state: Any, engine: AsyncEngine, client: mail.MailClient, profile: Profile,
                   item: Any) -> None:
    """Fetch → extract → (pictures) → rules → classify → act for one claimed item."""
    item_id, uid = int(item["id"]), int(item["uid"])
    raw = await client.fetch_raw(uid)
    if raw is None:
        await _skip(engine, profile, item_id, "message_gone", uid)
        return
    if profile.skip_if_read:
        flags = await client.flags(uid)
        if flags is None:
            await _skip(engine, profile, item_id, "message_gone", uid)
            return
        if mail.SEEN.casefold() in flags:
            await _skip(engine, profile, item_id, "already_read", uid)
            return

    extracted = extract.extract(raw, profile.max_body_chars)
    image_urls: list[str] = []
    summary: dict[str, Any] = {}
    if profile.fetch_images:
        image_urls, summary = await _pictures(state, profile, extracted)
    await store.save_extract(engine, item_id, extracted,
                             images=summary if profile.fetch_images else None)
    await _event(engine, profile.id, item_id, "extracted", {
        "body_source": extracted.body_source,
        "link_hosts": len(extracted.link_hosts),
        "images": len(summary.get("sent", [])),
        "image_skips": sum(summary.get("skipped", {}).values()),
        # Above the 25 MB cap only the header and the start of the body were read (03 §3.3.1).
        "clipped": isinstance(raw, mail.ClippedMessage),
    })

    decision, failure = await _decide(state, engine, profile, item_id, extracted, image_urls)
    if decision is None:
        raise _Retry("classify", failure or _model_error(None))
    live = await _read(engine, item_id)
    if live is None:  # pragma: no cover
        return
    await _act(state, engine, client, profile, live)


async def _skip(engine: AsyncEngine, profile: Profile, item_id: int, reason: SkipReason,
                uid: int) -> None:
    """Finish an item that needs no decision (03 §3.3.2–3.3.3); no model call, no write."""
    await store.skip(engine, item_id, reason)
    await _event(engine, profile.id, item_id, "skipped", {"reason": reason})
    LOGGER.info("Mail triage skipped an item", extra={
        "profile_id": profile.id, "item_id": item_id, "uid": uid, "reason": reason})


async def _pictures(state: Any, profile: Profile,
                    extracted: ExtractedMail) -> tuple[list[str], dict[str, Any]]:
    """The pictures worth sending, as ``(data urls for the model, item summary)``.

    A candidate or fetch failure never fails the item: the summary records what was skipped.
    """
    http = getattr(state, "http_client", None) or getattr(state, "client", None)
    try:
        found = images.candidates(extracted.html, extracted.to)
    except Exception:  # noqa: BLE001 - pictures never fail the message (03 §3.3.7)
        LOGGER.info("Mail triage could not inspect pictures", extra={"profile_id": profile.id})
        return [], {"sent": [], "skipped": {"fetch_failed": 1}}
    skipped = dict(getattr(found, "skipped", {}) or {})
    if not found:
        return [], {"sent": [], "skipped": skipped}
    if http is None:
        skipped["fetch_failed"] = skipped.get("fetch_failed", 0) + len(found)
        return [], {"sent": [], "skipped": skipped}
    try:
        parts, summary, _ = await images.fetch_images(http, found, recipient=extracted.to)
    except Exception:  # noqa: BLE001 - pictures never fail the message (03 §3.3.7)
        LOGGER.info("Mail triage could not fetch pictures", extra={
            "profile_id": profile.id, "candidates": len(found)})
        skipped["fetch_failed"] = skipped.get("fetch_failed", 0) + len(found)
        return [], {"sent": [], "skipped": skipped}
    for reason, count in (summary.get("skipped") or {}).items():
        skipped[reason] = skipped.get(reason, 0) + int(count)
    urls: list[str] = []
    for part in parts or []:
        url = part if isinstance(part, str) else getattr(part, "url", None)
        if url:
            urls.append(str(url))
    return urls, {"sent": list(summary.get("sent") or []), "skipped": skipped}


# --- Rules and classify (03 §3.4–3.5) -----------------------------------------------------------


async def _decide(state: Any, engine: AsyncEngine, profile: Profile, item_id: int,
                  extracted: ExtractedMail,
                  image_urls: list[str]) -> tuple[Classification | None, str | None]:
    """The stored decision, or no decision and the safe reason the attempt is retried with."""
    hit = rules.evaluate(profile.rules, extracted) if profile.rules else None
    if hit is not None:
        index, then = hit
        await _event(engine, profile.id, item_id, "rule_matched", {"rule": index, "then": then})
        reason = rules.match_reason(profile.rules[index])
        if then == "not_important":
            decision = Classification(
                important=False, confidence=RULE_CONFIDENCE, category=RULE_CATEGORY, reason=reason,
                notification="", decided_by=f"rule:{index}")
            await _store(engine, profile, item_id, decision, None, None)
            return decision, None
        if then == "important":
            # Only the alert text is wanted from the model; a failure keeps the rule's verdict.
            result = await _ask(state, engine, profile, extracted, image_urls)
            await _model_events(engine, profile.id, item_id, result)
            alert = ""
            if result.classification is not None and result.classification.notification.strip():
                alert = result.classification.notification
            else:
                template = await prompts.get(validate.UNCERTAIN_ALERT_KEY, engine)
                alert = validate.render_alert(template, extracted)[:validate.NOTIFICATION_CHARS]
            decision = Classification(
                important=True, confidence=RULE_CONFIDENCE, category=RULE_CATEGORY, reason=reason,
                notification=alert, decided_by=f"rule:{index}", model_name=result.model_name)
            await _store(engine, profile, item_id, decision, result, _raw_important(result))
            return decision, None
        # ``ask_model``: the match's event is recorded and the model decides.

    result = await _ask(state, engine, profile, extracted, image_urls)
    await _model_events(engine, profile.id, item_id, result)
    if result.classification is None:
        await _record_model_failure(engine, item_id, result)
        return None, _model_error(result.error)
    decision = result.classification
    await _store(engine, profile, item_id, decision, result, _raw_important(result))
    return decision, None


async def _ask(state: Any, engine: AsyncEngine, profile: Profile, extracted: ExtractedMail,
               image_urls: list[str]) -> Any:
    corrections = await _corrections(engine, profile.id)
    return await classifier.classify(state, profile, extracted, images=image_urls,
                                     corrections=corrections)


def _raw_important(result: Any | None) -> bool | None:
    """The model's own verdict before code-side safeguards, when it gave one."""
    if result is None or result.classification is None:
        return None
    classification = result.classification
    return False if classification.upgraded else classification.important


def _model_error(reason: str | None) -> str:
    """The classifier's failure in words for the person; the raw reason is logged only."""
    if reason in ("no_endpoint", "no_client"):
        return "No model is configured for mail triage."
    return "The model did not answer with a valid classification."


async def _model_events(engine: AsyncEngine, profile_id: int, item_id: int, result: Any) -> None:
    """The ``model_called``/``model_invalid`` trail entries, ids and safe codes only."""
    if result is None:
        return
    called = (result.model_role is not None or result.model_name is not None
              or result.latency_ms is not None)
    if called:
        detail = {
            "role": result.model_role,
            "model": result.model_name,
            "latency_ms": result.latency_ms,
        }
        if result.error is not None:
            detail["error"] = result.error
        await _event(engine, profile_id, item_id, "model_called", detail)
    if result.raw_if_invalid is not None:
        await _event(engine, profile_id, item_id, "model_invalid",
                     {"role": result.model_role, "error": result.error})


async def _record_model_failure(engine: AsyncEngine, item_id: int, result: Any) -> None:
    """Keep an invalid answer's clipped raw text and the failing model's ids for debugging."""
    async with engine.begin() as connection:
        raw = result.raw_if_invalid
        await connection.execute(text("""
            UPDATE mail_triage_items SET
                model_role = coalesce(:model_role, model_role),
                model_name = coalesce(:model_name, model_name),
                latency_ms = coalesce(:latency_ms, latency_ms),
                tokens_in = coalesce(:tokens_in, tokens_in),
                tokens_out = coalesce(:tokens_out, tokens_out),
                model_raw = coalesce(CAST(:model_raw AS text), model_raw),
                updated_at = now()
            WHERE id = :id
        """), {
            "id": item_id,
            "model_role": getattr(result, "model_role", None),
            "model_name": getattr(result, "model_name", None),
            "latency_ms": getattr(result, "latency_ms", None),
            "tokens_in": getattr(result, "tokens_in", None),
            "tokens_out": getattr(result, "tokens_out", None),
            "model_raw": raw[:EXCERPT_CHARS] if raw is not None else None,
        })


async def _store(engine: AsyncEngine, profile: Profile, item_id: int, decision: Classification,
                 result: Any | None, model_important: bool | None) -> None:
    """Store the decision on the item and in its history, with the events of 03 §3.5/3.8."""
    await store.save_classification(
        engine, item_id, decision,
        model_important=model_important,
        model_role=getattr(result, "model_role", None),
        latency_ms=getattr(result, "latency_ms", None),
        tokens_in=getattr(result, "tokens_in", None),
        tokens_out=getattr(result, "tokens_out", None),
        model_raw=getattr(result, "raw_if_invalid", None),
    )
    await store.add_decision(engine, item_id, decision, kind="initial", applied=True)
    await _event(engine, profile.id, item_id, "classified", {
        "important": decision.important, "confidence": decision.confidence,
        "category": decision.category, "decided_by": decision.decided_by,
        "model": decision.model_name or getattr(result, "model_name", None)})
    if decision.upgraded:
        await _event(engine, profile.id, item_id, "upgraded", {
            "confidence": decision.confidence, "threshold": profile.uncertain_threshold})


# --- Act (03 §3.6) -------------------------------------------------------------------------------


def mark_important_read(profile: Profile) -> bool:
    """Whether an important message is marked read once its alert went out (default true)."""
    return bool(getattr(profile, "mark_important_read", MARK_IMPORTANT_READ_DEFAULT))


async def _act(state: Any, engine: AsyncEngine, client: mail.MailClient | None,
               profile: Profile, item: Any) -> None:
    """Do what the item's decision asks (03 §3.6).

    The decision is already stored; a refused STORE or failed queue raises :class:`_Retry`
    with ``phase='act'`` or ``'notify'`` so the retry never classifies the message again.
    An important message is never stored here: :func:`refresh_alerts` marks it read once its
    alert job was delivered on at least one channel and ``mark_important_read`` is on.
    """
    item_id = int(item["id"])
    uid = int(item["uid"])
    uidvalidity = int(item["uidvalidity"])
    if profile.dry_run:
        if client is None:
            raise _Retry("act", mail.MISSING)
        await _verify_folder(engine, client, profile, item_id, uid, uidvalidity)
        if await _was_skipped(engine, item_id):
            return
        await _finish(engine, profile, item_id, "dry_run", {"important": bool(item["important"])})
        return
    if not item["important"]:
        if client is None:
            raise _Retry("act", mail.MISSING)
        await _verify_folder(engine, client, profile, item_id, uid, uidvalidity)
        if await _was_skipped(engine, item_id):
            return
        try:
            await client.mark_seen(uid, uidvalidity)
        except mail.MailboxChanged:
            await _skip(engine, profile, item_id, "uidvalidity_changed", uid)
            return
        except Exception as error:
            raise _Retry("act", safe_error(error)) from error
        await _finish(engine, profile, item_id, "marked_read", {"uid": uid})
        return

    # Important: verify the folder, queue one idempotent alert and leave the message unread.
    if client is not None:
        await _verify_folder(engine, client, profile, item_id, uid, uidvalidity)
        if await _was_skipped(engine, item_id):
            return
    text_value = item["notification"] or ""
    try:
        job_id = await notifier.queue_alert(
            engine, profile.person_key, (profile.id, uidvalidity, uid), text_value,
            purpose="alert")
    except Exception as error:
        raise _Retry("notify", safe_error(error)) from error
    try:
        await store.save_action(engine, item_id, "none", job_id=job_id)
        await _clear_retry(engine, item_id)
    except Exception as error:
        raise _Retry("notify", safe_error(error)) from error
    LOGGER.info("Mail triage queued an alert", extra={
        "profile_id": profile.id, "item_id": item_id, "job_id": job_id})


async def _verify_folder(engine: AsyncEngine, client: mail.MailClient, profile: Profile,
                         item_id: int, uid: int, uidvalidity: int) -> None:
    """Re-check UIDVALIDITY before any step of act; a changed folder skips the item."""
    try:
        current, _ = await client.status()
    except Exception as error:
        raise _Retry("act", safe_error(error)) from error
    if int(current) != uidvalidity:
        await _skip(engine, profile, item_id, "uidvalidity_changed", uid)


async def _was_skipped(engine: AsyncEngine, item_id: int) -> bool:
    """Whether the act step found the folder changed and already skipped the item."""
    async with engine.connect() as connection:
        state = await connection.scalar(
            text("SELECT state FROM mail_triage_items WHERE id = :id"), {"id": item_id})
    return state == "skipped"


async def _finish(engine: AsyncEngine, profile: Profile, item_id: int, action: Action,
                  detail: dict[str, Any] | None = None) -> None:
    try:
        await store.save_action(engine, item_id, action)
        await _clear_retry(engine, item_id)
    except Exception as error:
        raise _Retry("act", safe_error(error)) from error
    if action == "marked_read":
        await _event(engine, profile.id, item_id, "marked_read", detail or {})
    LOGGER.info("Mail triage finished an item", extra={
        "profile_id": profile.id, "item_id": item_id, "action": action})


async def _clear_retry(engine: AsyncEngine, item_id: int) -> None:
    """A finished item no longer carries a retry phase or due time."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_items SET retry_phase = NULL, retry_at = NULL WHERE id = :id
        """), {"id": item_id})


# --- Retry and defer (03 §3.7) -------------------------------------------------------------------


async def _failed(state: Any, engine: AsyncEngine, profile: Profile, item_id: int, item: Any,
                  phase: RetryPhase, error: str | None) -> None:
    """Wait for another attempt, or give up and tell the person once (03 §3.7)."""
    attempts = int(item["attempts"] or 0) if item is not None else 0
    if attempts < profile.max_attempts:
        due = datetime.now(UTC) + timedelta(seconds=profile.retry_seconds)
        await store.schedule_retry(engine, item_id, phase, due, error)
        await _event(engine, profile.id, item_id, "retry_scheduled", {
            "attempt": attempts, "max_attempts": profile.max_attempts, "phase": phase,
            "retry_at": due.isoformat(), "error": error})
        LOGGER.info("Mail triage will retry an item", extra={
            "profile_id": profile.id, "item_id": item_id, "attempt": attempts, "phase": phase})
        return
    await store.defer(engine, item_id, error)
    await _clear_retry(engine, item_id)
    await _event(engine, profile.id, item_id, "deferred", {"attempts": attempts, "error": error})
    await _failure_alert(engine, profile, item, attempts)
    LOGGER.info("Mail triage deferred an item", extra={
        "profile_id": profile.id, "item_id": item_id, "attempts": attempts})


async def _failure_alert(engine: AsyncEngine, profile: Profile, item: Any,
                         attempts: int) -> None:
    """One "needs manual review" alert per message (04 §4.7); its own failure never fails the item."""
    if item is None:  # pragma: no cover
        return
    message = ExtractedMail(subject=item["subject"] or "", from_addr=item["from_addr"],
                            from_name=item["from_name"])
    try:
        template = await prompts.get(FAILURE_KEY, engine)
        text_value = validate.render_alert(template, message).replace("{attempts}", str(attempts))
        await notifier.queue_alert(
            engine, profile.person_key,
            (profile.id, int(item["uidvalidity"]), int(item["uid"])),
            text_value, purpose="failure")
    except Exception:
        LOGGER.warning("Mail triage could not queue a failure alert", exc_info=True,
                       extra={"profile_id": profile.id, "item_id": int(item["id"])})


# --- Alert delivery (03 §3.6) --------------------------------------------------------------------


def _detail(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


async def refresh_alerts(state: Any) -> None:
    """Settle alerted items from their job's delivery result (03 §3.6).

    An item whose alert job is still pending (including a ``failed`` notify that notify will
    still retry) gets its per-channel detail refreshed and stays ``action='none'``. A job a
    channel confirmed (``sent``) sets ``action='notified'`` and, with ``mark_important_read``
    on and the profile still live (enabled, not a dry run), marks its message read exactly
    once; an ``uncertain`` delivery is ``notified`` too but the message stays unread, because
    nobody confirmed the person saw it. Every channel refused on the last attempt — or a
    cancelled job — sets ``action='notified_failed'`` and the message stays unread, as it does
    when the job was purged (``job_id`` became NULL). A mark-read that failed for a transient
    reason is retried on later passes, ``retry_seconds`` apart, up to ``max_attempts`` times.
    Items whose action already settled are left untouched.
    """
    engine: AsyncEngine = state.db
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, profile_id, uid, uidvalidity, action, job_id, notify_detail
            FROM mail_triage_items
            WHERE state = 'done' AND action = 'none'
            ORDER BY id
        """))).mappings().all()
    for row in rows:
        if row["job_id"] is None:
            await _orphaned(engine, row)
            continue
        try:
            status = await notifier.alert_status(engine, int(row["job_id"]))
        except LookupError:
            await _orphaned(engine, row)
            continue
        except Exception as error:  # noqa: BLE001 - one unreadable job never stops the pass
            LOGGER.info("Mail triage could not read an alert job", extra={
                "item_id": row["id"], "job_id": row["job_id"], "error": type(error).__name__})
            continue
        previous = dict(row["notify_detail"] or {})
        detail = dict(status.detail or {})
        for key in READ_RETRY_KEYS:
            if key in previous:
                detail[key] = previous[key]
        async with engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET notify_detail = CAST(:detail AS jsonb),
                    updated_at = now()
                WHERE id = :id
            """), {"id": int(row["id"]), "detail": _detail(detail)})
        if status.state == "pending":
            continue
        profile = await store.get_profile(engine, int(row["profile_id"]))
        if profile is None:  # pragma: no cover - cascades with its items
            continue
        await _settle(state, engine, profile, row, status, detail)


# The notify_detail keys that carry a pending mark-read retry across refresh passes.
READ_RETRY_KEYS = ("read_attempts", "read_retry_at")
ORPHANED_ERROR = "The alert job no longer exists, so its delivery is unknown."


async def _orphaned(engine: AsyncEngine, row: Any) -> None:
    """Settle an item whose alert job was purged: delivery unknown, the message stays unread."""
    item_id = int(row["id"])
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_items SET action = 'notified_failed', updated_at = now()
            WHERE id = :id AND action = 'none'
        """), {"id": item_id})
    await _event(engine, int(row["profile_id"]), item_id, "notify_failed", {
        "job_id": None, "error": ORPHANED_ERROR})
    LOGGER.info("Mail triage settled an alert whose job is gone", extra={"item_id": item_id})


def _due_again(detail: dict[str, Any]) -> bool:
    """Whether a mark-read retry, if one is waiting, has reached its time."""
    value = detail.get("read_retry_at")
    if not value:
        return True
    try:
        due = datetime.fromisoformat(str(value))
    except ValueError:
        return True
    return due <= datetime.now(UTC)


async def _settle(state: Any, engine: AsyncEngine, profile: Profile, row: Any,
                  status: Any, detail: dict[str, Any] | None = None) -> None:
    """Set one alerted item's final action from its job's ``AlertStatus``."""
    item_id = int(row["id"])
    detail = dict(detail or {})
    action: Action = "notified" if status.state == "delivered" else "notified_failed"
    if row["action"] == action:
        return
    if action == "notified":
        confirmed = bool(getattr(status, "confirmed", status.notify_status == "sent"))
        wants_read = (mark_important_read(profile) and confirmed and profile.enabled
                      and not profile.dry_run)
        read = False
        if wants_read:
            if not _due_again(detail):
                return
            outcome = await _mark_read(state, profile, row)
            if outcome == "retry":
                attempts = int(detail.get("read_attempts") or 0) + 1
                if attempts < profile.max_attempts:
                    due = datetime.now(UTC) + timedelta(seconds=profile.retry_seconds)
                    detail.update(read_attempts=attempts, read_retry_at=due.isoformat())
                    async with engine.begin() as connection:
                        await connection.execute(text("""
                            UPDATE mail_triage_items SET notify_detail = CAST(:detail AS jsonb),
                                updated_at = now()
                            WHERE id = :id
                        """), {"id": item_id, "detail": _detail(detail)})
                    await _event(engine, profile.id, item_id, "retry_scheduled", {
                        "attempt": attempts, "max_attempts": profile.max_attempts,
                        "phase": "act", "step": "mark_read", "retry_at": due.isoformat()})
                    return
            read = outcome == "read"
        await _event(engine, profile.id, item_id, "notified", {
            "job_id": status.job_id, "delivered": True, "confirmed": confirmed, "read": read})
    else:
        await _event(engine, profile.id, item_id, "notify_failed", {
            "job_id": status.job_id, "job_status": status.job_status,
            "outcome": status.notify_status, "error": status.error})
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_items SET action = :action, updated_at = now() WHERE id = :id
        """), {"action": action, "id": item_id})
    LOGGER.info("Mail triage settled an alert", extra={
        "item_id": item_id, "action": action, "job_id": status.job_id})


async def _mark_read(state: Any, profile: Profile, row: Any) -> str:
    """Mark one delivered alert's message read, after the same UIDVALIDITY check as act.

    ``read`` when the flag was stored; ``unread`` when it never can be (no mailbox, or the
    folder changed); ``retry`` when the mailbox failed for a reason worth trying again.
    """
    try:
        client = await _open(state, profile)
    except Exception as error:  # noqa: BLE001 - the alert is delivered; the item keeps going
        LOGGER.warning("Mail triage could not open the mailbox to mark a message read",
                       extra={"item_id": row["id"], "error": safe_error(error)})
        return "retry"
    if client is None:
        return "unread"
    try:
        await client.mark_seen(int(row["uid"]), int(row["uidvalidity"]))
    except mail.MailboxChanged:
        LOGGER.info("Mail triage alert delivered; the folder changed, the message stays unread",
                    extra={"item_id": row["id"]})
        return "unread"
    except Exception as error:  # noqa: BLE001 - tried again on a later pass
        LOGGER.info("Mail triage alert delivered but the message is still unread", extra={
            "item_id": row["id"], "error": safe_error(error)})
        return "retry"
    return "read"


__all__ = ["MARK_IMPORTANT_READ_DEFAULT", "mark_important_read", "process", "refresh_alerts",
           "safe_error"]
