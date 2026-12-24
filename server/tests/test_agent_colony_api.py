"""Scoped read-only colony routes on the agent API (SOL-20 / SW-C12).

The agent surface is the existing bearer-authenticated ``/agent/api`` router. Two additive
routes read the redacted mission metadata page and the shared mission trace projection. A
limited token is held to its own enabled person before any paging or trace lookup; a full token
reads the same allowlist across owners. Neither the console cookie nor the v1 service key opens
them, and every response (including errors) is uncached.

Database cases reuse the disposable PostgreSQL fixture from ``test_migrations_upgrade`` and skip
without one. Every person, mission, assignment and attempt written here is synthetic.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from uuid import UUID, uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from biflok import agent_api, api_tokens, auth
from biflok.api import create_app
from biflok.colony import traces
from biflok.colony.schema import ASSIGNMENT_TERMINAL, MISSION_TERMINAL
from biflok.config import Backend, Settings
from test_migrations_upgrade import colony_database, requires_database  # noqa: F401

AGENT = "/agent/api"
MISSIONS = f"{AGENT}/colony/missions"
DEPLOYMENT_TOKEN = "agent-colony-fixture-deployment-token-0123456789"
SERVICE_KEY = "service-key"
SENTINEL = "SENTINEL-COLONY-AGENT-FREE-TEXT-MUST-NOT-LEAK"

PAGE_FIELDS = {"collected_at", "items", "next_cursor"}
MISSION_ITEM_FIELDS = {"id", "mode", "status", "created_at", "updated_at", "finished_at"}
TRACE_FIELDS = {"mission_id", "collected_at", "origin", "spans"}
ORIGIN_FIELDS = {"turn_id", "trace_id"}
SPAN_FIELDS = {
    "id", "parent_id", "stage", "assignment_id", "attempt_no", "role", "status", "reason",
    "started_at", "work_started_at", "finished_at", "duration_ms",
}
FORBIDDEN_FIELDS = {
    "goal", "result_summary", "objective", "summary", "reference", "provenance", "persona_id",
    "persona", "owner_key", "owner", "scope", "request_key", "request_hash", "endpoint_label",
    "endpoint", "model", "models", "lease_token", "lease_until", "heartbeat_at", "arguments",
    "tool_id", "capability", "input", "output", "messages", "diagnostics", "principal",
    "person_key", "source", "trust", "token", "items_count", "search", "filter",
}
OMIT = object()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def keys_of(value: object) -> set[str]:
    if isinstance(value, dict):
        found = set(value)
        for item in value.values():
            found |= keys_of(item)
        return found
    if isinstance(value, list):
        return set().union(*(keys_of(item) for item in value)) if value else set()
    return set()


def make_app(engine: AsyncEngine, *, agent_token: str = DEPLOYMENT_TOKEN):
    app = create_app()
    app.state.db = engine
    app.state.settings = Settings(
        api_key=SERVICE_KEY, agent_token=SecretStr(agent_token), trace_retain_messages=True,
        primary=Backend(url="http://model.test/v1", model="fixture"),
    )
    return app


class Fixture:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine
        self.people: list[str] = []
        self.users: list[str] = []
        self.tokens: list[int] = []

    async def account(self, conn, *, role="viewer", linked=True, enabled=True):
        suffix = uuid4().hex[:12]
        username = f"agent-colony-user-{suffix}"
        self.users.append(username)
        await conn.execute(text("""
            INSERT INTO local_users (username, password_hash, role) VALUES (:username, 'fixture', :role)
        """), {"username": username, "role": role})
        person = None
        if linked:
            person = f"agent-colony-person-{suffix}"
            self.people.append(person)
            await conn.execute(text("""
                INSERT INTO people (key, display_name, kind, enabled)
                VALUES (:key, 'Fixture', 'adult', :enabled)
            """), {"key": person, "enabled": enabled})
            await conn.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:person, 'console_user', :username, 'verified')
            """), {"person": person, "username": username})
        return username, person

    async def token(self, *, username: str, scope: str, person_key: str | None) -> str:
        created = await api_tokens.create(
            self.engine, name=f"Fixture {scope} {uuid4().hex[:8]}", scope=scope,
            person_key=person_key, created_by=username,
        )
        self.tokens.append(created["id"])
        return created["token"]

    async def cleanup(self) -> None:
        async with self.engine.begin() as conn:
            if self.tokens:
                await conn.execute(text("DELETE FROM api_tokens WHERE id = ANY(:ids)"), {"ids": self.tokens})
            if self.users:
                await conn.execute(text("DELETE FROM local_users WHERE username = ANY(:users)"),
                                   {"users": self.users})
            if self.people:
                await conn.execute(text("DELETE FROM people WHERE key = ANY(:keys)"),
                                   {"keys": self.people})


