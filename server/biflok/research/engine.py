"""Durable deep-research report orchestrator and state machine."""

from __future__ import annotations

from datetime import datetime
import json
import logging
from typing import Any

from sqlalchemy import text

from ..hive import events
from ..llm import ModelError
from . import depth as depth_module
from . import stages
from .stages import (
    BudgetExhausted, Claim, Draft, Fetched, Note, Plan, ResearchBudget, SourceNote,
)

LOGGER = logging.getLogger("biflok.research.engine")
TERMINAL = frozenset({"done", "partial", "failed", "cancelled"})
ACTIVE = ("queued", "planning", "gathering", "writing", "verifying")
CANCELLABLE = frozenset({"queued", "planning", "gathering"})
LEASE_SECONDS = 120


def _decode_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return default
    return value


def _decode_report(row: Any) -> dict[str, Any]:
    data = dict(row)
    data["plan"] = _decode_json(data.get("plan"), None)
    data["stats"] = _decode_json(data.get("stats"), {})
    return data


def _decode_source(row: Any) -> dict[str, Any]:
    data = dict(row)
    data["notes"] = _decode_json(data.get("notes"), [])
    return data


def _source_note(row: dict[str, Any]) -> SourceNote:
    notes: list[Note] = []
    raw_notes = row.get("notes")
    if isinstance(raw_notes, list):
        for item in raw_notes:
            if not isinstance(item, dict):
                continue
            claim, quote = item.get("claim"), item.get("quote")
            if isinstance(claim, str) and isinstance(quote, str):
                notes.append(Note(claim=claim, quote=quote))
    fetched_at = row.get("fetched_at")
    if isinstance(fetched_at, str):
        try:
            fetched_at = datetime.fromisoformat(fetched_at)
        except ValueError:
            fetched_at = datetime.now().astimezone()
    return SourceNote(
        url=str(row.get("url") or ""),
        title=str(row.get("title") or ""),
        fetched_at=fetched_at,
        notes=notes,
        n=int(row["n"]) if row.get("n") is not None else None,
    )


def _plan_from_report(report: dict[str, Any]) -> Plan | None:
    data = report.get("plan")
    if not isinstance(data, dict):
        return None
    queries = [str(item) for item in data.get("queries", []) if isinstance(item, str) and item.strip()]
    sub_questions = [
        str(item) for item in data.get("sub_questions", []) if isinstance(item, str) and item.strip()
    ]
    if not queries:
        return None
    return Plan(sub_questions=sub_questions, queries=queries)


def _notes_json(source: SourceNote) -> str:
    return json.dumps([
        {"claim": note_item.claim, "quote": note_item.quote}
        for note_item in source.notes
    ])


def _stats(
    budget: ResearchBudget, *, sources_found: int, sources_used: int,
    claims: int, claims_dropped: int,
) -> dict[str, Any]:
    return {
        "sources_found": int(sources_found),
        "sources_used": int(sources_used),
        "claims": int(claims),
        "claims_dropped": int(claims_dropped),
        "model_calls": budget.model_calls,
        "tool_calls": budget.tool_calls,
        "seconds": round(budget.elapsed(), 3),
    }


def _safe_error(error: BaseException) -> str:
    if isinstance(error, ModelError):
        return f"model_error:{error.reason}"
    if isinstance(error, BudgetExhausted):
        return f"budget:{error.reason}"
    if isinstance(error, LookupError):
        return str(error)[:300] or "lookup_error"
    return type(error).__name__


