"""The colony shadow entry point: one metadata-only record, and a research response that never changes.

`POST /admin/api/me/research` already queues a question and verifies it read back before it
answers. Afterwards, and only while `BIFLOK_COLONY_PLANNING` is on and the caller is a verified,
non-shared console adult, it may also ask `biflok.colony.shadow.observe_research` to record that
the request happened. This file holds that contract to its two halves:

* the requesting path — the unchanged response and queue call, the gates that skip the observer,
  the bound that keeps a slow or broken observer from touching the answer, and cancellation
  still propagating; and
* the record itself — one mission and its budget row, finished in the same transaction, with no
  question, no plan, no event and no second write, proved against a disposable PostgreSQL.

The observer cases need a database and skip without one. `BIFLOK_FRESH_INSTALL_URL` names the
`postgres` maintenance database of a disposable server on a loopback address at port 5432;
`tools/fresh_install_db.py` starts such a container, hands the URL over and removes it again.
This file creates one database of its own beside the offered one, migrates it to head and drops
it again. Nothing here reads a household, a provider, Home Assistant or a device: the people,
the questions and the provider transports are invented.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from ipaddress import IPv4Address, ip_address
import logging
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import NAMESPACE_URL, uuid5

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from biflok import (
    admin, agent_api, assistants, auth, conversation, fast_path, jobs, matrix_bot,
    matrix_research, me_api, notify, overview, persisted_keys, pipeline, watches,
)
from biflok.api import create_app
from biflok.colony import shadow
from biflok.colony.budget import (
    DEFAULT_DEADLINE_SECONDS,
    DEFAULT_MAX_MODEL_CALLS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_TOOL_CALLS,
)
from biflok.colony.repository import MissionRequestConflict, create_mission
from biflok.colony.schema import BudgetLimits, MissionCreate, MissionScope, compact_json
from biflok.config import Backend, Settings
from biflok.conversation_settings import ConversationSettings
from biflok.identity import Principal

ME = "/admin/api/me/research"
API_KEY = "shadow-api-fixture-key"
USERNAME = "shadow-account-fixture"
PERSON = "shadow-person-fixture"
QUESTION = "Which synthetic fixture bee did the manufactured apiary study describe?"
OTHER_QUESTION = "Which invented fixture flower does no real bee visit?"
RETENTION = 30
MEASURED = datetime(2031, 5, 4, 3, 2, 1, tzinfo=timezone.utc)
# What SOL-13 says a shadow mission's metadata hash is: canonical JSON, no question in it.
OBSERVATION = {"observation": "web_research"}
REQUEST_HASH = sha256(compact_json(OBSERVATION)).digest()
EXPECTED_LIMITS = BudgetLimits(
    max_model_calls=DEFAULT_MAX_MODEL_CALLS,
    max_tool_calls=DEFAULT_MAX_TOOL_CALLS,
    max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
)
COLUMNS = {"id", "instruction", "created_at", "finished_at", "delivery", "status", "source"}

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE = "bf_c07_shadow_"
DATABASE_NAME = re.compile(r"bf_c07_shadow_[0-9a-f]{12}")
DB_SETTINGS = ("POSTGRES_USER", "POSTGRES_PASSWORD", "BIFLOK_DB_HOST", "POSTGRES_DB")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def web_event(person: str, request_id: uuid.UUID) -> str:
    """The research event ID the handler mints for one request, computed independently here."""
    return "web:" + str(uuid5(NAMESPACE_URL, f"{persisted_keys.WEB_RESEARCH}{person}:{request_id}"))


def shadow_key(event_id: str) -> uuid.UUID:
    """SOL-13's request key: the stable event ID, namespaced, and nothing else."""
    return uuid5(NAMESPACE_URL, f"{persisted_keys.COLONY_SHADOW}{event_id}")


# --------------------------------------------------------------------------------------------
# A stand-in database: the one read the handler makes, and the one transaction the observer opens
# --------------------------------------------------------------------------------------------


class StandInRows:
    """The result shape `.mappings().one()` needs from the verification read."""

    def __init__(self, row: dict) -> None:
        self._row = row

    def mappings(self) -> "StandInRows":
        return self

    def one(self) -> dict:
        return self._row


class ReadConnection:
    """The handler's own connection: it verifies the stored question and closes."""

    def __init__(self, engine: "StandInEngine") -> None:
        self._engine = engine

    async def execute(self, statement: Any, values: dict | None = None) -> StandInRows:
        self._engine.reads.append(values)
        return StandInRows(self._engine.row)

    async def __aenter__(self) -> "ReadConnection":
        return self

    async def __aexit__(self, *_: Any) -> bool:
        return False


class WriteConnection:
    """The observer's connection: a database clock and whatever statements it runs."""

    def __init__(self, engine: "StandInEngine") -> None:
        self._engine = engine

    async def scalar(self, statement: Any, values: dict | None = None) -> datetime:
        self._engine.clock_reads += 1
        return self._engine.clock

    async def execute(self, statement: Any, values: dict | None = None) -> None:
        self._engine.statements.append(statement)

    async def __aenter__(self) -> "WriteConnection":
        return self

    async def __aexit__(self, *_: Any) -> bool:
        self._engine.released += 1
        return False


class StandInEngine:
    """Counts what one research request opens, so a missing or extra connection is visible."""

    def __init__(self, row: dict, clock: datetime = MEASURED) -> None:
        self.row = row
        self.clock = clock
        self.connections = 0
        self.transactions = 0
        self.reads: list[dict | None] = []
        self.clock_reads = 0
        self.statements: list[Any] = []
        self.released = 0

    def connect(self) -> ReadConnection:
        self.connections += 1
        return ReadConnection(self)

    def begin(self) -> WriteConnection:
        self.transactions += 1
        return WriteConnection(self)


