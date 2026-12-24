"""Console-only Hive routes for the Hive page (UP-62): live snapshot, Pause all and Undo."""

from __future__ import annotations

from uuid import uuid4

import httpx
from sqlalchemy import text

from biflok import auth
from biflok.api import create_app
from biflok.hive import actions, runner

# The disposable-database fixtures and synthetic rows are shared with the guardrail tests.
from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    admin_context, database, hive_db, insert_automation_row, insert_run_row, make_bee, make_person, run,
)


def test_console_hive_routes_are_mounted():
    paths = set(create_app().openapi()["paths"])
    assert {
        "/admin/api/hive/live",
        "/admin/api/hive/pause",
        "/admin/api/hive/automations/{ref}/revert",
        "/admin/api/hive/bees/{bee_id}/revert",
        "/admin/api/hive/automations/dry-run",
        "/admin/api/hive/automations/{ref}/dry-run",
        "/admin/api/hive/automations/{ref}/run-now",
        "/admin/api/hive/automations/{ref}/pause",
        "/admin/api/hive/automations/{ref}/resume",
        "/admin/api/hive/automations/{ref}/runs",
        "/admin/api/hive/automations/{ref}/webhook-secret",
        "/admin/api/hive/blueprints",
    } <= paths


def test_pause_all_is_not_a_hive_action():
    names = {action.name for action in actions.list_actions(write=True)}
    assert not any("pause_all" in name or name.endswith(".pause_all") for name in names)


