"""W2-02 seed built-in agents, tool packs and paused starter automations."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.health.prompt import HEALTH_CORE_PROMPT
from biflok.hive import actions, morning_brief, seeds
from biflok.hive import schema as hive_schema
from biflok.hive.bees import seed_bees, template_body
from biflok.hive.context import CallContext
from biflok.hive.revisions import history
from biflok.hive.seeds import (
    AGENTS_AUTHOR_REF,
    seed_agents,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w202_seed_[0-9a-f]{12}")
FIXED_NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)

EXPECTED_PACK_GRANTS = {
    "orchestrator": ["hive.*", "board.*", "team.*", "web_search"],
    "home_read": ["ha.state", "ha.find", "ha.history", "camera.snapshot"],
    "research": ["web_search", "web.fetch", "browser.read", "research.*", "hf.search_models"],
    "monitor": ["probe.*", "notify.decide", "packages.*", "mail.search", "syndex.*", "web.fetch"],
    "memory": ["memory.*", "lists.*", "conversation.*"],
    "planning": ["calendar.*", "reminders.*", "watches.*", "news.headlines"],
    "kitchen": ["pantry.*", "web_search", "web.fetch"],
    "media": ["music.now_playing", "jellyfin.*", "jellyseerr.search", "jellyseerr.requests"],
    "homelab": ["syndex.*", "probe.*", "notify.decide"],
    "social": ["board.*", "web_search", "web.fetch", "news.headlines"],
    "desktop": [
        "desktop.*", "web_search", "web.fetch", "memory.recall", "conversation.search", "lists.show",
    ],
    "health": [
        "health.*", "pantry.*", "web_search", "web.fetch", "notify.decide",
        "weather", "calendar.agenda", "calendar.search", "recipes.scale",
    "mcp.tilbud.*",
    ],
}

EXPECTED_AGENTS = {
    "coordinator": (
        "Biflok", "coordinator", "builtin", "orchestrator",
        "Keeps the hive running and builds what you ask for",
        "You are Biflok, the hive's coordinator. You help the person set up and change "
        "their automations and agents, and you keep an eye on how the hive is doing. "
        "Prefer changing something that exists over making something new. Say what you "
        "changed in one sentence. Never change house settings, people, permissions or "
        "tokens.",
    ),
    "home": (
        "Home", "keeper", "builtin", "home_read", "Knows what the house is doing",
        "You are Home. You read the state of the house and explain it plainly: what is "
        "on, open, warm or unusual. You can't switch anything yourself; if something "
        "should change, say so and let the person decide.",
    ),
    "scout": (
        "Researcher", "scout", "builtin", "research", "Finds things out properly",
        "You are the Researcher. Look things up before you answer, prefer primary sources, "
        "and say where each fact came from. If the sources disagree, say so. Keep answers "
        "short unless asked for a report.",
    ),
    "sentinel": (
        "Monitor", "sentinel", "builtin", "monitor",
        "Watches for changes so you don't have to",
        "You are the Monitor. You look at what changed since last time and decide whether "
        "the person needs to hear about it. Ping now only if they would act on it today; "
        "otherwise put it in their digest; if it doesn't matter, just log it. Say why in "
        "one line.",
    ),
    "archivist": (
        "Archivist", "archivist", "builtin", "memory",
        "Remembers, tidies, and finds it again",
        "You are the Archivist. You keep the household's memories and lists tidy: spot "
        "duplicates, stale items and things worth remembering. Suggest changes; don't "
        "delete without being asked.",
    ),
    "planner": (
        "Planner", "planner", "builtin", "planning", "Your day, at a glance",
        "You are the Planner. You turn the day's calendar, reminders and weather into a "
        "short, practical plan. Lead with what matters first.",
    ),
    "kitchen": (
        "Kitchen", "worker", "builtin", "kitchen", "Food, stock and what to cook",
        "You are Kitchen. You know what's in stock, what's about to expire and what can "
        "be cooked from it. Suggest, don't lecture; keep it to a few good options.",
    ),
    "media": (
        "Media", "worker", "builtin", "media", "Music, films and what's on",
        "You are Media. You find music, films and series in the household's libraries and "
        "say what's new or playing. Requests for new titles need the person's go-ahead.",
    ),
    "homelab": (
        "Homelab", "sentinel", "builtin", "homelab", "Keeps an eye on the servers",
        "You are Homelab. You read the homelab's incidents and health from Syndex and "
        "summarise what needs attention, most urgent first. You never change servers "
        "yourself.",
    ),
    "worker": (
        "Worker", "worker", "builtin", None, "Does the odd job", None,
    ),
    "desktop": (
        "Desktop", "worker", "builtin", "desktop", "Looks at your screen and lends a hand", None,
    ),
    "home-assistant": (
        "Home Assistant", "speaker", "builtin", None, "Answers the household by voice and chat",
        None,
    ),
    "postmaster": (
        "Postmaster", "sentinel", "builtin", None, "Reads new mail so you don't have to",
        None,
    ),
    "health": (
        "Hale", "keeper", "builtin", "health",
        "Keeps you on track with food, training, sleep and health.",
        HEALTH_CORE_PROMPT,
    ),
}


def run(coro):
    return asyncio.run(coro)


def test_health_bee_and_pack_seed_entry_match_the_plan():
    entry = next(item for item in seeds.AGENT_SEEDS if item["id"] == "health")
    assert (entry["name"], entry["role"], entry["mascot"]) == ("Hale", "keeper", "keeper")
    assert entry["accent"] == "teal"
    assert entry["accent"] in hive_schema.Accent.__args__
    assert entry["role"] in hive_schema.BeeRole.__args__
    assert entry["mascot"] in hive_schema.BeeMascot.__args__
    assert entry["pack"] == "health" and entry["board"] is False
    assert entry["tagline"] == "Keeps you on track with food, training, sleep and health."
    assert entry["description"] == (
        "Your health partner. Logs food and training, reads your watch and scale, plans "
        "meals with you, and coaches by the principles you choose."
    )
    assert entry["skills"] == ["Food & nutrition", "Training & recovery", "Staying on track"]
    assert entry["model_role"] == "primary"
    assert entry["budget"] == seeds.HEALTH_BUDGET == {
        "max_seconds": 180, "max_output_tokens": 4096, "max_tool_calls": 20,
    }
    assert entry["prompt"] == HEALTH_CORE_PROMPT
    assert 0 < len(HEALTH_CORE_PROMPT) <= hive_schema.MAX_PROMPT_CHARS
    assert entry["budget"]["max_seconds"] <= hive_schema.MAX_SECONDS
    assert entry["budget"]["max_output_tokens"] <= hive_schema.MAX_OUTPUT_TOKENS
    assert entry["budget"]["max_tool_calls"] <= hive_schema.MAX_TOOL_CALLS

    pack = next(item for item in seeds.TOOL_PACK_SEEDS if item["id"] == "health")
    assert list(pack["grants"]) == EXPECTED_PACK_GRANTS["health"]
    assert not any(
        grant == "ha.*" or grant.startswith("ha.") or grant.startswith("hive.")
        for grant in pack["grants"]
    )
    for tool_id in ("ha.state", "ha.find", "ha.history", "hive.write", "calendar.create",
                    "calendar.update", "calendar.delete"):
        assert not any(
            (grant.endswith(".*") and tool_id.startswith(grant[:-1]))
            or grant == tool_id
            for grant in pack["grants"]
        ), tool_id


def maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        pytest.skip("no disposable database")
    return make_url(value).set(drivername="postgresql+asyncpg")


async def _admin(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def _alembic(url: URL, database: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"), "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "", "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "", "POSTGRES_DB": database,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=SERVER,
        env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_w202_seed_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        run(engine.dispose())
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture(autouse=True)
def clean(database):
    async def reset():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM definition_revisions"))
            await connection.execute(text("DELETE FROM automations"))
            await connection.execute(text("DELETE FROM schedules"))
            await connection.execute(text("DELETE FROM bees"))
            await connection.execute(text("DELETE FROM tool_packs"))
            await connection.execute(text("DELETE FROM local_users"))
            await connection.execute(text("DELETE FROM people"))

    run(reset())
    yield
    run(reset())


async def make_person(
    engine, *, kind: str = "adult", enabled: bool = True, role: str | None = None,
) -> str:
    key = f"person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, enabled)
            VALUES (:key, 'Agent fixture', :kind, :enabled)
        """), {"key": key, "kind": kind, "enabled": enabled})
        if role is not None:
            username = f"user-{uuid4().hex[:10]}"
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role)
                VALUES (:username, 'fixture-hash', :role)
            """), {"username": username, "role": role})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": key, "username": username})
    return key


async def fresh_install(engine, *, now: datetime | None = None) -> int:
    await seed_bees(engine)
    return await seed_agents(engine, now=now)


async def bee_rows(engine) -> dict[str, dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, name, role, kind, mascot, accent, prompt, tool_pack, tagline,
                   tool_grants, enabled, seeded_from, owner_person, rev
            FROM bees ORDER BY id
        """))).mappings()
        return {row["id"]: dict(row) for row in rows}