# --------------------------------------------------------------------------------------------
# One console research request over the stand-in database
# --------------------------------------------------------------------------------------------


class Research:
    """A signed-in adult's research request, with the queue, the identity and the observer stubbed."""

    def __init__(
        self,
        *,
        flags: dict[str, bool] | None = None,
        retention_days: int = RETENTION,
        queue_accepts: bool = True,
        stored_question: str = QUESTION,
        principal: Principal | None = None,
        observe: bool = False,
        observer: Any | None = None,
        row: dict | None = None,
    ) -> None:
        self.app = create_app()
        self.app.state.settings = Settings(
            api_key=API_KEY,
            primary=Backend(url="http://model.test/v1", model="fixture"),
            trace_retention_days=retention_days,
            **(flags or {}),
        )
        self.person = PERSON
        self.principal = principal or Principal(
            self.person, "verified", "console_user", kind="adult",
        )
        self.row = row or {
            "id": uuid.uuid4().hex,
            "instruction": stored_question,
            "created_at": MEASURED,
            "finished_at": None,
            "delivery": "chat",
            "status": "queued",
            "source": "web",
        }
        self.engine = StandInEngine(self.row)
        self.app.state.db = self.engine
        self.enqueue = AsyncMock(return_value=queue_accepts)
        self.observer = observer if observer is not None else AsyncMock()
        self.observe = observe
        self.request_id = uuid.uuid4()

    @property
    def event_id(self) -> str:
        return web_event(self.person, self.request_id)

    @contextmanager
    def patched(self):
        """The identity, the queue and (unless a case wants the real one) the observer."""
        with ExitStack() as stack:
            stack.enter_context(
                patch("biflok.identity.console_account", AsyncMock(return_value=self.principal)))
            stack.enter_context(patch("biflok.matrix_research.enqueue", self.enqueue))
            if not self.observe:
                stack.enter_context(
                    patch("biflok.colony.shadow.observe_research", self.observer))
            yield

    @asynccontextmanager
    async def signed_in(self):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": USERNAME, "role": "viewer",
        }
        try:
            with self.patched():
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=self.app), base_url="http://console.test",
                ) as api:
                    yield api
        finally:
            self.app.dependency_overrides.clear()

    async def submit(self, api, *, question: str = QUESTION) -> httpx.Response:
        return await api.post(
            ME, json={"question": question, "request_id": str(self.request_id)},
        )

    def assert_normal_response(self, response: httpx.Response) -> None:
        """Exactly today's response: the same status, the same six columns, the same values."""
        assert response.status_code == 202, response.text
        body = response.json()
        assert set(body) == COLUMNS
        assert body["id"] == self.row["id"]
        assert body["instruction"] == self.row["instruction"]
        assert datetime.fromisoformat(body["created_at"]) == self.row["created_at"]
        assert body["finished_at"] is None
        assert body["delivery"] == "chat"
        assert body["status"] == "queued"
        assert body["source"] == "web"

    def assert_queue_call(self, instruction: str = QUESTION) -> None:
        """The one queue call the handler makes, unchanged in every gate this file exercises."""
        assert self.enqueue.await_count == 1
        assert self.enqueue.await_args.args == (self.engine,)
        assert self.enqueue.await_args.kwargs == {
            "event_id": self.event_id,
            "person_key": self.person,
            "homeserver": "",
            "bot_user": "",
            "room_id": "",
            "sender": USERNAME,
            "instruction": instruction,
        }


def warnings_from(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == "biflok.me"]


# --------------------------------------------------------------------------------------------
# Defaults off and observation on: the same response, the same queue call
# --------------------------------------------------------------------------------------------


def test_defaults_off_answers_exactly_as_before_and_opens_no_second_connection():
    """The flag off: one verification read, the normal answer, and no observer at all."""
    async def go() -> None:
        research = Research()
        async with research.signed_in() as api:
            response = await research.submit(api)

        research.assert_normal_response(response)
        research.assert_queue_call()
        assert research.engine.connections == 1
        assert research.engine.transactions == 0
        assert research.engine.reads == [{"event": research.event_id, "owner": research.person}]
        research.observer.assert_not_awaited()

    asyncio.run(go())


