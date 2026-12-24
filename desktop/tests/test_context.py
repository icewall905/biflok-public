"""Context assembly (05 §5.3): the caps, the previous-session rule and the 8 KB budget."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from biflok_desktop_bee.context import (
    CONTEXT_MAX_BYTES,
    NOTES_MAX_CHARS,
    NOTES_MAX_COUNT,
    PINNED_MAX_NOTES,
    PREVIOUS_SESSION_LABEL,
    PREVIOUS_SESSION_MAX_AGE_MINUTES,
    PREVIOUS_SUMMARY_MAX_CHARS,
    SUMMARY_MAX_CHARS,
    assemble_context,
    context_size,
    empty_context,
)
from biflok_desktop_bee.notes import NotesStore, SessionNotFound
from biflok_desktop_bee.protocol import TurnStart

BASE = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)


def minutes(count: int) -> datetime:
    return BASE + timedelta(minutes=count)


@pytest.fixture
def store(tmp_path):
    """A store of its own, with no startup purge so timestamps stay as written."""
    with NotesStore(tmp_path / "notes.db", purge_on_open=False) as opened:
        yield opened


def older_session(store, summary: str = "") -> str:
    """A finished session two hours ago, optionally already summarized."""
    session = store.start_session(now=BASE - timedelta(hours=2), title="earlier")
    if summary:
        store.set_summary(session.id, summary, now=BASE - timedelta(hours=2))
    store.end_session(now=BASE - timedelta(hours=1))
    return session.id


# -- The shape the protocol takes ------------------------------------------------------------


def test_the_context_is_exactly_what_turn_start_takes(store):
    earlier = older_session(store)
    store.add_note("pinned reminder", session_id=earlier, at=BASE - timedelta(hours=2), pinned=True)
    session = store.start_session(now=BASE)
    store.add_note("wrote the invoice", session_id=session.id, at=BASE, app="kate")
    store.set_summary(session.id, "Doing invoices", now=minutes(1))

    context = assemble_context(store, now=minutes(2))

    assert set(context) == {"summary", "notes", "pinned"}
    assert context == {
        "summary": "Doing invoices",
        "notes": [{"at": "2026-12-16T10:00:00Z", "text": "wrote the invoice", "app": "kate"}],
        "pinned": ["pinned reminder"],
    }
    # And the protocol model accepts it as it stands.
    turn = TurnStart(
        type="turn.start", id="t-1", text="what am I doing?", context=context, allow_actions=False
    )
    assert turn.context.summary == "Doing invoices"
    assert [note.text for note in turn.context.notes] == ["wrote the invoice"]
    assert turn.context.notes[0].app == "kate"
    assert turn.context.pinned == ["pinned reminder"]
    assert json.loads(turn.model_dump_json())["context"] == context


def test_no_session_yet_means_an_empty_context(store):
    assert assemble_context(store, now=BASE) == empty_context()


def test_an_unknown_session_id_is_an_error(store):
    with pytest.raises(SessionNotFound):
        assemble_context(store, session_id="nope", now=BASE)


# -- Summary ---------------------------------------------------------------------------------


def test_the_summary_is_capped_at_1200_characters(store):
    session = store.start_session(now=BASE)
    store.add_note("a note", session_id=session.id, at=BASE)
    store.set_summary(session.id, "s" * (SUMMARY_MAX_CHARS * 4))

    context = assemble_context(store, now=minutes(1))

    assert len(context["summary"]) == SUMMARY_MAX_CHARS
    assert context["summary"] == "s" * SUMMARY_MAX_CHARS


@pytest.mark.parametrize("age", [9, 11])
def test_the_previous_session_summary_rides_along_at_nine_minutes_but_not_at_eleven(store, age):
    older_session(store, summary="Earlier: set up the invoicing sheet")
    session = store.start_session(now=BASE)
    store.set_summary(session.id, "Current work", now=BASE)

    context = assemble_context(store, now=BASE + timedelta(minutes=age))

    if age < PREVIOUS_SESSION_MAX_AGE_MINUTES:
        assert context["summary"] == (
            "Current work\n\n" + PREVIOUS_SESSION_LABEL + "Earlier: set up the invoicing sheet"
        )
    else:
        assert context["summary"] == "Current work"


@pytest.mark.parametrize("age", [0, 9])
def test_the_previous_session_summary_is_sent_while_the_session_is_young(store, age):
    older_session(store, summary="What came before")
    session = store.start_session(now=BASE)
    store.set_summary(session.id, "What is happening now", now=BASE)

    context = assemble_context(store, now=BASE + timedelta(minutes=age))

    assert PREVIOUS_SESSION_LABEL + "What came before" in context["summary"]
    assert context["summary"].startswith("What is happening now")


def test_exactly_ten_minutes_is_no_longer_young(store):
    older_session(store, summary="What came before")
    session = store.start_session(now=BASE)
    store.set_summary(session.id, "What is happening now", now=BASE)

    context = assemble_context(
        store, now=BASE + timedelta(minutes=PREVIOUS_SESSION_MAX_AGE_MINUTES)
    )

    assert context["summary"] == "What is happening now"


def test_without_a_current_summary_the_previous_one_leads(store):
    older_session(store, summary="What came before")
    store.start_session(now=BASE)

    context = assemble_context(store, now=minutes(1))

    assert context["summary"] == PREVIOUS_SESSION_LABEL + "What came before"


def test_a_previous_session_without_a_summary_adds_nothing(store):
    older_session(store)
    store.start_session(now=BASE)

    assert assemble_context(store, now=minutes(1))["summary"] == ""


def test_the_previous_summary_is_capped_at_600_characters(store):
    older_session(store, summary="p" * (PREVIOUS_SUMMARY_MAX_CHARS * 5))
    session = store.start_session(now=BASE)
    store.set_summary(session.id, "Current work", now=BASE)

    context = assemble_context(store, now=minutes(1))

    sent_previous = context["summary"].split(PREVIOUS_SESSION_LABEL, 1)[1]
    assert sent_previous == "p" * PREVIOUS_SUMMARY_MAX_CHARS
    assert context["summary"].startswith("Current work\n\n")


# -- Notes -----------------------------------------------------------------------------------


def test_the_notes_are_this_session_s_last_unfolded_ones_newest_last(store):
    earlier = older_session(store)
    store.add_note("another session", session_id=earlier, at=BASE - timedelta(hours=1))
    session = store.start_session(now=BASE)
    first = store.add_note("first", session_id=session.id, at=BASE, app="kate")
    store.add_note("second", session_id=session.id, at=minutes(1))
    store.add_note("third", session_id=session.id, at=minutes(2), app="firefox")
    store.fold_notes([first.id])  # already part of the summary: not context any more

    context = assemble_context(store, now=minutes(3))

    assert [note["text"] for note in context["notes"]] == ["second", "third"]
    assert [note["app"] for note in context["notes"]] == [None, "firefox"]
    assert [note["at"] for note in context["notes"]] == [
        "2026-12-16T10:01:00Z",
        "2026-12-16T10:02:00Z",
    ]


def test_at_most_25_notes_are_sent_newest_last(store):
    session = store.start_session(now=BASE)
    for index in range(NOTES_MAX_COUNT + 5):
        store.add_note(f"n{index:02d}", session_id=session.id, at=BASE + timedelta(seconds=index))

    context = assemble_context(store, now=minutes(1))

    assert len(context["notes"]) == NOTES_MAX_COUNT
    # The newest 25, in order, so the oldest five were dropped.
    assert [note["text"] for note in context["notes"]] == [
        f"n{index:02d}" for index in range(5, NOTES_MAX_COUNT + 5)
    ]


def test_no_more_than_4000_characters_of_notes_are_sent(store):
    session = store.start_session(now=BASE)
    for index in range(NOTES_MAX_COUNT):
        store.add_note(
            f"n{index:02d} " + "x" * 290, session_id=session.id, at=BASE + timedelta(seconds=index)
        )

    context = assemble_context(store, now=minutes(1))

    sent = [note["text"] for note in context["notes"]]
    assert 0 < len(sent) < NOTES_MAX_COUNT  # fewer notes than the count cap allows
    assert sum(len(text) for text in sent) <= NOTES_MAX_CHARS
    # Again the newest ones, oldest first: a suffix of the whole session.
    everything = [note.text for note in store.notes(session.id)]
    assert sent == everything[len(everything) - len(sent):]


def test_a_note_text_may_hold_any_utf8(store):
    session = store.start_session(now=BASE)
    store.add_note("Zahlung für die Rechnung 日本語 ✅", session_id=session.id, at=BASE, app="kate")

    context = assemble_context(store, now=minutes(1))

    assert context["notes"][0]["text"] == "Zahlung für die Rechnung 日本語 ✅"
    assert context_size(context) == len(
        json.dumps(context, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )


# -- Pinned notes ----------------------------------------------------------------------------


def test_pinned_notes_come_from_every_session_newest_first_and_stop_at_ten(store):
    sessions = [store.start_session(now=minutes(index)) for index in range(3)]
    for index in range(PINNED_MAX_NOTES + 2):
        store.add_note(
            f"pinned {index:02d}",
            session_id=sessions[index % 3].id,
            at=BASE + timedelta(minutes=index),
            pinned=True,
        )

    context = assemble_context(store, now=minutes(30))

    assert len(context["pinned"]) == PINNED_MAX_NOTES
    assert context["pinned"] == [
        f"pinned {index:02d}" for index in range(PINNED_MAX_NOTES + 1, 1, -1)
    ]


def test_unpinned_notes_stay_out_of_the_pinned_list(store):
    session = store.start_session(now=BASE)
    note = store.add_note("pinned once", session_id=session.id, at=BASE, pinned=True)
    store.add_note("never pinned", session_id=session.id, at=minutes(1))

    assert assemble_context(store, now=minutes(2))["pinned"] == ["pinned once"]

    store.set_pinned(note.id, False)
    assert assemble_context(store, now=minutes(3))["pinned"] == []


# -- The 8 KB cap ----------------------------------------------------------------------------

def test_the_8kb_cap_drops_the_oldest_notes_first(store):
    earlier = older_session(store)
    for index in range(6):
        store.add_note(
            f"pinned {index} " + "y" * 690,
            session_id=earlier,
            at=BASE - timedelta(hours=2) + timedelta(seconds=index),
            pinned=True,
        )
    session = store.start_session(now=BASE)
    for index in range(24):
        store.add_note(
            f"note {index:02d} " + "x" * 150,
            session_id=session.id,
            at=BASE + timedelta(seconds=index),
        )

    everything = [note.text for note in store.notes(session.id)]
    pinned = [note.text for note in store.pinned_notes()]
    untrimmed = {
        "summary": "",
        "notes": [
            {"at": note.at, "text": note.text, "app": note.app}
            for note in store.notes(session.id)
        ],
        "pinned": pinned,
    }
    # The whole session really is over the cap, so trimming has to happen.
    assert context_size(untrimmed) > CONTEXT_MAX_BYTES
    assert len(untrimmed["notes"]) == 24
    assert sum(len(text) for text in everything) <= NOTES_MAX_CHARS  # the char cap is not it

    context = assemble_context(store, now=minutes(1))

    sent = [note["text"] for note in context["notes"]]
    assert context_size(context) <= CONTEXT_MAX_BYTES
    assert 0 < len(sent) < len(everything)
    # What went is the oldest end: the rest is a suffix of the session, newest last.
    assert sent == everything[len(everything) - len(sent):]
    assert sent[-1] == everything[-1]
    # The pinned notes were not touched: the cap bit on the notes first.
    assert context["pinned"] == pinned


def test_when_the_notes_are_gone_the_cap_takes_the_oldest_pinned_notes_then_the_summary(store):
    session = store.start_session(now=BASE)
    for index in range(PINNED_MAX_NOTES):
        store.add_note(
            f"pinned {index:02d} " + "y" * 990,
            session_id=session.id,
            at=BASE + timedelta(seconds=index),
            pinned=True,
        )
    store.set_summary(session.id, "s" * SUMMARY_MAX_CHARS, now=BASE)
    store.fold_notes([note.id for note in store.notes(session.id)])  # no unfolded notes left

    untrimmed = {
        "summary": "s" * SUMMARY_MAX_CHARS,
        "notes": [],
        "pinned": [note.text for note in store.pinned_notes()],
    }
    assert context_size(untrimmed) > CONTEXT_MAX_BYTES

    context = assemble_context(store, now=minutes(1))

    assert context_size(context) <= CONTEXT_MAX_BYTES
    assert 0 < len(context["pinned"]) < PINNED_MAX_NOTES
    # The newest pinned notes survive, the oldest are what went; the summary is intact.
    assert context["pinned"] == untrimmed["pinned"][: len(context["pinned"])]
    assert context["summary"] == "s" * SUMMARY_MAX_CHARS


def test_one_oversized_note_is_left_out_instead_of_emptying_the_list(store):
    session = store.start_session(now=BASE)
    store.add_note("small note", session_id=session.id, at=BASE)
    store.add_note("huge note " + "x" * 9000, session_id=session.id, at=BASE + timedelta(seconds=1))

    context = assemble_context(store, now=minutes(1))

    assert [note["text"] for note in context["notes"]] == ["small note"]
    assert context_size(context) <= CONTEXT_MAX_BYTES


# -- The toggle ------------------------------------------------------------------------------


class _NeverRead:
    """A stand-in store that fails loudly if anything reads it."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"the store was read while 'use my notes as context' is off: {name}")