async def _console_admin(engine) -> tuple[str, str]:
    person = await make_person(engine)
    username = f"fixture-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text(
            "INSERT INTO local_users (username, password_hash, role) VALUES (:u, 'x', 'admin')"
        ), {"u": username})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:p, 'console_user', :u, 'verified')
        """), {"p": person, "u": username})
    return username, person


def _client(engine, username: str, configured_tools: list | None = None) -> httpx.AsyncClient:
    app = create_app()
    app.state.db = engine
    if configured_tools is not None:
        app.state.configured_tools = configured_tools

    async def admin():
        return {"username": username, "role": "admin"}

    app.dependency_overrides[auth.require_admin] = admin
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test")


def test_live_pause_and_undo(hive_db):
    engine = hive_db

    async def scenario():
        username, person = await _console_admin(engine)
        bee = await make_bee(engine, tool_grants=[])
        automation = await insert_automation_row(engine, person_key=person, slug=f"live-{uuid4().hex[:6]}",
                                                 bee_id=bee, title="Car search")
        await insert_run_row(engine, automation_id=automation, bee_id=bee)

        async with _client(engine, username) as client:
            live = (await client.get("/admin/api/hive/live")).json()
            assert live["paused"] is False
            mine = next(item for item in live["bees"] if item["id"] == bee)
            assert mine["automations"] == 1
            assert mine["state"] in {"idle", "running", "done", "needs_you"}
            assert "mood" in mine  # W2-24: the life layer's mood rides along with the live state
            assert any(item["type"] == "run" and item["automation_id"] == automation for item in live["activity"])
            assert {"counts", "attention", "now"} <= set(live)

            assert (await client.put("/admin/api/hive/pause", json={"paused": True})).json() == {"paused": True}
            assert (await runner.get_hive_settings(engine)).paused is True
            assert (await client.get("/admin/api/hive/live")).json()["paused"] is True
            await client.put("/admin/api/hive/pause", json={"paused": False})
            assert (await runner.get_hive_settings(engine)).paused is False

            updated = await actions.call("hive.bee.update", {
                "id": bee, "base_rev": 1, "name": "Renamed bee", "reason": "fixture edit",
            }, admin_context(engine, person))
            assert updated["rev"] == 2
            live = (await client.get("/admin/api/hive/live")).json()
            change = next(item for item in live["activity"]
                          if item["type"] == "change" and item["ref"] == bee and item["rev"] == 2)
            assert change["undoable"] is True

            stale = await client.post(f"/admin/api/hive/bees/{bee}/revert", json={"to_rev": 1, "base_rev": 1})
            assert stale.status_code == 409
            undone = await client.post(f"/admin/api/hive/bees/{bee}/revert", json={"to_rev": 1, "base_rev": 2})
            assert undone.status_code == 200, undone.text
            async with engine.connect() as connection:
                name = await connection.scalar(text("SELECT name FROM bees WHERE id = :id"), {"id": bee})
            assert name == f"Bee {bee}"

            missing = await client.post("/admin/api/hive/automations/999999/revert",
                                        json={"to_rev": 1, "base_rev": 2})
            assert missing.status_code == 404

    run(scenario())


def test_console_edits_an_automation_end_to_end(hive_db):
    engine = hive_db

    async def scenario():
        username, person = await _console_admin(engine)
        slug = f"console-{uuid4().hex[:6]}"
        definition = {"slug": slug, "person_key": person, "title": "Console fixture", "bee_id": "worker",
                      "instruction": "Check the synthetic page.", "tools": [], "trigger": {"type": "manual"},
                      "condition": "change"}
        async with _client(engine, username) as client:
            preview = await client.post("/admin/api/hive/automations/dry-run", json={"definition": definition})
            assert preview.status_code == 200, preview.text
            assert preview.json()["ok"] is True and "prompt" in preview.json()

            bad = await client.post("/admin/api/hive/automations/dry-run",
                                    json={"definition": {**definition, "trigger": {"type": "schedule",
                                                                                   "rrule": "FREQ=MINUTELY;INTERVAL=1"}}})
            assert bad.status_code == 422
            assert bad.json()["detail"]["message"]

            created = await client.post("/admin/api/hive/automations", json={"definition": definition})
            assert created.status_code == 200, created.text
            ref = str(created.json()["id"])

            changed = await client.patch(f"/admin/api/hive/automations/{ref}",
                                         json={"base_rev": 1, "patch": {"title": "Renamed fixture"}})
            assert changed.status_code == 200, changed.text
            assert changed.json()["rev"] == 2
            stale = await client.patch(f"/admin/api/hive/automations/{ref}",
                                       json={"base_rev": 1, "patch": {"title": "Stale"}})
            assert stale.status_code == 409
            assert stale.json()["detail"]["rev"] == 2

            paused = await client.post(f"/admin/api/hive/automations/{ref}/pause", json={})
            assert paused.status_code == 200, paused.text
            resumed = await client.post(f"/admin/api/hive/automations/{ref}/resume", json={})
            assert resumed.status_code == 200, resumed.text

            await insert_run_row(engine, automation_id=int(ref), bee_id="worker")
            runs = (await client.get(f"/admin/api/hive/automations/{ref}/runs", params={"limit": 1})).json()
            assert len(runs["runs"]) == 1 and runs["more"] is False

            history = (await client.get(f"/admin/api/hive/automations/{ref}/history")).json()
            assert any(item.get("diff") and "title" in item["diff"]["changed_fields"] for item in history["revisions"])

            secret = await client.post(f"/admin/api/hive/automations/{ref}/webhook-secret")
            assert secret.status_code == 422

            blueprints = (await client.get("/admin/api/hive/blueprints")).json()["blueprints"]
            assert {"web_page_change", "blank", "daily_digest"} <= {item["key"] for item in blueprints}

            removed = await client.delete(f"/admin/api/hive/automations/{ref}")
            assert removed.status_code == 200, removed.text

    run(scenario())


def test_console_edits_a_bee_end_to_end(hive_db):
    engine = hive_db

    async def scenario():
        username, person = await _console_admin(engine)
        bee_id = f"helper-{uuid4().hex[:6]}"
        async with _client(engine, username) as client:
            templates = (await client.get("/admin/api/hive/bee-templates")).json()["templates"]
            assert {"coordinator", "scout", "planner"} <= {item["id"] for item in templates}
            assert all(item["prompt"] for item in templates)

            created = await client.post("/admin/api/hive/bees", json={"definition": {
                "id": bee_id, "name": "Helper", "role": "custom", "mascot": "bee", "accent": "teal",
                "description": "A synthetic test bee.", "skills": ["Testing"], "prompt": "Be brief.",
                "tool_grants": ["web_search"],
            }})
            assert created.status_code == 200, created.text

            changed = await client.patch(f"/admin/api/hive/bees/{bee_id}",
                                         json={"base_rev": 1, "patch": {"prompt": "Be very brief."}})
            assert changed.status_code == 200, changed.text
            stale = await client.patch(f"/admin/api/hive/bees/{bee_id}",
                                       json={"base_rev": 1, "patch": {"name": "Stale"}})
            assert stale.status_code == 409
            assert stale.json()["detail"]["rev"] == 2

            history = (await client.get(f"/admin/api/hive/bees/{bee_id}/history")).json()["revisions"]
            latest = next(item for item in history if item["rev"] == 2)
            assert latest["diff"]["changed_fields"] == ["prompt"]
            assert "Be very brief." in latest["diff"]["text"]

            runs = await client.get(f"/admin/api/hive/bees/{bee_id}/runs")
            assert runs.status_code == 200 and runs.json() == {"runs": [], "more": False}
            assert (await client.get("/admin/api/hive/bees/no-such-bee/runs")).status_code == 404

    run(scenario())


def test_changes_feed_and_prompt_settings(hive_db):
    engine = hive_db

    async def scenario():
        username, person = await _console_admin(engine)
        bee_id = f"feed-{uuid4().hex[:6]}"
        async with _client(engine, username) as client:
            await client.post("/admin/api/hive/bees", json={"definition": {
                "id": bee_id, "name": "Feed", "role": "custom", "description": "Synthetic.", "prompt": "One."}})
            await client.patch(f"/admin/api/hive/bees/{bee_id}", json={"base_rev": 1, "patch": {"prompt": "Two."}})
            feed = (await client.get("/admin/api/hive/changes", params={"kind": "bee", "ref": bee_id})).json()
            assert [item["rev"] for item in feed["changes"]] == [2, 1] and feed["more"] is False
            latest, first = feed["changes"]
            assert latest["title"] == "Feed" and latest["undoable"] is True and first["undoable"] is False
            assert latest["diff"]["changed_fields"] == ["prompt"] and first["diff"] is None
            assert "body" in latest and "created_at" in latest
            page = (await client.get("/admin/api/hive/changes",
                                     params={"kind": "bee", "ref": bee_id, "limit": 1})).json()
            assert page["more"] is True
            older = (await client.get("/admin/api/hive/changes", params={
                "kind": "bee", "ref": bee_id, "before": page["changes"][0]["id"]})).json()
            assert [item["rev"] for item in older["changes"]] == [1]

            listed = (await client.get("/admin/api/hive/prompts")).json()["prompts"]
            key = "conversation.clarify"
            current = next(item for item in listed if item["key"] == key)
            saved = await client.put(f"/admin/api/hive/prompts/{key}",
                                     json={"body": "Ask again, briefly.", "base_rev": current["rev"]})
            assert saved.status_code == 200, saved.text
            stale = await client.put(f"/admin/api/hive/prompts/{key}",
                                     json={"body": "Stale.", "base_rev": current["rev"]})
            assert stale.status_code == 409
            got = (await client.get(f"/admin/api/hive/prompts/{key}")).json()
            assert got["override"] == "Ask again, briefly."
            reset = await client.post(f"/admin/api/hive/prompts/{key}/reset", json={"base_rev": got["rev"]})
            assert reset.status_code == 200, reset.text
            assert (await client.get(f"/admin/api/hive/prompts/{key}")).json()["override"] is None
            missing = await client.put("/admin/api/hive/prompts/no.such.key", json={"body": "x", "base_rev": 0})
            assert missing.status_code == 404

    run(scenario())


def test_bee_editor_reads_answer_on_a_fresh_install(hive_db):
    """Everything the bee editor reads answers with real data on a fresh install (UP-67)."""
    engine = hive_db

    async def scenario():
        username, person = await _console_admin(engine)
        async with _client(engine, username) as client:
            scout = (await client.get("/admin/api/hive/bees/scout")).json()
            edited = await client.patch("/admin/api/hive/bees/scout", json={
                "base_rev": scout["rev"], "patch": {"prompt": scout["prompt"] + "\nPrefer service history."}})
            assert edited.status_code == 200, edited.text
            for path in ("/hive/bees/scout", "/hive/tools", "/hive/bee-templates",
                         "/hive/bees?include_disabled=true", "/hive/bees/scout/history"):
                response = await client.get("/admin/api" + path)
                assert response.status_code == 200, (path, response.text[:300])

    run(scenario())


def test_tool_catalog_lists_the_configured_tools(hive_db):
    """The app keeps configured tools as a plain list; the catalog must read it (UP-67)."""
    from pydantic import BaseModel

    from biflok.tools.registry import Tool

    class NoArguments(BaseModel):
        pass

    async def handler(arguments):
        return None

    engine = hive_db

    async def scenario():
        username, _ = await _console_admin(engine)
        tool = Tool(id="fixture.read", description="Reads a synthetic fixture.", arguments=NoArguments,
                    handler=handler, access="read")
        async with _client(engine, username, configured_tools=[tool]) as client:
            listed = await client.get("/admin/api/hive/tools")
            assert listed.status_code == 200, listed.text
            tools = listed.json()["tools"]
            assert tools[0] == {"id": "fixture.read", "access": "read",
                                "description": "Reads a synthetic fixture.", "confirmation": False}
            assert {"web_search", "web.fetch"} <= {tool["id"] for tool in tools}

    run(scenario())