async def add_mission(
    conn, owner: str, *, mode="read_only", status="running", created_at=None, updated_at=None,
    finished_at=None, plan_version=0, goal: str | None = SENTINEL, result_summary: str | None = SENTINEL,
    persona_id: str = SENTINEL, mission_id: UUID | None = None,
) -> UUID:
    ident = mission_id or uuid4()
    created = created_at or _now() - timedelta(minutes=5)
    if finished_at is None and status in MISSION_TERMINAL:
        finished_at = created + timedelta(seconds=30)
    await conn.execute(text("""
        INSERT INTO colony_missions (id, owner_key, request_key, request_hash, initiator_trust, scope,
            persona_id, origin_channel, mode, status, goal, result_summary, plan_version, created_at,
            updated_at, deadline_at, expires_at, finished_at)
        VALUES (:id, :owner_key, :request_key, :request_hash, 'verified', '{}'::jsonb, :persona_id,
            'web', :mode, :status, :goal, :result_summary, :plan_version, :created_at, :updated_at,
            :deadline_at, :expires_at, :finished_at)
    """), {
        "id": ident, "owner_key": owner, "request_key": uuid4(), "request_hash": b"x" * 32,
        "persona_id": persona_id, "mode": mode, "status": status, "goal": goal,
        "result_summary": result_summary, "plan_version": plan_version, "created_at": created,
        "updated_at": updated_at or created, "deadline_at": created + timedelta(minutes=10),
        "expires_at": created + timedelta(days=2), "finished_at": finished_at,
    })
    return ident


async def add_assignment(
    conn, mission_id: UUID, *, plan_version=1, role="scout", status="running", created_at=None,
    finished_at=None, failure_code=None,
) -> UUID:
    ident = uuid4()
    created = created_at or datetime(2026, 1, 1, 9, 0, 1, tzinfo=timezone.utc)
    if finished_at is None and status in ASSIGNMENT_TERMINAL:
        finished_at = created + timedelta(seconds=2)
    await conn.execute(text("""
        INSERT INTO colony_assignments (mission_id, id, plan_version, node_key, role, capability,
            objective, required, priority, status, ready_at, finished_at, failure_code, created_at, updated_at)
        VALUES (:mission_id, :id, :plan_version, :node_key, :role, 'public_search', :objective, true, 1,
            :status, :created_at, :finished_at, :failure_code, :created_at, :created_at)
    """), {
        "mission_id": mission_id, "id": ident, "plan_version": plan_version,
        "node_key": uuid4().hex[:16], "role": role, "objective": SENTINEL, "status": status,
        "created_at": created, "finished_at": finished_at, "failure_code": failure_code,
    })
    return ident


