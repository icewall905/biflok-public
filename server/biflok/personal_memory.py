"""Handle explicit memory commands under the server-resolved principal."""

import re
from datetime import datetime
from time import perf_counter

from sqlalchemy import text

from . import memory_v2_settings
from .memory import record_event
from .open_loops import content_words
from .timeparse import derive_until

REMEMBER = re.compile(r"remember\s+(?:that\s+)?(.{1,2000})", re.IGNORECASE | re.DOTALL)
FORGET = re.compile(r"forget\s+(.{1,2000})", re.IGNORECASE | re.DOTALL)
REVIEW = re.compile(r"(approve|reject) (?:that|my latest) (?:memory|suggestion)[.!]?", re.IGNORECASE)
RECALL = re.compile(r"what do you (?:know|remember) about me[?.]?", re.IGNORECASE)
# A correction points at the memory instead of naming its words ("that is incorrect,
# please delete that memory"), so the command is matched inside the sentence and its
# subject becomes the deictic "that" the forget statement already understands.
DELETE = re.compile(
    r"(?:delete|remove|forget|drop|erase)\s+(?:that|this|the|my)\s+"
    # "Note" is not here: "delete my note" means a notebook, not a memory.
    r"(?:last\s+|latest\s+|previous\s+)?(?:memory|memories|fact)\b"
    r"(?:\s+about\s+(.{1,200}))?", re.IGNORECASE)
# "Don't forget that memory" asks for the opposite of a deletion.
NEGATED = re.compile(r"\b(?:not|never|no)\b|n't", re.IGNORECASE)
REMEMBERED = "I'll remember that."
PENDING = "I saved that for you to confirm."
FORGOT = "I forgot that."
NOT_FOUND = "I couldn't find that memory."
SHARED_MEMORY = ("I couldn't find one of your own memories to forget. A shared household "
                 "memory can only be removed on the Memory page.")
HOUSEHOLD = "household"
HOUSEHOLD_REMEMBERED = "I'll remember that for the whole household."
HOUSEHOLD_PENDING = ("I saved that as a household memory. An administrator confirms it on the "
                     "Memory page before I use it.")
HOUSEHOLD_REFUSED = "Only an adult of the household can save something for everyone."
# Sentences that are a definite answer, so a caller can report them as a fact rather than
# as a change it could not confirm.
DEFINITE = frozenset({REMEMBERED, PENDING, FORGOT, NOT_FOUND, SHARED_MEMORY,
                      HOUSEHOLD_REMEMBERED, HOUSEHOLD_PENDING, HOUSEHOLD_REFUSED})


def delete_command(text: str) -> re.Match | None:
    """The clause asking for a memory to be removed, unless a negation governs it."""
    for match in DELETE.finditer(text):
        # Only the clause the command is in can negate it: "No, that's wrong, delete that
        # memory" is a deletion, "don't delete that memory" is not.
        clause = re.split(r"[.,;:!?]|\bbut\b", text[:match.start()], flags=re.IGNORECASE)[-1]
        if not NEGATED.search(clause):
            return match
    return None


async def hide_conversations(connection, person: str, subject: str) -> int:
    """Stop recalling the speaker's own past turns and episodes about a forgotten subject.

    Only with memory v2 on, and only for a named subject: "forget that" points at the last
    memory, not at a topic. Rows stay for export and erasure; they are just never recalled.
    """
    settings = memory_v2_settings.peek()
    words = sorted(content_words(subject))
    if settings is None or not settings.enabled or not words:
        return 0
    query = " & ".join(words)
    turns = (await connection.execute(text("""
        UPDATE conversation_turns SET recallable = false
        WHERE person_key = :person AND recallable
            AND tsv @@ to_tsquery('simple', :subject)
    """), {"person": person, "subject": query})).rowcount
    episodes = (await connection.execute(text("""
        UPDATE episodes SET recallable = false
        WHERE person_key = :person AND COALESCE(recallable, true)
            AND tsv @@ to_tsquery('simple', :subject)
    """), {"person": person, "subject": query})).rowcount
    return int(turns or 0) + int(episodes or 0)


