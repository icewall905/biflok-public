"""Lossless 0045 migration rehearsal on disposable PostgreSQL.

Covers collision refusal (assistant_modes primary key and sound override slug independently),
atomic rollback including the Alembic revision, normal rename, safe re-run, reverse direction,
new-origin protection, and previous-artifact readable normalized rows. Skips cleanly without a
disposable database; run through `tools/fresh_install_db.py`.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import uuid
from ipaddress import IPv4Address, ip_address
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from migration_head import migration_head

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE = "bf_0045_lossless_"
NAME = re.compile(r"bf_0045_lossless_[0-9a-f]{12}")
DEFAULTS_REVISION = "0044_biflok_defaults"
HEAD_REVISION = migration_head()
PROVENANCE = "biflok_migration_0045_provenance"

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def upgrade_url(offered: str) -> URL:
    try:
        url = make_url(offered)
    except (ValueError, Exception):
        raise AssertionError(f"{OFFERED} must name a disposable PostgreSQL server") from None
    host = url.host
    try:
        address = ip_address(host or "")
    except ValueError:
        address = None
    if not (isinstance(address, IPv4Address) and IPv4Address("127.0.0.5") <= address <= IPv4Address("127.0.0.59")):
        raise AssertionError(f"{OFFERED} must name a disposable loopback PostgreSQL server")
    if url.get_backend_name() != "postgresql" or url.port != 5432 or url.database != "postgres" or url.query:
        raise AssertionError(f"{OFFERED} must name the disposable postgresql maintenance database on port 5432")
    return url.set(drivername="postgresql+asyncpg")


def alembic(url: URL, database: str, *command: str) -> subprocess.CompletedProcess:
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
    return subprocess.run(
        [sys.executable, "-m", "alembic", *command],
        cwd=SERVER, env=environment, capture_output=True, text=True, timeout=300,
    )


async def admin(url: URL, *statements: tuple[str, dict | None]) -> list:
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


async def execute(url: URL, *statements: tuple[str, dict | None]) -> None:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            for statement, values in statements:
                await connection.execute(text(statement), values)
    finally:
        await engine.dispose()


async def scalar(url: URL, statement: str, values: dict | None = None):
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return await connection.scalar(text(statement), values)
    finally:
        await engine.dispose()


async def rows(url: URL, statement: str, values: dict | None = None) -> list[dict]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return [dict(row) for row in (await connection.execute(text(statement), values)).mappings()]
    finally:
        await engine.dispose()


def new_database(server: URL) -> str:
    name = DATABASE + uuid.uuid4().hex[:12]
    assert NAME.fullmatch(name)
    asyncio.run(admin(server, (f'CREATE DATABASE "{name}" TEMPLATE template0', None)))
    return name


def drop_database(server: URL, name: str) -> None:
    remaining = asyncio.run(admin(
        server,
        (f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', None),
        ("SELECT count(*) FROM pg_database WHERE datname = :name", {"name": name}),
    ))
    assert remaining[-1] == 0


def revision(source: URL) -> list[str]:
    return [r for r in asyncio.run(rows(source, "SELECT version_num FROM alembic_version"))]


def revision_value(source: URL) -> str:
    return asyncio.run(scalar(source, "SELECT version_num FROM alembic_version"))


def seed_legacy(source: URL, *, mode: bool = True, override: bool = True) -> None:
    statements: list[tuple[str, dict | None]] = [
        ("""INSERT INTO people (key, display_name, kind) VALUES ('fixture-0045', 'Fixture 0045', 'adult')""", None),
        ("""INSERT INTO memories (assistant, person, category, content, importance, source) VALUES
            ('retinue', 'fixture-0045', 'fact', 'old-origin memory', 0.5, 'explicit'),
            ('mycroft', 'fixture-0045', 'fact', 'custom memory', 0.5, 'explicit')""", None),
        ("""INSERT INTO conversation_turns (turn_id, assistant_id, person_key, trust, thread_key,
                channel, source, user_text) VALUES
            ('4f14c0de-0000-4000-8000-000000000501', 'retinue', 'fixture-0045', 'verified',
             'p:fixture-0045:retinue', 'console', 'fixture', 'old-origin turn'),
            ('4f14c0de-0000-4000-8000-000000000502', 'mycroft', 'fixture-0045', 'verified',
             'p:fixture-0045:mycroft', 'console', 'fixture', 'custom turn')""", None),
        ("""INSERT INTO episodes (assistant_id, person_key, thread_key, turn_count) VALUES
            ('retinue', 'fixture-0045', 'p:fixture-0045:retinue', 1)""", None),
        ("""INSERT INTO open_loops (person_key, assistant_id, text, due_after) VALUES
            ('fixture-0045', 'retinue', 'old-origin loop', now() + interval '1 day')""", None),
        ("""INSERT INTO assistant_self (assistant_id, section, text, source) VALUES
            ('retinue', 'identity', 'old-origin trait', 'admin')""", None),
        ("""INSERT INTO assistant_self_events (assistant_id, action, actor) VALUES
            ('retinue', 'add', 'fixture-admin')""", None),
        ("""INSERT INTO colony_missions (id, owner_key, request_key, request_hash,
                initiator_trust, scope, persona_id, origin_channel, mode, deadline_at, expires_at)
            VALUES ('4f14c0de-0000-4000-8000-000000000503', 'fixture-0045',
                '4f14c0de-0000-4000-8000-000000000504', decode(repeat('00', 32), 'hex'),
                'verified', '{}'::jsonb, 'retinue', 'web', 'shadow', now() + interval '1 day',
                now() + interval '2 days')""", None),
        ("""INSERT INTO person_preferences (person_key, key, value, source, confidence) VALUES
            ('fixture-0045', 'assistant', '"retinue"'::jsonb, 'explicit', 1),
            ('fixture-0045', 'assistant_name', '"Retinue"'::jsonb, 'explicit', 1)""", None),
        ("""INSERT INTO settings (key, value, updated_by) VALUES
            ('conversation', '{"lab_assistant":"retinue","weather_city":"Fixture"}'::jsonb, 'fixture')""", None),
    ]
    if mode:
        statements.append(
            ("""INSERT INTO assistant_modes (assistant_id, mode) VALUES ('retinue', 'static')""", None)
        )
    if override:
        statements.append(
            ("""INSERT INTO animal_sound_overrides (slug, audio) VALUES ('retinue', decode('1020', 'hex'))""", None)
        )
    asyncio.run(execute(source, *statements))


def prepare(server: URL) -> tuple[str, URL]:
    name = new_database(server)
    source = server.set(database=name)
    applied = alembic(server, name, "upgrade", DEFAULTS_REVISION)
    assert applied.returncode == 0, applied.stderr
    return name, source


@pytest.mark.parametrize("conflict", ["mode", "override"])
@requires_database
def test_0045_refuses_atomic_on_each_independent_key_collision(conflict):
    server = upgrade_url(os.environ[OFFERED])
    name, source = prepare(server)
    try:
        seed_legacy(source)
        if conflict == "mode":
            asyncio.run(execute(source, (
                "INSERT INTO assistant_modes (assistant_id, mode) VALUES ('biflok', 'evolving')", None,
            )))
            expected = "assistant_modes primary-key collision"
        else:
            asyncio.run(execute(source, (
                "INSERT INTO animal_sound_overrides (slug, audio) VALUES ('biflok', decode('aabb', 'hex'))", None,
            )))
            expected = "animal_sound_overrides slug collision"
        result = alembic(server, name, "upgrade", "head")
        assert result.returncode != 0
        assert expected in result.stderr, result.stderr
        assert revision_value(source) == DEFAULTS_REVISION
        assert asyncio.run(scalar(
            source, "SELECT assistant FROM memories WHERE content = 'old-origin memory'")) == "retinue"
        assert asyncio.run(scalar(
            source, "SELECT mode FROM assistant_modes WHERE assistant_id = 'retinue'")) == "static"
        assert asyncio.run(scalar(
            source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug = 'retinue'")) == "1020"
        assert asyncio.run(scalar(
            source, f"SELECT to_regclass('public.{PROVENANCE}')")) is None
        if conflict == "mode":
            assert asyncio.run(scalar(
                source, "SELECT mode FROM assistant_modes WHERE assistant_id = 'biflok'")) == "evolving"
        else:
            assert asyncio.run(scalar(
                source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug = 'biflok'")) == "aabb"
    finally:
        drop_database(server, name)


@requires_database
def test_0045_refuses_atomically_when_both_collisions_are_present_and_lists_both_tables():
    server = upgrade_url(os.environ[OFFERED])
    name, source = prepare(server)
    try:
        seed_legacy(source)
        asyncio.run(execute(source,
            ("INSERT INTO assistant_modes (assistant_id, mode) VALUES ('biflok', 'evolving')", None),
            ("INSERT INTO animal_sound_overrides (slug, audio) VALUES ('biflok', decode('aabb', 'hex'))", None),
        ))
        result = alembic(server, name, "upgrade", "head")
        assert result.returncode != 0
        assert "assistant_modes primary-key collision" in result.stderr
        assert "animal_sound_overrides slug collision" in result.stderr
        assert revision_value(source) == DEFAULTS_REVISION
        assert asyncio.run(scalar(
            source, "SELECT assistant FROM memories WHERE content = 'old-origin memory'")) == "retinue"
        assert asyncio.run(scalar(
            source, "SELECT to_regclass('public." + PROVENANCE + "')")) is None
        assert asyncio.run(scalar(
            source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug = 'retinue'")) == "1020"
        assert asyncio.run(scalar(
            source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug = 'biflok'")) == "aabb"
    finally:
        drop_database(server, name)


@requires_database
def test_0045_normal_rename_rerun_downgrade_and_new_origin_preservation():
    server = upgrade_url(os.environ[OFFERED])
    name, source = prepare(server)
    try:
        seed_legacy(source)
        upgraded = alembic(server, name, "upgrade", "head")
        assert upgraded.returncode == 0, upgraded.stderr
        assert revision_value(source) == HEAD_REVISION
        # Every rewritten initial row is visible in its canonical spelling; custom copy survives.
        assert asyncio.run(rows(
            source, "SELECT assistant FROM memories ORDER BY id")) == [{"assistant": "biflok"}, {"assistant": "mycroft"}]
        assert asyncio.run(rows(
            source, "SELECT assistant_id, thread_key FROM conversation_turns ORDER BY id")) == [
            {"assistant_id": "biflok", "thread_key": "p:fixture-0045:biflok"},
            {"assistant_id": "mycroft", "thread_key": "p:fixture-0045:mycroft"},
        ]
        assert asyncio.run(scalar(source, "SELECT assistant_id FROM assistant_modes")) == "biflok"
        assert asyncio.run(scalar(source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug='biflok'")) == "1020"
        assert asyncio.run(scalar(source, "SELECT slug FROM animal_sound_overrides")) == "biflok"
        assert asyncio.run(scalar(source, "SELECT value #>> '{}' FROM person_preferences WHERE key='assistant'")) == "biflok"
        assert asyncio.run(scalar(source, "SELECT value #>> '{}' FROM person_preferences WHERE key='assistant_name'")) == "Retinue"
        assert asyncio.run(scalar(source, "SELECT value->>'lab_assistant' FROM settings WHERE key='conversation'")) == "biflok"
        assert asyncio.run(scalar(source, "SELECT value->>'weather_city' FROM settings WHERE key='conversation'")) == "Fixture"
        assert asyncio.run(scalar(source, "SELECT persona_id FROM colony_missions")) == "biflok"
        assert asyncio.run(scalar(source, "SELECT assistant_id FROM open_loops")) == "biflok"
        assert asyncio.run(scalar(source, "SELECT assistant_id FROM assistant_self")) == "biflok"
        assert asyncio.run(scalar(source, "SELECT assistant_id FROM assistant_self_events")) == "biflok"
        assert asyncio.run(scalar(source, "SELECT count(*) FROM biflok_migration_0045_provenance")) > 0

        # Safe re-run at head is a no-op with identical rows and provenance.
        again = alembic(server, name, "upgrade", "head")
        assert again.returncode == 0, again.stderr
        assert revision_value(source) == HEAD_REVISION
        assert asyncio.run(scalar(source, "SELECT assistant FROM memories WHERE content='old-origin memory'")) == "biflok"

        # Previous cutover artifact readback contract: cutover accepts canonical default ID,
        # dual-reads canonical thread keys, and reads canonical settings/override rows.
        assert asyncio.run(scalar(
            source, "SELECT assistant FROM memories WHERE assistant IN ('biflok','retinue') AND content='old-origin memory'")) == "biflok"
        assert asyncio.run(scalar(
            source, "SELECT value->>'lab_assistant' FROM settings WHERE key='conversation'")) in {"biflok", "retinue"}
        assert asyncio.run(scalar(
            source, "SELECT assistant_id FROM conversation_turns WHERE turn_id='4f14c0de-0000-4000-8000-000000000501'")) == "biflok"
        assert asyncio.run(scalar(
            source, "SELECT slug FROM animal_sound_overrides WHERE slug IN ('biflok','retinue')")) == "biflok"
        assert asyncio.run(scalar(
            source, "SELECT assistant_id FROM assistant_modes WHERE assistant_id IN ('biflok','retinue')")) == "biflok"

        # New-origin canonical rows added after the upgrade are not recorded as rewritten.
        asyncio.run(execute(source,
            ("INSERT INTO memories (assistant, person, category, content, importance, source) VALUES "
             "('biflok', 'fixture-0045', 'fact', 'new-origin canonical memory', 0.5, 'explicit')", None),
            ("INSERT INTO animal_sound_overrides (slug, audio) VALUES ('duck', decode('beef', 'hex'))", None),
            ("INSERT INTO assistant_modes (assistant_id, mode) VALUES ('bob', 'static')", None),
        ))
        downgraded = alembic(server, name, "downgrade", DEFAULTS_REVISION)
        assert downgraded.returncode == 0, downgraded.stderr
        assert revision_value(source) == DEFAULTS_REVISION
        assert asyncio.run(rows(source, "SELECT assistant, content FROM memories ORDER BY id")) == [
            {"assistant": "retinue", "content": "old-origin memory"},
            {"assistant": "mycroft", "content": "custom memory"},
            {"assistant": "biflok", "content": "new-origin canonical memory"},
        ]
        assert asyncio.run(rows(source, "SELECT assistant_id, thread_key FROM conversation_turns ORDER BY id")) == [
            {"assistant_id": "retinue", "thread_key": "p:fixture-0045:retinue"},
            {"assistant_id": "mycroft", "thread_key": "p:fixture-0045:mycroft"},
        ]
        assert asyncio.run(scalar(source, "SELECT assistant_id FROM assistant_modes WHERE mode='static'")) in {"retinue", "bob"}
        assert asyncio.run(scalar(source, "SELECT assistant_id FROM assistant_modes WHERE assistant_id='retinue'")) == "retinue"
        assert asyncio.run(scalar(source, "SELECT mode FROM assistant_modes WHERE assistant_id='bob'")) == "static"
        assert asyncio.run(scalar(source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug='retinue'")) == "1020"
        assert asyncio.run(scalar(source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug='duck'")) == "beef"
        assert asyncio.run(scalar(source, "SELECT value #>> '{}' FROM person_preferences WHERE key='assistant'")) == "retinue"
        assert asyncio.run(scalar(source, "SELECT value #>> '{}' FROM person_preferences WHERE key='assistant_name'")) == "Retinue"
        assert asyncio.run(scalar(source, "SELECT value->>'lab_assistant' FROM settings WHERE key='conversation'")) == "retinue"
        assert asyncio.run(scalar(source, f"SELECT to_regclass('public.{PROVENANCE}')")) is None

        reupgraded = alembic(server, name, "upgrade", "head")
        assert reupgraded.returncode == 0, reupgraded.stderr
        assert asyncio.run(scalar(
            source, "SELECT assistant FROM memories WHERE content='old-origin memory'")) == "biflok"
        assert asyncio.run(scalar(
            source, "SELECT assistant FROM memories WHERE content='new-origin canonical memory'")) == "biflok"
    finally:
        drop_database(server, name)


@pytest.mark.parametrize("kind", ["mode", "override"])
@requires_database
def test_0045_downgrade_refuses_atomically_when_new_origin_old_key_collides(kind):
    server = upgrade_url(os.environ[OFFERED])
    name, source = prepare(server)
    try:
        seed_legacy(source)
        assert alembic(server, name, "upgrade", "head").returncode == 0
        if kind == "mode":
            asyncio.run(execute(source, (
                "INSERT INTO assistant_modes (assistant_id, mode) VALUES ('retinue', 'evolving')", None,
            )))
            expected = "assistant_modes rollback primary-key collision"
        else:
            asyncio.run(execute(source, (
                "INSERT INTO animal_sound_overrides (slug, audio) VALUES ('retinue', decode('9988', 'hex'))", None,
            )))
            expected = "animal_sound_overrides rollback slug collision"
        result = alembic(server, name, "downgrade", DEFAULTS_REVISION)
        assert result.returncode != 0
        assert expected in result.stderr, result.stderr
        assert revision_value(source) == HEAD_REVISION
        assert asyncio.run(scalar(
            source, "SELECT assistant FROM memories WHERE content='old-origin memory'")) == "biflok"
        assert asyncio.run(scalar(
            source, f"SELECT to_regclass('public.{PROVENANCE}')")) is not None
        if kind == "mode":
            assert asyncio.run(scalar(source, "SELECT mode FROM assistant_modes WHERE assistant_id='retinue'")) == "evolving"
            assert asyncio.run(scalar(source, "SELECT mode FROM assistant_modes WHERE assistant_id='biflok'")) == "static"
        else:
            assert asyncio.run(scalar(
                source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug='retinue'")) == "9988"
            assert asyncio.run(scalar(
                source, "SELECT encode(audio, 'hex') FROM animal_sound_overrides WHERE slug='biflok'")) == "1020"
    finally:
        drop_database(server, name)


IMMUTABLE_HISTORY_SHA256 = {
    "0001_console.py": "cdcec9223cee899b00da1a3da490676cd41e933ff608516876f8175b30bfba10",
    "0002_tool_actions.py": "ad6062fba903bc0ce6b42040fb76af707bcf524ed47338b880246a046b43bfae",
    "0003_routing_revisions.py": "c57288c6da4fb374c70e74959b6c2ab60403a9c90fb0ae49db4cde4159f162d7",
    "0004_jobs.py": "1e943b386201dcdafbbf1ca72bf69a9fdf38d8a87be55ecce923c89dccf48355",
    "0005_memory.py": "abc0738a6dfad51c18a011e1ca9ede789b89f2e31c63b2aa3d1c7424675793c4",
    "0006_tool_sources.py": "4442cdcc3d17082cd58c45b71877f1117519eba67dfa91b3c5b82081408d21ff",
    "0007_settings.py": "d7cefaa7a976813b37a3186a72197098ede0a7027a91ddc7b9b8cbd4d2c1576b",
    "0008_notify.py": "cbfb4d17711b9a62aed7181d0d1674c477a1f7621784805ff2687c7a4ac606f1",
    "0009_assistants.py": "1f88a4016c41000acba3be43aa45cd49ab643a97162ac85c2ca3fd93449e0e93",
    "0010_turn_messages.py": "7756db6df43baceb153b403ab4098c9172c14026e418c4b36357a157b7f04249",
    "0011_account_invites.py": "e1160298e8728bc9dfc5bcaca8dc672889bf65c0c47bdc87dbcd558b5853a422",
    "0012_people.py": "f6f42ac5d3b52700806f9a90b2f313ba5f83793f643cb4d6bbeeae7f8e716664",
    "0013_heard.py": "cd3a19574b8175d19da95b716b4471e1acda0d081faa61400fe2ca281d7630d0",
    "0014_turn_followups.py": "cfa66bef84a07328115834e60691e24161ed48d5e839d36ea150c63026cf855a",
    "0015_schedules.py": "25e6a784d1e53b9be843c6dff2842a4b6d77598ad07dcb1a539ae64e6dfd3283",
    "0016_speaker_presence.py": "33423a7d961c8d195027a4ea1ad3999323074a45445682dd6f914cb41368bf0b",
    "0017_person_rules.py": "9ecd2b844d022dc39a00a3a174238adca484caa8fd3ae0c6b3b27c4dbd298525",
    "0018_watches.py": "ddeae05b3b15461077af905233214ff37bda6973613cfbff935fd2aabbe47729",
    "0019_person_accounts.py": "f389d9f562d30254015b62bce33528745ba8a7db83e878c3fb2d1afe8417e98a",
    "0020_packages.py": "64d2e608d5f01812a256b371864463d8175f56b6e394f0e3227d732e7fffcb45",
    "0021_reminder_ack.py": "10e3de24ce5278dacc2e8541c4f5aca93d53d2ca0a6dac887d6fab4f76f0e738",
    "0022_watch_queue.py": "711c8c6ae2a59fe1c0a81e4c76e5924c2f69412c6ded35a40696f2f282b44555",
    "0023_notify_transports.py": "fdfbf74a66c373ed8effa95d85033bcbd59ea70e1bbddf4e5a7cfbe57e7711db",
    "0024_matrix_bot.py": "bc3ced007db855672e43ea9a9ce3b8ff7c1701485e183584f9a8313a3a875484",
    "0025_job_origin.py": "42e2300fd1d7c213f75794595f0b6b4b486a222de1058f179d8ed64dba4e755d",
    "0026_api_tokens.py": "ef9bf35f4a7d0d4ac65ca632822a8f8d0056fa5c8fcb385a94bb32216ce2e9c3",
    "0027_conversation_turns.py": "93faa433a1001a2e5e1bdc8b2b810d3163202e74a7db3b55278ceae74bff793d",
    "0028_episodes.py": "f026b41e5db6f71943d08277df94bf5d2cff52c2a0c7a3872fc2d2007f8c2bec",
    "0029_turn_recalled.py": "0c22842447ad13f000e86e8e44142714fa80d640a448077d811a6fe09a408618",
    "0030_turn_labels.py": "c9c022dd3d40af4ad336b4d4d7b2e42a13722d186da53d0c9e3bfb78febcbbce",
    "0031_account_media_and_hub.py": "9c21587f0d847e372c1aec715a1ea94039e37e488b676338ae3f0ceaf212e9e0",
    "0032_rule_expiry.py": "cc1020de0ec3850c2687775e224e785f5a89c09431d7357b676ea4ff4998eeee",
    "0033_assistant_self.py": "5fb4660813a341d0421772ac127120e028b5b114425a93dfbb96028dfcd66280",
    "0034_speech_calls.py": "d000dce06d3a8814a5ec9dbbd7b02fce55537aa5eb65a5ebec06675561e88001",
    "0035_matrix_research.py": "e3843873a666338f8fafc97c80d0929c4ed16fac659df1e223a2e29ba4f1a140",
    "0036_pantrynanny_account.py": "4f41317fbd6b8cfb882106a0fb7e0314f834b1fd8337ba8ef082be030cc73780",
    "0037_speaker_feedback.py": "b422f390a5596af400249faf38934420498ae59d057e27f516534d48bc461e9d",
    "0038_animal_sound_overrides.py": "1e6799c0ca0a9fae0d4e56fd7b04beb3e08b0634b8907090a6041c08d3e5748b",
    "0039_package_history.py": "6d11b8d5216da1b8253c208b9db2561979ef3aef316b6737ce3dd4ddf66cfcac",
    "0040_colony_missions.py": "3054592092861bc1a3cb8b18b77a622b16422e7ab663e17cfa247adb44447d55",
    "0041_colony_attempt_budget.py": "9512095e50025a6cab842ec5a429f737acd6f547f74b4cc0a7c39d396d6f98d9",
    "0042_colony_capacity.py": "27c985ec8d7dfde8c3737b64a74d6c41e22613ef5db6fa49755a226bf3b54d11",
    "0043_biflok_stock_copy.py": "0869dc454d8fdd36f8a944b669d41057bbd78bf3c185532572864cb32dff507b",
    "0044_biflok_defaults.py": "eb3d2ddb2943c318b85089f71c6f9e9086c2c0a4f460d046e91113412045c585",
}


def test_0001_through_0044_are_byte_for_byte_immutable():
    """Guard the historical migration chain and 0044 against accidental edits."""
    import hashlib

    directory = SERVER / "migrations" / "versions"
    for name, expected in IMMUTABLE_HISTORY_SHA256.items():
        path = directory / name
        assert path.is_file(), name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected, name
    assert "0043_biflok_stock_copy.py" in IMMUTABLE_HISTORY_SHA256
    assert "0044_biflok_defaults.py" in IMMUTABLE_HISTORY_SHA256
    assert "0045_biflok_identifier_cleanup.py" not in IMMUTABLE_HISTORY_SHA256