async def add_attempt(
    conn, mission_id: UUID, assignment_id: UUID, *, attempt_no=1, status="running", started_at=None,
    finished_at=None, failure_code=None, work_started_at=OMIT,
) -> None:
    started = started_at or datetime(2026, 1, 1, 9, 0, 1, 250000, tzinfo=timezone.utc)
    if finished_at is None and status != "running":
        finished_at = started + timedelta(milliseconds=750)
    if work_started_at is OMIT:
        work_started_at = started + timedelta(milliseconds=250)
    await conn.execute(text("""
        INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token, lease_until,
            heartbeat_at, started_at, finished_at, endpoint_label, status, failure_code, work_started_at)
        VALUES (:mission_id, :assignment_id, :attempt_no, :lease_token, :lease_until, :heartbeat_at,
            :started_at, :finished_at, :endpoint_label, :status, :failure_code, :work_started_at)
    """), {
        "mission_id": mission_id, "assignment_id": assignment_id, "attempt_no": attempt_no,
        "lease_token": uuid4(), "lease_until": started + timedelta(seconds=60), "heartbeat_at": started,
        "started_at": started, "finished_at": finished_at, "endpoint_label": SENTINEL,
        "status": status, "failure_code": failure_code, "work_started_at": work_started_at,
    })


# --- the pure contract ---------------------------------------------------------------


def test_agent_colony_routes_are_typed_and_additive_in_openapi():
    schema = create_app().openapi()
    paths = schema["paths"]
    list_path = "/agent/api/colony/missions"
    trace_path = "/agent/api/colony/missions/{mission_id}/trace"
    assert list_path in paths and trace_path in paths
    for existing in (
        "/agent/api", "/agent/api/overview", "/agent/api/turns", "/agent/api/turns/{ref}",
        "/agent/api/errors", "/agent/api/jobs", "/agent/api/actions", "/agent/api/watches",
        "/agent/api/memory-events",
    ):
        assert existing in paths, existing

    assert set(paths[list_path]) == {"get"}
    assert set(paths[trace_path]) == {"get"}
    list_operation = paths[list_path]["get"]
    parameters = {parameter["name"]: parameter for parameter in list_operation["parameters"]}
    assert set(parameters) == {"limit", "cursor"}
    assert parameters["limit"]["schema"]["default"] == 25
    assert (parameters["limit"]["schema"]["minimum"], parameters["limit"]["schema"]["maximum"]) == (1, 100)
    cursor_schema = next(
        variant for variant in parameters["cursor"]["schema"]["anyOf"] if variant.get("type") == "string"
    )
    assert (cursor_schema["minLength"], cursor_schema["maxLength"]) == (1, 192)
    response = list_operation["responses"]["200"]["content"]["application/json"]
    assert response["schema"]["$ref"] == "#/components/schemas/AgentMissionPage"
    trace_response = paths[trace_path]["get"]["responses"]["200"]["content"]["application/json"]
    assert trace_response["schema"]["$ref"] == "#/components/schemas/MissionTrace"
    trace_parameters = {parameter["name"] for parameter in paths[trace_path]["get"]["parameters"]}
    assert trace_parameters == {"mission_id"}

    schemas = schema["components"]["schemas"]
    assert set(schemas["AgentMissionSummary"]["properties"]) == MISSION_ITEM_FIELDS
    assert set(schemas["AgentMissionPage"]["properties"]) == PAGE_FIELDS
    assert set(schemas["MissionTrace"]["properties"]) == TRACE_FIELDS


def test_agent_colony_cursor_round_trips_and_rejects_malformed_values():
    stamp = datetime(2026, 1, 1, 9, 0, 0, 123456, tzinfo=timezone.utc)
    ident = uuid4()
    item = agent_api.AgentMissionSummary(
        id=ident, mode="read_only", status="queued", created_at=stamp, updated_at=stamp, finished_at=None,
    )
    cursor = agent_api._encode_mission_cursor(item)
    assert 1 <= len(cursor) <= 192
    assert agent_api._decode_mission_cursor(cursor) == (stamp, ident)
    assert agent_api._decode_mission_cursor(None) is None
    from base64 import urlsafe_b64encode
    malformed = [
        "not-a-cursor", "!!!!", "", "a" * 193,
        urlsafe_b64encode(b"[]").decode().rstrip("="),
        urlsafe_b64encode(b"not-json").decode().rstrip("="),
        urlsafe_b64encode(b'["2026-01-01T09:00:00", "not-a-uuid"]').decode().rstrip("="),
        urlsafe_b64encode(f'["2026-01-01T09:00:00", "{ident}"]'.encode()).decode().rstrip("="),
    ]
    for value in malformed:
        try:
            agent_api._decode_mission_cursor(value)
        except agent_api.HTTPException as refused:
            assert refused.status_code == 422 and refused.headers["Cache-Control"] == "no-store"
        else:
            raise AssertionError(f"cursor {value!r} was accepted")