async def reply(turn, state, trace, *, until: datetime | None = None) -> str | None:
    """Answer remember/forget/recall/review commands; a remembered fact may carry an end.

    ``until`` is the first moment the fact stops holding; without it the fact's own words
    ("until January", "this week") name the end, and otherwise it holds for good.
    """
    remember, forget, recall, review = (pattern.fullmatch(turn.text) for pattern in (REMEMBER, FORGET, RECALL, REVIEW))
    command = forget[1] if forget is not None else None
    corrected = False
    if forget is None and (deleted := delete_command(turn.text)) is not None:
        forget, corrected = deleted, True
        command = deleted[1] or "that"
    if not (remember or forget or recall or review):
        return None
    principal = turn._principal
    trusted = principal and principal.allows("memory")
    if not principal or not principal.person_key or not (trusted or (remember and principal.trust == "probable")):
        return "I need to know who's speaking before I can use personal memories."
    params = {"person": principal.person_key, "turn": turn.turn_id, "assistant": turn.assistant_id}
    started = perf_counter()
    async with state.db.begin() as connection:
        enabled = (await connection.execute(text(
            "SELECT key, timezone FROM people WHERE key = :person AND enabled FOR KEY SHARE"), params)).first()
        if enabled is None:
            return "This profile is unavailable."
        if forget:
            await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(CAST(CAST(:turn AS uuid) AS text)))"), params)
            prior = await connection.scalar(text("""
                SELECT memory_id FROM memory_events WHERE person = :person AND kind = 'forget'
                    AND detail->>'turn_id' = CAST(CAST(:turn AS uuid) AS text) LIMIT 1
            """), params)
            if prior is not None:
                trace.record("memory.forget", started, "duplicate")
                trace.diagnostic("memory.forget", memory_ids=[prior])
                return FORGOT
        if remember:
            params.update(content=remember[1].strip(), status="active" if trusted else "pending")
            if not params["content"]:
                return "What would you like me to remember?"
            params["expires"] = until or derive_until(params["content"], enabled.timezone or "UTC")
            await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(CAST(CAST(:turn AS uuid) AS text)))"), params)
            await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:person))"), params)
            memory_id = await connection.scalar(text("""
                INSERT INTO memories (assistant, person, category, content, status, source_turn_id, sensitivity,
                                      expires_at)
                SELECT :assistant, :person, 'fact', :content, :status, :turn, 'private', :expires
                WHERE NOT EXISTS (SELECT 1 FROM memories WHERE person = :person AND scope = 'person'
                    AND (source_turn_id = :turn OR (status = :status AND deleted_at IS NULL
                        AND lower(content) = lower(:content))))
                RETURNING id
            """), params)
            if memory_id is not None:
                await record_event(connection, person=principal.person_key, kind="remember", memory_id=memory_id)
            response = REMEMBERED if trusted else PENDING
            ids = [memory_id] if memory_id else []
            stage = "memory.remember"
        elif review:
            status = "active" if review[1].casefold() == "approve" else "rejected"
            memory_id = await connection.scalar(text("""
                UPDATE memories SET status = :status, updated_at = clock_timestamp()
                WHERE id = (SELECT id FROM memories
                    WHERE person = :person AND scope = 'person' AND status = 'pending'
                        AND (expires_at IS NULL OR expires_at > now())
                        AND (sensitivity = 'normal' OR :private)
                    ORDER BY updated_at DESC, id DESC LIMIT 1)
                  AND status = 'pending' RETURNING id
            """), {**params, "status": status, "private": not principal.shared})
            if memory_id is not None:
                await record_event(connection, person=principal.person_key, kind="remember", memory_id=memory_id,
                                   detail={"status": status, "turn_id": str(turn.turn_id)})
            ids = [memory_id] if memory_id else []
            response = ("I approved your latest suggestion." if status == "active" else "I rejected your latest suggestion."
                        ) if memory_id else "There are no suggestions to review here."
            stage = "memory.review"
        elif principal.shared:
            return "Open a private session to review or forget personal memories."
        elif recall:
            rows = (await connection.execute(text("""
                SELECT id, content FROM memories
                WHERE person = :person AND scope = 'person' AND status = 'active' AND deleted_at IS NULL
                    AND (expires_at IS NULL OR expires_at > now())
                ORDER BY updated_at DESC LIMIT 10
            """), params)).all()
            ids = [row.id for row in rows]
            response = "Here are the latest things I remember. " + " ".join(
                row.content.rstrip(".") + "." for row in rows
            ) if rows else "I have no personal memories to list."
            stage = "memory.recall"
        else:
            params["query"] = command.strip().rstrip(".")
            memory_id = await connection.scalar(text("""
                UPDATE memories SET status = 'forgotten', deleted_at = now(), updated_at = now()
                WHERE id = (SELECT id FROM memories
                    WHERE person = :person AND scope = 'person' AND status = 'active' AND deleted_at IS NULL
                      AND (lower(content) = lower(:query)
                           OR (lower(:query) = 'that' AND source = 'explicit' AND source_turn_id IS NOT NULL))
                    ORDER BY updated_at DESC, id DESC LIMIT 1)
                  AND deleted_at IS NULL
                RETURNING id
            """), params)
            if memory_id is not None:
                await record_event(connection, person=principal.person_key, kind="forget", memory_id=memory_id,
                                   detail={"turn_id": str(turn.turn_id)})
            ids = [memory_id] if memory_id else []
            response = FORGOT if memory_id else (SHARED_MEMORY if corrected else NOT_FOUND)
            hidden = await hide_conversations(connection, principal.person_key, params["query"])
            if hidden:
                trace.diagnostic("memory.forget.conversations", hidden=hidden)
                response = (FORGOT if memory_id else "Done") + \
                    f" I also set aside {hidden} past conversation{'s' if hidden > 1 else ''} about it."
            stage = "memory.forget"
    trace.record(stage, started)
    trace.diagnostic(stage, memory_ids=ids)
    return response


