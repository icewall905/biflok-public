"""Colony retention, erasure and export keep their promises on a real PostgreSQL.

A maintenance pass deletes only missions that expired on their own stored clock and finished,
one bounded batch in a stable order, taking their colony children through the cascades and
leaving traces, jobs, the action ledger and every other household alone. A person's export is a
closed projection of their own missions, their plan and their findings: no goal, summary,
scope, hash, lease, endpoint or finding reference, and a provenance kind that is not public
arrives as null. Erasing a person cascades their colony rows in the same transaction while
another household's rows survive.

The households here are invented: `fixture-retention-*` people, synthetic missions, goals and
evidence references that describe nothing a real house did. No production database, Home
Assistant instance or device is read or written, and no provider is called.

A database has to be offered. `BIFLOK_FRESH_INSTALL_URL` names the `postgres` maintenance
database of a disposable server on a loopback address at port 5432 — the port
`biflok.db.database_url()` builds; `tools/fresh_install_db.py` starts such a container, hands
the URL over and removes it again. This file creates one database of its own beside the offered
one, migrates it to head with the same `alembic upgrade head` the `migrate` service runs, and
drops it again; the offered database is never migrated, written to or dropped. Without the
variable every database case here skips, with the reason the runner would have fixed it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from ipaddress import IPv4Address, ip_address
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from biflok import people_api
from biflok.colony.retention import BATCH, export_missions, prune_expired_missions
from biflok.colony.schema import ASSIGNMENT_TERMINAL, MISSION_TERMINAL
from biflok.db import prune_traces

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE = "bf_c09_retention_"
DATABASE_NAME = re.compile(r"bf_c09_retention_[0-9a-f]{12}")
# The settings biflok.db.database_url() reads: the ones the migrations connect with.
DB_SETTINGS = ("POSTGRES_USER", "POSTGRES_PASSWORD", "BIFLOK_DB_HOST", "POSTGRES_DB")
# One owner per case, so no case is read through another case's rows.
LAZY_OWNER = "fixture-retention-lazy"
LAZY_NEIGHBOUR = "fixture-retention-neighbour"
BATCH_OWNER = "fixture-retention-batch"
LINK_OWNER = "fixture-retention-link"
LEDGER_OWNER = "fixture-retention-ledger"
ERASED_OWNER = "fixture-retention-erased"
KEPT_OWNER = "fixture-retention-kept"
EXPORT_OWNER = "fixture-retention-export"
OTHER_OWNER = "fixture-retention-other"
WIRED_OWNER = "fixture-retention-wired"
SECTION_OWNER = "fixture-retention-section"
SECTION_NEIGHBOUR = "fixture-retention-section-neighbour"
TIE_OWNER = "fixture-retention-tie"
STRANGER = "fixture-retention-nobody"
# The colony children a mission can own, and how many rows one synthetic plan of each holds.
CHILDREN = {
    "colony_assignments": 2,
    "colony_dependencies": 1,
    "colony_attempts": 1,
    "colony_findings": 1,
    "colony_events": 1,
    "colony_proposals": 1,
    "colony_budgets": 1,
}
# The projection SOL-14 approves, spelled out here rather than read from the module: a field
# added to the export without this list changing is a field the reviewer did not see.
MISSION_KEYS = {
    "id", "mode", "status", "created_at", "updated_at", "finished_at", "deadline_at",
    "expires_at", "assignments", "findings",
}
ASSIGNMENT_KEYS = {"id", "role", "capability", "status", "created_at", "updated_at", "finished_at"}
FINDING_KEYS = {"id", "assignment_id", "created_at", "provenance"}

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)

Case = Callable[[AsyncEngine], Awaitable[None]]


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
    # template0 holds no user objects, so the migrated database starts empty rather than
    # "empty except for whatever a previous run left in template1".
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
def database() -> Iterator[URL]:
    """A disposable database at head, empty but for what a case writes into it."""
    if os.getenv(OFFERED) is None:
        pytest.skip(f"set {OFFERED} to a disposable PostgreSQL server")
    server = database_url(os.environ[OFFERED])
    name = DATABASE + uuid.uuid4().hex[:12]
    create_empty_database(server, name)
    try:
        applied = alembic_upgrade(server, name)
        assert applied.returncode == 0, (
            f"alembic upgrade head failed on the retention database ({name}):\n"
            f"{applied.stdout}\n{applied.stderr}")
        yield server.set(database=name)
    finally:
        drop_database(server, name)


def scenario(url: URL, case: Case) -> None:
    """Run one case in an event loop and an engine of its own, and dispose both afterwards."""
    async def main() -> None:
        engine = create_async_engine(url)
        try:
            await case(engine)
        finally:
            await engine.dispose()
    asyncio.run(main())


def digest(material: str) -> bytes:
    """A request hash the way SOL-10 describes one: SHA-256 over canonical UTF-8 JSON."""
    return sha256(material.encode()).digest()


async def add_person(connection: AsyncConnection, key: str) -> None:
    await connection.execute(text("""
        INSERT INTO people (key, display_name, kind)
        VALUES (:key, :name, 'adult')
    """), {"key": key, "name": f"Fixture resident {key}"})


async def add_mission(
    connection: AsyncConnection,
    owner: str,
    *,
    status: str = "succeeded",
    mission_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
    expires_at: datetime | None = None,
    goal: str | None = None,
    result_summary: str | None = None,
    scope: dict[str, Any] | None = None,
    trace_id: int | None = None,
    job_id: int | None = None,
) -> uuid.UUID:
    """One synthetic mission of `owner`, with the timestamps its case is about.

    The defaults describe a mission that finished long ago and expired yesterday: pruning
    territory. `created_at` and `expires_at` are explicit datetimes rather than database
    expressions, so a case places a row on either side of `now()` on purpose. `finished_at`
    follows the status, which is what the table's own check requires.
    """
    now = datetime.now(timezone.utc)
    start = created_at if created_at is not None else now - timedelta(days=40)
    expiry = expires_at if expires_at is not None else now - timedelta(days=1)
    identifier = mission_id if mission_id is not None else uuid.uuid4()
    await connection.execute(text("""
        INSERT INTO colony_missions (id, owner_key, request_key, request_hash, initiator_trust,
            scope, persona_id, origin_channel, mode, status, goal, result_summary, trace_id,
            job_id, created_at, updated_at, deadline_at, expires_at, finished_at)
        VALUES (:id, :owner, :request_key, :request_hash, 'verified', CAST(:scope AS jsonb),
            'biflok', 'web', 'read_only', :status, :goal, :result_summary, :trace_id, :job_id,
            :created_at, :created_at, :deadline_at, :expires_at, :finished_at)
    """), {
        "id": identifier,
        "owner": owner,
        "request_key": uuid.uuid4(),
        "request_hash": digest(f"fixture mission request of {owner}"),
        "scope": json.dumps(scope if scope is not None else {"tool_ids": ["fixture.scope-tool"]}),
        "status": status,
        "goal": goal,
        "result_summary": result_summary,
        "trace_id": trace_id,
        "job_id": job_id,
        "created_at": start,
        "deadline_at": start + timedelta(seconds=90),
        "expires_at": expiry,
        "finished_at": start + timedelta(seconds=60) if status in MISSION_TERMINAL else None,
    })
    return identifier


async def add_assignment(
    connection: AsyncConnection,
    mission: uuid.UUID,
    *,
    role: str = "scout",
    capability: str = "fixture.capability",
    status: str = "succeeded",
    node_key: str | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> uuid.UUID:
    """One synthetic plan node; a case changes only the node it is about."""
    now = datetime.now(timezone.utc)
    start = created_at if created_at is not None else now - timedelta(days=40)
    identifier = uuid.uuid4()
    await connection.execute(text("""
        INSERT INTO colony_assignments (mission_id, id, plan_version, node_key, role, capability,
            objective, priority, status, ready_at, created_at, updated_at, finished_at)
        VALUES (:mission, :id, 1, :node_key, :role, :capability,
            'Record one synthetic observation.', 1, :status, :ready_at, :created_at, :updated_at,
            :finished_at)
    """), {
        "mission": mission,
        "id": identifier,
        "node_key": node_key if node_key is not None else f"fixture-node-{identifier.hex[:8]}",
        "role": role,
        "capability": capability,
        "status": status,
        "ready_at": start if status == "ready" else None,
        "created_at": start,
        "updated_at": updated_at if updated_at is not None else start,
        "finished_at": start + timedelta(seconds=30) if status in ASSIGNMENT_TERMINAL else None,
    })
    return identifier


async def add_attempt(
    connection: AsyncConnection,
    mission: uuid.UUID,
    assignment: uuid.UUID,
    *,
    status: str = "succeeded",
    started_at: datetime | None = None,
) -> None:
    """One finished attempt at an assignment, which is what a finding hangs from."""
    now = datetime.now(timezone.utc)
    start = started_at if started_at is not None else now - timedelta(days=40)
    await connection.execute(text("""
        INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token,
            lease_until, heartbeat_at, started_at, finished_at, status)
        VALUES (:mission, :assignment, 1, :lease, :lease_until, :start, :start, :finished, :status)
    """), {
        "mission": mission,
        "assignment": assignment,
        "lease": uuid.uuid4(),
        "lease_until": start + timedelta(seconds=90),
        "start": start,
        "finished": start + timedelta(seconds=30) if status != "running" else None,
        "status": status,
    })


async def add_finding(
    connection: AsyncConnection,
    mission: uuid.UUID,
    assignment: uuid.UUID,
    *,
    kind: str,
    reference: str,
    ordinal: int = 1,
    created_at: datetime | None = None,
) -> uuid.UUID:
    """One synthetic observation with the provenance the table requires: kind and reference."""
    identifier = uuid.uuid4()
    await connection.execute(text("""
        INSERT INTO colony_findings (mission_id, id, assignment_id, attempt_no, ordinal, summary,
            provenance, created_at)
        VALUES (:mission, :id, :assignment, 1, :ordinal, 'Synthetic observation.',
            CAST(:provenance AS jsonb), :created_at)
    """), {
        "mission": mission,
        "id": identifier,
        "assignment": assignment,
        "ordinal": ordinal,
        "provenance": json.dumps({"kind": kind, "reference": reference}),
        "created_at": created_at if created_at is not None else datetime.now(timezone.utc) - timedelta(days=40),
    })
    return identifier


async def add_colony_rows(
    connection: AsyncConnection, mission: uuid.UUID, *, ledger_id: str | None = None,
) -> dict[str, uuid.UUID]:
    """One row of every colony child a mission can own, so a delete has something to take."""
    scout = await add_assignment(connection, mission, role="scout", node_key="fixture-scout")
    worker = await add_assignment(
        connection, mission, role="worker", status="failed", node_key="fixture-worker")
    await connection.execute(text("""
        INSERT INTO colony_dependencies (mission_id, assignment_id, needs_id)
        VALUES (:mission, :assignment, :needs)
    """), {"mission": mission, "assignment": worker, "needs": scout})
    await add_attempt(connection, mission, scout)
    finding = await add_finding(
        connection, mission, scout, kind="public_search",
        reference="https://fixture.example.invalid/retention")
    await connection.execute(text("""
        INSERT INTO colony_events (mission_id, assignment_id, kind, details)
        VALUES (:mission, :assignment, 'assignment.succeeded', '{}'::jsonb)
    """), {"mission": mission, "assignment": scout})
    proposal = uuid.uuid4()
    await connection.execute(text("""
        INSERT INTO colony_proposals (mission_id, id, assignment_id, idempotency_key, tool_id,
            arguments, status, ledger_id)
        VALUES (:mission, :id, :assignment, :key, 'web.fetch', CAST(:arguments AS jsonb),
            'proposed', :ledger)
    """), {
        "mission": mission,
        "id": proposal,
        "assignment": worker,
        "key": uuid.uuid4(),
        "arguments": json.dumps({"url": "https://fixture.example.invalid/retention"}),
        "ledger": ledger_id,
    })
    await connection.execute(text("""
        INSERT INTO colony_budgets (mission_id, max_model_calls, max_tool_calls, max_output_tokens)
        VALUES (:mission, 12, 16, 2048)
    """), {"mission": mission})
    return {"scout": scout, "worker": worker, "finding": finding, "proposal": proposal}


async def add_turn(connection: AsyncConnection, *, hours_ago: int) -> int:
    """One console turn of the given age, the row the trace cycle prunes by."""
    return await connection.scalar(text("""
        INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages,
            created_at)
        VALUES (:turn_id, 'console', 'ok', 2.28, (SELECT min(id) FROM config_revisions),
            '[]'::jsonb, CAST(:messages AS json), now() - make_interval(hours => :hours))
        RETURNING id
    """), {
        "turn_id": uuid.uuid4(),
        "messages": json.dumps({"input": "Synthetic fixture question"}),
        "hours": hours_ago,
    })


async def add_job(connection: AsyncConnection, person: str) -> int:
    """One queued intention of this person, which a mission may name as its origin."""
    return await connection.scalar(text("""
        INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at, person_key)
        VALUES (:person, :key, :hash, 'intention', 'Synthetic fixture mission source.',
            now() + interval '1 hour', :person)
        RETURNING id
    """), {"person": person, "key": uuid.uuid4(), "hash": digest(f"fixture job for {person}")})


async def add_tool_action(connection: AsyncConnection) -> str:
    """One applied entry of the existing action ledger, which a mission's prune must not touch."""
    identifier = uuid.uuid4().hex + uuid.uuid4().hex
    await connection.execute(text("""
        INSERT INTO tool_actions (id, turn_id, actor_id, tool_id, target, status, finished_at)
        VALUES (:id, :turn_id, 'fixture-actor', 'web.fetch', 'https://fixture.example.invalid/action',
            'applied', now())
    """), {"id": identifier, "turn_id": uuid.uuid4()})
    return identifier


