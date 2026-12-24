"""Import active curated Mycroft facts from a private JSONL stream."""

import asyncio
from collections import Counter
import json
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from .db import database_url
from .memory import record_event

HOUSEHOLD = {"ha_instance_global"}


def owner(session_id: str) -> str:
    """Mycroft keyed people as ``person:<name>``; Biflok keys them as ``<name>``."""
    return session_id.removeprefix("person:")


CATEGORIES = {"preferences": "preference", "personality": "preference", "planning": "event"}


async def import_memories(connection, records: list[dict]) -> Counter:
    await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('mycroft_memory_import'))"))
    known = set((await connection.scalars(text("""
        SELECT (detail->>'legacy_id')::bigint FROM memory_events
        WHERE kind = 'remember' AND detail->>'source' = 'mycroft'
    """))).all())
    counts = Counter(imported=0, already_present=0)
    for row in records:
        legacy_id = int(row["id"])
        if legacy_id in known:
            counts["already_present"] += 1
            continue
        category = row["category"]
        memory_id = await connection.scalar(text("""
            INSERT INTO memories (assistant, person, scope, category, content, importance, created_at, updated_at, source)
            VALUES ('mycroft', :person, :scope, :category, :content, :importance,
                    CAST(:updated_at AS text)::timestamptz, CAST(:updated_at AS text)::timestamptz, 'imported')
            RETURNING id
        """), {
            "person": owner(row["session_id"]), "scope": "household" if row["session_id"] in HOUSEHOLD else "person",
            "category": CATEGORIES.get(category, "fact"),
            "content": row["memory_value"], "importance": float(row["importance_score"]) / 10,
            "updated_at": row["updated_at"],
        })
        await record_event(connection, person=owner(row["session_id"]), kind="remember", memory_id=memory_id, detail={
            "source": "mycroft", "legacy_id": legacy_id, "legacy_key": row["memory_key"],
            "legacy_category": category, "legacy_type": row["memory_type"],
        })
        known.add(legacy_id)
        counts["imported"] += 1
    return counts


async def main():
    records = [json.loads(line) for line in sys.stdin if line.strip()]
    if not records:
        raise ValueError("The curated memory stream was empty")
    engine = create_async_engine(database_url(), hide_parameters=True)
    try:
        async with engine.begin() as connection:
            counts = await import_memories(connection, records)
    finally:
        await engine.dispose()
    print(json.dumps(counts))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as error:
        # Keep household content out of command output, including failed input validation.
        raise SystemExit(f"Mycroft memory import failed ({type(error).__name__})") from None