def test_observation_on_keeps_the_response_and_the_queue_call_and_observes_once():
    """The flag on: the answer is exactly the same, and one observation follows it."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True})
        async with research.signed_in() as api:
            response = await research.submit(api)

        research.assert_normal_response(response)
        research.assert_queue_call()
        assert research.engine.connections == 1
        assert research.engine.transactions == 0
        research.observer.assert_awaited_once_with(
            research.engine,
            owner_key=PERSON,
            event_id=research.event_id,
            retention_days=RETENTION,
        )

    asyncio.run(go())


def test_defaults_off_and_observation_on_answer_the_same_request_identically():
    """One request ID, one stored row, two flag states: the caller cannot tell them apart."""
    async def go() -> None:
        off = Research()
        on = Research(flags={"colony_planning": True}, row=off.row)
        on.request_id = off.request_id
        async with off.signed_in() as api:
            without = await off.submit(api)
        async with on.signed_in() as api:
            observed = await on.submit(api)

        assert without.json() == observed.json()
        off.assert_normal_response(without)
        on.assert_normal_response(observed)
        assert off.enqueue.await_args.kwargs == on.enqueue.await_args.kwargs
        off.observer.assert_not_awaited()
        on.observer.assert_awaited_once()

    asyncio.run(go())


def test_the_observation_follows_the_configured_retention():
    async def go() -> None:
        research = Research(flags={"colony_planning": True}, retention_days=7)
        async with research.signed_in() as api:
            response = await research.submit(api)

        research.assert_normal_response(response)
        research.observer.assert_awaited_once_with(
            research.engine, owner_key=PERSON, event_id=research.event_id, retention_days=7,
        )

    asyncio.run(go())


def test_only_the_planning_flag_gates_the_observation():
    """Execution, UI and action flags are not consent to observe; planning alone is."""
    async def go() -> None:
        research = Research(flags={
            "colony_execution": True, "colony_ui": True, "colony_live_actions": True,
        })
        assert research.app.state.settings.colony_planning is False
        async with research.signed_in() as api:
            response = await research.submit(api)

        research.assert_normal_response(response)
        research.assert_queue_call()
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


def test_all_four_flags_on_still_make_one_metadata_observation_only():
    """Four flags are one observation: no dispatch, no plan, no extra write, same answer."""
    async def go() -> None:
        research = Research(flags={
            "colony_planning": True, "colony_execution": True, "colony_ui": True,
            "colony_live_actions": True,
        })
        async with research.signed_in() as api:
            response = await research.submit(api)

        research.assert_normal_response(response)
        research.assert_queue_call()
        research.observer.assert_awaited_once()
        assert research.engine.transactions == 0
        assert research.observer.await_args.kwargs["event_id"] == research.event_id

    asyncio.run(go())


# --------------------------------------------------------------------------------------------
# Ineligible paths return the normal response and never observe
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("principal", [
    # No linked person at all.
    Principal(None, "unknown", "none"),
    # A linked profile that is not an adult.
    Principal(PERSON, "verified", "console_user", kind="child"),
])
def test_a_profile_the_existing_guard_refuses_is_denied_before_the_queue(principal):
    async def go() -> None:
        research = Research(flags={"colony_planning": True}, principal=principal)
        async with research.signed_in() as api:
            response = await research.submit(api)

        assert response.status_code == 403
        assert response.json() == {
            "detail": "Link your adult profile before starting private research.",
        }
        research.enqueue.assert_not_awaited()
        research.observer.assert_not_awaited()
        assert research.engine.transactions == 0

    asyncio.run(go())


@pytest.mark.parametrize("principal", [
    # A recognized identity is not a verified one.
    Principal(PERSON, "recognized", "console_user", kind="adult"),
    # A shared principal is a household speaker or a room, not this person's own console.
    Principal(PERSON, "verified", "console_user", kind="adult", shared=True),
    Principal(PERSON, "verified", "console_user", kind="adult", sticky=True),
    # A verified adult who is not the console identity that asked.
    Principal(PERSON, "verified", "ha_user", kind="adult"),
])
def test_a_principal_that_is_not_a_verified_console_adult_is_not_observed(principal):
    """The existing guard let these through, so the observer's own gate has to skip them."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True}, principal=principal)
        async with research.signed_in() as api:
            response = await research.submit(api)

        research.assert_normal_response(response)
        research.assert_queue_call()
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


def test_a_full_queue_is_saturated_as_before_and_is_never_observed():
    async def go() -> None:
        research = Research(flags={"colony_planning": True}, queue_accepts=False)
        async with research.signed_in() as api:
            response = await research.submit(api)

        assert response.status_code == 429
        assert response.json() == {
            "detail": "You have four unfinished research requests. Wait for one or cancel it.",
        }
        assert research.enqueue.await_count == 1
        research.observer.assert_not_awaited()
        assert research.engine.connections == 0
        assert research.engine.transactions == 0

    asyncio.run(go())


def test_a_reused_request_id_for_another_question_is_refused_and_never_observed():
    async def go() -> None:
        research = Research(flags={"colony_planning": True}, stored_question=OTHER_QUESTION)
        async with research.signed_in() as api:
            response = await research.submit(api)

        assert response.status_code == 409
        assert response.json() == {
            "detail": "That request ID is already in use for a different question.",
        }
        research.assert_queue_call()
        assert research.engine.connections == 1
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


