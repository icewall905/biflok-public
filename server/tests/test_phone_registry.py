"""The desktop registry and the phone relay (android-app-plan/03 §3.2, §3.3), without a database."""

from __future__ import annotations

import asyncio
import json
import logging
from uuid import uuid4

import pytest

from biflok.desktop import protocol
from biflok.desktop import remote_protocol as rp
from biflok.desktop.registry import DesktopRegistry, PhoneLink

FRAME = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAC0lE"
         "QVR4nGNgQAYAAA4AAamRc7EAAAAASUVORK5CYII=")
SCREEN = {"width": 1920, "height": 1080, "letterbox": {"x": 0, "y": 0, "w": 1280, "h": 720}}


class FakeSession:
    def __init__(self, person: str, *, remote: bool = True) -> None:
        self.session_id = uuid4()
        self.person_key = person
        self.token_id = 1
        caps = ["click", "type", "remote"] if remote else ["click"]
        self.hello = protocol.Hello(client="bee", version="0.1.0", platform="kde-wayland",
                                    screen=SCREEN, capabilities=caps)
        self.sent: list = []
        self.turn_task = None

        async def send(message) -> None:
            self.sent.append(message)

        self.send = send


class Phone:
    def __init__(self, person: str, *, admin: bool = False, dead: bool = False) -> None:
        self.received: list[dict] = []

        async def send(payload: str) -> None:
            if dead:
                raise RuntimeError("gone")
            self.received.append(json.loads(payload))

        self.link = PhoneLink(person_key=person, username=person, is_admin=admin, send=send)

    def of(self, kind: str) -> list[dict]:
        return [message for message in self.received if message["type"] == kind]


def run(coroutine):
    return asyncio.run(coroutine)


async def setup(person="hugo", **kwargs):
    registry = DesktopRegistry()
    session = FakeSession(person, **kwargs)
    live = await registry.register(None, session)
    return registry, session, live


def test_visibility_own_admin_and_other_person():
    async def scenario():
        registry, session, live = await setup()
        await registry.client_message(session, protocol.RemoteState(allowed=True, active_app="kate"))
        sid = live.session_id
        own = registry.visible_to("hugo", False)
        assert own[0]["controllable"] and own[0]["active_app"] == "kate"
        assert registry.visible_to("guest", False) == []
        other = registry.visible_to("admin", True)
        assert other[0]["controllable"] is False and other[0]["active_app"] is None
        assert registry.controllable(sid, "hugo")
        assert not registry.controllable(sid, "admin")
    run(scenario())


def test_not_controllable_until_the_pc_allows_it_or_without_the_capability():
    async def scenario():
        registry, _session, live = await setup()
        assert not registry.controllable(live.session_id, "hugo")
        registry2, session2, live2 = await setup(remote=False)
        await registry2.client_message(session2, protocol.RemoteState(allowed=True))
        assert not registry2.controllable(live2.session_id, "hugo")
    run(scenario())


def test_attach_refuses_another_person_even_an_admin():
    async def scenario():
        registry, session, live = await setup()
        admin = Phone("admin", admin=True)
        registry.add_phone(admin.link)
        assert await registry.attach(admin.link, live.session_id) is None
        own = Phone("hugo")
        registry.add_phone(own.link)
        assert await registry.attach(own.link, live.session_id) is live
        assert session.sent[-1] == protocol.RemoteAttached(phones=1)
        await registry.remove_phone(own.link)
        assert session.sent[-1] == protocol.RemoteAttached(phones=0)
    run(scenario())


def test_fan_out_survives_a_dead_phone():
    async def scenario():
        registry, _session, live = await setup()
        dead, alive = Phone("hugo", dead=True), Phone("hugo")
        for phone in (dead, alive):
            registry.add_phone(phone.link)
            await registry.attach(phone.link, live.session_id)
        await registry.fan_out(live.session_id, rp.PhonePong())
        assert dead.link.closed and alive.of("pong")
    run(scenario())


def turn_start(origin="desktop", remote_id=None, turn_id="t1"):
    return protocol.TurnStart(id=turn_id, text="open downloads", allow_actions=True,
                              origin=origin, remote_id=remote_id)


