"""The colony repository creates, reads and pages a mission over the caller's connection.

One mission and its budget row are one write, a repeated request is the mission it already
made, a changed request under the same key is refused, and every read is scoped to its owner
in SQL. This file holds those promises to a real PostgreSQL: the rows the functions write, the
constraints the table enforces, and the keyset a page is cut on.

The household here is invented: `fixture-mission-*` people, a synthetic job, a synthetic watch
and one synthetic run of it, and a goal that describes nothing a real house asked for. No
production database, Home Assistant instance or device is read or written.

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
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from biflok.colony.repository import (
    MissionRequestConflict,
    create_mission,
    get_mission,
    list_assignments,
    list_missions,
)
from biflok.colony.schema import BudgetLimits, MissionCreate, MissionScope

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE = "bf_c03_repository_"
DATABASE_NAME = re.compile(r"bf_c03_repository_[0-9a-f]{12}")
# The settings biflok.db.database_url() reads: the ones the migrations connect with.
DB_SETTINGS = ("POSTGRES_USER", "POSTGRES_PASSWORD", "BIFLOK_DB_HOST", "POSTGRES_DB")
# The synthetic people each case acts on, one owner per case so no case is read through another
# case's rows. A name that is never written to `people` is the erased one.
RECORD_OWNER = "fixture-mission-record"
OWNER = "fixture-mission-owner"
NEIGHBOUR = "fixture-mission-neighbour"
PLAN_OWNER = "fixture-mission-plan"
DISABLED = "fixture-mission-disabled"
ERASED = "fixture-mission-erased"
RETRY_OWNER = "fixture-mission-retry"
RIVAL = "fixture-mission-rival"
CONFLICT_OWNER = "fixture-mission-conflict"
BUDGET_OWNER = "fixture-mission-budget"
SOURCE_OWNER = "fixture-mission-source"
SCHEDULER = "fixture-mission-scheduler"
PAGER = "fixture-mission-pager"
LIMIT_OWNER = "fixture-mission-limit"
TRUSTED_OWNER = "fixture-mission-trusted"
# SOL-10's default initial ceilings, which a creation starts its budget row from.
LIMITS = BudgetLimits(max_model_calls=12, max_tool_calls=16, max_output_tokens=2048)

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
            f"alembic upgrade head failed on the repository database ({name}):\n"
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


def mission_input(**changes: Any) -> MissionCreate:
    """One synthetic create input; a case changes only the field it is about."""
    now = datetime.now(timezone.utc)
    values: dict[str, Any] = {
        "initiator_trust": "verified",
        "scope": MissionScope(tool_ids=["fixture.light", "fixture.sensor"]),
        "persona_id": "biflok",
        "origin_channel": "web",
        "mode": "read_only",
        "goal": "Record one synthetic observation of the fixture light.",
        "deadline_at": now + timedelta(seconds=90),
        "expires_at": now + timedelta(days=30),
    }
    values.update(changes)
    return MissionCreate(**values)


async def add_person(connection: AsyncConnection, key: str, *, enabled: bool = True) -> None:
    await connection.execute(text("""
        INSERT INTO people (key, display_name, kind, enabled)
        VALUES (:key, :name, 'adult', :enabled)
    """), {"key": key, "name": f"Fixture resident {key}", "enabled": enabled})


async def add_job(connection: AsyncConnection, person: str) -> int:
    """One queued intention of this person, which a mission may name as its origin."""
    return await connection.scalar(text("""
        INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at, person_key)
        VALUES (:person, :key, :hash, 'intention', 'Synthetic fixture mission source.',
            now() + interval '1 hour', :person)
        RETURNING id
    """), {"person": person, "key": uuid.uuid4(), "hash": digest(f"fixture job for {person}")})


async def add_watch_run(connection: AsyncConnection, person: str) -> int:
    """One run of a standing task of this person; a run itself carries no owner."""
    watch = await connection.scalar(text("""
        INSERT INTO watches (person_key, title, instruction)
        VALUES (:person, 'Synthetic fixture watch', 'Check the fixture reading.')
        RETURNING id
    """), {"person": person})
    return await connection.scalar(text("""
        INSERT INTO watch_runs (watch_id, outcome) VALUES (:watch, 'success') RETURNING id
    """), {"watch": watch})


async def add_assignment(
    connection: AsyncConnection, mission: uuid.UUID, node_key: str, priority: int,
) -> None:
    """One synthetic node of a plan version; the repository reads these, it never writes them."""
    await connection.execute(text("""
        INSERT INTO colony_assignments (mission_id, id, plan_version, node_key, role, capability,
            objective, priority)
        VALUES (:mission_id, :id, 1, :node_key, 'scout', 'fixture.capability',
            'Record one synthetic observation.', :priority)
    """), {"mission_id": mission, "id": uuid.uuid4(), "node_key": node_key, "priority": priority})


async def count_where(connection: AsyncConnection, statement: str, values: dict) -> int:
    return await connection.scalar(text(statement), values)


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


def test_the_trusted_create_inputs_forbid_what_a_caller_may_not_name():
    """The two records are closed: no id, status or spend from a caller, and no extra key."""
    with pytest.raises(ValidationError, match="extra_forbidden"):
        MissionCreate(**{**mission_input().model_dump(), "status": "running"})
    with pytest.raises(ValidationError, match="trace_id"):
        mission_input(trace_id=7)
    with pytest.raises(ValidationError, match="extra_forbidden"):
        BudgetLimits(**{**LIMITS.model_dump(), "spent_model_calls": 1})
    with pytest.raises(ValidationError, match="greater than 0"):
        BudgetLimits(max_model_calls=0, max_tool_calls=16, max_output_tokens=2048)
    with pytest.raises(ValidationError, match="expires_at"):
        mission_input(deadline_at=datetime(2031, 1, 1, tzinfo=timezone.utc),
                      expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(ValidationError, match="job or a watch run"):
        mission_input(job_id=1, watch_run_id=2)


@requires_database
def test_a_mission_is_created_with_the_budget_row_it_reserves_against(database):
    async def case(engine: AsyncEngine) -> None:
        request_key, request_hash = uuid.uuid4(), digest("fixture create")
        async with engine.begin() as connection:
            await add_person(connection, RECORD_OWNER)
            record, created = await create_mission(
                connection, owner_key=RECORD_OWNER, request_key=request_key,
                request_hash=request_hash,
                mission=mission_input(origin_turn_id=uuid.uuid4()), limits=LIMITS,
            )
            assert created is True
            # Server-assigned, so a caller never names them.
            assert record.owner_key == RECORD_OWNER
            assert record.request_key == request_key
            assert record.request_hash == request_hash
            assert record.status == "queued" and record.plan_version == 0
            assert record.created_at.tzinfo is not None
            assert record.deadline_at > record.created_at
            # Nothing a later stage writes is written here.
            assert record.trace_id is None and record.result_summary is None
            assert record.finished_at is None and record.cancel_requested_at is None
            assert record.scope.tool_ids == ["fixture.light", "fixture.sensor"]
            budget = (await connection.execute(text("""
                SELECT max_model_calls, max_tool_calls, max_output_tokens, reserved_model_calls,
                    spent_model_calls, spent_tool_calls, spent_output_tokens
                FROM colony_budgets WHERE mission_id = :id
            """), {"id": record.id})).mappings().one()
            assert (budget["max_model_calls"], budget["max_tool_calls"],
                    budget["max_output_tokens"]) == (12, 16, 2048)
            assert budget["reserved_model_calls"] == 0 and budget["spent_model_calls"] == 0
            assert budget["spent_tool_calls"] == 0 and budget["spent_output_tokens"] == 0
            # The row reads back as the record the creation returned.
            assert await get_mission(
                connection, owner_key=RECORD_OWNER, mission_id=record.id) == record
    scenario(database, case)


@requires_database
def test_two_owners_cannot_see_each_others_missions(database):
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, OWNER)
            await add_person(connection, NEIGHBOUR)
            mine, _ = await create_mission(
                connection, owner_key=OWNER, request_key=uuid.uuid4(),
                request_hash=digest("owner create"), mission=mission_input(), limits=LIMITS,
            )
            theirs, _ = await create_mission(
                connection, owner_key=NEIGHBOUR, request_key=uuid.uuid4(),
                request_hash=digest("neighbour create"), mission=mission_input(), limits=LIMITS,
            )
            await add_assignment(connection, mine.id, "fixture-node", 1)
            # A mission is readable only through the owner it belongs to, even given its id.
            assert await get_mission(connection, owner_key=OWNER, mission_id=theirs.id) is None
            assert await get_mission(connection, owner_key=NEIGHBOUR, mission_id=mine.id) is None
            assert await get_mission(connection, owner_key=OWNER, mission_id=mine.id) == mine
            # A page is cut on the owner, so nothing of the other household is in it.
            assert [m.id for m in await list_missions(
                connection, owner_key=OWNER, before=None, limit=100)] == [mine.id]
            assert [m.id for m in await list_missions(
                connection, owner_key=NEIGHBOUR, before=None, limit=100)] == [theirs.id]
            # A plan is readable only through the owner of the mission it belongs to.
            assert [a.node_key for a in await list_assignments(
                connection, owner_key=OWNER, mission_id=mine.id)] == ["fixture-node"]
            assert await list_assignments(
                connection, owner_key=NEIGHBOUR, mission_id=mine.id) == []
            assert await list_assignments(
                connection, owner_key=OWNER, mission_id=uuid.uuid4()) == []
    scenario(database, case)


@requires_database
def test_a_plan_reads_back_in_plan_order(database):
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, PLAN_OWNER)
            record, _ = await create_mission(
                connection, owner_key=PLAN_OWNER, request_key=uuid.uuid4(),
                request_hash=digest("plan create"), mission=mission_input(), limits=LIMITS,
            )
            # Written out of order on purpose: the read sorts by priority, lower first.
            for node_key, priority in (("fixture-c", 2), ("fixture-a", 0), ("fixture-b", 1)):
                await add_assignment(connection, record.id, node_key, priority)
            plan = await list_assignments(connection, owner_key=PLAN_OWNER, mission_id=record.id)
            assert [assignment.node_key for assignment in plan] == [
                "fixture-a", "fixture-b", "fixture-c"]
            assert [assignment.priority for assignment in plan] == [0, 1, 2]
            assert all(assignment.status == "queued" for assignment in plan)
    scenario(database, case)


@requires_database
def test_a_disabled_or_erased_owner_is_refused(database):
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, DISABLED, enabled=False)
            with pytest.raises(ValueError, match="is disabled"):
                await create_mission(
                    connection, owner_key=DISABLED, request_key=uuid.uuid4(),
                    request_hash=digest("disabled create"), mission=mission_input(), limits=LIMITS,
                )
            with pytest.raises(ValueError, match="no person named"):
                await create_mission(
                    connection, owner_key=ERASED, request_key=uuid.uuid4(),
                    request_hash=digest("erased create"), mission=mission_input(), limits=LIMITS,
                )
            # A refusal writes nothing, for either owner.
            assert await count_where(
                connection, "SELECT count(*) FROM colony_missions WHERE owner_key = ANY(:keys)",
                {"keys": [DISABLED, ERASED]}) == 0
    scenario(database, case)


@requires_database
def test_an_exact_request_retry_returns_the_same_mission_and_false(database):
    async def case(engine: AsyncEngine) -> None:
        request_key, request_hash = uuid.uuid4(), digest("fixture retry")
        request = dict(
            owner_key=RETRY_OWNER, request_key=request_key, request_hash=request_hash,
            mission=mission_input(), limits=LIMITS,
        )
        async with engine.begin() as connection:
            await add_person(connection, RETRY_OWNER)
            await add_person(connection, RIVAL)
            first, created = await create_mission(connection, **request)
            assert created is True
            again, created_again = await create_mission(connection, **request)
            assert created_again is False
            assert again == first
            # One mission and one budget row: the retry wrote neither a second mission nor a
            # second budget.
            assert await count_where(
                connection, "SELECT count(*) FROM colony_missions WHERE owner_key = :owner",
                {"owner": RETRY_OWNER}) == 1
            assert await count_where(
                connection, "SELECT count(*) FROM colony_budgets WHERE mission_id = :id",
                {"id": first.id}) == 1
            # An independent owner may reuse the key: idempotency is per owner.
            theirs, created_theirs = await create_mission(
                connection, **{**request, "owner_key": RIVAL})
            assert created_theirs is True
            assert theirs.id != first.id and theirs.request_key == request_key
    scenario(database, case)


@requires_database
def test_the_same_key_with_a_different_hash_is_a_conflict(database):
    async def case(engine: AsyncEngine) -> None:
        request_key = uuid.uuid4()
        async with engine.begin() as connection:
            await add_person(connection, CONFLICT_OWNER)
            first, created = await create_mission(
                connection, owner_key=CONFLICT_OWNER, request_key=request_key,
                request_hash=digest("first intent"), mission=mission_input(), limits=LIMITS,
            )
            assert created is True
            # One small ValueError subclass, so a caller already handling ValueError keeps it.
            assert issubclass(MissionRequestConflict, ValueError)
            with pytest.raises(MissionRequestConflict, match="request key"):
                await create_mission(
                    connection, owner_key=CONFLICT_OWNER, request_key=request_key,
                    request_hash=digest("changed intent"), mission=mission_input(), limits=LIMITS,
                )
            # The conflict changes nothing, and the caller's transaction is still usable.
            assert await get_mission(
                connection, owner_key=CONFLICT_OWNER, mission_id=first.id) == first
            assert await count_where(
                connection, "SELECT count(*) FROM colony_missions WHERE owner_key = :owner",
                {"owner": CONFLICT_OWNER}) == 1
    scenario(database, case)


@requires_database
def test_a_budget_row_the_table_refuses_leaves_no_mission_behind(database):
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, BUDGET_OWNER)
        # A ceiling of zero cannot be built through the model, so it is forced past validation:
        # the table's own check refuses it, which is the failure a creation has to survive.
        forced = BudgetLimits.model_construct(
            max_model_calls=0, max_tool_calls=16, max_output_tokens=2048)
        request_key = uuid.uuid4()
        async with engine.connect() as connection:
            with pytest.raises(IntegrityError):
                await create_mission(
                    connection, owner_key=BUDGET_OWNER, request_key=request_key,
                    request_hash=digest("refused budget"), mission=mission_input(), limits=forced,
                )
            # The savepoint took the mission with it, and this connection still answers.
            assert await list_missions(
                connection, owner_key=BUDGET_OWNER, before=None, limit=10) == []
            assert await count_where(
                connection, "SELECT count(*) FROM colony_missions WHERE owner_key = :owner",
                {"owner": BUDGET_OWNER}) == 0
            await connection.rollback()
        # The same request key is free afterwards: nothing of the failed write is left behind.
        async with engine.begin() as connection:
            record, created = await create_mission(
                connection, owner_key=BUDGET_OWNER, request_key=request_key,
                request_hash=digest("sound budget"), mission=mission_input(), limits=LIMITS,
            )
            assert created is True
            assert await count_where(
                connection, "SELECT count(*) FROM colony_budgets WHERE mission_id = :id",
                {"id": record.id}) == 1
    scenario(database, case)


@requires_database
def test_a_source_link_must_belong_to_the_owner(database):
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, SOURCE_OWNER)
            await add_person(connection, SCHEDULER)
            mine, theirs = (await add_job(connection, SOURCE_OWNER),
                            await add_job(connection, SCHEDULER))
            my_run = await add_watch_run(connection, SOURCE_OWNER)
            their_run = await add_watch_run(connection, SCHEDULER)
            from_job, created = await create_mission(
                connection, owner_key=SOURCE_OWNER, request_key=uuid.uuid4(),
                request_hash=digest("job source"),
                mission=mission_input(origin_channel="job", job_id=mine), limits=LIMITS,
            )
            assert created is True and from_job.job_id == mine
            from_watch, created = await create_mission(
                connection, owner_key=SOURCE_OWNER, request_key=uuid.uuid4(),
                request_hash=digest("watch source"),
                mission=mission_input(origin_channel="watch", watch_run_id=my_run), limits=LIMITS,
            )
            assert created is True and from_watch.watch_run_id == my_run
            # Somebody else's job, somebody else's watch run, and a link that does not exist
            # are all refused before a row is written.
            for number, source in enumerate((
                {"origin_channel": "job", "job_id": theirs},
                {"origin_channel": "watch", "watch_run_id": their_run},
                {"origin_channel": "job", "job_id": 999_999_999},
            )):
                with pytest.raises(ValueError, match="does not belong"):
                    await create_mission(
                        connection, owner_key=SOURCE_OWNER, request_key=uuid.uuid4(),
                        request_hash=digest(f"refused source {number}"),
                        mission=mission_input(**source), limits=LIMITS,
                    )
            assert await count_where(
                connection, "SELECT count(*) FROM colony_missions WHERE owner_key = :owner",
                {"owner": SOURCE_OWNER}) == 2
    scenario(database, case)


@requires_database
def test_a_page_is_a_stable_keyset_when_created_at_ties(database):
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, PAGER)
            # One transaction is one `now()`, so all five missions share a `created_at` and only
            # the id can order them: the tie is the case this page has to survive.
            missions = [
                (await create_mission(
                    connection, owner_key=PAGER, request_key=uuid.uuid4(),
                    request_hash=digest(f"paged {number}"), mission=mission_input(),
                    limits=LIMITS,
                ))[0]
                for number in range(5)
            ]
            assert len({mission.created_at for mission in missions}) == 1
            newest_first = sorted((mission.id for mission in missions), reverse=True)
            paged: list[uuid.UUID] = []
            before: tuple[datetime, uuid.UUID] | None = None
            while len(paged) < len(missions):
                page = await list_missions(
                    connection, owner_key=PAGER, before=before, limit=2)
                assert page, "a page before the last mission is never empty"
                paged.extend(mission.id for mission in page)
                before = (page[-1].created_at, page[-1].id)
            assert paged == newest_first
            # A page boundary handed back unchanged continues the order, and nothing repeats.
            first_page = await list_missions(connection, owner_key=PAGER, before=None, limit=2)
            assert [mission.id for mission in first_page] == newest_first[:2]
            second_page = await list_missions(
                connection, owner_key=PAGER,
                before=(first_page[-1].created_at, first_page[-1].id), limit=2,
            )
            assert [mission.id for mission in second_page] == newest_first[2:4]
            # A cursor one second past the newest mission restarts this owner's page.
            assert [mission.id for mission in await list_missions(
                connection, owner_key=PAGER,
                before=(missions[0].created_at + timedelta(seconds=1), uuid.uuid4()), limit=100,
            )] == newest_first
    scenario(database, case)


@requires_database
def test_a_page_limit_is_bounded(database):
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, LIMIT_OWNER)
            for refused in (0, 101):
                with pytest.raises(ValueError, match="1 to 100"):
                    await list_missions(
                        connection, owner_key=LIMIT_OWNER, before=None, limit=refused)
            assert await list_missions(
                connection, owner_key=LIMIT_OWNER, before=None, limit=1) == []
            assert await list_missions(
                connection, owner_key=LIMIT_OWNER, before=None, limit=100) == []
    scenario(database, case)


@requires_database
def test_a_creation_refuses_shadow_content_and_a_short_request_hash(database):
    async def case(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await add_person(connection, TRUSTED_OWNER)
            with pytest.raises(ValueError, match="metadata only"):
                await create_mission(
                    connection, owner_key=TRUSTED_OWNER, request_key=uuid.uuid4(),
                    request_hash=digest("shadow with goal"),
                    mission=mission_input(mode="shadow"), limits=LIMITS,
                )
            # A request hash is the SHA-256 the column is 32 bytes wide for.
            with pytest.raises(ValueError, match="32 bytes"):
                await create_mission(
                    connection, owner_key=TRUSTED_OWNER, request_key=uuid.uuid4(),
                    request_hash=b"short", mission=mission_input(), limits=LIMITS,
                )
            assert await list_missions(
                connection, owner_key=TRUSTED_OWNER, before=None, limit=10) == []
    scenario(database, case)


@requires_database
def test_exact_retry_survives_source_pruning_and_disabled_owners_cannot_read(database):
    async def case(engine: AsyncEngine) -> None:
        owner = "fixture-source-prune"
        async with engine.begin() as connection:
            await add_person(connection, owner)
            job = await add_job(connection, owner)
            create = dict(owner_key=owner, request_key=uuid.uuid4(), request_hash=digest("source prune"),
                          mission=mission_input(job_id=job), limits=LIMITS)
            initial, _ = await create_mission(connection, **create)
            await connection.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": job})
            retry, created = await create_mission(connection, **create)
            assert (retry.id, retry.job_id, created) == (initial.id, None, False)
            await connection.execute(text("UPDATE people SET enabled = false WHERE key = :key"), {"key": owner})
            assert await get_mission(connection, owner_key=owner, mission_id=initial.id) is None
            assert await list_missions(connection, owner_key=owner, before=None, limit=1) == []
            assert await list_assignments(connection, owner_key=owner, mission_id=initial.id) == []
    scenario(database, case)
