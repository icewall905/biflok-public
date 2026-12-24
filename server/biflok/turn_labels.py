"""What the household said a turn was: a request for the assistant, or speech it overheard.

A label is the only judgement about noise that does not come from the model, so a nightly
pass copies the labelled voice turns into the private case file the replay tools read.
The file holds one case per turn: the routing input the turn carried, the label the
household gave it, and the route the assistant took at the time.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import time

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .env_aliases import resolve_setting

LOGGER = logging.getLogger("uvicorn.error")
FIELDS = "turn_id, label, labelled_by, labelled_at"
# Where the nightly export writes, when a deployment names it (the household's private
# `eval/local/household-routing-labelled.json`). Unset, nothing is written: a container has
# no repository to append to, and silence beats a file in the wrong place.
CASES_ENV = "BIFLOK_LABELLED_CASES"
EXPORT_SECONDS = 86_400
VOICE_ACTOR = "voice"
WAKE = r"^(?:hey |oh )?(?:(?:mycroft|biflok)[, ]+)?"
# A spoken verdict on the turn before it. It is the household's own judgement, so the
# phrases are whole utterances: nothing inside a longer sentence labels a turn.
OVERHEARD = re.compile(
    WAKE + r"(?:"
    r"(?:that|this|it)(?: one)? (?:wasn't|was not|isn't|is not) (?:meant )?for you"
    r"|(?:i|we) (?:wasn't|was not|weren't|were not) talking to you"
    r"|(?:nobody|no one) (?:was )?talk(?:ing|ed) to you"
    r"|you weren't (?:meant|supposed) to hear that"
    r")$"
)
ADDRESSED = re.compile(
    WAKE + r"(?:"
    r"(?:that|this|it)(?: one)? (?:was|is) (?:meant )?for you(?: to answer)?"
    r"|you should(?: have|'ve) (?:answered|got) (?:that|this|it)(?: one)?"
    r")$"
)
OVERHEARD_REPLY = "Right, that one wasn't for me."
ADDRESSED_REPLY = "Right, I'll answer that one next time."
NOTHING_TO_LABEL = "I don't have an earlier turn here to label."

# The routing decision the assistant recorded for the turn, which is what the case means by
# `observed`. `conversation.route_turn` writes it as a `route.conversation` diagnostic.
ROUTE = """jsonb_array_elements(COALESCE(t.messages::jsonb -> 'diagnostics', '[]'::jsonb))"""
LANE = f"(SELECT d ->> 'lane' FROM {ROUTE} AS d WHERE d ->> 'stage' = 'route.conversation' LIMIT 1)"
REASON = f"(SELECT d ->> 'reason' FROM {ROUTE} AS d WHERE d ->> 'stage' = 'route.conversation' LIMIT 1)"

EXPORTED = f"""
    SELECT t.id,
        t.messages::jsonb ->> 'input' AS input,
        t.messages::jsonb ->> 'silent' AS silent,
        t.messages::jsonb #>> '{{context,satellite_id}}' AS satellite_id,
        t.messages::jsonb #>> '{{context,area_id}}' AS area_id,
        t.messages::jsonb #>> '{{context,language}}' AS language,
        t.messages::jsonb #>> '{{context,speaker,status}}' AS speaker_status,
        l.label, l.labelled_by, l.labelled_at,
        {LANE} AS lane,
        {REASON} AS reason
    FROM turn_labels l JOIN turns t ON t.id = l.turn_id
    WHERE t.messages::jsonb #>> '{{context,satellite_id}}' IS NOT NULL
        AND COALESCE(t.messages::jsonb ->> 'input', '') <> ''
    ORDER BY t.id