def test_the_same_request_twice_answers_the_same_and_keeps_one_event_id():
    """A retry is the same queued request and the same observation key, never a second one."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True})
        async with research.signed_in() as api:
            first = await research.submit(api)
            second = await research.submit(api)

        assert first.json() == second.json()
        research.assert_normal_response(first)
        research.assert_normal_response(second)
        assert research.enqueue.await_count == 2
        assert research.observer.await_count == 2
        assert [
            call.kwargs["event_id"] for call in research.observer.await_args_list
        ] == [research.event_id, research.event_id]

    asyncio.run(go())


# --------------------------------------------------------------------------------------------
# A bounded, best-effort observation: timeouts and errors change nothing the caller sees
# --------------------------------------------------------------------------------------------


def test_a_slow_observer_is_cut_off_and_the_response_is_unchanged(caplog):
    async def go() -> None:
        cancelled: list[bool] = []

        async def slow(*_: Any, **__: Any) -> None:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        research = Research(flags={"colony_planning": True}, observer=slow)
        caplog.set_level(logging.WARNING, logger="biflok.me")
        async with research.signed_in() as api:
            started = asyncio.get_running_loop().time()
            response = await research.submit(api)
            elapsed = asyncio.get_running_loop().time() - started

        research.assert_normal_response(response)
        research.assert_queue_call()
        assert elapsed < 2, "the observer was waited on"
        assert cancelled == [True], "the timed-out observation was not cancelled"
        assert warnings_from(caplog) == [me_api.SHADOW_WARNING]
        assert all(record.exc_info is None for record in caplog.records)

    asyncio.run(go())


@pytest.mark.parametrize("error", [
    SQLAlchemyError("fixture database failure"),
    ValueError("fixture refusal"),
    MissionRequestConflict("fixture request key conflict"),
])
def test_an_observer_error_leaves_the_normal_response_and_one_fixed_warning(caplog, error):
    async def go() -> None:
        async def failing(*_: Any, **__: Any) -> None:
            raise error

        research = Research(flags={"colony_planning": True}, observer=failing)
        caplog.set_level(logging.WARNING, logger="biflok.me")
        async with research.signed_in() as api:
            response = await research.submit(api)

        research.assert_normal_response(response)
        research.assert_queue_call()
        assert warnings_from(caplog) == [me_api.SHADOW_WARNING]

    asyncio.run(go())


def test_the_fixed_warning_names_nothing_about_the_request():
    """No person, event, question, exception or setting: the line is the same for every skip."""
    warned = me_api.SHADOW_WARNING
    for private in (USERNAME, PERSON, QUESTION, "web:", "colony_planning", "retention"):
        assert private not in warned
    assert warned == "A colony shadow observation was not recorded"


def test_cancelling_the_request_cancels_the_observation_rather_than_swallowing_it():
    """The research handler lets a cancelled request stay cancelled."""
    async def go() -> None:
        entered = asyncio.Event()

        async def stuck(*_: Any, **__: Any) -> None:
            entered.set()
            await asyncio.sleep(30)

        research = Research(flags={"colony_planning": True}, observer=stuck)
        data = me_api.ResearchRequest(question=QUESTION, request_id=research.request_id)
        request = SimpleNamespace(app=SimpleNamespace(state=research.app.state))
        with research.patched():
            task = asyncio.create_task(
                me_api.submit_research(data, request, {"username": USERNAME}),
            )
            await asyncio.wait_for(entered.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert task.cancelled()

    asyncio.run(go())


# --------------------------------------------------------------------------------------------
# What the observer writes, exactly: the merged repository call, then one finishing update
# --------------------------------------------------------------------------------------------


def test_the_observer_creates_one_shadow_mission_with_the_documented_inputs():
    """The real observer through the route: one transaction, the merged create, one update."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True}, observe=True)
        record = SimpleNamespace(id=uuid.uuid4())
        create = AsyncMock(return_value=(record, True))
        with patch("biflok.colony.shadow.create_mission", create):
            async with research.signed_in() as api:
                response = await research.submit(api)

        research.assert_normal_response(response)
        assert research.engine.connections == 1
        assert research.engine.transactions == 1
        assert research.engine.clock_reads == 1
        assert research.engine.released == 1, "the observation's connection was not released"
        assert create.await_count == 1
        assert create.await_args.kwargs["owner_key"] == PERSON
        assert create.await_args.kwargs["request_key"] == shadow_key(research.event_id)
        assert create.await_args.kwargs["request_hash"] == REQUEST_HASH
        assert create.await_args.kwargs["limits"] == EXPECTED_LIMITS
        mission = create.await_args.kwargs["mission"]
        assert mission.initiator_trust == "verified"
        assert mission.scope == MissionScope()
        assert mission.persona_id == "biflok"
        assert mission.origin_channel == "web"
        assert mission.mode == "shadow"
        assert mission.goal is None
        assert mission.origin_turn_id is None
        assert mission.job_id is None
        assert mission.watch_run_id is None
        assert mission.config_revision is None
        assert mission.deadline_at == MEASURED + timedelta(seconds=DEFAULT_DEADLINE_SECONDS)
        assert mission.expires_at == MEASURED + timedelta(days=RETENTION)
        # One finishing update, in the same transaction, and nothing else.
        assert len(research.engine.statements) == 1
        statement = research.engine.statements[0]
        assert str(statement).startswith("UPDATE colony_missions")
        values = statement.compile().params
        assert values["status"] == "succeeded"
        assert values["finished_at"] == MEASURED
        assert values["updated_at"] == MEASURED
        assert record.id in values.values() and PERSON in values.values()

    asyncio.run(go())


def test_the_observer_caps_the_expiry_at_thirty_days():
    async def go() -> None:
        research = Research(flags={"colony_planning": True}, retention_days=365, observe=True)
        create = AsyncMock(return_value=(SimpleNamespace(id=uuid.uuid4()), True))
        with patch("biflok.colony.shadow.create_mission", create):
            async with research.signed_in() as api:
                await research.submit(api)

        assert create.await_args.kwargs["mission"].expires_at == MEASURED + timedelta(days=30)

    asyncio.run(go())