async def count(connection: AsyncConnection, statement: str, values: dict) -> int:
    return await connection.scalar(text(statement), values)


async def missions_of(connection: AsyncConnection, owner: str) -> set[uuid.UUID]:
    return set((await connection.execute(text(
        "SELECT id FROM colony_missions WHERE owner_key = :owner"), {"owner": owner})).scalars())


async def children_of(connection: AsyncConnection, mission: uuid.UUID) -> dict[str, int]:
    return {
        table: await count(connection, f"SELECT count(*) FROM {table} WHERE mission_id = :mission",
                           {"mission": mission})
        for table in CHILDREN
    }


def test_the_guard_only_accepts_a_disposable_local_maintenance_database():
    """The offered URL is checked before anything is created, migrated or dropped."""
    for refused in (
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@db.example.invalid:5432/postgres",
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/biflok",
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:6543/postgres",
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.1:5432/postgres",
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.60:5432/postgres",
        "postgresql+asyncpg://fixture@127.0.0.5:5432/postgres",
    ):
        with pytest.raises(AssertionError, match=OFFERED):
            database_url(refused)
    # The one shape the runner offers is accepted, and comes back on the asyncpg driver.
    accepted = database_url(
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/postgres")
    assert accepted.drivername == "postgresql+asyncpg"


@requires_database
def test_a_prune_takes_only_what_expired_and_finished_and_leaves_a_neighbour_alone(database):
    """Eligibility is expiry plus a terminal state; a person's row is not the prune's business."""
    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        async with engine.begin() as connection:
            await add_person(connection, LAZY_OWNER)
            await add_person(connection, LAZY_NEIGHBOUR)
            expired = await add_mission(connection, LAZY_OWNER, status="succeeded")
            await add_colony_rows(connection, expired)
            # Expired but still running: SOL-17 terminalizes it, retention does not erase it.
            overdue = await add_mission(connection, LAZY_OWNER, status="running")
            # Finished but not expired: the household may still be reading it.
            unfinished = await add_mission(
                connection, LAZY_OWNER, status="failed",
                expires_at=now + timedelta(days=1))
            # Another owner's mission has its own clock; both of these stay.
            neighbour = await add_mission(
                connection, LAZY_NEIGHBOUR, status="succeeded",
                expires_at=now + timedelta(days=1))
            neighbour_queued = await add_mission(connection, LAZY_NEIGHBOUR, status="queued")
            assert await prune_expired_missions(connection) == 1
            assert await missions_of(connection, LAZY_OWNER) == {overdue, unfinished}
            assert await missions_of(connection, LAZY_NEIGHBOUR) == {neighbour, neighbour_queued}
            # The expired mission took its colony children with it, and nothing else.
            assert await children_of(connection, expired) == dict.fromkeys(CHILDREN, 0)
            # Retention is not erasure: the person whose mission went is still a person.
            assert await count(connection, "SELECT count(*) FROM people WHERE key = :key",
                               {"key": LAZY_OWNER}) == 1
    scenario(database, case)


@requires_database
def test_one_pass_takes_five_hundred_missions_in_expiry_then_id_order(database):
    """A batch is bounded, and the rows it takes are the earliest by `(expires_at, id)`."""
    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        busy, early = now - timedelta(days=5), now - timedelta(days=10)

        def numbered(number: int) -> uuid.UUID:
            return uuid.UUID(f"00000000-0000-4000-8000-{number:012x}")

        async with engine.begin() as connection:
            await add_person(connection, BATCH_OWNER)
            # 510 missions share one expiry, and their ids run 1..510; 10 more expired earlier
            # and carry the highest ids. Ordering on expiry first and id second is the only
            # order that deletes the early ten and the lowest ids of the tied group.
            for number in range(1, 511):
                await add_mission(connection, BATCH_OWNER, status="succeeded",
                                  mission_id=numbered(number), expires_at=busy)
            for number in range(511, 521):
                await add_mission(connection, BATCH_OWNER, status="partial",
                                  mission_id=numbered(number), expires_at=early)
            assert BATCH == 500
            assert await prune_expired_missions(connection) == 500
            assert await missions_of(connection, BATCH_OWNER) == {
                numbered(number) for number in range(491, 511)}
            # The rest of the backlog goes on the next pass, and then there is nothing left.
            assert await prune_expired_missions(connection) == 20
            assert await missions_of(connection, BATCH_OWNER) == set()
            assert await prune_expired_missions(connection) == 0
    scenario(database, case)


@requires_database
def test_linked_traces_and_jobs_keep_their_existing_lifecycle(database):
    """The trace cycle unlinks an old trace and a deleted job; neither erases the mission."""
    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        async with engine.begin() as connection:
            await add_person(connection, LINK_OWNER)
            old_turn = await add_turn(connection, hours_ago=24 * 40)
            recent_turn = await add_turn(connection, hours_ago=2)
            job = await add_job(connection, LINK_OWNER)
            linked = await add_mission(
                connection, LINK_OWNER, status="succeeded", expires_at=now + timedelta(days=1),
                trace_id=old_turn, job_id=job)
            recent = await add_mission(
                connection, LINK_OWNER, status="queued", expires_at=now + timedelta(days=1),
                trace_id=recent_turn)
        # The existing maintenance cycle owns the trace window; the mission outlives its trace.
        await prune_traces(engine, 30)
        async with engine.connect() as connection:
            assert await count(
                connection, "SELECT count(*) FROM turns WHERE id = ANY(CAST(:ids AS bigint[]))",
                {"ids": [old_turn, recent_turn]}) == 1
            rows = (await connection.execute(text("""
                SELECT id, trace_id, job_id FROM colony_missions WHERE owner_key = :owner
            """), {"owner": LINK_OWNER})).mappings()
            links = {row["id"]: (row["trace_id"], row["job_id"]) for row in rows}
            assert links == {linked: (None, job), recent: (recent_turn, None)}
        # A job keeps its own lifecycle; losing it unlinks the mission rather than deleting it.
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": job})
        async with engine.connect() as connection:
            assert await missions_of(connection, LINK_OWNER) == {linked, recent}
            assert await connection.scalar(
                text("SELECT job_id FROM colony_missions WHERE id = :id"),
                {"id": linked}) is None
    scenario(database, case)


@requires_database
def test_a_colony_prune_leaves_the_action_ledger_alone(database):
    """The external-effect ledger is not a colony child: deleting the mission leaves it."""
    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        async with engine.begin() as connection:
            await add_person(connection, LEDGER_OWNER)
            ledger = await add_tool_action(connection)
            mission = await add_mission(connection, LEDGER_OWNER, status="failed")
            await add_colony_rows(connection, mission, ledger_id=ledger)
            assert await prune_expired_missions(connection) == 1
            assert await missions_of(connection, LEDGER_OWNER) == set()
            assert await children_of(connection, mission) == dict.fromkeys(CHILDREN, 0)
            action = (await connection.execute(text("""
                SELECT tool_id, target, status, finished_at FROM tool_actions WHERE id = :id
            """), {"id": ledger})).mappings().one()
            assert (action["tool_id"], action["status"]) == ("web.fetch", "applied")
            assert action["target"] == "https://fixture.example.invalid/action"
            assert action["finished_at"] is not None
    scenario(database, case)


@requires_database
def test_deleting_a_person_cascades_their_colony_rows_in_the_same_transaction(database):
    """The existing erasure handler needs no colony code: the foreign keys do it, at once."""
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, ERASED_OWNER)
            await add_person(connection, KEPT_OWNER)
            erased = await add_mission(connection, ERASED_OWNER, status="succeeded")
            await add_colony_rows(connection, erased)
            kept = await add_mission(connection, KEPT_OWNER, status="succeeded")
            await add_colony_rows(connection, kept)
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key = :key"), {"key": ERASED_OWNER})
            # Before this transaction commits: the owner and every colony row of theirs are gone.
            assert await count(connection, "SELECT count(*) FROM people WHERE key = :key",
                               {"key": ERASED_OWNER}) == 0
            assert await missions_of(connection, ERASED_OWNER) == set()
            assert await children_of(connection, erased) == dict.fromkeys(CHILDREN, 0)
            # Another household's mission and its children are exactly as they were.
            assert await missions_of(connection, KEPT_OWNER) == {kept}
            assert await children_of(connection, kept) == CHILDREN
        async with engine.connect() as connection:
            assert await missions_of(connection, ERASED_OWNER) == set()
            assert await missions_of(connection, KEPT_OWNER) == {kept}
    scenario(database, case)


