"""The screen session comes back by itself after the portal ends it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from biflok_desktop_bee import app as bee_app
from biflok_desktop_bee.platform.base import Signal


def _wiring() -> SimpleNamespace:
    platform = SimpleNamespace(session_closed=Signal("session_closed"))
    return SimpleNamespace(platform=platform, tasks=set())


def _answers(monkeypatch: pytest.MonkeyPatch, *answers: tuple[bool, str]) -> list[int]:
    calls: list[int] = []
    queue = list(answers)

    async def fake_reselect(_wiring: object) -> tuple[bool, str]:
        calls.append(1)
        return queue.pop(0)

    monkeypatch.setattr(bee_app, "reselect_monitor", fake_reselect)
    return calls


async def _settle(wiring: SimpleNamespace) -> None:
    while wiring.tasks:
        await asyncio.gather(*tuple(wiring.tasks))


async def test_a_closed_session_is_started_again(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _answers(monkeypatch, (True, "Screen 7040×1440 selected."))
    wiring = _wiring()
    bee_app.watch_portal_session(wiring, delays=(0.0,))
    wiring.platform.session_closed.emit(None)
    await _settle(wiring)
    assert len(calls) == 1


async def test_a_failed_restart_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _answers(
        monkeypatch,
        (False, "The screen-sharing dialog failed (PortalError)."),
        (True, "Screen 7040×1440 selected."),
    )
    wiring = _wiring()
    bee_app.watch_portal_session(wiring, delays=(0.0,))
    wiring.platform.session_closed.emit(None)
    await _settle(wiring)
    assert len(calls) == 2


async def test_a_cancelled_consent_stops_the_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _answers(monkeypatch, (False, bee_app.CONSENT_CANCELLED_MESSAGE))
    wiring = _wiring()
    bee_app.watch_portal_session(wiring, delays=(0.0,))
    wiring.platform.session_closed.emit(None)
    await _settle(wiring)
    assert len(calls) == 1


async def test_a_second_close_during_a_restart_starts_no_second_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _answers(monkeypatch, (True, "Screen 7040×1440 selected."))
    wiring = _wiring()
    bee_app.watch_portal_session(wiring, delays=(0.01,))
    wiring.platform.session_closed.emit(None)
    wiring.platform.session_closed.emit(None)
    assert len(wiring.tasks) == 1
    await _settle(wiring)
    assert len(calls) == 1


async def test_the_session_is_watched_again_after_it_came_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _answers(monkeypatch, (True, "one"), (True, "two"))
    wiring = _wiring()
    bee_app.watch_portal_session(wiring, delays=(0.0,))
    wiring.platform.session_closed.emit(None)
    await _settle(wiring)
    wiring.platform.session_closed.emit(None)
    await _settle(wiring)
    assert len(calls) == 2
