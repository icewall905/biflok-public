"""Import legacy person keys without changing notification configuration."""

from hashlib import sha256
import logging
import re

from sqlalchemy import text

logger = logging.getLogger(__name__)


async def import_people(engine, people: dict[str, str], adults: frozenset[str]) -> int:
    """Copy legacy identities and adult assignments into the people tables.

    ``adults`` is the tool-adults setting as the settings loader resolved it, so either
    spelling may have supplied it. Nothing here reads the environment itself.
    """
    if adults:
        logger.warning("Importing adult assignments from BIFLOK_TOOL_ADULTS")
    if people:
        logger.warning("Importing legacy identities from the routing seed")
    async with engine.begin() as connection:
        legacy = await connection.scalars(text("""
            SELECT person FROM memories WHERE scope = 'person' UNION SELECT owner FROM jobs
            UNION SELECT jsonb_object_keys(value -> 'targets')
            FROM settings WHERE key = 'notifications' AND jsonb_typeof(value -> 'targets') = 'object'
        """))
        adult_keys = {people.get(value, value) for value in adults}
        keys = set(legacy) | set(people.values()) | adult_keys
        valid = {key for key in keys if key != "household" and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", key)}
        erased = set(await connection.scalars(text("""
            SELECT snapshot->>'key_hash' FROM settings_revisions WHERE section = 'person_erasure'
        """)))
        valid = {key for key in valid if sha256(key.encode()).hexdigest() not in erased}
        for key in sorted(valid):
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind) VALUES (:key, :name, :kind)
                ON CONFLICT DO NOTHING
            """), {"key": key, "name": key.replace("_", " ").replace("-", " ").title(),
                   "kind": "adult" if key in adult_keys else "guest"})
        for value in set(people) | adults:
            key = people.get(value, value)
            if key in valid:
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:key, 'ha_user', :value, 'verified') ON CONFLICT DO NOTHING
                """), {"key": key, "value": value})
        await connection.execute(text("""
            UPDATE jobs SET person_key = p.key FROM people p
            WHERE jobs.person_key IS NULL AND (jobs.owner = p.key OR EXISTS (
                SELECT 1 FROM person_identities i
                WHERE i.person_key = p.key AND i.kind = 'ha_user' AND i.value = jobs.owner
                AND NOT EXISTS (SELECT 1 FROM people WHERE key = jobs.owner)
            ))
        """))
    return len(valid)