def test_an_exact_retry_writes_no_second_statement():
    """`create_mission` says the mission was already there, so nothing else is written."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True}, observe=True)
        create = AsyncMock(return_value=(SimpleNamespace(id=uuid.uuid4()), False))
        with patch("biflok.colony.shadow.create_mission", create):
            async with research.signed_in() as api:
                response = await research.submit(api)

        research.assert_normal_response(response)
        assert create.await_count == 1
        assert research.engine.statements == []

    asyncio.run(go())


# --------------------------------------------------------------------------------------------
# Entry points that must never reach the observer
# --------------------------------------------------------------------------------------------


# Every surface the spec says the hook must stay out of, and the module that owns it.
SURFACES = (
    conversation,    # JSON and SSE conversation, simple chat, voice turns
    pipeline,        # the shared turn pipeline and its tools
    fast_path,       # deterministic fast paths, timers and media
    matrix_bot,      # Matrix rooms and the Matrix research queue
    matrix_research, # the research worker and its queue
    jobs,            # scheduled jobs and reminders
    watches,         # standing watches and their runs
    notify,          # notification processing and delivery
    assistants,      # persona profiles and the preview prompt
    admin,           # persona previews and the console's own turns
    agent_api,       # the Home Assistant agent surface
    overview,        # the counts around a turn
)


def test_only_the_research_handler_names_the_observer():
    """No conversation, voice, Matrix, timer, watch, notification or preview module is wired."""
    package = Path(me_api.__file__).resolve().parent
    mentions = {}
    for path in package.rglob("*.py"):
        if path.name == "shadow.py":
            continue
        found = path.read_text(encoding="utf-8").count("observe_research")
        if found:
            mentions[path.relative_to(package).as_posix()] = found
    assert mentions == {"me_api.py": 1}
    assert [module.__name__ for module in SURFACES if "observe_research" in vars(module)] == []


def served_routes(router):
    """Every route an app or a router will serve; a version with lazy includes nests them."""
    for route in router.routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            yield from served_routes(included)
        else:
            yield route


def test_no_route_exposes_the_observer_and_the_research_route_is_unchanged():
    routes = list(served_routes(create_app()))
    research = [
        route for route in routes
        if getattr(route, "endpoint", None) is me_api.submit_research
    ]
    assert [(route.path, sorted(route.methods)) for route in research] == [
        ("/admin/api/me/research", ["POST"]),
    ]
    assert research[0].status_code == 202
    exposed = [
        route for route in routes
        if getattr(getattr(route, "endpoint", None), "__module__", "") == shadow.__name__
    ]
    assert exposed == []


def test_a_simple_chat_turn_never_reaches_the_observer():
    """The console's own chat turn is a conversation, so it never asks for a colony record."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True})

        @asynccontextmanager
        async def tracking(state):
            yield object()

        reply = conversation.Reply(
            turn_id=uuid.uuid4(), conversation_id=None, text="Hello from the fixture chat.",
        )
        with (
            patch("biflok.conversation.run_turn", AsyncMock(return_value=(reply, 4))),
            patch("biflok.overview.tracking", tracking),
        ):
            async with research.signed_in() as api:
                response = await api.post("/admin/api/me/chat", json={"text": "Hello fixture."})

        assert response.status_code == 200
        assert response.json()["reply"]["text"] == "Hello from the fixture chat."
        assert response.json()["trace_id"] == 4
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


def test_a_persona_preview_never_reaches_the_observer():
    """A preview renders a draft through the model; it is not a research request."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True})
        research.app.state.client = object()
        research.app.dependency_overrides[auth.session_user] = lambda: {
            "username": USERNAME, "role": "admin",
        }
        try:
            with research.patched(), patch(
                "biflok.admin.answer", AsyncMock(return_value="A fixture preview."),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=research.app),
                    base_url="http://console.test",
                ) as api:
                    response = await api.post(
                        "/admin/api/assistant-designer/preview",
                        json={
                            "name": "Fixture preview",
                            "system_prompt": "You are a fixture assistant.",
                            "text": "Say hello to the fixture.",
                        },
                    )
        finally:
            research.app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json() == {"text": "A fixture preview."}
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


def test_a_deterministic_fast_path_reply_never_reaches_the_observer():
    """A clock answer is decided in the fast path and never asks for a colony record."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True})
        state = SimpleNamespace(
            settings=Settings(
                api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                timezone="Europe/Copenhagen", fast_path_mode="active", colony_planning=True,
            ),
            db=research.engine,
        )
        turn = SimpleNamespace(
            text="What time is it?", satellite_id="assist_satellite.kitchen",
            _principal=Principal(PERSON, "verified", "ha_user", kind="adult"),
        )
        stages: list[str] = []
        with patch("biflok.colony.shadow.observe_research", research.observer):
            answer = await fast_path.respond(state, turn, lambda stage, *_: stages.append(stage))

        assert answer is not None and answer.startswith("It's ")
        assert "route.fast.time" in stages
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


def test_a_voice_turn_never_reaches_the_observer():
    """An assistant satellite turn is a conversation turn, not a research request."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True})
        state = SimpleNamespace(
            settings=Settings(
                api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                colony_planning=True,
            ),
            db=research.engine, client=object(), background=set(), turns=None,
            recent_turns=SimpleNamespace(reply=lambda *args: None),
            continuity=SimpleNamespace(remember=lambda *args: None),
        )
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        preferences = ConversationSettings()

        async def prepare(self, turn, request, **kwargs):
            return 1, [{"role": "system", "content": "Fixture."}], preferences, None

        async def save(*args, **kwargs):
            return 7

        async def model(*args, **kwargs):
            yield "The invented fixture bee was not studied anywhere."

        with (
            patch("biflok.colony.shadow.observe_research", research.observer),
            patch.object(conversation.TurnTrace, "prepare", prepare),
            patch.object(conversation.TurnTrace, "save", save),
            patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)),
            patch("biflok.conversation.stream_answer", model),
        ):
            turn = conversation.Turn(
                text="Tell me about the fixture bee.", satellite_id="assist_satellite.kitchen",
            )
            turn._principal = Principal(PERSON, "verified", "speaker_id", kind="adult")
            events = [part async for part in await conversation.stream_turn(turn, request)]

        assert any("fixture bee" in part for part in events)
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


def matrix_loop(research: Research) -> matrix_bot.MatrixLoop:
    """A bot over a stubbed database, with the homeserver calls replaced."""
    state = SimpleNamespace(
        db=None, secret_box=None,
        settings=Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
            colony_planning=True, web_search_url="http://search.test/v1",
        ),
    )
    loop = matrix_bot.MatrixLoop(SimpleNamespace(state=state))
    loop._identity = ("http://matrix.test",)
    loop.user_id = "@biflok:matrix.test"
    loop.mark_read = AsyncMock()
    loop.set_typing = AsyncMock()
    loop.keep_typing = AsyncMock()
    loop.send = AsyncMock(return_value=True)
    loop.recent_history = AsyncMock(return_value=[])
    loop.picture = AsyncMock(return_value=None)
    return loop


def test_a_matrix_research_request_never_reaches_the_observer():
    """The Matrix research queue is its own path: an adult's request is queued, never observed."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True})
        loop = matrix_loop(research)
        message = matrix_bot.Message(
            room_id="!fixture:matrix.test", event_id="$fixture-research",
            sender="@adult:matrix.test",
            body="Research the fixture bee and get back to me.",
            mentions=(), shared=False,
        )
        adult = Principal(PERSON, "verified", "matrix", kind="adult", shared=False)
        enqueue = AsyncMock(return_value=True)
        with (
            patch("biflok.colony.shadow.observe_research", research.observer),
            patch("biflok.identity.matrix_principal", AsyncMock(return_value=adult)),
            patch("biflok.matrix_research.enqueue", enqueue),
        ):
            answered = await loop.answer(message, object(), set())

        assert answered is True
        assert enqueue.await_count == 1
        assert enqueue.await_args.kwargs["event_id"] == "$fixture-research"
        assert enqueue.await_args.kwargs["person_key"] == PERSON
        assert enqueue.await_args.kwargs["homeserver"] == "http://matrix.test"
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