async def attached_phone(registry, live):
    phone = Phone(live.person_key)
    registry.add_phone(phone.link)
    await registry.attach(phone.link, live.session_id)
    return phone


def test_a_phone_turn_is_mirrored_with_the_phones_id_and_one_frame_per_result():
    async def scenario():
        registry, session, live = await setup()
        phone = await attached_phone(registry, live)
        await registry.turn_started(session, turn_start("phone", "p1"))
        await session.send(protocol.TurnStatus(re="t1", state="acting", step=1))
        await session.send(protocol.TurnDelta(re="t1", text="Opening"))
        await session.send(protocol.ActionRequest(id="a1", re="t1", tool="desktop.click",
                                                  args={"x": 1, "y": 2}, why="open"))
        await registry.action_result(session, protocol.ActionResult(re="a1", ok=True, frame=FRAME))
        await session.send(protocol.TurnReply(re="t1", text="Done.", stopped="done", steps=1))
        assert phone.of("turn.started")[0] == {"type": "turn.started", "id": "p1",
                                                "origin": "phone", "text": "open downloads"}
        assert phone.of("turn.status")[0]["re"] == "p1"
        assert phone.of("turn.delta")[0]["re"] == "p1"
        actions = phone.of("action")
        assert [a["state"] for a in actions] == ["requested", "done"]
        frames = phone.of("frame")
        assert len(frames) == 1 and frames[0]["re"] == "p1" and frames[0]["data"] == FRAME
        assert phone.of("turn.reply")[0]["re"] == "p1"
        assert [entry["role"] for entry in live.history] == ["user", "assistant"]
        assert live.client_id("p1") == "t1"
    run(scenario())


def test_a_desktop_turn_is_mirrored_without_frames():
    async def scenario():
        registry, session, live = await setup()
        phone = await attached_phone(registry, live)
        await registry.turn_started(session, turn_start())
        await session.send(protocol.ActionRequest(id="a1", re="t1", tool="desktop.look"))
        await registry.action_result(session, protocol.ActionResult(re="a1", ok=True, frame=FRAME))
        assert phone.of("turn.started")[0]["origin"] == "desktop"
        assert phone.of("frame") == []
    run(scenario())


def test_a_declined_action_is_mirrored_as_declined():
    async def scenario():
        registry, session, live = await setup()
        phone = await attached_phone(registry, live)
        await registry.turn_started(session, turn_start())
        await session.send(protocol.ActionRequest(id="a1", re="t1", tool="desktop.type_submit",
                                                  needs_confirmation=True))
        await registry.action_result(session, protocol.ActionResult(
            re="a1", ok=False, frame=FRAME, note="user declined"))
        assert phone.of("action")[-1]["state"] == "declined"
    run(scenario())


def test_confirm_and_ask_pending_and_done_reach_the_phone():
    async def scenario():
        registry, session, live = await setup()
        phone = await attached_phone(registry, live)
        await registry.turn_started(session, turn_start("phone", "p1"))
        await session.send(protocol.ActionRequest(id="a1", re="t1", tool="desktop.type_submit"))
        await registry.client_message(session, protocol.ConfirmPending(re="a1", text="Send?"))
        await registry.client_message(session, protocol.ConfirmDone(re="a1", ok=True, by="phone"))
        await registry.client_message(session, protocol.AskPending(re="a2", question="Which?"))
        await registry.client_message(session, protocol.AskDone(re="a2", by="timeout"))
        request = phone.of("confirm.request")[0]
        assert (request["id"], request["re"], request["text"]) == ("a1", "p1", "Send?")
        assert phone.of("confirm.resolved")[0] == {"type": "confirm.resolved", "re": "a1",
                                                   "ok": True, "by": "phone"}
        assert phone.of("ask.request")[0]["question"] == "Which?"
        assert phone.of("ask.resolved")[0]["by"] == "timeout"
    run(scenario())


def test_snapshot_result_goes_only_to_the_phone_that_asked_and_private_hides_the_frame():
    async def scenario():
        registry, session, live = await setup()
        asker, other = await attached_phone(registry, live), await attached_phone(registry, live)
        registry.snapshot_wait(live, asker.link, "s1")
        await registry.client_message(session, protocol.SnapshotResult(re="s1", frame=FRAME))
        assert asker.of("frame")[0]["data"] == FRAME and other.of("frame") == []
        registry.snapshot_wait(live, asker.link, "s2")
        await registry.client_message(session, protocol.SnapshotResult(
            re="s2", frame=None, private=True))
        assert asker.of("frame")[1] | {"at": None} == {"type": "frame", "re": "s2", "at": None,
                                                        "data": None, "private": True}
    run(scenario())