def test_turned_off_the_context_is_empty_so_only_the_question_and_frame_go():
    assert assemble_context(_NeverRead(), use_notes=False) == {
        "summary": "",
        "notes": [],
        "pinned": [],
    }


def test_turned_off_the_real_store_is_not_consulted(store):
    older_session(store, summary="Something from before")
    session = store.start_session(now=BASE)
    store.add_note("a note", session_id=session.id, at=BASE, pinned=True)
    store.set_summary(session.id, "A summary", now=BASE)

    context = assemble_context(store, now=minutes(1), use_notes=False)

    assert context == empty_context()
    turn = TurnStart(
        type="turn.start", id="t-2", text="just the question", context=context, allow_actions=False
    )
    assert turn.context.summary == ""
    assert turn.context.notes == []
    assert turn.context.pinned == []


@pytest.mark.parametrize("arrow", ["->", "→"])
def test_a_task_note_goes_without_the_answer_it_ended_with(store, arrow):
    session = store.start_session(now=BASE)
    store.add_note(f"Did: find the newest file {arrow} It is old.txt.", source="task", at=BASE)
    store.add_note("Reads a -> b in the docs", source="observer", at=minutes(1))

    texts = [note["text"] for note in assemble_context(store, now=minutes(2))["notes"]]

    assert texts == ["Did: find the newest file", "Reads a -> b in the docs"]
    assert "old.txt" in store.unfolded_notes(session.id)[0].text  # the person's own list keeps it