def test_a_matrix_conversation_turn_never_reaches_the_observer():
    """A room message that asks for nothing is answered by the conversation path."""
    async def go() -> None:
        research = Research(flags={"colony_planning": True})
        loop = matrix_loop(research)
        message = matrix_bot.Message(
            room_id="!fixture:matrix.test", event_id="$fixture-chat",
            sender="@adult:matrix.test", body="Hello from the fixture room.",
            mentions=(), shared=False,
        )
        adult = Principal(PERSON, "verified", "matrix", kind="adult", shared=False)
        reply = conversation.Reply(
            turn_id=uuid.uuid4(), conversation_id=None, text="Hello to the fixture room.",
        )
        with (
            patch("biflok.colony.shadow.observe_research", research.observer),
            patch("biflok.identity.matrix_principal", AsyncMock(return_value=adult)),
            patch("biflok.conversation.run_turn", AsyncMock(return_value=(reply, 11))),
        ):
            answered = await loop.answer(message, object(), set())

        assert answered is True
        loop.send.assert_awaited_once()
        assert research.engine.transactions == 0
        research.observer.assert_not_awaited()

    asyncio.run(go())


# --------------------------------------------------------------------------------------------
# The record itself, against a disposable PostgreSQL
# --------------------------------------------------------------------------------------------


def is_disposable_address(host: str | None) -> bool:
    try:
        address = ip_address(host or "")
    except ValueError:
        return False
    return (
        isinstance(address, IPv4Address)
        and IPv4Address("127.0.0.5") <= address <= IPv4Address("127.0.0.59")
    )


def database_url(offered: str) -> URL:
    """The offered URL with the asyncpg driver, checked to be a disposable local server.

    This file creates one database of its own beside the offered one, so the URL has to name the
    maintenance database of a server the swarm may throw away — never a household's database and
    never a container the host keeps for something else.
    """
    try:
        url = make_url(offered)
    except (ArgumentError, ValueError):
        raise AssertionError(f"{OFFERED} must name a disposable PostgreSQL server") from None
    complaints = []
    if url.get_backend_name() != "postgresql":
        complaints.append("a PostgreSQL URL")
    if not is_disposable_address(url.host):
        complaints.append("the fixture loopback range (127.0.0.5 to 127.0.0.59)")
    if url.query:
        complaints.append("no connection URL query parameters")
    if url.port != 5432:
        complaints.append("port 5432, the port biflok.db.database_url() connects to")
    if url.database != "postgres":
        complaints.append("the 'postgres' maintenance database, never an application database")
    if not url.username or not url.password:
        complaints.append("a user and a password")
    assert not complaints, (
        f"{OFFERED} must name a disposable PostgreSQL server: " + ", ".join(complaints) + "."
    )
    return url.set(drivername="postgresql+asyncpg")


async def admin_call(url: URL, *statements: tuple[str, dict | None]) -> list:
    """Run statements on the offered server; CREATE and DROP DATABASE need autocommit."""
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            return [
                await connection.scalar(text(statement), values) if values is not None
                else await connection.execute(text(statement))
                for statement, values in statements
            ]
    finally:
        await engine.dispose()


def create_empty_database(url: URL, name: str) -> None:
    assert DATABASE_NAME.fullmatch(name), f"unexpected database name {name!r}"
    asyncio.run(admin_call(url, (f'CREATE DATABASE "{name}" TEMPLATE template0', None)))


def drop_database(url: URL, name: str) -> None:
    remaining = asyncio.run(admin_call(
        url,
        (f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', None),
        ("SELECT count(*) FROM pg_database WHERE datname = :name", {"name": name}),
    ))
    assert remaining[-1] == 0, f"the disposable database {name} was not removed"


def alembic_upgrade(url: URL, database: str) -> subprocess.CompletedProcess:
    """`alembic upgrade head` against one database, with the database settings and nothing else."""
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "",
        "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "",
        "POSTGRES_DB": database,
    }
    assert set(DB_SETTINGS) <= set(environment)
    return subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=SERVER, env=environment, capture_output=True, text=True, timeout=300,
    )