@requires_database
def test_the_export_is_a_closed_projection_with_no_reference(database):
    """Every field is named, nothing private is in it, and a non-public provenance is null."""
    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        async with engine.begin() as connection:
            await add_person(connection, EXPORT_OWNER)
            await add_person(connection, OTHER_OWNER)
            first = await add_mission(
                connection, EXPORT_OWNER, status="partial",
                created_at=now - timedelta(hours=3), expires_at=now + timedelta(days=1),
                goal="Synthetic goal that must not leave the household",
                result_summary="Synthetic summary that must not leave the household")
            second = await add_mission(
                connection, EXPORT_OWNER, status="queued",
                created_at=now - timedelta(hours=2), expires_at=now + timedelta(days=1))
            other = await add_mission(
                connection, OTHER_OWNER, status="succeeded",
                created_at=now - timedelta(hours=1), expires_at=now + timedelta(days=1))
            scout = await add_assignment(
                connection, first, role="scout", status="succeeded", node_key="fixture-scout",
                created_at=now - timedelta(minutes=170),
                updated_at=now - timedelta(minutes=160))
            worker = await add_assignment(
                connection, first, role="worker", capability="web.fetch", status="failed",
                node_key="fixture-worker", created_at=now - timedelta(minutes=150),
                updated_at=now - timedelta(minutes=140))
            await add_attempt(connection, first, scout, started_at=now - timedelta(minutes=169))
            await add_attempt(connection, first, worker, status="failed",
                              started_at=now - timedelta(minutes=149))
            search = await add_finding(
                connection, first, scout, kind="public_search",
                reference="https://fixture.example.invalid/private-query",
                created_at=now - timedelta(minutes=130))
            fetch = await add_finding(
                connection, first, worker, kind="public_fetch",
                reference="fixture-internal-row-42",
                created_at=now - timedelta(minutes=120))
            private = await add_finding(
                connection, first, scout, kind="private_memory",
                reference="fixture-private-query", ordinal=2,
                created_at=now - timedelta(minutes=110))
            other_assignment = await add_assignment(connection, other, node_key="fixture-other")
            await add_attempt(connection, other, other_assignment)
            await add_finding(
                connection, other, other_assignment, kind="public_search",
                reference="fixture-other-reference",
                created_at=now - timedelta(minutes=5))
        async with engine.connect() as connection:
            exported = await export_missions(connection, owner_key=EXPORT_OWNER)
            neighbours = await export_missions(connection, owner_key=OTHER_OWNER)
            stranger = await export_missions(connection, owner_key=STRANGER)

        # One owner's missions, in admission order; another owner's never join them.
        assert [mission["id"] for mission in exported] == [first, second]
        assert [mission["id"] for mission in neighbours] == [other]
        assert stranger == []
        for mission in exported:
            assert set(mission) == MISSION_KEYS
        assert exported[0]["mode"] == "read_only" and exported[0]["status"] == "partial"
        assert exported[0]["created_at"] == now - timedelta(hours=3)
        assert exported[0]["finished_at"] is not None
        assert exported[0]["deadline_at"] == now - timedelta(hours=3) + timedelta(seconds=90)
        assert exported[0]["expires_at"] == now + timedelta(days=1)
        assert exported[1]["status"] == "queued" and exported[1]["finished_at"] is None
        assert exported[1]["assignments"] == [] and exported[1]["findings"] == []

        # The plan: named fields only, in `(created_at, id)` order.
        assert [assignment["id"] for assignment in exported[0]["assignments"]] == [scout, worker]
        for assignment in exported[0]["assignments"]:
            assert set(assignment) == ASSIGNMENT_KEYS
        assert [(item["role"], item["capability"], item["status"])
                for item in exported[0]["assignments"]] == [
            ("scout", "fixture.capability", "succeeded"), ("worker", "web.fetch", "failed")]
        assert exported[0]["assignments"][0]["created_at"] == now - timedelta(minutes=170)
        assert exported[0]["assignments"][1]["finished_at"] is not None

        # The observations: `{kind}` for public evidence, null for anything else.
        findings = exported[0]["findings"]
        assert [finding["id"] for finding in findings] == [search, fetch, private]
        assert [(finding["id"], finding["assignment_id"]) for finding in findings] == [
            (search, scout), (fetch, worker), (private, scout)]
        for finding in findings:
            assert set(finding) == FINDING_KEYS
        assert findings[0]["provenance"] == {"kind": "public_search"}
        assert findings[1]["provenance"] == {"kind": "public_fetch"}
        assert findings[2]["provenance"] is None
        assert findings[0]["created_at"] == now - timedelta(minutes=130)

        # Nothing outside the projection is in the document, and no reference is anywhere in it.
        serialized = json.dumps(exported, default=str)
        assert "reference" not in serialized
        for withheld in (
            "fixture.example.invalid/private-query", "fixture-internal-row-42",
            "fixture-private-query", "fixture-other-reference",
            "Synthetic goal that must not leave the household",
            "Synthetic summary that must not leave the household",
            "fixture.scope-tool", "tool_ids", "request_hash", "request_key", "persona_id",
            "endpoint_label", "lease_token", "arguments",
        ):
            assert withheld not in serialized, withheld
    scenario(database, case)


