"""Owner and capability boundaries for the additive console colony routes."""

import asyncio
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, colony_api
from biflok.api import create_app
from biflok.colony import budget, scheduler, worker
from biflok.colony.planner_schema import PlanSpec
from biflok.colony.repository import create_mission
from biflok.colony.schema import BudgetLimits, MissionCreate, MissionScope, Provenance
from test_migrations_upgrade import colony_database, requires_database  # noqa: F401

BASE = "/admin/api/colony"


def test_colony_routes_have_additive_openapi_models():
    paths = create_app().openapi()["paths"]
    assert {
        path.removeprefix(BASE) for path in paths if path.startswith(BASE + "/")
    } == {"/access", "/overview", "/slots", "/missions", "/missions/{mission_id}",
          "/missions/{mission_id}/cancel", "/missions/{mission_id}/trace"}
    response = paths[BASE + "/missions"]["get"]["responses"]["200"]["content"]["application/json"]
    assert response["schema"]["$ref"] == "#/components/schemas/MissionPage"
    trace = paths[BASE + "/missions/{mission_id}/trace"]["get"]["responses"]["200"]["content"]["application/json"]
    assert trace["schema"]["$ref"] == "#/components/schemas/MissionTrace"


async def user(conn, *, role="viewer", linked=True):
    key, token = "colony-api-" + uuid4().hex, token_urlsafe(32)
    values = {"key": key, "role": role, "token": auth.digest(token)}
    await conn.execute(text("""
        INSERT INTO local_users (username, password_hash, role) VALUES (:key, 'fixture', :role)
    """), values)
    await conn.execute(text("""
        INSERT INTO admin_sessions (token_hash, username, expires_at) VALUES (:token, :key, now() + interval '20 days')
    """), values)
    if linked:
        await conn.execute(text("INSERT INTO people (key, display_name, kind) VALUES (:key, 'Fixture', 'adult')"), values)
        await conn.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust) VALUES (:key, 'console_user', :key, 'verified')
        """), values)
    return key, {"cookie": f"{auth.COOKIE}={token}"}


async def new_mission(conn, owner, goal, *, shadow=False):
    now = datetime.now(timezone.utc)
    record, _ = await create_mission(
        conn, owner_key=owner, request_key=uuid4(), request_hash=b"x" * 32,
        mission=MissionCreate(
            initiator_trust="verified", scope=MissionScope(), persona_id="biflok",
            origin_channel="web", mode="shadow" if shadow else "read_only", goal=goal,
            deadline_at=now + timedelta(seconds=30), expires_at=now + timedelta(minutes=5),
        ),
        limits=BudgetLimits(max_model_calls=2, max_tool_calls=3, max_output_tokens=32),
    )
    return str(record.id)


@requires_database
def test_console_projections_scope_before_filters_paging_and_actions(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        app = FastAPI()
        app.include_router(colony_api.router)
        app.state.db = engine
        app.state.settings = SimpleNamespace(colony_ui=True, secure_cookie=False)
        try:
            async with engine.begin() as conn:
                basic_key, basic = await user(conn)
                admin_key, admin = await user(conn, role="admin")
                _, operator = await user(conn, role="admin", linked=False)
                own = await new_mission(conn, basic_key, "Fixture public goal with 100%")
                sibling = await new_mission(conn, basic_key, "Second fixture")
                observation = await new_mission(conn, basic_key, None, shadow=True)
                foreign = await new_mission(conn, admin_key, "Foreign fixture goal")
            assert await scheduler.configure_pool(engine, pool="fixture_pool", capacity=2, revision=1)
            ticket = await scheduler.enqueue(
                engine, pool="fixture_pool", revision=1, lane="foreground",
                deadline=datetime.now(timezone.utc) + timedelta(seconds=30),
            )
            assert ticket is not None and await scheduler.try_grant(engine, ticket)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.test") as client:
                assert (await client.get(BASE + "/access")).status_code == 401
                assert (await client.get(BASE + "/access", headers=basic)).json() == {
                    "colony": True, "missions": True, "capacity": False,
                }
                assert (await client.get(BASE + "/access", headers=operator)).json() == {
                    "colony": True, "missions": False, "capacity": True,
                }
                denied = await client.get(f"{BASE}/missions/{foreign}", headers=basic)
                missing = await client.get(f"{BASE}/missions/{uuid4()}", headers=basic)
                assert (denied.status_code, denied.json()) == (missing.status_code, missing.json()) == (
                    404, {"detail": "Colony resource not found"},
                )
                assert (await client.get(f"{BASE}/missions/{own}", headers=admin)).status_code == 404
                assert (await client.post(f"{BASE}/missions/{own}/cancel", headers=admin)).status_code == 404
                assert (await client.get(BASE + "/missions", headers=operator)).status_code == 404
                page = await client.get(BASE + "/missions", headers=basic, params={"limit": 1})
                assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
                listed = []
                while True:
                    data = page.json()
                    listed.extend(item["id"] for item in data["items"])
                    if data["next_cursor"] is None:
                        break
                    page = await client.get(BASE + "/missions", headers=basic,
                                            params={"limit": 1, "cursor": data["next_cursor"]})
                    assert page.status_code == 200
                assert set(listed) == {own, sibling, observation} and len(listed) == 3
                matching = await client.get(BASE + "/missions", headers=basic, params={"q": "100%"})
                assert [item["id"] for item in matching.json()["items"]] == [own]
                assert (await client.get(BASE + "/missions", headers=basic, params={"cursor": "bad"})).status_code == 422

                detail = (await client.get(f"{BASE}/missions/{own}", headers=basic)).json()
                assert detail["can_cancel"] and not detail["can_retry"] and detail["trace_id"] is None
                assert detail["budget"]["max_model_calls"] == 2
                assert detail["assignments"] == detail["findings"] == detail["dependencies"] == detail["proposals"] == []
                assert {"request_key", "request_hash", "scope", "owner_key"}.isdisjoint(detail["mission"])
                shadow = (await client.get(f"{BASE}/missions/{observation}", headers=basic)).json()
                assert not shadow["can_cancel"] and shadow["mission"]["goal"] is None
                assert (await client.post(f"{BASE}/missions/{observation}/cancel", headers=basic)).status_code == 409
                cancelled = await client.post(f"{BASE}/missions/{own}/cancel", headers=basic)
                assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
                assert (await client.post(f"{BASE}/missions/{own}/cancel", headers=basic)).json() == cancelled.json()

                assert (await client.get(BASE + "/slots", headers=basic)).json()["pools"] is None
                slots = (await client.get(BASE + "/slots", headers=operator)).json()
                assert slots["assignments"] == []
                assert slots["pools"] == [{
                    "pool": "fixture_pool", "capacity": 2, "used": 1, "foreground": 1,
                    "background": 0, "queued": 0, "quarantined": 0, "state": "busy",
                }]
                overview = (await client.get(BASE + "/overview", headers=basic)).json()
                assert overview["queued"] == 2 and overview["active"] == 0 and overview["pools"] is None

                app.state.settings.colony_ui = False
                assert (await client.get(BASE + "/access", headers=admin)).json() == {
                    "colony": False, "missions": False, "capacity": False,
                }
                assert (await client.get(BASE + "/slots", headers=admin)).status_code == 404
                assert (await client.post(f"{BASE}/missions/{foreign}/cancel", headers=admin)).status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_current_plan_results_and_running_slots_are_projected_for_the_owner(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        app = FastAPI()
        app.include_router(colony_api.router)
        app.state.db = engine
        app.state.settings = SimpleNamespace(colony_ui=True, secure_cookie=False)
        guard = worker.Guard(True, True, {"public_search": {"scout"}})
        allowance = budget.BudgetAmounts(tool_calls=1)

        async def planned(owner, headers, title):
            session_hash = auth.digest(headers["cookie"].split("=", 1)[1])
            now = datetime.now(timezone.utc)
            mid = await worker.admit(
                engine, owner_key=owner, session_token_hash=session_hash, request_key=uuid4(), request_hash=b"x" * 32,
                mission=MissionCreate(
                    initiator_trust="verified", scope=MissionScope(tool_ids=["web_search"]), persona_id="biflok",
                    origin_channel="web", mode="read_only", goal=title, deadline_at=now + timedelta(seconds=40),
                    expires_at=now + timedelta(minutes=5),
                ), limits=BudgetLimits(max_model_calls=2, max_tool_calls=3, max_output_tokens=32),
                data_class="public", guard=guard,
            )
            assert mid is not None
            plan = PlanSpec.model_validate({"schema_version": 1, "assignments": [
                {"key": key, "role": "scout", "capability": "public_search", "objective": title, "needs": needs,
                 "required": True, "budget": {"model_calls": 0, "tool_calls": 1, "output_tokens": 0}}
                for key, needs in (("root", []), ("next", ["root"]))
            ]})
            assert await worker.install_plan(
                engine, owner_key=owner, mission_id=mid, session_token_hash=session_hash, plan=plan, guard=guard,
            )
            return mid

        async def start(mid):
            candidate = next(item for item in await worker.ready_candidates(engine) if item.mission_id == mid)
            claim = await worker.claim(engine, candidate, guard=guard, want=allowance)
            assert claim is not None
            assert await worker.mark_started(engine, claim, guard=guard, timeout=1) is not None
            return claim

        try:
            async with engine.begin() as conn:
                basic_key, basic = await user(conn)
                admin_key, admin = await user(conn, role="admin")
            own = await planned(basic_key, basic, "Fixture evidence")
            foreign = await planned(admin_key, admin, "Foreign fixture")
            finished = await start(own)
            assert await worker.complete(
                engine, finished, guard=guard, usage=allowance,
                findings=(worker.Finding(
                    summary="Synthetic public finding",
                    provenance=Provenance(kind="public_search", reference="raw-reference-omitted"),
                ),),
            )
            running = await start(own)
            other_running = await start(foreign)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.test") as client:
                packet = await client.get(f"{BASE}/missions/{own}", headers=basic)
                assert packet.status_code == 200 and "raw-reference-omitted" not in packet.text
                detail = packet.json()
                assert {item["id"] for item in detail["assignments"]} == {
                    str(finished.assignment_id), str(running.assignment_id),
                }
                assert detail["dependencies"] == [{
                    "assignment_id": str(running.assignment_id), "needs_id": str(finished.assignment_id),
                }]
                finding, = detail["findings"]
                assert (finding["summary"], finding["source"], finding["assignment_id"]) == (
                    "Synthetic public finding", "public_search", str(finished.assignment_id),
                )
                for headers, mission_id, assignment_id in (
                    (basic, own, running.assignment_id), (admin, foreign, other_running.assignment_id),
                ):
                    slots = (await client.get(BASE + "/slots", headers=headers)).json()
                    slot, = slots["assignments"]
                    assert UUID(slot["mission_id"]) == mission_id and UUID(slot["assignment_id"]) == assignment_id
                    assert slot["trace_id"] is None
                async with engine.begin() as conn:
                    await conn.execute(text("UPDATE people SET enabled = false WHERE key = :key"), {"key": basic_key})
                assert (await client.get(f"{BASE}/missions/{own}", headers=basic)).status_code == 404
                assert (await client.get(BASE + "/slots", headers=basic)).status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(case())