@pytest.fixture(scope="module")
def database():
    """A disposable database at head, empty but for what a case writes into it."""
    if os.getenv(OFFERED) is None:
        pytest.skip(f"set {OFFERED} to a disposable PostgreSQL server")
    server = database_url(os.environ[OFFERED])
    name = DATABASE + uuid.uuid4().hex[:12]
    create_empty_database(server, name)
    try:
        applied = alembic_upgrade(server, name)
        assert applied.returncode == 0, (
            f"alembic upgrade head failed on the shadow database ({name}):\n"
            f"{applied.stdout}\n{applied.stderr}")
        yield server.set(database=name)
    finally:
        drop_database(server, name)


def observed(url: URL, case) -> None:
    """Run one case in an event loop and an engine of its own, and dispose both afterwards."""
    async def main() -> None:
        engine = create_async_engine(url)
        try:
            await case(engine)
        finally:
            await engine.dispose()
    asyncio.run(main())


async def add_person(connection, key: str) -> None:
    await connection.execute(text("""
        INSERT INTO people (key, display_name, kind, enabled)
        VALUES (:key, :name, 'adult', true)
    """), {"key": key, "name": f"Fixture resident {key}"})


async def count(connection, statement: str, values: dict) -> int:
    return await connection.scalar(text(statement), values)


MISSION = """
    SELECT id, owner_key, request_key, request_hash, initiator_trust, scope, persona_id,
        config_revision, origin_channel, origin_turn_id, trace_id, job_id, watch_run_id, mode,
        status, goal, result_summary, plan_version, created_at, updated_at, deadline_at,
        expires_at, cancel_requested_at, finished_at
    FROM colony_missions WHERE owner_key = :owner
"""
NOTHING_ELSE = ("colony_assignments", "colony_attempts", "colony_findings", "colony_events",
                "colony_proposals")


def test_the_database_guard_only_accepts_a_disposable_local_maintenance_database():
    for refused in (
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@db.example.invalid:5432/postgres",
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/biflok",
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:6543/postgres",
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.1:5432/postgres",
        "postgresql+asyncpg://fixture@127.0.0.5:5432/postgres",
    ):
        with pytest.raises(AssertionError, match=OFFERED):
            database_url(refused)
    accepted = database_url(
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/postgres")
    assert accepted.drivername == "postgresql+asyncpg"


@requires_database
def test_an_observation_writes_one_mission_and_one_budget_row_and_nothing_else(database):
    owner, event = "fixture-shadow-record", "web:" + uuid.uuid4().hex

    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, owner)
        await shadow.observe_research(
            engine, owner_key=owner, event_id=event, retention_days=RETENTION,
        )
        async with engine.begin() as connection:
            rows = (await connection.execute(text(MISSION), {"owner": owner})).mappings().all()
            assert len(rows) == 1
            row = rows[0]
            assert row["request_key"] == shadow_key(event)
            assert bytes(row["request_hash"]) == REQUEST_HASH
            assert row["initiator_trust"] == "verified"
            assert row["scope"] == {"tool_ids": []}
            assert row["persona_id"] == "biflok"
            assert row["origin_channel"] == "web"
            assert row["mode"] == "shadow"
            assert row["status"] == "succeeded"
            assert row["plan_version"] == 0
            assert row["goal"] is None and row["result_summary"] is None
            assert row["config_revision"] is None and row["origin_turn_id"] is None
            assert row["trace_id"] is None
            assert row["job_id"] is None and row["watch_run_id"] is None
            assert row["cancel_requested_at"] is None
            # The clock is the database's: one instant, and the documented offsets from it.
            assert row["finished_at"] == row["updated_at"]
            assert row["created_at"] == row["finished_at"]
            assert row["deadline_at"] == (
                row["created_at"] + timedelta(seconds=DEFAULT_DEADLINE_SECONDS))
            assert row["expires_at"] == row["created_at"] + timedelta(days=RETENTION)
            budgets = (await connection.execute(text("""
                SELECT max_model_calls, max_tool_calls, max_output_tokens, reserved_model_calls,
                    spent_model_calls, reserved_tool_calls, spent_tool_calls,
                    reserved_output_tokens, spent_output_tokens
                FROM colony_budgets WHERE mission_id = :id
            """), {"id": row["id"]})).mappings().all()
            assert len(budgets) == 1
            budget = budgets[0]
            assert (budget["max_model_calls"], budget["max_tool_calls"],
                    budget["max_output_tokens"]) == (
                DEFAULT_MAX_MODEL_CALLS, DEFAULT_MAX_TOOL_CALLS, DEFAULT_MAX_OUTPUT_TOKENS)
            assert not any(
                value for key, value in budget.items() if key.startswith(("spent_", "reserved_")))
            # Nothing a plan, an attempt, a finding, an event or a proposal would write.
            for table in (*NOTHING_ELSE, "colony_dependencies"):
                assert await count(
                    connection, f"SELECT count(*) FROM {table} WHERE mission_id = :id",
                    {"id": row["id"]},
                ) == 0, table
            assert await count(
                connection, "SELECT count(*) FROM colony_missions WHERE owner_key = :owner",
                {"owner": owner},
            ) == 1

    observed(database, case)


@requires_database
def test_an_exact_retry_is_a_no_op(database):
    owner, event = "fixture-shadow-retry", "web:" + uuid.uuid4().hex

    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, owner)
        await shadow.observe_research(
            engine, owner_key=owner, event_id=event, retention_days=RETENTION)
        async with engine.begin() as connection:
            first = (await connection.execute(text(MISSION), {"owner": owner})).mappings().one()
        await shadow.observe_research(
            engine, owner_key=owner, event_id=event, retention_days=RETENTION)
        async with engine.begin() as connection:
            rows = (await connection.execute(text(MISSION), {"owner": owner})).mappings().all()
            assert len(rows) == 1
            assert rows[0]["id"] == first["id"]
            assert rows[0]["created_at"] == first["created_at"]
            assert rows[0]["finished_at"] == first["finished_at"]
            assert await count(
                connection, "SELECT count(*) FROM colony_budgets WHERE mission_id = :id",
                {"id": first["id"]},
            ) == 1

    observed(database, case)


