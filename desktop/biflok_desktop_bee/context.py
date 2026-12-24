"""Context assembly: what rides along with every `turn.start` (05 §5.3).

The plan's table, applied here:

============================  ===============================================================
`summary`                     the current session's summary (≤ 1200 chars)
`pinned`                      pinned notes across sessions, newest first, ≤ 10
`notes`                       this session's last unfolded notes, newest last, ≤ 25 or ≤ 4000 chars
previous session              when the session is < 10 minutes old, the previous session's
                              summary (≤ 600 chars), appended to `summary`
============================  ===============================================================

Hard cap: 8 KB of context JSON. Over it, the oldest notes go first, then the oldest pinned notes,
then the summary is cut; the result always fits.

`TurnContext` (`protocol.py`) has exactly three fields — `summary`, `notes`, `pinned` — so the
previous session's summary has to travel inside `summary`; there is no fourth field for it and
this module does not invent one. `notes` entries carry `at`, `text` and `app`, which is what
`NoteEntry` accepts.

With "Use my notes as context" off, the context is empty: only the question and the frame are
sent (05 §5.3), and this module does not even read the store.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from .notes import Note, NotesStore, Session, text_for_model, utc_now

#: 05 §5.3 caps, in the order they are applied.
SUMMARY_MAX_CHARS = 1200
PINNED_MAX_NOTES = 10
NOTES_MAX_COUNT = 25
NOTES_MAX_CHARS = 4000
PREVIOUS_SUMMARY_MAX_CHARS = 600
PREVIOUS_SESSION_MAX_AGE_MINUTES = 10

#: Hard cap on the context JSON the client puts into `turn.start`.
CONTEXT_MAX_BYTES = 8 * 1024

#: What marks the previous session's summary inside `summary`.
PREVIOUS_SESSION_LABEL = "Previous session: "


def empty_context() -> dict[str, Any]:
    """The context sent when notes are turned off: nothing at all."""
    return {"summary": "", "notes": [], "pinned": []}


def assemble_context(
    store: NotesStore,
    *,
    session_id: str | None = None,
    now: datetime | None = None,
    use_notes: bool = True,
) -> dict[str, Any]:
    """Build the `turn.start` context for a question at `now` (05 §5.3).

    `session_id=None` means the session that is open. `use_notes=False` is the overlay's
    "Use my notes as context" toggle in the off position: an empty context, so the turn carries
    only the question and the frame, and no note is read. The returned dict is exactly what
    `TurnContext` takes: `{"summary": str, "notes": [{"at", "text", "app"}], "pinned": [str]}`.
    """
    if not use_notes:
        return empty_context()
    moment = utc_now() if now is None else now
    session = store.get_session(session_id) if session_id is not None else store.current_session()
    if session is None:
        return empty_context()
    context = {
        "summary": _summary_part(store, session, moment),
        "notes": _notes_part(store, session),
        "pinned": [
            note.text for note in store.pinned_notes(limit=PINNED_MAX_NOTES)
        ],
    }
    return _fit_to_budget(context)


def context_size(context: dict[str, Any]) -> int:
    """The size of the context as it goes on the wire, in bytes of UTF-8 JSON."""
    return len(json.dumps(context, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _summary_part(store: NotesStore, session: Session, moment: datetime) -> str:
    """The session summary, plus the previous session's while this one is still young."""
    summary = session.summary.strip()[:SUMMARY_MAX_CHARS].rstrip()
    if moment - session.started >= timedelta(minutes=PREVIOUS_SESSION_MAX_AGE_MINUTES):
        return summary
    previous = store.previous_session(session.id)
    if previous is None:
        return summary
    earlier = previous.summary.strip()[:PREVIOUS_SUMMARY_MAX_CHARS].rstrip()
    if not earlier:
        return summary
    labelled = f"{PREVIOUS_SESSION_LABEL}{earlier}"
    return f"{summary}\n\n{labelled}" if summary else labelled


def _notes_part(store: NotesStore, session: Session) -> list[dict[str, Any]]:
    """The newest unfolded notes that fit 25 notes and 4000 characters, oldest first.

    A note that would push the total past the character budget is left out and the older ones
    are still considered, so one unusually long note cannot empty the list.
    """
    recent = store.unfolded_notes(session.id, limit=NOTES_MAX_COUNT)
    kept: list[Note] = []
    characters = 0
    for note in reversed(recent):  # from the newest, so a budget shortage drops the oldest
        text = text_for_model(note)
        if characters + len(text) > NOTES_MAX_CHARS:
            continue
        kept.append(note)
        characters += len(text)
    kept.reverse()
    return [{"at": note.at, "text": text_for_model(note), "app": note.app} for note in kept]


def _fit_to_budget(context: dict[str, Any]) -> dict[str, Any]:
    """Trim the context in place until its JSON fits `CONTEXT_MAX_BYTES` (05 §5.3).

    Oldest notes first, then the oldest pinned notes (the list is newest first), and only then
    the summary — the summary is the part a turn is least useful without.
    """
    if context_size(context) <= CONTEXT_MAX_BYTES:
        return context
    notes = context["notes"]
    while notes and context_size(context) > CONTEXT_MAX_BYTES:
        notes.pop(0)
    pinned = context["pinned"]
    while pinned and context_size(context) > CONTEXT_MAX_BYTES:
        pinned.pop()
    while context["summary"] and context_size(context) > CONTEXT_MAX_BYTES:
        excess = context_size(context) - CONTEXT_MAX_BYTES
        summary = context["summary"]
        context["summary"] = summary[: max(0, len(summary) - max(1, excess))].rstrip()
    return context


__all__ = [
    "CONTEXT_MAX_BYTES",
    "NOTES_MAX_CHARS",
    "NOTES_MAX_COUNT",
    "PINNED_MAX_NOTES",
    "PREVIOUS_SESSION_LABEL",
    "PREVIOUS_SESSION_MAX_AGE_MINUTES",
    "PREVIOUS_SUMMARY_MAX_CHARS",
    "SUMMARY_MAX_CHARS",
    "assemble_context",
    "context_size",
    "empty_context",
]