async def create_report(
    engine, person_key: str, question: str, depth: str, *,
    bee_id: str | None = None, run_id: int | None = None, origin: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> int:
    cleaned_question = str(question or "").strip()
    if not cleaned_question or len(cleaned_question) > 1000:
        raise ValueError("Research question must be 1 to 1000 characters")
    depth_module.preset(depth)
    stats = {"origin": origin} if origin else {}
    if metadata:
        stats.update(metadata)
    async with engine.begin() as connection:
        report_id = await connection.scalar(text("""
            INSERT INTO research_reports (person_key, question, depth, status, bee_id, run_id, stats)
            VALUES (:person_key, :question, :depth, 'queued', :bee_id, :run_id,
                    CAST(:stats AS jsonb))
            RETURNING id
        """), {
            "person_key": person_key, "question": cleaned_question, "depth": depth,
            "bee_id": bee_id, "run_id": run_id, "stats": json.dumps(stats),
        })
    await events.publish(
        engine, "research.status", {"report_id": int(report_id), "status": "queued"},
        person_key=person_key,
    )
    return int(report_id)


async def get_report(engine, report_id: int) -> dict[str, Any] | None:
    async with engine.connect() as connection:
        result = await connection.execute(
            text("SELECT * FROM research_reports WHERE id = :id"), {"id": report_id},
        )
        row = result.mappings().first()
    return _decode_report(row) if row is not None else None


async def get_sources(engine, report_id: int) -> list[dict[str, Any]]:
    async with engine.connect() as connection:
        result = await connection.execute(text("""
            SELECT id, report_id, n, url, title, fetched_at, notes
            FROM research_sources WHERE report_id = :id ORDER BY n
        """), {"id": report_id})
        rows = result.mappings().all()
    return [_decode_source(row) for row in rows]


async def _transition(
    engine, report_id: int, status: str, person_key: str, *,
    plan: Plan | None = None,
    body: str | None = None,
    summary: str | None = None,
    stats: dict[str, Any] | None = None,
    error: str | None = None,
    finished: bool = False,
    allowed: tuple[str, ...],
    clear_error: bool = False,
) -> bool:
    updates = ["status = :status"]
    params: dict[str, Any] = {"id": report_id, "status": status, "allowed": list(allowed)}
    if plan is not None:
        updates.append("plan = CAST(:plan AS jsonb)")
        params["plan"] = json.dumps({
            "sub_questions": plan.sub_questions, "queries": plan.queries,
        })
    if body is not None:
        updates.append("body = :body")
        params["body"] = body
    if summary is not None:
        updates.append("summary = :summary")
        params["summary"] = summary
    if stats is not None:
        updates.append("stats = CAST(:stats AS jsonb)")
    if error is not None:
        updates.append("error = :error")
        params["error"] = error
    elif clear_error:
        updates.append("error = NULL")
    if finished:
        updates.append("finished_at = now()")
    async with engine.begin() as connection:
        if stats is not None:
            existing_raw = await connection.scalar(text(
                "SELECT stats FROM research_reports WHERE id = :id FOR UPDATE"
            ), {"id": report_id})
            existing = _decode_json(existing_raw, {})
            merged = dict(existing) if isinstance(existing, dict) else {}
            merged.update(stats)
            params["stats"] = json.dumps(merged)
        result = await connection.execute(text(f"""
            UPDATE research_reports SET {", ".join(updates)}
            WHERE id = :id AND status = ANY(CAST(:allowed AS text[]))
            RETURNING id
        """), params)
        changed = result.scalar() is not None
    if changed:
        await events.publish(
            engine, "research.status", {"report_id": int(report_id), "status": status},
            person_key=person_key,
        )
    return changed


async def _insert_source(engine, report_id: int, source: SourceNote) -> bool:
    async with engine.begin() as connection:
        inserted = await connection.scalar(text("""
            INSERT INTO research_sources (report_id, n, url, title, fetched_at, notes)
            VALUES (:report_id, :n, :url, :title, :fetched_at, CAST(:notes AS jsonb))
            ON CONFLICT DO NOTHING
            RETURNING id
        """), {
            "report_id": report_id, "n": source.n, "url": source.url,
            "title": source.title or None, "fetched_at": source.fetched_at,
            "notes": _notes_json(source),
        })
    return inserted is not None


async def _fail(
    engine, report_id: int, person_key: str, error: str,
    *, stats: dict[str, Any] | None = None,
) -> None:
    await _transition(
        engine, report_id, "failed", person_key, stats=stats, error=error,
        finished=True, allowed=ACTIVE,
    )


async def cancel_report(engine, report_id: int) -> str:
    """Cancel a report before writing/verifying; returns the resulting status."""
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT person_key, status FROM research_reports WHERE id = :id
        """), {"id": report_id})).mappings().first()
        if row is None:
            raise LookupError(f"Unknown research report {report_id}")
        person_key = str(row["person_key"])
        if row["status"] not in CANCELLABLE:
            return str(row["status"])
        await connection.execute(text("""
            UPDATE research_reports
            SET status = 'cancelled', finished_at = now(), error = 'cancelled'
            WHERE id = :id AND status = ANY(CAST(:allowed AS text[]))
        """), {"id": report_id, "allowed": list(CANCELLABLE)})
    await events.publish(
        engine, "research.status", {"report_id": int(report_id), "status": "cancelled"},
        person_key=person_key,
    )
    return "cancelled"


async def _current_status(engine, report_id: int) -> str | None:
    async with engine.connect() as connection:
        return await connection.scalar(
            text("SELECT status FROM research_reports WHERE id = :id"), {"id": report_id},
        )


async def run_report(state, report_id: int) -> None:
    """Run or resume one research report through its persisted state machine."""
    engine = state.db
    report = await get_report(engine, report_id)
    if report is None or report["status"] in TERMINAL:
        return
    person_key = str(report["person_key"])
    try:
        preset = depth_module.preset(report["depth"])
    except ValueError as error:
        await _fail(engine, report_id, person_key, _safe_error(error))
        return
    budget = ResearchBudget.from_preset(preset)
    status = str(report["status"])
    plan_data = _plan_from_report(report)
    sources: list[SourceNote] = []
    draft: Draft | None = None
    sources_found = 0

    try:
        if status == "queued":
            if not await _transition(engine, report_id, "planning", person_key, allowed=("queued",)):
                return
            status = "planning"
        if status == "planning" or (status == "gathering" and plan_data is None):
            plan_data = await stages.plan(state, report, budget, preset)
            if not await _transition(
                engine, report_id, "gathering", person_key, plan=plan_data,
                allowed=("planning", "gathering"),
            ):
                return
            status = "gathering"
        if status == "gathering" and plan_data is not None:
            if await _current_status(engine, report_id) == "cancelled":
                return
            existing_rows = await get_sources(engine, report_id)
            sources = [_source_note(row) for row in existing_rows]
            existing_urls = {stages.normalize_url(source.url) for source in sources}
            next_n = max([source.n or 0 for source in sources], default=0) + 1
            fetched = await stages.gather(state, report, budget, plan_data)
            sources_found = max(len(sources), len(fetched))
            for fetched_source in fetched:
                if len(sources) >= preset.sources_used:
                    break
                if stages.normalize_url(fetched_source.url) in existing_urls:
                    continue
                if not budget.model_left():
                    budget.partial = True
                    break
                try:
                    note = await stages.note(state, report, budget, fetched_source)
                except BudgetExhausted:
                    budget.partial = True
                    break
                except ModelError as error:
                    if str(error) != "invalid_json":
                        raise
                    continue  # one page the model could not take notes on is skipped
                if note is None:
                    continue
                note = SourceNote(
                    url=note.url, title=note.title, fetched_at=note.fetched_at,
                    notes=note.notes, n=next_n,
                )
                if not await _insert_source(engine, report_id, note):
                    continue
                sources.append(note)
                existing_urls.add(stages.normalize_url(note.url))
                next_n += 1
            if not sources:
                reason = "budget" if budget.partial else "no_usable_source"
                await _fail(
                    engine, report_id, person_key, reason,
                    stats=_stats(budget, sources_found=len(fetched), sources_used=0,
                                 claims=0, claims_dropped=0),
                )
                return
            if not await _transition(engine, report_id, "writing", person_key, allowed=("gathering",)):
                return
            status = "writing"
        elif status == "gathering":
            await _fail(engine, report_id, person_key, "no_usable_source")
            return

        if status in ("writing", "verifying"):
            if await _current_status(engine, report_id) == "cancelled":
                return
            if not sources:
                rows = await get_sources(engine, report_id)
                sources = [_source_note(row) for row in rows]
                sources_found = max(sources_found, len(sources))
            if not sources:
                await _fail(
                    engine, report_id, person_key, "no_usable_source",
                    stats=_stats(budget, sources_found=0, sources_used=0,
                                 claims=0, claims_dropped=0),
                )
                return
            try:
                draft = await stages.synthesise(state, report, budget, sources)
            except ModelError as error:
                if str(error) != "invalid_json":
                    raise
                # The notes are kept: a draft the model could not write as JSON becomes
                # the partial report of the gathered sources instead of a failure.
                budget.partial = True
                draft = stages.partial_draft(report, sources)
            if status == "writing":
                if not await _transition(
                    engine, report_id, "verifying", person_key, allowed=("writing",),
                ):
                    return
                status = "verifying"
            verified = None
            verify_partial = False
            try:
                verified = await stages.verify(state, report, budget, draft, sources)
            except BudgetExhausted:
                verify_partial = True
            valid_numbers = {source.n for source in sources if source.n is not None}
            if verified is not None:
                body = stages.enforce_citations(verified.body_md, valid_numbers)
                dropped = verified.dropped
            else:
                body = stages.enforce_citations(draft.body_md, valid_numbers)
                dropped = 0
            final_status = "partial" if (budget.partial or verify_partial) else "done"
            if final_status == "partial" and "(partial)" not in body.casefold():
                body = body.rstrip() + "\n\n(partial)"
            summary = stages.summarise(body)
            stats = _stats(
                budget, sources_found=sources_found, sources_used=len(sources),
                claims=len(draft.claims), claims_dropped=dropped,
            )
            await _transition(
                engine, report_id, final_status, person_key, body=body, summary=summary,
                stats=stats, finished=True, allowed=("gathering", "writing", "verifying"),
                clear_error=True,
            )
            return

        if not sources:
            await _fail(engine, report_id, person_key, "no_usable_source")
            return
    except BudgetExhausted:
        if not sources:
            await _fail(
                engine, report_id, person_key, "budget",
                stats=_stats(budget, sources_found=sources_found, sources_used=0,
                             claims=0, claims_dropped=0),
            )
            return
        partial = stages.partial_draft(report, sources)
        valid_numbers = {source.n for source in sources if source.n is not None}
        body = stages.enforce_citations(partial.body_md, valid_numbers)
        stats = _stats(
            budget, sources_found=sources_found, sources_used=len(sources),
            claims=len(partial.claims), claims_dropped=0,
        )
        await _transition(
            engine, report_id, "partial", person_key, body=body,
            summary=stages.partial_summary(len(sources)), stats=stats, finished=True,
            allowed=ACTIVE, clear_error=True,
        )
        return
    except ModelError as error:
        await _fail(
            engine, report_id, person_key, _safe_error(error),
            stats=_stats(budget, sources_found=sources_found, sources_used=len(sources),
                         claims=len(draft.claims) if draft else 0, claims_dropped=0),
        )
        return


async def claim_report(engine) -> dict[str, Any] | None:
    """Lease the next due research report for a worker."""
    async with engine.begin() as connection:
        result = await connection.execute(text(f"""
            WITH due AS (
                SELECT id FROM research_reports
                WHERE status NOT IN ('done', 'partial', 'failed', 'cancelled')
                  AND (lease_until IS NULL OR lease_until <= now())
                ORDER BY created_at, id
                FOR UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE research_reports r
            SET lease_until = now() + interval '{LEASE_SECONDS} seconds'
            FROM due WHERE r.id = due.id
            RETURNING r.*
        """))
        row = result.mappings().first()
    return _decode_report(row) if row is not None else None


async def renew_report(engine, report_id: int, token: Any = None) -> bool:
    """Extend an active report's lease (the schema has no lease token column)."""
    del token
    async with engine.begin() as connection:
        renewed = await connection.scalar(text(f"""
            UPDATE research_reports
            SET lease_until = now() + interval '{LEASE_SECONDS} seconds'
            WHERE id = :id AND status NOT IN ('done', 'partial', 'failed', 'cancelled')
            RETURNING true
        """), {"id": report_id})
    return bool(renewed)


async def release_report(
    engine, report_id: int, token: Any = None, *, delay: float = 0,
) -> bool:
    """Release a report lease, optional delay before another worker may claim it."""
    del token
    async with engine.begin() as connection:
        released = await connection.scalar(text("""
            UPDATE research_reports
            SET lease_until = CASE WHEN :delay > 0
                THEN now() + make_interval(secs => :delay) ELSE NULL END
            WHERE id = :id AND status NOT IN ('done', 'partial', 'failed', 'cancelled')
            RETURNING true
        """), {"id": report_id, "delay": float(delay)})
    return bool(released)
