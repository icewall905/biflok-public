"""The Home Assistant bee: a seeded bee whose live state follows the latest conversation turn."""

from datetime import datetime, timedelta, timezone

from biflok.hive.schema import HOME_ASSISTANT_BEE
from biflok.hive.seeds import AGENT_SEEDS
from biflok.hive.state import DONE, IDLE, NEEDS_YOU, RUNNING, _conversation_state, _row_state

NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)


def _turn(minutes_ago: int, *, outcome: str = "ok", output: str = "Lights are on.") -> dict:
    return {"id": 1, "outcome": outcome, "created_at": NOW - timedelta(minutes=minutes_ago),
            "output": output}


def test_home_assistant_bee_is_a_builtin_seed_without_tools_or_board_turns():
    entry = next(item for item in AGENT_SEEDS if item["id"] == HOME_ASSISTANT_BEE)
    assert entry["name"] == "Home Assistant"
    assert entry["role"] == "speaker"
    assert entry["pack"] is None
    assert entry["board"] is False


def test_an_idle_bee_shows_its_latest_reply():
    derived = _row_state(None, [], None, None)
    assert derived["state"] == IDLE
    shown = _conversation_state(derived, _turn(2, output="  Lights are\non. "))
    assert shown["state"] == shown["status"] == DONE
    assert shown["text"] == shown["summary"] == "Lights are on."
    assert shown["updated_at"] == NOW - timedelta(minutes=2)


def test_a_failed_turn_reads_as_a_failed_reply_not_as_needs_you():
    shown = _conversation_state(_row_state(None, [], None, None), _turn(1, outcome="failed"))
    assert shown["state"] == DONE
    assert shown["text"] == "Reply failed"


def test_running_and_waiting_automations_keep_priority():
    running = _row_state(None, [], {"id": 3, "automation_id": 1, "summary": "", "started_at": NOW},
                         None)
    assert _conversation_state(running, _turn(0)) is running
    waiting = _row_state(None, [{"id": 1, "status": "needs_you"}], None, None)
    assert waiting["state"] == NEEDS_YOU
    assert _conversation_state(waiting, _turn(0)) is waiting
    assert running["state"] == RUNNING


def test_a_newer_run_beats_an_older_turn_and_no_turn_changes_nothing():
    run = {"id": 9, "automation_id": 1, "outcome": "success", "summary": "Ran",
           "started_at": NOW, "finished_at": NOW}
    derived = _row_state(run, [], None, None)
    assert _conversation_state(derived, _turn(5)) is derived
    assert _conversation_state(derived, None) is derived


def test_state_names_the_running_automation_and_the_next_one():
    automations = [{"id": 1, "title": "Nightly check", "status": "active"},
                   {"id": 2, "title": "Morning brief", "status": "active"}]
    unfinished = {"id": 9, "automation_id": 1, "summary": "", "started_at": NOW}
    shown = _row_state({"automation_id": 2, "summary": "Old result"}, automations, unfinished,
                       NOW, "Morning brief")
    assert shown["state"] == RUNNING
    assert shown["automation_title"] == "Nightly check"
    assert shown["next_title"] == "Morning brief"
    # A conversation reply is not the last automation's work.
    replied = _conversation_state(_row_state(None, automations, None, None), _turn(0))
    assert replied["automation_title"] is None