@requires_database
def test_the_export_order_is_creation_then_id_at_every_level(database):
    """Rows admitted on one clock still have one order: the id breaks every tie."""
    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        stamp = now - timedelta(hours=1)
        async with engine.begin() as connection:
            await add_person(connection, TIE_OWNER)
            # Written with the larger id first, so insertion order cannot be the answer.
            late = await add_mission(
                connection, TIE_OWNER, mission_id=uuid.UUID("00000000-0000-4000-8000-000000000002"),
                created_at=stamp, expires_at=now + timedelta(days=1))
            early = await add_mission(
                connection, TIE_OWNER, mission_id=uuid.UUID("00000000-0000-4000-8000-000000000001"),
                created_at=stamp, expires_at=now + timedelta(days=1))
            second = await add_assignment(connection, late, node_key="fixture-late", created_at=stamp)
            first = await add_assignment(connection, late, node_key="fixture-early", created_at=stamp)
            await add_attempt(connection, late, first, started_at=stamp)
            await add_attempt(connection, late, second, started_at=stamp)
            one = await add_finding(connection, late, first, kind="public_search",
                                    reference="fixture-one", created_at=stamp)
            two = await add_finding(connection, late, second, kind="public_fetch",
                                    reference="fixture-two", created_at=stamp)
        async with engine.connect() as connection:
            exported = await export_missions(connection, owner_key=TIE_OWNER)
        assert [mission["id"] for mission in exported] == [early, late]
        assert [item["id"] for item in exported[1]["assignments"]] == sorted([second, first])
        assert [item["id"] for item in exported[1]["findings"]] == sorted([one, two])
    scenario(database, case)