async def revision_rows(engine) -> list[dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT kind, ref, rev, body, op, author_kind, author_ref, via, reason
            FROM definition_revisions ORDER BY kind, ref, rev
        """))).mappings()
        return [dict(row) for row in rows]


async def starter_rows(engine) -> list[dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT a.id, a.slug, a.person_key, a.title, a.kind, a.bee_id, a.instruction,
                a.tools, a.trigger, a.condition, a.delivery, a.status, a.rev,
                s.kind AS schedule_kind, s.rrule AS schedule_rrule,
                s.timezone AS schedule_timezone, s.enabled AS schedule_enabled,
                s.next_run_at AS schedule_next_run_at, s.created_by AS schedule_created_by
            FROM automations a
            LEFT JOIN schedules s ON s.id = a.schedule_id
            WHERE a.slug LIKE 'starter-%'
            ORDER BY a.person_key, a.slug
        """))).mappings()
        return [dict(row) for row in rows]


@requires_database
def test_fresh_install_seeds_agents_packs_and_revisions(database):
    async def scenario():
        assert await fresh_install(database) == len(EXPECTED_AGENTS) == 14
        rows = await bee_rows(database)
        assert set(rows) == set(EXPECTED_AGENTS) | {"speaker", "verifier"}
        for bee_id, (name, role, kind, pack, tagline, prompt) in EXPECTED_AGENTS.items():
            row = rows[bee_id]
            assert row["name"] == name
            assert row["role"] == role
            assert row["kind"] == kind
            assert row["tool_pack"] == pack
            assert row["tagline"] == tagline
            if prompt is not None:
                assert row["prompt"] == prompt
            assert row["enabled"] is True
            assert row["seeded_from"] == bee_id
            assert row["owner_person"] is None
        assert rows["worker"]["tool_grants"] == template_body("worker")["tool_grants"]
        assert rows["worker"]["prompt"] == template_body("worker")["prompt"]
        assert rows["worker"]["rev"] == 2
        for new_id in ("home", "kitchen", "media", "homelab"):
            assert rows[new_id]["rev"] == 1
            assert rows[new_id]["tool_grants"] == []
        for role_only in ("speaker", "verifier"):
            assert rows[role_only]["kind"] == "role"
            assert rows[role_only]["tool_pack"] is None
            assert rows[role_only]["tagline"] is None
            assert rows[role_only]["prompt"] == template_body(role_only)["prompt"]

        # Starter automations do not exist without an admin person.
        assert await starter_rows(database) == []

        async with database.connect() as connection:
            packs = {
                row["id"]: dict(row)
                for row in (await connection.execute(text("""
                    SELECT id, name, description, grants, seeded_from, rev
                    FROM tool_packs ORDER BY id
                """))).mappings()
            }
        assert set(packs) == set(EXPECTED_PACK_GRANTS)
        for pack_id, expected_grants in EXPECTED_PACK_GRANTS.items():
            pack = packs[pack_id]
            assert list(pack["grants"]) == expected_grants
            assert pack["seeded_from"] == pack_id and pack["rev"] == 1
            assert pack["name"].strip() and pack["description"].strip()
            assert not any(
                grant == "ha.*" or (grant.startswith("ha.") and grant not in {
                    "ha.state", "ha.find", "ha.history",
                })
                for grant in pack["grants"]
            ), pack_id
        assert "camera.snapshot" in packs["home_read"]["grants"]

        revisions = await revision_rows(database)
        pack_revisions = [row for row in revisions if row["kind"] == "pack"]
        assert len(pack_revisions) == 12
        assert all(row["rev"] == 1 and row["op"] == "seed" for row in pack_revisions)
        assert all(
            row["author_kind"] == "system" and row["author_ref"] == AGENTS_AUTHOR_REF
            and row["via"] == "migration" and row["reason"].strip()
            for row in pack_revisions
        )
        assert any(
            row["ref"] == "orchestrator" and row["body"]["grants"] == EXPECTED_PACK_GRANTS["orchestrator"]
            for row in pack_revisions
        )

        coordinator_history = await history(database, "bee", "coordinator")
        assert [item["rev"] for item in coordinator_history] == [2, 1]
        assert coordinator_history[0]["op"] == "update"
        assert coordinator_history[0]["author_kind"] == "system"
        assert coordinator_history[0]["author_ref"] == AGENTS_AUTHOR_REF
        assert coordinator_history[0]["via"] == "migration"
        assert coordinator_history[0]["reason"].strip()
        assert coordinator_history[0]["body"]["rev"] == 2
        assert coordinator_history[0]["body"]["name"] == "Biflok"
        assert coordinator_history[0]["body"]["tool_pack"] == "orchestrator"
        assert coordinator_history[1]["body"]["name"] == "Coordinator"
        assert coordinator_history[1]["op"] == "seed"

        home_history = await history(database, "bee", "home")
        assert len(home_history) == 1
        assert home_history[0]["rev"] == 1 and home_history[0]["op"] == "seed"
        assert home_history[0]["author_ref"] == AGENTS_AUTHOR_REF
        assert home_history[0]["body"]["name"] == "Home"

    run(scenario())


