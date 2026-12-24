"""The owner's phone on the PC side (android-app-plan/04): turns, STOP, shared cards, snapshots."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from test_controller import (
    STOPPED_TEXT,
    FakeAsker,
    FakeClient,
    FakeConfirmer,
    TurnResult,
    action,
    build,
    wait_until,
)

from biflok_desktop_bee import protocol
from biflok_desktop_bee.config import Config
from biflok_desktop_bee.remote_confirm import RemoteAnswers, first_answer
from biflok_desktop_bee.snapshot import take_snapshot


class RemoteClient(FakeClient):
    """A fake client that also records the phone-relay messages the controller sends."""

    def __init__(self, script=None) -> None:
        super().__init__(script)
        self.sent: list = []

    async def send_remote(self, message) -> bool:
        self.sent.append(message)
        return True

    def of(self, kind: str) -> list:
        return [message for message in self.sent if message.type == kind]


def remote_turn(allow: bool = False, turn_id: str = "p1", text: str = "What is on my screen?"):
    return protocol.RemoteTurn(id=turn_id, text=text, allow_actions=allow)


async def phone_bee(tmp_path, script=None, **kwargs):
    bee = await build(tmp_path, client=RemoteClient(script), **kwargs)
    bee.controller.set_remote(True)
    return bee


# -- Settings (D-01) -----------------------------------------------------------------------


def test_the_phone_settings_default_off_and_on_and_persist(tmp_path):
    assert Config().remote_allowed is False and Config().remote_may_drive is True
    config = Config.from_table({"remote_allowed": True, "remote_may_drive": False})
    assert (config.remote_allowed, config.remote_may_drive) == (True, False)


async def test_remote_state_is_sent_after_welcome_and_when_it_changes(tmp_path):
    bee = await build(tmp_path, client=RemoteClient())
    bee.client.on_connected()
    await wait_until(lambda: bee.client.of("remote.state"))
    assert bee.client.of("remote.state")[-1].allowed is False
    bee.controller.set_remote(True)
    await wait_until(lambda: any(m.allowed for m in bee.client.of("remote.state")))
    await asyncio.sleep(0.02)
    count = len(bee.client.of("remote.state"))
    bee.controller.set_remote(True)
    await asyncio.sleep(0.02)
    assert len(bee.client.of("remote.state")) == count  # unchanged state is not repeated


# -- Remote turns (D-02) -------------------------------------------------------------------


async def test_a_phone_turn_runs_the_typed_turn_path_with_its_origin_and_id(tmp_path):
    bee = await phone_bee(tmp_path)
    await bee.controller.handle_remote(remote_turn())
    turn = bee.client.turns[-1]
    assert (turn["origin"], turn["turn_id"], turn["allow_actions"]) == ("phone", "p1", False)
    assert ("user", "What is on my screen?") in [tuple(e) for e in bee.view.entries]


async def test_a_phone_turn_is_refused_when_not_allowed_paused_or_busy(tmp_path):
    bee = await build(tmp_path, client=RemoteClient())
    assert await bee.controller.start_remote_turn(remote_turn()) is False  # opt-in is off
    bee.controller.set_remote(True)
    bee.controller.pause()
    assert await bee.controller.start_remote_turn(remote_turn()) is False
    bee.controller.resume()
    bee.controller.set_screen_locked(True)
    assert await bee.controller.start_remote_turn(remote_turn()) is False
    assert bee.client.turns == []


async def test_let_it_drive_is_the_phones_and_the_pcs_together(tmp_path):
    bee = await phone_bee(tmp_path)
    await bee.controller.handle_remote(remote_turn(allow=True))
    assert bee.client.turns[-1]["allow_actions"] is True
    assert bee.controller.allow_actions is False  # the PC's own toggle is untouched
    bee.controller.set_remote(True, may_drive=False)
    await bee.controller.handle_remote(remote_turn(allow=True, turn_id="p2"))
    assert bee.client.turns[-1]["allow_actions"] is False


async def test_a_phone_turn_that_may_drive_runs_a_click_and_a_desktop_turn_still_may_not(tmp_path):
    async def script(client, turn, cancel):
        result = await turn["on_action"](action("desktop.click", {"x": 100, "y": 100}))
        script.results.append(result)
        return TurnResult(turn_id="p1", text="Clicked.")

    script.results = []
    bee = await phone_bee(tmp_path, script)
    await bee.controller.handle_remote(remote_turn(allow=True))
    assert script.results[0].ok is True
    await bee.controller.ask("Click it")
    assert script.results[1].ok is False  # Let it drive is off on the PC


async def test_remote_cancel_is_the_stop_path_and_releases_the_keys(tmp_path):
    results = []

    async def script(client, turn, cancel):
        await bee.controller.input.key_down("ctrl+t")  # held through the whole STOP
        await cancel.wait()
        results.append(await turn["on_action"](action("desktop.click", {"x": 100, "y": 100})))
        return TurnResult(turn_id="p1", text="", stopped="cancelled")

    bee = await phone_bee(tmp_path, script)
    task = asyncio.create_task(bee.controller.handle_remote(remote_turn(allow=True)))
    await wait_until(lambda: bee.controller.input.holding)
    await bee.controller.handle_remote(protocol.RemoteCancel(re="p1"))
    await asyncio.wait_for(task, 2)
    assert bee.client.cancelled == 1
    assert bee.controller.input.holding is False
    assert results[0].ok is False
    assert not bee.controller.busy
    assert STOPPED_TEXT in bee.view.notices


async def test_remote_cancel_for_another_turn_is_ignored(tmp_path):
    async def script(client, turn, cancel):
        await asyncio.sleep(0.05)
        return TurnResult(turn_id="p1", text="ok")

    bee = await phone_bee(tmp_path, script)
    task = asyncio.create_task(bee.controller.handle_remote(remote_turn()))
    await wait_until(lambda: bee.controller.busy)
    await bee.controller.handle_remote(protocol.RemoteCancel(re="someone-else"))
    await task
    assert bee.client.cancelled == 0


async def test_remote_watch_and_the_phone_chip(tmp_path):
    bee = await phone_bee(tmp_path)
    await bee.controller.handle_remote(protocol.RemoteWatch(on=True))
    assert bee.controller.watching
    await bee.controller.handle_remote(protocol.RemoteWatch(on=False))
    assert not bee.controller.watching
    await bee.controller.handle_remote(protocol.RemoteAttached(phones=1))
    assert bee.controller.phones == 1


# -- Shared confirmations and questions (D-03) ---------------------------------------------


class SlowConfirmer(FakeConfirmer):
    """A card nobody clicks: it waits until it is cancelled."""

    def __init__(self) -> None:
        super().__init__(answer=False)
        self.cancelled = False

    async def confirm(self, prompt):
        self.prompts.append(prompt)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return False


def confirmed_script():
    async def script(client, turn, cancel):
        result = await turn["on_action"](action(
            "desktop.type_submit", {"text": "hello"}, needs_confirmation=True, request_id="a1"))
        script.results.append(result)
        return TurnResult(turn_id="p1", text="Sent.")

    script.results = []
    return script


async def test_the_phone_answers_a_confirm_card_first(tmp_path):
    script = confirmed_script()
    confirmer = SlowConfirmer()
    bee = await phone_bee(tmp_path, script, confirmer=confirmer)
    task = asyncio.create_task(bee.controller.handle_remote(remote_turn(allow=True)))
    await wait_until(lambda: bee.client.of("confirm.pending"))
    pending = bee.client.of("confirm.pending")[0]
    assert (pending.re, pending.reason) == ("a1", "irreversible")
    await bee.controller.handle_remote(protocol.RemoteConfirm(re="a1", ok=True))
    await asyncio.wait_for(task, 2)
    assert script.results[0].ok is True
    assert bee.client.of("confirm.done")[0] == protocol.ConfirmDone(re="a1", ok=True, by="phone")
    assert confirmer.cancelled  # the PC's card went away


async def test_a_local_click_answers_first_and_the_phone_hears_who(tmp_path):
    script = confirmed_script()
    bee = await phone_bee(tmp_path, script, confirmer=FakeConfirmer(answer=False))
    await bee.controller.handle_remote(remote_turn(allow=True))
    assert script.results[0].ok is False
    assert bee.client.of("confirm.done")[0].by == "desktop"


async def test_a_card_nobody_answers_times_out_as_declined():
    sent = []

    async def send(message):
        sent.append(message)

    answers = RemoteAnswers(send, timeout=0.05)
    never = asyncio.get_running_loop().create_future()
    assert await answers.confirm("a1", never, text="Send?", reason="irreversible") is False
    assert sent[-1] == protocol.ConfirmDone(re="a1", ok=False, by="timeout")


async def test_without_phones_a_desktop_turn_does_not_share_its_card(tmp_path):
    script = confirmed_script()
    bee = await build(tmp_path, script=script, client=RemoteClient(script),
                      confirmer=FakeConfirmer(answer=True))
    bee.controller.set_allow_actions(True)
    await bee.controller.ask("Send it")
    assert bee.client.of("confirm.pending") == []


async def test_a_refused_action_stays_refused_during_a_phone_turn(tmp_path):
    async def script(client, turn, cancel):
        result = await turn["on_action"](action("desktop.key", {"keys": "ctrl+alt+Delete"},
                                                request_id="a9"))
        script.results.append(result)
        return TurnResult(turn_id="p1", text="")

    script.results = []
    bee = await phone_bee(tmp_path, script, confirmer=FakeConfirmer(answer=True))
    await bee.controller.handle_remote(remote_turn(allow=True))
    assert script.results[0].ok is False
    assert bee.client.of("confirm.pending") == []  # refusals never become a phone question
    await bee.controller.handle_remote(protocol.RemoteConfirm(re="a9", ok=True))  # ignored


async def test_the_phone_answers_a_question(tmp_path):
    class SlowAsker(FakeAsker):
        async def ask(self, question, timeout=None):
            self.questions.append((question, timeout))
            await asyncio.Event().wait()

    async def script(client, turn, cancel):
        request = protocol.ActionRequest(id="q1", re="p1", tool="desktop.ask_user",
                                         args={"question": "Which folder?"})
        script.results.append(await turn["on_action"](request))
        return TurnResult(turn_id="p1", text="")

    script.results = []
    asker = SlowAsker()
    bee = await phone_bee(tmp_path, script, asker=asker)
    task = asyncio.create_task(bee.controller.handle_remote(remote_turn()))
    await wait_until(lambda: bee.client.of("ask.pending"))
    assert asker.questions[0][1] > 150  # the PC's card waits as long as the phone may
    await bee.controller.handle_remote(protocol.RemoteAnswer(re="q1", text="Downloads"))
    await asyncio.wait_for(task, 2)
    assert (script.results[0].ok, script.results[0].note) == (True, "Downloads")
    assert bee.client.of("ask.done")[0].by == "phone"


async def test_first_answer_reports_the_local_card():
    async def local():
        return True

    remote = asyncio.get_running_loop().create_future()
    assert await first_answer(local(), remote, 1) == (True, "desktop")
    assert remote.cancelled()


# -- Snapshots (D-04) ----------------------------------------------------------------------


async def test_a_snapshot_sends_the_masked_frame_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bee = await phone_bee(tmp_path)
    await bee.controller.handle_remote(protocol.RemoteSnapshot(id="s1"))
    result = bee.client.of("snapshot.result")[0]
    assert result.re == "s1" and result.frame.startswith("data:image/jpeg;base64,")
    assert result.private is False
    assert {p.name for p in tmp_path.iterdir()} <= {"notes.db", "notes.db-wal", "notes.db-shm"}


async def test_a_private_window_answers_private_without_a_frame():
    result = await take_snapshot("s1", latest_frame=lambda: object(), is_private=lambda: True,
                                 active_window=lambda: None)
    assert (result.frame, result.private) == (None, True)


async def test_a_snapshot_waits_briefly_for_the_first_frame():
    frames = [None, None]

    async def sleep(_seconds):
        frames.pop()

    result = await take_snapshot("s1", latest_frame=lambda: None,
                                 is_private=lambda: False, active_window=lambda: None,
                                 wait=0.3, sleep=sleep)
    assert result.frame is None and result.private is False


async def test_a_pc_that_does_not_allow_its_phone_sends_no_screen(tmp_path):
    bee = await build(tmp_path, client=RemoteClient())
    await bee.controller.handle_remote(protocol.RemoteSnapshot(id="s1"))
    assert bee.client.of("snapshot.result")[0].frame is None


# -- Review fixes ---------------------------------------------------------------------------


async def test_an_action_for_a_turn_that_is_over_is_refused(tmp_path):
    class TrackingClient(RemoteClient):
        current_turn_id = "now"

    async def script(client, turn, cancel):
        late = action("desktop.click", {"x": 100, "y": 100})  # re="turn-1", not "now"
        script.results.append(await turn["on_action"](late))
        return TurnResult(turn_id="now", text="")

    script.results = []
    bee = await build(tmp_path, client=TrackingClient(script))
    bee.controller.set_allow_actions(True)
    await bee.controller.ask("click")
    assert script.results[0].ok is False and "over" in script.results[0].error
    assert bee.platform.events_of("button") == []


async def test_opting_out_stops_a_phone_turn_in_flight(tmp_path):
    async def script(client, turn, cancel):
        await cancel.wait()
        return TurnResult(turn_id="p1", text="", stopped="cancelled")

    bee = await phone_bee(tmp_path, script)
    task = asyncio.create_task(bee.controller.handle_remote(remote_turn()))
    await wait_until(lambda: bee.controller.busy)
    bee.controller.set_remote(False)
    await asyncio.wait_for(task, 2)
    assert bee.client.cancelled == 1


async def test_a_cancelled_shared_card_still_tells_the_phone_it_closed():
    sent = []

    async def send(message):
        sent.append(message)

    answers = RemoteAnswers(send, timeout=5)
    never = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(answers.confirm("a1", never, text="Send?", reason="irreversible"))
    await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert sent[-1] == protocol.ConfirmDone(re="a1", ok=False, by="desktop")


async def test_stop_closes_shared_cards_as_declined():
    sent = []

    async def send(message):
        sent.append(message)

    answers = RemoteAnswers(send, timeout=5)
    never = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(answers.confirm("a1", never, text="Send?", reason="irreversible"))
    await asyncio.sleep(0.01)
    answers.cancel_all()
    assert await task is False
    assert sent[-1] == protocol.ConfirmDone(re="a1", ok=False, by="desktop")


async def test_a_notice_from_biflok_shows_as_a_desktop_notification(tmp_path):
    bee = await build(tmp_path, client=RemoteClient())
    shown = []
    bee.controller._tray = SimpleNamespace(show_notice=lambda title, text: shown.append((title, text)))
    await bee.controller.handle_remote(
        protocol.Notice(id="7", title="Reminder", text="Stand up and stretch.")
    )
    assert shown == [("Reminder", "Stand up and stretch.")]
    assert bee.view.notices[-1] == "Reminder: Stand up and stretch."