@requires_database
def test_the_existing_maintenance_cycle_prunes_expired_missions(database):
    """`db.prune_traces` is the cycle the server already runs; it must take the expired ones."""
    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        async with engine.begin() as connection:
            await add_person(connection, WIRED_OWNER)
            await add_mission(connection, WIRED_OWNER, status="timed_out")
            live = await add_mission(
                connection, WIRED_OWNER, status="succeeded", expires_at=now + timedelta(days=1))
        await prune_traces(engine, 30)
        async with engine.connect() as connection:
            assert await missions_of(connection, WIRED_OWNER) == {live}
            # The cycle already took the batch, so a direct pass has nothing left to do.
            assert await prune_expired_missions(connection) == 0
    scenario(database, case)


@requires_database
def test_the_person_export_carries_the_colony_section(database):
    """`export_person` adds the colony projection in its own read-only repeatable-read read."""
    async def case(engine: AsyncEngine) -> None:
        now = datetime.now(timezone.utc)
        async with engine.begin() as connection:
            await add_person(connection, SECTION_OWNER)
            await add_person(connection, SECTION_NEIGHBOUR)
            mission = await add_mission(
                connection, SECTION_OWNER, status="queued", expires_at=now + timedelta(days=1),
                goal="Synthetic goal that stays inside the household")
            assignment = await add_assignment(connection, mission, status="queued")
            await add_mission(
                connection, SECTION_NEIGHBOUR, status="succeeded",
                expires_at=now + timedelta(days=1))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=engine)))
        sections = await people_api.export_person(
            SECTION_OWNER, request, {"username": "fixture-admin", "role": "admin"})
        assert {"profile", "identities", "memories", "colony_missions"} <= set(sections)
        assert [item["id"] for item in sections["colony_missions"]] == [mission]
        colony = sections["colony_missions"][0]
        assert set(colony) == MISSION_KEYS
        assert [item["id"] for item in colony["assignments"]] == [assignment]
        assert colony["findings"] == []
        assert "Synthetic goal that stays inside the household" not in json.dumps(
            sections, default=str)
    scenario(database, case)
