"""Use the routing encoder's cached multilingual model for memory embeddings."""

import asyncio
import logging
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .memory import format_embedding
from .routing.semantic import MODEL

logger = logging.getLogger(__name__)

MEMORY_BATCH = 32
BATCH = 64
# A turn is embedded from both sides of the exchange, capped so one long reply stays one vector.
TURN_LIMIT = 1_000


def load(cache: str):
    from fastembed import TextEmbedding

    return TextEmbedding(MODEL, cache_dir=str(Path(cache)), threads=2, local_files_only=True)


async def load_or_none(cache: str):
    """The encoder, or None when it cannot be loaded: recall then goes by words, and nothing stops."""
    try:
        return await asyncio.to_thread(load, cache)
    except Exception as error:  # noqa: BLE001 - a missing package, model or a broken file all mean the same
        logger.warning("Biflok could not load the embedding model (%s); recall goes by words only",
                       type(error).__name__)
        return None


async def query(model, query_text: str):
    return await asyncio.to_thread(lambda: next(iter(model.embed([query_text]))))


def turn_text(row) -> str:
    """What a turn is embedded as: ``user / reply``, with whichever side the row has."""
    return " / ".join(part for part in (row["user_text"], row["reply_text"]) if part)[:TURN_LIMIT]


def episode_text(row) -> str:
    """What an episode is embedded as: its title and its summary together."""
    return " ".join(part for part in (row["title"], row["summary"]) if part)


async def embed(model, texts: list[str]):
    return await asyncio.to_thread(lambda: list(model.embed(texts)))


async def fill_memories(engine, model) -> bool:
    """Embed a batch of saved memories, oldest import first, and say whether any was written."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, content, updated_at FROM memories
            WHERE embedding IS NULL AND deleted_at IS NULL AND status = 'active'
            ORDER BY CASE WHEN source = 'imported' THEN 0 ELSE 1 END, id LIMIT :limit
        """), {"limit": MEMORY_BATCH})).mappings().all()
    if not rows:
        return False
    embeddings = await embed(model, [row["content"] for row in rows])
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE memories SET embedding = CAST(CAST(:embedding AS text) AS vector)
            WHERE id = :id AND updated_at = :updated_at AND embedding IS NULL
        """), [{"id": row["id"], "updated_at": row["updated_at"], "embedding": format_embedding(vector)}
               for row, vector in zip(rows, embeddings, strict=True)])
    return True


async def fill_turns(engine, model) -> bool:
    """Embed a batch of transcript rows that carry something to search for."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, user_text, reply_text FROM conversation_turns
            WHERE embedding IS NULL
                AND (coalesce(user_text, '') <> '' OR coalesce(reply_text, '') <> '')
            ORDER BY id LIMIT :limit
        """), {"limit": BATCH})).mappings().all()
    if not rows:
        return False
    embeddings = await embed(model, [turn_text(row) for row in rows])
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE conversation_turns SET embedding = CAST(CAST(:embedding AS text) AS vector)
            WHERE id = :id AND embedding IS NULL
        """), [{"id": row["id"], "embedding": format_embedding(vector)}
               for row, vector in zip(rows, embeddings, strict=True)])
    return True


async def fill_episodes(engine, model) -> bool:
    """Embed a batch of summarized episodes; the empty rows of short sessions are left alone."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, title, summary FROM episodes
            WHERE embedding IS NULL AND summary IS NOT NULL
            ORDER BY id LIMIT :limit
        """), {"limit": BATCH})).mappings().all()
    if not rows:
        return False
    embeddings = await embed(model, [episode_text(row) for row in rows])
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE episodes SET embedding = CAST(CAST(:embedding AS text) AS vector)
            WHERE id = :id AND embedding IS NULL
        """), [{"id": row["id"], "embedding": format_embedding(vector)}
               for row, vector in zip(rows, embeddings, strict=True)])
    return True


async def fill_health(engine, model) -> bool:
    """Embed a batch of health document chunks imported while there was no encoder.

    With an encoder the health search ranks by meaning and passes over a chunk that has no
    embedding, so these have to be filled as soon as a deployment gets one.
    """
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, text FROM health_knowledge_chunks
            WHERE embedding IS NULL ORDER BY id LIMIT :limit
        """), {"limit": BATCH})).mappings().all()
    if not rows:
        return False
    embeddings = await embed(model, [row["text"] for row in rows])
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE health_knowledge_chunks SET embedding = CAST(CAST(:embedding AS text) AS vector)
            WHERE id = :id AND embedding IS NULL
        """), [{"id": row["id"], "embedding": format_embedding(vector)}
               for row, vector in zip(rows, embeddings, strict=True)])
    return True


async def coverage(engine) -> dict[str, dict[str, int]]:
    """How many rows recall could find by meaning, and how many of them have an embedding."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT 'memories' AS name, count(*) AS total, count(embedding) AS embedded FROM memories
            WHERE deleted_at IS NULL AND status = 'active'
            UNION ALL SELECT 'turns', count(*), count(embedding) FROM conversation_turns
            WHERE coalesce(user_text, '') <> '' OR coalesce(reply_text, '') <> ''
            UNION ALL SELECT 'episodes', count(*), count(embedding) FROM episodes WHERE summary IS NOT NULL
            UNION ALL SELECT 'health', count(*), count(embedding) FROM health_knowledge_chunks
        """))).mappings().all()
    return {row["name"]: {"total": row["total"], "embedded": row["embedded"]} for row in rows}


async def fill_once(engine, model) -> bool:
    """One pass over the four tables, and whether it wrote anything."""
    filled = await fill_memories(engine, model)
    if await fill_turns(engine, model):
        filled = True
    if await fill_episodes(engine, model):
        filled = True
    if await fill_health(engine, model):
        filled = True
    return filled


async def backfill(engine, cache: str | None, stopping: asyncio.Event, *, model=None) -> None:
    """Fill the embeddings memories, turns and episodes are searched by, until the worker stops.

    Memories go first, because recall ranks them highest. Turns and episodes follow in
    batches of ``BATCH``: a turn is both sides of the exchange, an episode its title and
    summary. Health document chunks come last. An episode with no summary is the empty row of a session too short to summarize,
    and is never embedded. ``model`` lets a caller bring its own encoder.

    A database that cannot be reached costs one warning, not the worker: the pass is tried
    again a moment later.
    """
    encoder = model if model is not None else await load_or_none(cache)
    if encoder is None:
        return
    reported = False
    while not stopping.is_set():
        filled = False
        try:
            filled = await fill_once(engine, encoder)
            reported = False
        except SQLAlchemyError:
            if not reported:
                logger.warning("Biflok could not backfill embeddings; retrying")
                reported = True
        if filled:
            continue
        try:
            await asyncio.wait_for(stopping.wait(), 30)
        except TimeoutError:
            continue