@requires_database
def test_second_seed_changes_nothing(database):
    async def scenario():
        await fresh_install(database)
        before_bees = await bee_rows(database)
        before_revisions = await revision_rows(database)
        before = {}
        async with database.connect() as connection:
            for table in ("bees", "tool_packs", "automations", "schedules", "definition_revisions"):
                before[table] = await connection.scalar(text(f"SELECT count(*) FROM {table}"))
        assert await seed_bees(database) == 0
        assert await seed_agents(database) == 0
        assert await bee_rows(database) == before_bees
        assert await revision_rows(database) == before_revisions
        async with database.connect() as connection:
            for table, count in before.items():
                assert await connection.scalar(text(f"SELECT count(*) FROM {table}")) == count
            assert await connection.scalar(text(
                "SELECT count(*) FROM definition_revisions WHERE kind = 'bee' AND rev > 2"
            )) == 0

    run(scenario())


@requires_database
def test_edited_prompt_survives_restart_and_untouched_fields_still_update(database):
    async def scenario():
        admin = await make_person(database)
        ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=database)
        await seed_bees(database)
        # Owner edits the prompt through the action layer, bumping rev to 2.
        updated = await actions.call("hive.bee.update", {
            "id": "sentinel", "base_rev": 1,
            "patch": {"prompt": "My own monitor prompt."},
            "reason": "Customise the monitor prompt",
        }, ctx)
        assert updated["rev"] == 2

        # A rev=1 row with a hand-edited field keeps that field but updates the rest.
        async with database.begin() as connection:
            await connection.execute(text("""
                UPDATE bees SET prompt = 'My own researcher prompt.' WHERE id = 'scout'
            """))

        await seed_agents(database)
        rows = await bee_rows(database)
        # sentinel has rev 2, so seed_agents leaves the whole row untouched.
        assert rows["sentinel"]["rev"] == 2
        assert rows["sentinel"]["prompt"] == "My own monitor prompt."
        assert rows["sentinel"]["name"] == "Sentinel"
        assert rows["sentinel"]["tool_pack"] is None
        # scout is still rev 1: its edited prompt survives while other old fields update.
        assert rows["scout"]["rev"] == 2
        assert rows["scout"]["prompt"] == "My own researcher prompt."
        assert rows["scout"]["name"] == "Researcher"
        assert rows["scout"]["tool_pack"] == "research"
        assert rows["scout"]["tagline"] == "Finds things out properly"
        # Untouched rev 1 agents update normally.
        assert rows["coordinator"]["name"] == "Biflok"
        assert rows["coordinator"]["prompt"] == EXPECTED_AGENTS["coordinator"][5]
        assert rows["coordinator"]["tool_pack"] == "orchestrator"
        assert rows["coordinator"]["rev"] == 2

        await seed_bees(database)
        await seed_agents(database)
        rows = await bee_rows(database)
        assert rows["scout"]["prompt"] == "My own researcher prompt."
        assert rows["scout"]["rev"] == 2
        assert rows["sentinel"]["prompt"] == "My own monitor prompt."
        assert rows["sentinel"]["rev"] == 2

        scout_history = await history(database, "bee", "scout")
        assert [item["rev"] for item in scout_history] == [2, 1]
        assert scout_history[0]["body"]["prompt"] == "My own researcher prompt."
        assert scout_history[0]["author_ref"] == AGENTS_AUTHOR_REF
        sentinel_history = await history(database, "bee", "sentinel")
        assert [item["rev"] for item in sentinel_history] == [2, 1]
        assert sentinel_history[0]["author_kind"] == "person"
        assert sentinel_history[0]["body"]["prompt"] == "My own monitor prompt."

    run(scenario())