async def remember_household(turn, state, trace, content: str, *, until: datetime | None = None) -> str:
    """Save a fact about the home or the family as a whole: a household memory.

    It is recalled for everyone, so it is always of normal sensitivity, and only an adult
    the server identified may write one. It is saved at once only on verified trust (a console
    session or another authenticated channel) whose person is a console administrator; a
    recognized or probable voice is not a sign-in, so that memory, like anybody else's, waits
    on the Memory page, as a learned household fact does.
    """
    principal = turn._principal
    if not principal or not principal.person_key or not principal.allows("memory"):
        return "I need to know who's speaking before I can save a household memory."
    if principal.kind != "adult":
        return HOUSEHOLD_REFUSED
    content = content.strip()
    if not content:
        return "What would you like me to remember?"
    params = {"person": principal.person_key, "turn": turn.turn_id, "assistant": turn.assistant_id,
              "content": content, "household": HOUSEHOLD}
    started = perf_counter()
    async with state.db.begin() as connection:
        speaker = (await connection.execute(text("""
            SELECT p.timezone, EXISTS (
                SELECT 1 FROM person_identities i JOIN local_users u ON u.username = i.value
                WHERE i.person_key = p.key AND i.kind = 'console_user' AND u.role = 'admin'
            ) AS admin
            FROM people p WHERE p.key = :person AND p.enabled FOR KEY SHARE OF p
        """), params)).first()
        if speaker is None:
            return "This profile is unavailable."
        params["status"] = "active" if speaker.admin and principal.trust == "verified" else "pending"
        params["expires"] = until or derive_until(content, speaker.timezone or "UTC")
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:household))"), params)
        memory_id = await connection.scalar(text("""
            INSERT INTO memories (assistant, person, scope, category, content, status, source,
                                  source_turn_id, sensitivity, expires_at)
            SELECT :assistant, :household, 'household', 'fact', :content, :status, 'explicit',
                :turn, 'normal', :expires
            WHERE NOT EXISTS (SELECT 1 FROM memories WHERE person = :household AND scope = 'household'
                AND (source_turn_id = :turn OR (status IN ('active', 'pending') AND deleted_at IS NULL
                    AND lower(content) = lower(:content))))
            RETURNING id
        """), params)
        if memory_id is not None:
            await record_event(connection, person=HOUSEHOLD, kind="remember", memory_id=memory_id,
                               detail={"source": "explicit", "status": params["status"],
                                       "by": principal.person_key, "turn_id": str(turn.turn_id)})
    trace.record("memory.remember", started)
    trace.diagnostic("memory.remember", memory_ids=[memory_id] if memory_id else [], scope="household")
    return HOUSEHOLD_REMEMBERED if params["status"] == "active" else HOUSEHOLD_PENDING
