"""Weaken what the assistant recalled when the person's next words say it was wrong.

The previous exchange of the same personal thread stores what its prompt recalled. When
this turn reads as a correction, each saved memory among those loses confidence and each
episode loses importance, so the same mistake is less likely to be recalled again. Use
without a correction already counts through ``use_count``; nothing here rewards.
"""

from __future__ import annotations

from datetime import timedelta
import re

from sqlalchemy import text

from .memory import record_event

CONFIDENCE_STEP = 0.15
IMPORTANCE_STEP = 0.1
CORRECTION = re.compile(
    r"^\s*(?:no[,.!]?\s+(?:that|it|this)\s+(?:was|is|wasn't|isn't)|no[,.!]?\s+(?:not|wrong)|"
    r"that'?s\s+(?:wrong|not\s+(?:right|true|it|what\s+i\s+meant))|you'?re\s+wrong|wrong[,.!]|"
    r"not\s+what\s+i\s+meant|i\s+didn'?t\s+(?:say|mean)\s+that|"
    r"nej[,.!]?\s+det\s+(?:var|er)|det\s+er\s+forkert|forkert[,.!]|det\s+passer\s+ikke)",
    re.IGNORECASE,
)


def is_correction(said: str) -> bool:
    return bool(CORRECTION.search(said or ""))


async def apply(connection, *, person: str, thread: str, said: str, gap: timedelta,
                exclude_turn_id=None) -> list[dict]:
    """Weaken what the previous exchange recalled, when this turn corrects it."""
    if not person or not is_correction(said):
        return []
    previous = (await connection.execute(text("""
        SELECT id, recalled FROM conversation_turns
        WHERE thread_key = :thread AND kind = 'exchange'
            AND (CAST(:turn AS uuid) IS NULL OR turn_id IS DISTINCT FROM CAST(:turn AS uuid))
            AND created_at >= now() - make_interval(secs => :gap)
        ORDER BY created_at DESC, id DESC LIMIT 1
    """), {"thread": thread, "turn": str(exclude_turn_id) if exclude_turn_id else None,
           "gap": gap.total_seconds()})).mappings().first()
    if previous is None or not previous["recalled"]:
        return []
    refs = [ref for ref in previous["recalled"] if isinstance(ref, dict)]
    memories = [int(ref["id"]) for ref in refs if ref.get("kind") == "memory"]
    episodes = [int(ref["id"]) for ref in refs if ref.get("kind") == "episode"]
    if memories:
        weakened = (await connection.execute(text("""
            UPDATE memories SET confidence = GREATEST(0, confidence - :step), updated_at = now()
            WHERE id = ANY(:ids) AND (person = :person OR scope = 'household')
            RETURNING id
        """), {"ids": memories, "person": person, "step": CONFIDENCE_STEP})).scalars().all()
        for memory_id in weakened:
            await record_event(connection, person=person, kind="curate", memory_id=memory_id,
                               detail={"source": "correction", "confidence_delta": -CONFIDENCE_STEP,
                                       "transcript_id": previous["id"]})
    if episodes:
        await connection.execute(text("""
            UPDATE episodes SET importance = GREATEST(0, importance - :step)
            WHERE id = ANY(:ids) AND person_key = :person
        """), {"ids": episodes, "person": person, "step": IMPORTANCE_STEP})
        await record_event(connection, person=person, kind="curate",
                           detail={"source": "correction", "episodes": episodes,
                                   "importance_delta": -IMPORTANCE_STEP, "transcript_id": previous["id"]})
    return refs