"""


def stamp(value: object) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else (str(value) if value is not None else None)


async def label(engine: AsyncEngine, turn_id: int, verdict: str, actor: str) -> dict | None:
    """Save one turn's label, replacing the one it had; None when the turn does not exist."""
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO turn_labels (turn_id, label, labelled_by)
            SELECT :turn_id, :label, :actor WHERE EXISTS (SELECT 1 FROM turns WHERE id = :turn_id)
            ON CONFLICT (turn_id) DO UPDATE
                SET label = EXCLUDED.label, labelled_by = EXCLUDED.labelled_by, labelled_at = now()
            RETURNING {FIELDS}
        """), {"turn_id": turn_id, "label": verdict, "actor": actor})).mappings().first()
        return dict(row) if row is not None else None


def feedback_command(text: str) -> str | None:
    """The verdict a spoken remark gives the turn before it, or None when it is not one."""
    said = " ".join(text.casefold().replace("\u2019", "'").split()).strip(" .!?,")
    if OVERHEARD.fullmatch(said):
        return "overheard"
    return "addressed" if ADDRESSED.fullmatch(said) else None


async def previous_at(engine: AsyncEngine, satellite: str) -> int | None:
    """The newest recorded turn at a satellite, which is the one a spoken verdict is about.

    A verdict is about what was said, not about an earlier verdict: the turns that carried
    one are skipped, so saying it twice corrects the same turn instead of labelling itself.
    """
    async with engine.connect() as connection:
        return await connection.scalar(text("""
            SELECT id FROM turns t WHERE t.messages::jsonb #>> '{context,satellite_id}' = :satellite
                AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(t.spans) AS s
                                WHERE s ->> 'stage' = 'label.feedback')
            ORDER BY t.id DESC LIMIT 1
        """), {"satellite": satellite})


async def feedback_reply(turn, state, trace) -> str | None:
    """Label the previous turn at this satellite when the person says what it was."""
    verdict = feedback_command(turn.text)
    engine = getattr(state, "db", None)
    if verdict is None or not turn.satellite_id or engine is None:
        return None
    started = time.perf_counter()
    previous = await previous_at(engine, turn.satellite_id)
    if previous is None:
        trace.record("label.feedback", started, "no_turn")
        return NOTHING_TO_LABEL
    principal = getattr(turn, "_principal", None)
    actor = principal.person_key if principal is not None and principal.person_key else VOICE_ACTOR
    await label(engine, previous, verdict, actor)
    trace.record("label.feedback", started, verdict)
    trace.diagnostic("label.feedback", turn=previous, label=verdict)
    return OVERHEARD_REPLY if verdict == "overheard" else ADDRESSED_REPLY


def case_from_row(row: dict) -> dict | None:
    """One labelled voice turn as a case the replay tools can read."""
    if not row.get("satellite_id") or not row.get("input"):
        return None
    inputs: dict = {"text": row["input"], "voice": True}
    for field, value in (("area", row.get("area_id")), ("language", row.get("language")),
                         ("speaker_status", row.get("speaker_status"))):
        if value:
            inputs[field] = value
    silent = row.get("silent")
    return {
        "id": f"turn-{row['id']}",
        "input": inputs,
        "label": row["label"],
        "observed": {"lane": row.get("lane"), "reason": row.get("reason"),
                     "silent": None if silent is None else silent == "true"},
        "satellite": row["satellite_id"],
        "labelled_by": row["labelled_by"],
        "labelled_at": stamp(row.get("labelled_at")),
    }


def read_cases(path: Path) -> list[dict]:
    if not path.exists():
        return []
    cases = json.loads(path.read_text())
    if not isinstance(cases, list) or not all(isinstance(case, dict) and "id" in case for case in cases):
        raise ValueError(f"{path} is not a list of routing cases")
    return cases


def append_cases(path: Path, cases: list[dict]) -> int:
    """Append the cases the file does not hold yet, and say how many were added."""
    existing = read_cases(path)
    known = {case["id"] for case in existing}
    added = [case for case in cases if case["id"] not in known]
    if not added:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(existing + added, ensure_ascii=False, indent=2) + "\n"
    # The case file is household evidence, so it is written private and replaced in one step.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(payload)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return len(added)


async def export(engine: AsyncEngine, path: Path) -> int:
    """Append every labelled voice turn the case file does not hold yet."""
    async with engine.connect() as connection:
        rows = await connection.execute(text(EXPORTED))
        cases = [case for row in rows.mappings() if (case := case_from_row(dict(row))) is not None]
    return append_cases(path, cases)


def case_path() -> Path | None:
    """The private case file this deployment exports to, or None when it names none."""
    named = resolve_setting(os.environ, "LABELLED_CASES")
    return Path(named) if named else None


class LabelExportLoop:
    """Copy the household's labels into the private case file, once a day."""

    def __init__(self, engine: AsyncEngine, *, path: Path | None = None,
                 interval_seconds: float = EXPORT_SECONDS) -> None:
        self.engine = engine
        self.path = path if path is not None else case_path()
        self.interval_seconds = interval_seconds
        self.next_run = 0.0

    async def run(self, stopping: asyncio.Event) -> None:
        while not stopping.is_set():
            await self.run_once()
            try:
                await asyncio.wait_for(stopping.wait(), self.interval_seconds)
            except TimeoutError:
                continue

    async def run_once(self) -> int:
        if self.path is None:
            return 0
        if time.monotonic() < self.next_run:
            return 0
        self.next_run = time.monotonic() + self.interval_seconds
        try:
            return await export(self.engine, self.path)
        except (SQLAlchemyError, OSError, ValueError):
            LOGGER.warning("Biflok could not export the labelled turns; trying again tomorrow")
            return 0