# --- database cases ------------------------------------------------------------------


@requires_database
def test_agent_colony_auth_scope_and_shared_contract(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        fixture = Fixture(engine)
        app = make_app(engine)
        try:
            base = datetime(2026, 2, 1, 12, 0, 0, tzinfo=timezone.utc)
            session_token = token_urlsafe(32)
            async with engine.begin() as conn:
                user_a, owner_a = await fixture.account(conn)
                _, owner_b = await fixture.account(conn)
                admin_user, _ = await fixture.account(conn, role="admin", linked=False)
                await conn.execute(text("""
                    INSERT INTO admin_sessions (token_hash, username, expires_at)
                    VALUES (:hash, :username, now() + interval '1 day')
                """), {"hash": auth.digest(session_token), "username": user_a})
                own = await add_mission(conn, owner_a, created_at=base + timedelta(minutes=10))
                own_shadow = await add_mission(
                    conn, owner_a, mode="shadow", status="queued", created_at=base, plan_version=0,
                    goal=None, result_summary=None,
                )
                foreign = await add_mission(conn, owner_b, created_at=base + timedelta(minutes=20))
            limited_token = await fixture.token(username=user_a, scope="limited", person_key=owner_a)
            full_token = await fixture.token(username=admin_user, scope="full", person_key=None)
            limited, full = bearer(limited_token), bearer(full_token)
            cookie = {"Cookie": f"{auth.COOKIE}={session_token}"}

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://biflok.test") as client:
                for path in (MISSIONS, f"{MISSIONS}/{own}/trace"):
                    for headers in (None, bearer("wrong-token"), cookie, bearer(SERVICE_KEY)):
                        refused = await client.get(path, headers=headers) if headers else await client.get(path)
                        assert refused.status_code == 401, (path, headers, refused.text)
                        assert refused.headers["cache-control"] == "no-store"
                assert (await client.post(MISSIONS, headers=full)).status_code == 405
                assert (await client.post(f"{MISSIONS}/{own}/trace", headers=full)).status_code == 405

                listed = await client.get(MISSIONS, headers=limited)
                assert listed.status_code == 200 and listed.headers["cache-control"] == "no-store"
                page = listed.json()
                assert set(page) == PAGE_FIELDS
                assert {item["id"] for item in page["items"]} == {str(own), str(own_shadow)}
                assert page["next_cursor"] is None
                assert all(set(item) == MISSION_ITEM_FIELDS for item in page["items"])
                assert [item["id"] for item in page["items"]] == [str(own), str(own_shadow)]
                assert (keys_of(page) & FORBIDDEN_FIELDS) == set()
                assert SENTINEL not in listed.text and str(foreign) not in listed.text
                collected = datetime.fromisoformat(page["collected_at"])
                assert collected.tzinfo is not None and collected.utcoffset() == timedelta(0)

                every = await client.get(MISSIONS, headers=full)
                assert every.status_code == 200 and every.headers["cache-control"] == "no-store"
                every_ids = {item["id"] for item in every.json()["items"]}
                assert {str(own), str(own_shadow), str(foreign)} <= every_ids
                assert all(set(item) == MISSION_ITEM_FIELDS for item in every.json()["items"])

                deployment = await client.get(MISSIONS, headers=bearer(DEPLOYMENT_TOKEN))
                assert deployment.status_code == 200
                assert {str(own), str(own_shadow), str(foreign)} <= {
                    item["id"] for item in deployment.json()["items"]
                }

                own_trace = await client.get(f"{MISSIONS}/{own}/trace", headers=limited)
                assert own_trace.status_code == 200 and own_trace.headers["cache-control"] == "no-store"
                body = own_trace.json()
                assert set(body) == TRACE_FIELDS and body["origin"] is None
                assert body["mission_id"] == str(own)
                spans = body["spans"]
                assert len(spans) == 1 and spans[0]["id"] == f"mission:{own}"
                assert set(spans[0]) == SPAN_FIELDS
                traces.MissionTrace.model_validate(body)
                assert (keys_of(body) & FORBIDDEN_FIELDS) == set()
                assert SENTINEL not in own_trace.text

                denied = await client.get(f"{MISSIONS}/{foreign}/trace", headers=limited)
                missing = await client.get(f"{MISSIONS}/{uuid4()}/trace", headers=limited)
                assert (denied.status_code, denied.json()) == (missing.status_code, missing.json()) == (
                    404, {"detail": "Colony resource not found"},
                )
                assert denied.headers["cache-control"] == missing.headers["cache-control"] == "no-store"

                foreign_full = await client.get(f"{MISSIONS}/{foreign}/trace", headers=full)
                assert foreign_full.status_code == 200
                assert foreign_full.json()["mission_id"] == str(foreign)
                own_full = await client.get(f"{MISSIONS}/{own}/trace", headers=full)
                assert own_full.status_code == 200
                assert own_full.json()["spans"] == body["spans"]
                assert own_full.json()["origin"] == body["origin"]
                missing_full = await client.get(f"{MISSIONS}/{uuid4()}/trace", headers=full)
                assert (missing_full.status_code, missing_full.json()) == (
                    404, {"detail": "Colony resource not found"},
                )
                assert missing_full.headers["cache-control"] == "no-store"
        finally:
            await fixture.cleanup()
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_limited_agent_identity_filters_before_paging_and_fails_closed(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        fixture = Fixture(engine)
        app = make_app(engine)
        try:
            base = datetime(2026, 2, 2, 12, 0, 0, tzinfo=timezone.utc)
            tie_high = UUID("ffffffff-ffff-4fff-bfff-ffffffffffff")
            tie_low = UUID("00000000-0000-4000-8000-000000000001")
            async with engine.begin() as conn:
                user_a, owner_a = await fixture.account(conn)
                _, owner_b = await fixture.account(conn)
                a_old = await add_mission(
                    conn, owner_a, created_at=base,
                    mission_id=UUID("00000000-0000-4000-8000-000000000010"),
                )
                a_tie_low = await add_mission(conn, owner_a, created_at=base + timedelta(minutes=5),
                                              mission_id=tie_low)
                a_tie_high = await add_mission(conn, owner_a, created_at=base + timedelta(minutes=5),
                                               mission_id=tie_high)
                a_new = await add_mission(conn, owner_a, created_at=base + timedelta(minutes=10))
                b_newest = await add_mission(conn, owner_b, created_at=base + timedelta(minutes=30))
                await add_mission(conn, owner_b, created_at=base + timedelta(minutes=7))
                await add_mission(conn, owner_b, created_at=base + timedelta(minutes=5))
            token = await fixture.token(username=user_a, scope="limited", person_key=owner_a)
            headers = bearer(token)
            expected = [str(a_new), str(a_tie_high), str(a_tie_low), str(a_old)]

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://biflok.test") as client:
                seen: list[str] = []
                cursor = None
                for _ in range(10):
                    params = {"limit": 1}
                    if cursor is not None:
                        params["cursor"] = cursor
                    response = await client.get(MISSIONS, params=params, headers=headers)
                    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
                    body = response.json()
                    assert set(body) == PAGE_FIELDS
                    seen.extend(item["id"] for item in body["items"])
                    cursor = body["next_cursor"]
                    if cursor is None:
                        break
                else:
                    raise AssertionError("pagination did not terminate")
                assert seen == expected
                assert str(b_newest) not in seen
                assert (await client.get(MISSIONS, params={"limit": 100}, headers=headers)).status_code == 200

                for params in ({"limit": 0}, {"limit": 101}, {"limit": "many"}):
                    refused = await client.get(MISSIONS, params=params, headers=headers)
                    assert refused.status_code == 422 and refused.headers["cache-control"] == "no-store"

                from base64 import urlsafe_b64encode
                malformed = [
                    "bad", "!!!!", "", "a" * 193,
                    urlsafe_b64encode(b"[]").decode().rstrip("="),
                    urlsafe_b64encode(b"not-json").decode().rstrip("="),
                    urlsafe_b64encode(f'["2026-01-01T00:00:00", "{tie_high}"]'.encode()).decode().rstrip("="),
                ]
                for value in malformed:
                    refused = await client.get(MISSIONS, params={"cursor": value}, headers=headers)
                    assert refused.status_code == 422, (value, refused.text)
                    assert refused.headers["cache-control"] == "no-store"

                baseline = (await client.get(MISSIONS, headers=headers)).json()
                baseline_ids = [item["id"] for item in baseline["items"]]
                for extra in (
                    {"q": SENTINEL}, {"search": SENTINEL}, {"status": "succeeded"},
                    {"owner": owner_b}, {"person": owner_b},
                    {"q": SENTINEL, "status": "queued", "owner": owner_b, "search": "x"},
                ):
                    response = await client.get(MISSIONS, params=extra, headers=headers)
                    assert response.status_code == 200
                    assert [item["id"] for item in response.json()["items"]] == baseline_ids

                async with engine.begin() as conn:
                    disabled_key = f"agent-colony-disabled-{uuid4().hex[:8]}"
                    fixture.people.append(disabled_key)
                    await conn.execute(text("""
                        INSERT INTO people (key, display_name, kind, enabled)
                        VALUES (:key, 'Fixture', 'adult', false)
                    """), {"key": disabled_key})
                    disabled_mission = await add_mission(
                        conn, disabled_key, created_at=base + timedelta(minutes=40),
                    )
                for person in (None, "", f"agent-colony-missing-{uuid4().hex[:8]}", disabled_key):
                    app.dependency_overrides[agent_api.agent_token] = (
                        lambda person=person: agent_api.Access("limited", person)
                    )
                    listed = await client.get(MISSIONS, headers=headers)
                    assert listed.status_code == 200 and listed.headers["cache-control"] == "no-store"
                    body = listed.json()
                    assert set(body) == PAGE_FIELDS
                    assert body["items"] == [] and body["next_cursor"] is None
                    collected = datetime.fromisoformat(body["collected_at"])
                    assert collected.tzinfo is not None and collected.utcoffset() == timedelta(0)
                    trace = await client.get(f"{MISSIONS}/{disabled_mission}/trace", headers=headers)
                    assert trace.status_code == 404
                    assert trace.json() == {"detail": "Colony resource not found"}
                    assert trace.headers["cache-control"] == "no-store"
                app.dependency_overrides.pop(agent_api.agent_token, None)
        finally:
            await fixture.cleanup()
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_trace_endpoint_projects_the_shared_redacted_schema(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        fixture = Fixture(engine)
        app = make_app(engine)
        try:
            start = datetime(2026, 3, 1, 10, 0, 0, 123456, tzinfo=timezone.utc)
            end = datetime(2026, 3, 1, 10, 0, 2, 987654, tzinfo=timezone.utc)
            async with engine.begin() as conn:
                user_a, owner_a = await fixture.account(conn)
                _, owner_b = await fixture.account(conn)
                admin_user, _ = await fixture.account(conn, role="admin", linked=False)
                own = await add_mission(
                    conn, owner_a, status="failed", created_at=start, finished_at=end, plan_version=1,
                )
                node = await add_assignment(
                    conn, own, plan_version=1, role="scout", status="failed",
                    created_at=start + timedelta(seconds=1), finished_at=start + timedelta(seconds=2),
                    failure_code="transient",
                )
                await add_attempt(
                    conn, own, node, attempt_no=1, status="failed",
                    started_at=start + timedelta(seconds=1, milliseconds=250),
                    work_started_at=start + timedelta(seconds=1, milliseconds=500),
                    finished_at=start + timedelta(seconds=2, milliseconds=200),
                    failure_code="transient",
                )
                shadow = await add_mission(
                    conn, owner_a, mode="shadow", status="queued", created_at=start, plan_version=0,
                    goal=None, result_summary=None,
                )
                foreign = await add_mission(
                    conn, owner_b, status="succeeded", created_at=start, finished_at=end, plan_version=0,
                )
            limited_token = await fixture.token(username=user_a, scope="limited", person_key=owner_a)
            full_token = await fixture.token(username=admin_user, scope="full", person_key=None)
            limited, full = bearer(limited_token), bearer(full_token)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://biflok.test") as client:
                response = await client.get(f"{MISSIONS}/{own}/trace", headers=limited)
                assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
                body = response.json()
                assert set(body) == TRACE_FIELDS
                assert traces.MissionTrace.model_validate(body) is not None
                assert body["mission_id"] == str(own) and body["origin"] is None
                assert [span["id"] for span in body["spans"]] == [
                    f"mission:{own}", f"assignment:{node}", f"attempt:{node}:1",
                ]
                assert all(set(span) == SPAN_FIELDS for span in body["spans"])
                root, assignment_span, attempt_span = body["spans"]
                assert root["stage"] == "mission" and root["parent_id"] is None and root["reason"] is None
                assert root["status"] == "failed" and root["duration_ms"] == 2864
                assert assignment_span["stage"] == "assignment" and assignment_span["role"] == "scout"
                assert assignment_span["parent_id"] == f"mission:{own}"
                assert assignment_span["reason"] == "transient" and assignment_span["duration_ms"] == 1000
                assert attempt_span["stage"] == "attempt" and attempt_span["attempt_no"] == 1
                assert attempt_span["parent_id"] == f"assignment:{node}"
                assert attempt_span["role"] == "scout" and attempt_span["reason"] == "transient"
                assert attempt_span["work_started_at"] is not None and attempt_span["duration_ms"] == 950
                assert (keys_of(body) & FORBIDDEN_FIELDS) == set()
                assert SENTINEL not in response.text
                collected = datetime.fromisoformat(body["collected_at"])
                assert collected.tzinfo is not None and collected.utcoffset() == timedelta(0)

                full_own = await client.get(f"{MISSIONS}/{own}/trace", headers=full)
                assert full_own.status_code == 200 and full_own.headers["cache-control"] == "no-store"
                assert full_own.json()["mission_id"] == body["mission_id"]
                assert full_own.json()["origin"] == body["origin"]
                assert full_own.json()["spans"] == body["spans"]

                foreign_full = await client.get(f"{MISSIONS}/{foreign}/trace", headers=full)
                assert foreign_full.status_code == 200
                foreign_body = foreign_full.json()
                assert foreign_body["mission_id"] == str(foreign)
                assert [span["id"] for span in foreign_body["spans"]] == [f"mission:{foreign}"]

                denied = await client.get(f"{MISSIONS}/{foreign}/trace", headers=limited)
                missing = await client.get(f"{MISSIONS}/{uuid4()}/trace", headers=limited)
                missing_full = await client.get(f"{MISSIONS}/{uuid4()}/trace", headers=full)
                assert (denied.status_code, denied.json()) == (missing.status_code, missing.json()) == (
                    missing_full.status_code, missing_full.json()
                ) == (404, {"detail": "Colony resource not found"})
                assert denied.headers["cache-control"] == missing.headers["cache-control"] == "no-store"
                assert missing_full.headers["cache-control"] == "no-store"

                shadow_response = await client.get(f"{MISSIONS}/{shadow}/trace", headers=limited)
                assert shadow_response.status_code == 200
                shadow_body = shadow_response.json()
                assert [span["id"] for span in shadow_body["spans"]] == [f"mission:{shadow}"]
                assert set(shadow_body["spans"][0]) == SPAN_FIELDS

                malformed = await client.get(f"{MISSIONS}/not-a-uuid/trace", headers=limited)
                assert malformed.status_code == 422
                assert malformed.headers["cache-control"] == "no-store"
        finally:
            await fixture.cleanup()
            await engine.dispose()

    asyncio.run(case())