def test_a_snapshot_with_no_answer_times_out():
    async def scenario():
        registry, _session, live = await setup()
        phone = await attached_phone(registry, live)
        registry.snapshot_wait(live, phone.link, "s1", timeout=0.01)
        await asyncio.sleep(0.05)
        assert phone.of("error")[0]["code"] == "timeout"
    run(scenario())


def test_unregister_ends_the_session_for_its_phones_and_forgets_its_history():
    async def scenario():
        registry, session, live = await setup()
        phone = await attached_phone(registry, live)
        await registry.turn_started(session, turn_start())
        await registry.unregister(session, "normal")
        assert phone.of("session.ended")[0]["reason"] == "normal"
        assert phone.link.attached is None and registry.get(live.session_id) is None
        assert not live.history
    run(scenario())


def test_busy_while_a_phone_turn_waits_for_the_pc():
    async def scenario():
        registry, session, live = await setup()
        live.pending_turns["p1"] = __import__("time").monotonic()
        assert live.busy
        await registry.turn_started(session, turn_start("phone", "p1"))
        assert not live.busy
    run(scenario())


def test_frames_never_reach_a_log(caplog):
    async def scenario():
        registry, session, live = await setup()
        await attached_phone(registry, live)
        await registry.turn_started(session, turn_start("phone", "p1"))
        await session.send(protocol.ActionRequest(id="a1", re="t1", tool="desktop.click"))
        await registry.action_result(session, protocol.ActionResult(re="a1", ok=True, frame=FRAME))
    with caplog.at_level(logging.DEBUG):
        run(scenario())
    assert "base64" not in caplog.text


@pytest.mark.parametrize("origin, expected", [("phone", 180), ("desktop", 30)])
def test_the_action_wait_is_longer_for_a_phone_turn(origin, expected):
    from biflok.desktop import loop

    assert loop.action_timeout(turn_start(origin, "p1" if origin == "phone" else None)) == expected


# -- Review fixes ---------------------------------------------------------------------------


def test_a_stalled_phone_is_dropped_instead_of_holding_up_the_pc(monkeypatch):
    from biflok.desktop import registry as registry_module

    monkeypatch.setattr(registry_module, "PHONE_SEND_SECONDS", 0.05)

    async def scenario():
        registry, _session, live = await setup()
        stalled = PhoneLink(person_key="hugo", username="h", is_admin=False,
                            send=lambda _payload: asyncio.Event().wait())
        registry.add_phone(stalled)
        await registry.attach(stalled, live.session_id)
        await asyncio.wait_for(registry.fan_out(live.session_id, rp.PhonePong()), 1)
        assert stalled.closed
    run(scenario())


def test_a_phone_turn_the_pc_never_starts_is_answered_with_a_timeout():
    async def scenario():
        registry, _session, live = await setup()
        phone = await attached_phone(registry, live)
        registry.turn_wait(live, phone.link, "p1", timeout=0.01)
        assert live.busy
        await asyncio.sleep(0.05)
        error = phone.of("error")[0]
        assert (error["re"], error["code"]) == ("p1", "timeout")
        assert not live.busy
    run(scenario())


def test_the_device_name_from_the_hello_reaches_the_phones():
    async def scenario():
        registry = DesktopRegistry()
        named = FakeSession("hugo")
        named.hello = named.hello.model_copy(update={"device_name": "  Laptop  "})
        await registry.register(None, named)
        await registry.register(None, FakeSession("hugo"))
        names = sorted(str(item.get("device_name")) for item in registry.visible_to("hugo", False))
        assert names == ["Laptop", "None"]
    run(scenario())


def test_a_hello_refuses_an_overlong_device_name():
    with pytest.raises(ValueError):
        protocol.Hello(client="bee", version="0.1.0", platform="kde-wayland", screen=SCREEN,
                       device_name="x" * (protocol.DEVICE_NAME_MAX + 1))