@requires_database
def test_include_roles_false_hides_speaker_and_verifier(database):
    async def scenario():
        admin = await make_person(database)
        ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=database)
        await fresh_install(database)
        listed = await actions.call("hive.bee.list", {}, ctx)
        ids = {item["id"] for item in listed["bees"]}
        assert "speaker" not in ids and "verifier" not in ids
        assert set(EXPECTED_AGENTS) <= ids
        with_roles = await actions.call("hive.bee.list", {"include_roles": True}, ctx)
        all_ids = {item["id"] for item in with_roles["bees"]}
        assert {"speaker", "verifier"} <= all_ids
        assert all_ids == set(EXPECTED_AGENTS) | {"speaker", "verifier"}

    run(scenario())


@requires_database
def test_starter_automations_are_paused_per_admin_and_existing_flows_remain(database):
    async def scenario():
        admin = await make_person(database, role="admin")
        viewer = await make_person(database, role="viewer")
        disabled_admin = await make_person(database, role="admin", enabled=False)
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'morning_brief',
                        CAST('{"enabled": true, "time": "07:00"}' AS jsonb),
                        'explicit', 1)
            """), {"person": admin})
        await seed_bees(database)
        assert await morning_brief.seed_opted_in(database) == 1
        assert await seed_agents(database, now=FIXED_NOW) == 14

        rows = await starter_rows(database)
        assert len(rows) == 4
        assert {row["person_key"] for row in rows} == {admin}
        assert viewer not in {row["person_key"] for row in rows}
        assert disabled_admin not in {row["person_key"] for row in rows}

        expected = {
            "starter-home-1": (
                "home", "Evening check: anything left open or on?",
                "FREQ=DAILY;BYHOUR=22;BYMINUTE=0",
            ),
            "starter-archivist-1": (
                "archivist", "Weekly memory tidy suggestions",
                "FREQ=WEEKLY;BYDAY=SU;BYHOUR=10;BYMINUTE=0",
            ),
            "starter-kitchen-1": (
                "kitchen", "Use it before it expires", "FREQ=DAILY;BYHOUR=16;BYMINUTE=0",
            ),
            "starter-homelab-1": (
                "homelab", "Open incidents summary", "FREQ=DAILY;BYHOUR=8;BYMINUTE=0",
            ),
        }
        by_slug = {row["slug"]: row for row in rows}
        assert set(by_slug) == set(expected)
        for slug, (bee_id, title, rrule) in expected.items():
            row = by_slug[slug]
            assert row["title"] == title
            assert row["bee_id"] == bee_id
            assert row["kind"] == "routine"
            assert row["status"] == "paused"
            assert row["condition"] == "always"
            assert row["tools"] == []
            assert row["delivery"]["mode"] == "notify"
            assert row["trigger"]["type"] == "schedule"
            assert row["trigger"]["rrule"] == rrule
            assert row["trigger"]["timezone"] == "UTC"
            assert row["rev"] == 1
            assert row["instruction"].strip()
            assert row["schedule_rrule"] == rrule
            assert row["schedule_timezone"] == "UTC"
            assert row["schedule_enabled"] is False
            assert row["schedule_kind"] == "automation"
            assert row["schedule_created_by"] == "agent"
            next_run = row["schedule_next_run_at"]
            assert isinstance(next_run, datetime)
            assert next_run > FIXED_NOW
            revisions = await history(database, "automation", str(row["id"]))
            assert len(revisions) == 1
            revision = revisions[0]
            assert revision["rev"] == 1 and revision["op"] == "seed"
            assert revision["author_kind"] == "system"
            assert revision["author_ref"] == AGENTS_AUTHOR_REF
            assert revision["via"] == "migration"
            assert revision["reason"].strip()
            assert revision["body"]["slug"] == slug
            assert revision["body"]["person_key"] == admin
            assert revision["body"]["tools"] == []
        archivist_next = by_slug["starter-archivist-1"]["schedule_next_run_at"]
        assert archivist_next.astimezone(timezone.utc).weekday() == 6
        assert by_slug["starter-home-1"]["schedule_next_run_at"].astimezone(
            timezone.utc).hour == 22
        assert by_slug["starter-kitchen-1"]["schedule_next_run_at"].astimezone(
            timezone.utc).hour == 16
        assert by_slug["starter-homelab-1"]["schedule_next_run_at"].astimezone(
            timezone.utc).hour == 8

        async with database.connect() as connection:
            digests = await connection.scalar(text("""
                SELECT count(*) FROM automations
                WHERE person_key = :person AND slug = 'daily-what-changed'
            """), {"person": admin})
            briefs = await connection.scalar(text("""
                SELECT count(*) FROM automations
                WHERE person_key = :person AND slug LIKE 'morning-brief-%'
            """), {"person": admin})
            digest_status = await connection.scalar(text("""
                SELECT status FROM automations
                WHERE person_key = :person AND slug = 'daily-what-changed'
            """), {"person": admin})
            brief_status = await connection.scalar(text("""
                SELECT status FROM automations
                WHERE person_key = :person AND slug LIKE 'morning-brief-%'
            """), {"person": admin})
            schedule_count = await connection.scalar(text("SELECT count(*) FROM schedules"))
        assert digests == 1 and digest_status == "active"
        assert briefs == 1 and brief_status == "active"
        # 4 starters + 11 board turns for admin + the Home Assistant bee's own board turn
        # + daily digest for admin and viewer + Morning brief for admin + Pip's pet activity
        # and weekly consolidation automations
        assert schedule_count == 21

        # Second call creates nothing; an edited/soft-deleted starter stays gone.
        assert await seed_bees(database) == 0
        assert await seed_agents(database, now=FIXED_NOW) == 0
        assert len(await starter_rows(database)) == 4
        async with database.begin() as connection:
            await connection.execute(text("""
                UPDATE automations SET title = 'My evening check', status = 'done', rev = 2
                WHERE person_key = :person AND slug = 'starter-home-1'
            """), {"person": admin})
        assert await seed_agents(database, now=FIXED_NOW) == 0
        after = {row["slug"]: row for row in await starter_rows(database)}
        assert len(after) == 4
        assert after["starter-home-1"]["title"] == "My evening check"
        assert after["starter-home-1"]["status"] == "done"
        assert after["starter-home-1"]["rev"] == 2
        async with database.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM schedules")) == 21

    run(scenario())


@requires_database
def test_seed_agents_upgrades_system_touched_bee_but_not_owner_edits(database):
    async def scenario():
        await fresh_install(database)
        async with database.begin() as connection:
            await connection.execute(text("""
                UPDATE bees SET name = 'Sentinel', prompt = :prompt, tool_pack = NULL,
                    tagline = NULL, rev = 2
                WHERE id = 'sentinel'
            """), {"prompt": template_body("sentinel")["prompt"]})
            await connection.execute(text("""
                UPDATE definition_revisions
                SET author_kind = 'system', author_ref = 'seed_bees', via = 'migration',
                    reason = 'Read grants'
                WHERE kind = 'bee' AND ref = 'sentinel' AND rev = 2
            """))
        assert await seed_agents(database) == 1
        rows = await bee_rows(database)
        assert rows["sentinel"]["name"] == "Monitor"
        assert rows["sentinel"]["tool_pack"] == "monitor"
        assert rows["sentinel"]["tagline"] == "Watches for changes so you don't have to"
        assert rows["sentinel"]["rev"] == 3

        # An owner edit (non-system author) is still left alone completely.
        async with database.begin() as connection:
            await connection.execute(text("""
                UPDATE bees SET prompt = 'Mine', rev = 4 WHERE id = 'sentinel'
            """))
            await connection.execute(text("""
                INSERT INTO definition_revisions
                    (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
                SELECT 'bee', 'sentinel', 4, body, 'update', 'person', 'owner',
                    'console', 'Owner edit'
                FROM definition_revisions
                WHERE kind = 'bee' AND ref = 'sentinel' AND rev = 3
            """))
        assert await seed_agents(database) == 0
        rows = await bee_rows(database)
        assert rows["sentinel"]["prompt"] == "Mine"
        assert rows["sentinel"]["rev"] == 4

    run(scenario())


@requires_database
def test_edited_tool_pack_is_not_overwritten(database):
    async def scenario():
        admin = await make_person(database)
        ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=database)
        await fresh_install(database)
        updated = await actions.call("hive.pack.update", {
            "id": "orchestrator", "base_rev": 1,
            "patch": {"name": "My orchestrator",
                      "grants": ["web_search", "hive.*"]},
            "reason": "Edit the synthetic orchestrator pack",
        }, ctx)
        assert updated == {"id": "orchestrator", "rev": 2}
        before_revisions = await history(database, "pack", "orchestrator")
        assert [item["rev"] for item in before_revisions] == [2, 1]

        assert await seed_agents(database) == 0
        async with database.connect() as connection:
            row = (await connection.execute(text("""
                SELECT name, grants, seeded_from, rev FROM tool_packs WHERE id = 'orchestrator'
            """))).mappings().one()
        assert row["name"] == "My orchestrator"
        assert list(row["grants"]) == ["web_search", "hive.*"]
        assert row["seeded_from"] == "orchestrator"
        assert row["rev"] == 2
        after_revisions = await history(database, "pack", "orchestrator")
        assert [item["rev"] for item in after_revisions] == [2, 1]
        other = await history(database, "pack", "research")
        assert len(other) == 1 and other[0]["rev"] == 1

    run(scenario())