@requires_database
def test_the_expiry_is_the_retention_capped_at_thirty_days(database):
    owner, event = "fixture-shadow-expiry", "web:" + uuid.uuid4().hex

    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, owner)
        await shadow.observe_research(engine, owner_key=owner, event_id=event, retention_days=365)
        async with engine.begin() as connection:
            row = (await connection.execute(text(MISSION), {"owner": owner})).mappings().one()
            assert row["expires_at"] == row["created_at"] + timedelta(days=30)

    observed(database, case)


@requires_database
def test_a_request_key_used_with_different_metadata_changes_nothing(database):
    owner, event = "fixture-shadow-conflict", "web:" + uuid.uuid4().hex

    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        async with engine.begin() as connection:
            await add_person(connection, owner)
            stored, created = await create_mission(
                connection, owner_key=owner, request_key=shadow_key(event),
                request_hash=sha256(b"a different fixture observation").digest(),
                mission=MissionCreate(
                    initiator_trust="verified", scope=MissionScope(), persona_id="biflok",
                    origin_channel="web", mode="shadow",
                    deadline_at=now + timedelta(seconds=DEFAULT_DEADLINE_SECONDS),
                    expires_at=now + timedelta(days=RETENTION),
                ),
                limits=EXPECTED_LIMITS,
            )
            assert created is True
        with pytest.raises(MissionRequestConflict):
            await shadow.observe_research(
                engine, owner_key=owner, event_id=event, retention_days=RETENTION,
            )
        async with engine.begin() as connection:
            rows = (await connection.execute(text(MISSION), {"owner": owner})).mappings().all()
            assert len(rows) == 1
            assert rows[0]["id"] == stored.id
            assert rows[0]["status"] == "queued" and rows[0]["finished_at"] is None
            assert bytes(rows[0]["request_hash"]) == stored.request_hash
            assert await count(
                connection, "SELECT count(*) FROM colony_budgets WHERE mission_id = :id",
                {"id": stored.id},
            ) == 1

    observed(database, case)


@requires_database
def test_a_failed_finish_rolls_the_whole_observation_back(database):
    """The mission, its budget and the finishing update are one transaction or none of them."""
    owner, event = "fixture-shadow-rollback", "web:" + uuid.uuid4().hex

    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, owner)

        def broken(*_: Any):
            from biflok.colony.schema import colony_missions
            return colony_missions.update().values(no_such_column=1)

        with patch("biflok.colony.shadow._finished", broken):
            with pytest.raises(SQLAlchemyError):
                await shadow.observe_research(
                    engine, owner_key=owner, event_id=event, retention_days=RETENTION,
                )
        async with engine.begin() as connection:
            assert await count(
                connection, "SELECT count(*) FROM colony_missions WHERE owner_key = :owner",
                {"owner": owner},
            ) == 0
            assert await count(
                connection,
                "SELECT count(*) FROM colony_budgets b JOIN colony_missions m ON m.id = b.mission_id"
                " WHERE m.owner_key = :owner",
                {"owner": owner},
            ) == 0

    observed(database, case)


@requires_database
def test_an_erased_owner_is_refused_and_writes_nothing(database):
    async def case(engine: AsyncEngine) -> None:
        with pytest.raises(ValueError):
            await shadow.observe_research(
                engine, owner_key="fixture-shadow-erased",
                event_id="web:" + uuid.uuid4().hex, retention_days=RETENTION,
            )
        async with engine.begin() as connection:
            assert await count(
                connection, "SELECT count(*) FROM colony_missions WHERE owner_key = :owner",
                {"owner": "fixture-shadow-erased"},
            ) == 0

    observed(database, case)


@requires_database
def test_all_four_flags_on_do_not_make_the_shadow_record_executable(database):
    """With every colony flag on, the record is still metadata: no plan, no event, no tools."""
    owner, event = "fixture-shadow-flags", "web:" + uuid.uuid4().hex
    settings = Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        colony_planning=True, colony_execution=True, colony_ui=True, colony_live_actions=True,
    )
    assert (settings.colony_planning, settings.colony_execution, settings.colony_ui,
            settings.colony_live_actions) == (True, True, True, True)

    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, owner)
        await shadow.observe_research(
            engine, owner_key=owner, event_id=event, retention_days=RETENTION)
        async with engine.begin() as connection:
            row = (await connection.execute(text(MISSION), {"owner": owner})).mappings().one()
            assert row["mode"] == "shadow"
            assert row["status"] == "succeeded" and row["finished_at"] is not None
            assert row["scope"] == {"tool_ids": []} and row["goal"] is None
            assert row["plan_version"] == 0
            for table in NOTHING_ELSE:
                assert await count(
                    connection, f"SELECT count(*) FROM {table} WHERE mission_id = :id",
                    {"id": row["id"]},
                ) == 0, table
            # A shadow mission reserves against a budget it never spends.
            budget = (await connection.execute(text("""
                SELECT spent_model_calls, spent_tool_calls, spent_output_tokens
                FROM colony_budgets WHERE mission_id = :id
            """), {"id": row["id"]})).mappings().one()
            assert tuple(budget.values()) == (0, 0, 0)

    observed(database, case)
