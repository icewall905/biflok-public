"""Ask about what a person left open, once, and then let it go.

An episode leaves at most two loops behind: concrete future events a friend would ask
about later, each with the time it becomes worth asking about and the time after which it
is not. A loop is offered one at a time, when it is due and not yet expired, so a turn
carries one question and not a list of them.

A loop that was put in front of the person is ``surfaced`` with the time it was shown at.
The person's next reply closes it when it shares two content words with the loop, which is
what an answer to that question looks like; a loop shown a day ago is closed as well, since
an answer that late is not coming. The daily sweep closes what has expired or gone
unanswered, whatever it was left at.
"""

from datetime import datetime, timedelta
import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from .episodes import opened

Session = AsyncConnection | AsyncSession
# A loop shown this long ago is not answered any more.
SURFACED_TTL = timedelta(hours=24)
# A reply answers a loop when it shares this many content words with it.
MINIMUM_OVERLAP = 2
# A word of two letters is a particle in both languages, and never worth matching.
MINIMUM_WORD = 3
WORD = re.compile(r"[^\W\d_]+")
# Filler words in the two languages the household speaks; anything else is worth matching on.
ENGLISH = frozenset({
    "the", "and", "but", "for", "nor", "not", "with", "from", "into", "about", "after",
    "before", "between", "since", "until", "over", "under", "than", "then", "because",
    "you", "your", "yours", "she", "her", "hers", "him", "his", "they", "them", "their",
    "there", "these", "those", "this", "that", "its", "our", "ours", "all", "any", "some",
    "both", "each", "other", "another", "such", "own", "same", "which", "what", "when",
    "where", "who", "whom", "why", "how", "have", "has", "had", "are", "was", "were",
    "been", "being", "will", "would", "can", "could", "should", "shall", "may", "might",
    "must", "did", "does", "done", "doing", "just", "also", "very", "more", "most",
    "much", "many", "only", "again", "still", "yet", "now", "please", "thanks", "thank",
    "okay",
})
DANISH = frozenset({
    "jeg", "den", "det", "der", "som", "til", "har", "for", "med", "om", "han", "hun",
    "ikke", "kan", "skal", "vil", "være", "været", "bliver", "blev", "havde", "kunne",
    "skulle", "ville", "fra", "hvor", "hvad", "hvordan", "når", "også", "men", "eller",
    "hvis", "min", "mit", "mine", "din", "dit", "dine", "vores", "sig", "dem", "mig",
    "dig", "hende", "ham", "her", "over", "under", "efter", "igen", "tak", "lige",
    "godt", "gerne", "måske", "bare", "sammen", "sådan", "altid", "aldrig", "meget",
    "noget", "nogen", "andet",
})
STOPWORDS = ENGLISH | DANISH


def content_words(phrase: str) -> set[str]:
    """The words of a text worth matching on: three letters or more, and not a filler word."""
    return {word for word in (token.casefold() for token in WORD.findall(phrase or ""))
            if len(word) >= MINIMUM_WORD and word not in STOPWORDS}


async def due(session: Session | AsyncEngine, person_key: str, assistant_id: str | None,
              now: datetime) -> list[dict]:
    """The one loop worth asking this person about now, and at most one.

    A loop is due from its ``due_after`` until it expires, oldest due first. A loop that
    expires at or before ``now`` is never offered, and neither is one that has already been
    surfaced or closed. A loop another assistant wrote stays with that assistant; a loop
    written with no assistant on it belongs to whichever assistant is reading.
    """
    where = ["person_key = :person", "status = 'open'", "due_after <= :now",
             "(expires_at IS NULL OR :now < expires_at)"]
    params: dict = {"person": person_key, "now": now}
    if assistant_id is not None:
        where.append("(assistant_id = :assistant OR assistant_id IS NULL)")
        params["assistant"] = assistant_id
    async with opened(session) as running:
        rows = (await running.execute(text(f"""
            SELECT id, text, due_after, expires_at, created_at
            FROM open_loops
            WHERE {' AND '.join(where)}
            ORDER BY due_after, created_at, id
            LIMIT 1
        """), params)).mappings().all()
    return [dict(row) for row in rows]


async def mark_surfaced(session: Session | AsyncEngine, loop_id: int, now: datetime) -> bool:
    """Put a loop in front of the person, and return whether it moved there.

    Only a loop still open moves: one that was already shown keeps the time it was first
    shown at, and one that is done or dismissed stays where it is.
    """
    async with opened(session) as running:
        moved = await running.scalar(text("""
            UPDATE open_loops SET status = 'surfaced', surfaced_at = :now
            WHERE id = :id AND status = 'open'
            RETURNING id
        """), {"id": loop_id, "now": now})
    return moved is not None


async def resolve_from_turn(session: Session | AsyncEngine, person_key: str,
                            user_text: str) -> int:
    """Close the loops this reply answers, and those the person never answered.

    A reply answers a loop when the two share at least two content words. A loop surfaced
    a day ago is closed unanswered. Returns how many loops were closed.
    """
    ttl = SURFACED_TTL.total_seconds()
    async with opened(session) as running:
        stale = (await running.execute(text("""
            UPDATE open_loops SET status = 'done'
            WHERE person_key = :person AND status = 'surfaced'
                AND coalesce(surfaced_at, created_at)
                    <= now() - make_interval(secs => CAST(:ttl AS double precision))
        """), {"person": person_key, "ttl": ttl})).rowcount
        shown = (await running.execute(text("""
            SELECT id, text FROM open_loops
            WHERE person_key = :person AND status = 'surfaced'
        """), {"person": person_key})).mappings().all()
        said = content_words(user_text)
        answered = [row["id"] for row in shown
                    if len(content_words(row["text"]) & said) >= MINIMUM_OVERLAP]
        closed = 0
        if answered:
            closed = (await running.execute(text("""
                UPDATE open_loops SET status = 'done'
                WHERE id = ANY(:ids) AND status = 'surfaced'
            """), {"ids": answered})).rowcount
    return stale + closed


async def expire(session: Session | AsyncEngine, now: datetime) -> int:
    """Close every loop whose moment has passed, and return how many were closed.

    That is every loop that expired, shown or not, and every loop shown a day ago that was
    left unanswered, so the sweep leaves nothing behind that can never be asked again.
    """
    async with opened(session) as running:
        swept = (await running.execute(text("""
            UPDATE open_loops SET status = 'done'
            WHERE status IN ('open', 'surfaced')
                AND (
                    (expires_at IS NOT NULL AND expires_at <= :now)
                    OR (status = 'surfaced' AND coalesce(surfaced_at, created_at)
                        <= :now - make_interval(secs => CAST(:ttl AS double precision)))
                )
        """), {"now": now, "ttl": SURFACED_TTL.total_seconds()})).rowcount
    return swept
