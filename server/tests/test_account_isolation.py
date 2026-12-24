"""A Basic account reads its own console pages and no other person's.

SW-D15 asks for a Basic-account view check — only own data shown — as a UI check with a
matching API test. SOL-18, SOL-19 and SOL-20 have landed, so the mounted colony console pages
(SW-D01 to SW-D14) and their owner-scoped routes are covered here and in the web test file
``web/tests/colony-basic-isolation.test.mjs``.

The surface it covers:

* ``/admin/api/me/*`` — the signed-in person's own pages: ``profile``, ``preferences``,
  ``memories``, ``activity``, ``history``, ``jobs``, ``schedules``, ``watches``, ``packages``
  and ``research``;
* ``/admin/api/*`` — the household views that need an administrator: ``accounts``, ``traces``,
  ``jobs/owners``, ``people`` and ``dashboards``;
* ``/admin/api/colony/*`` — the owner-scoped colony console: ``access``, ``overview``,
  ``slots``, ``missions``, one mission, its trace and cancellation, for a linked Basic account,
  a linked admin and an unlinked admin;
* ``/agent/api/*`` — the index, ``turns``, one turn, ``jobs``, ``watches`` and ``overview``, read
  once through a limited token and once through a full one.

What it proves:

1. a linked Basic account sees its own rows through every one of those person pages, and a
   marker written only into the other person's rows never comes back;
2. a page limit is applied after the owner filter, so the two-owner fixture — whose foreign
   rows are newer than the caller's own — cannot leak a foreign row into a short page;
3. a request for another owner's record answers exactly like a request for a record that does
   not exist: the same 404 status and the same body, for the reading routes and for the
   mutating ones, and the foreign row is unchanged afterwards. Naming another person in the
   ``?person=`` query parameter is a different, documented refusal — 403 with no key in it —
   because that parameter is an explicit request for a person, not a lookup by record ID;
4. an unauthenticated caller is refused by the existing handling: no session cookie, a cookie
   of the right shape that no session backs, the service API key and an agent token all fail to
   open a console page, and a console session does not open the agent log;
5. an admin account gets the household views, and its own pages stay its own unless it names
   another person, which is the current policy; an unlinked admin gets nobody's pages;
6. an agent token's scope limits it to its own owner's metadata: a limited token reads its own
   turns, jobs and watches, is handed no deployment-wide state, and answers a foreign turn
   exactly like a missing one. A full token is the household contrast.

The colony routes are covered beside the rest of the matrix: a Basic account reads only its
own missions, trace and slots; an administrator gets operational pool aggregates but still only
their own missions and assignments; an unlinked admin gets pools and no missions. Foreign and
missing colony resources answer with the same 404, and foreign rows stay unchanged. The UI half
of SW-D15 lives in ``web/tests/colony-basic-isolation.test.mjs`` and the read-only browser run
uses the same synthetic shapes.

The household is invented: three synthetic people, two linked console accounts and one account
with no link, ``Fixture`` labels in every row, and a marker string that only the foreign
owner's rows carry. No production database, Home Assistant instance, provider or device is read
or written.

A database has to be offered. ``BIFLOK_FRESH_INSTALL_URL`` names the ``postgres`` maintenance
database of a disposable server on a loopback address at port 5432 — the port
``biflok.db.database_url()`` builds; ``tools/fresh_install_db.py`` starts such a container,
hands the URL over and removes it again. This file creates one database of its own beside the
offered one, migrates it to head with the same ``alembic upgrade head`` the ``migrate`` service
runs, and drops it again; the offered database is never migrated, written to or dropped. Without
the variable every database case here skips, with the reason the runner would have fixed it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address, ip_address
import json
import os
import re
import secrets
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import api_tokens, auth, matrix_research
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.package_store import NewPackage, PackageStore
from biflok.schedules import NewSchedule, ScheduleStore
from biflok.settings_store import SecretBox
from biflok.watches import NewWatch, WatchStore

CONSOLE = "/admin/api"
ME = "/admin/api/me"
COLONY = "/admin/api/colony"
AGENT = "/agent/api"
API_KEY = "isolation-api-fixture-key"
# A string only the foreign owner's rows carry, so one assertion covers every payload.
FOREIGN = "foreign-owner-only"
MISSING_ID = 2**62
# The agent log addresses a turn by record id (up to 18 digits) or by its UUID, so this is a
# turn nobody wrote rather than a path the pattern refuses.
MISSING_TURN = str(uuid.uuid4())
MISSING_RESEARCH = "0" * 32
SIGNED_OUT = "Sign in to continue"
NOT_YOURS = "You can only see your own pages."
ADMIN_ONLY = "Administrator access required"

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE = "bf_d15_isolation_"
DATABASE_NAME = re.compile(r"bf_d15_isolation_[0-9a-f]{12}")
# The settings biflok.db.database_url() reads: the ones the migrations connect with.
DB_SETTINGS = ("POSTGRES_USER", "POSTGRES_PASSWORD", "BIFLOK_DB_HOST", "POSTGRES_DB")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)

Case = Callable[["Household"], Awaitable[None]]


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

    This file creates one database of its own beside the offered one, so the URL has to name
    the maintenance database of a server the swarm may throw away — never a household's
    database and never a container the host keeps for something else.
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
            f"alembic upgrade head failed on the isolation database ({name}):\n"
            f"{applied.stdout}\n{applied.stderr}")
        yield server.set(database=name)
    finally:
        drop_database(server, name)


class Household:
    """One invented household: a linked Basic account, a linked admin, and a person with no account.

    Every row is written the way the product writes it — `auth.invite_account` for the three
    console accounts, the stores for schedules, watches and parcels, `matrix_research.enqueue`
    for research requests — so the fixture meets the same constraints a real household does.
    Each of the three people gets a key of its own, so no case is read through another case's
    rows, and everything the rows say is a fixture label.
    """

    def __init__(self, url: URL) -> None:
        tag = uuid.uuid4().hex[:8]
        self.engine = create_async_engine(url)
        self.own = f"isolation-own-{tag}"
        self.other = f"isolation-other-{tag}"
        self.admin_person = f"isolation-admin-person-{tag}"
        self.basic_account = f"isolation-basic-{tag}"
        self.admin_account = f"isolation-admin-account-{tag}"
        self.unlinked_admin = f"isolation-unlinked-{tag}"
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key=API_KEY, primary=Backend(url="http://model.test/v1", model="fixture"),
            colony_ui=True,
        )
        # The lifespan sets this on a running app; the account and parcel pages read it for
        # sealed secrets. No fixture here stores one.
        self.app.state.secret_box = SecretBox(None)
        self.own_turn_id = uuid.uuid4()
        self.own_episode = self.own_newer = self.own_older = 0
        self.own_trace = self.other_trace = 0
        self.own_job = self.other_job = 0
        self.own_schedule = self.other_schedule = 0
        self.own_watch = self.other_watch = 0
        self.own_parcel = self.other_parcel = 0
        self.own_memory = self.other_memory = 0
        self.own_research = self.other_research = ""
        self.limited_token = self.full_token = ""
        self._traces: list[int] = []
        self._jobs: list[int] = []
        self._watches: list[int] = []
        self._tokens: list[int] = []
        self.sessions: dict[str, str] = {}
        self.pool = ""
        self._pools: list[str] = []
        self.own_missions: dict[str, uuid.UUID] = {}
        self.own_assignments: dict[str, uuid.UUID] = {}
        self.own_finding = uuid.UUID(int=0)
        self.own_proposal = uuid.UUID(int=0)
        self.other_missions: dict[str, uuid.UUID] = {}
        self.other_assignments: dict[str, uuid.UUID] = {}
        self.admin_missions: dict[str, uuid.UUID] = {}
        self.admin_assignments: dict[str, uuid.UUID] = {}

    @property
    def people(self) -> list[str]:
        return [self.own, self.other, self.admin_person]

    @property
    def accounts(self) -> list[str]:
        return [self.basic_account, self.admin_account, self.unlinked_admin]

    async def __aenter__(self) -> "Household":
        async with self.engine.begin() as connection:
            for key, name in ((self.own, "Fixture owner"), (self.other, "Fixture neighbour"),
                              (self.admin_person, "Fixture administrator")):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone, language)
                    VALUES (:key, :name, 'adult', 'UTC', 'en')
                """), {"key": key, "name": name})
        # The real invite path writes the account row and its console link in one transaction.
        await auth.invite_account(self.engine, self.basic_account, "viewer", person_key=self.own)
        await auth.invite_account(self.engine, self.admin_account, "admin",
                                  person_key=self.admin_person)
        await auth.invite_account(self.engine, self.unlinked_admin, "admin")
        async with self.engine.begin() as connection:
            for account in self.accounts:
                token = secrets.token_urlsafe(32)
                await connection.execute(text("""
                    INSERT INTO admin_sessions (token_hash, username, expires_at)
                    VALUES (:token, :username, now() + interval '20 days')
                """), {"token": auth.digest(token), "username": account})
                self.sessions[account] = token
        await self._seed()
        return self

    async def __aexit__(self, *_: Any) -> None:
        """Remove everything this household wrote, children before the people they hang on."""
        async with self.engine.begin() as connection:
            values = {"traces": self._traces, "jobs": self._jobs, "watches": self._watches,
                      "tokens": self._tokens, "people": self.people, "accounts": self.accounts,
                      "pools": self._pools}
            for statement in (
                "DELETE FROM watch_runs WHERE watch_id = ANY(:watches)",
                "DELETE FROM api_tokens WHERE id = ANY(:tokens)",
                "DELETE FROM colony_capacity_tickets WHERE pool_key = ANY(CAST(:pools AS text[]))",
                "DELETE FROM colony_capacity_pools WHERE pool_key = ANY(CAST(:pools AS text[]))",
                "DELETE FROM local_users WHERE username = ANY(CAST(:accounts AS text[]))",
                "DELETE FROM conversation_turns WHERE person_key = ANY(CAST(:people AS text[]))",
                "DELETE FROM episodes WHERE person_key = ANY(CAST(:people AS text[]))",
                "DELETE FROM turns WHERE id = ANY(CAST(:traces AS bigint[]))",
                "DELETE FROM jobs WHERE id = ANY(CAST(:jobs AS bigint[]))",
                "DELETE FROM memories WHERE person = ANY(CAST(:people AS text[]))",
                # Schedules, watches, parcels, research requests, identities and colony rows cascade.
                "DELETE FROM people WHERE key = ANY(CAST(:people AS text[]))",
            ):
                await connection.execute(text(statement), values)
        await self.engine.dispose()

    # ------------------------------------------------------------------------------------
    # Seeding: two owners with rows of every kind, and the admin's own person
    # ------------------------------------------------------------------------------------

    async def _seed(self) -> None:
        async with self.engine.begin() as connection:
            # The other person's conversation is newer than every row the Basic account owns,
            # so a page cut before the owner filter would return a foreign row.
            self.own_older = await self._said(connection, self.own, "Own question, older", 60)
            self.own_newer = await self._said(connection, self.own, "Own question, newer", 40)
            self.own_episode = await self._summed_up(connection, self.own, "Own episode", 20)
            await self._said(connection, self.other, f"{FOREIGN} question, older", 2)
            await self._said(connection, self.other, f"{FOREIGN} question, newer", 1)
            await self._summed_up(connection, self.other, f"{FOREIGN} episode", 1)
            self.own_trace, self.own_turn_id = await self._traced(
                connection, self.own, "Own fixture turn")
            self.other_trace, _ = await self._traced(
                connection, self.other, f"{FOREIGN} turn")
            self.own_memory = await self._memory(connection, self.own, "Own fixture memory")
            self.other_memory = await self._memory(connection, self.other, f"{FOREIGN} memory")
        self.own_job = await self._job(self.own, "Own fixture reminder", status="queued")
        self.other_job = await self._job(self.other, f"{FOREIGN} reminder", status="delivered")
        self.own_schedule = await self._schedule(self.own, "Own fixture reminder")
        self.other_schedule = await self._schedule(self.other, f"{FOREIGN} reminder")
        self.own_watch = await self._watch(self.own, "Own fixture watch")
        self.other_watch = await self._watch(self.other, f"{FOREIGN} watch")
        self.own_parcel = await self._parcel(self.own, "00000000000000000001",
                                             "Own fixture parcel")
        self.other_parcel = await self._parcel(self.other, "00000000000000000002",
                                               f"{FOREIGN} parcel")
        self.own_research = await self._research(self.own, "Own fixture research question")
        self.other_research = await self._research(self.other, f"{FOREIGN} research question")
        limited = await api_tokens.create(
            self.engine, name="Fixture basic token", scope="limited", person_key=self.own,
            created_by=self.basic_account,
        )
        full = await api_tokens.create(
            self.engine, name="Fixture admin token", scope="full", person_key=None,
            created_by=self.admin_account,
        )
        self._tokens = [limited["id"], full["id"]]
        self.limited_token, self.full_token = limited["token"], full["token"]
        await self._seed_colony()

    async def _said(self, connection, person: str, question: str, minutes_ago: int) -> int:
        """One console turn in the person's own thread, the way a chat turn stores it."""
        return await connection.scalar(text("""
            INSERT INTO conversation_turns (created_at, assistant_id, person_key, trust, thread_key,
                channel, source, user_text, reply_text)
            VALUES (now() - make_interval(mins => :minutes), 'mycroft', :person, 'verified',
                :thread, 'console', 'console', :question, 'Fixture reply')
            RETURNING id
        """), {"minutes": minutes_ago, "person": person, "thread": f"p:{person}:mycroft",
               "question": question})

    async def _summed_up(self, connection, person: str, title: str, minutes_ago: int) -> int:
        """One episode over the person's own thread, the way the summariser stores it."""
        return await connection.scalar(text("""
            INSERT INTO episodes (assistant_id, person_key, thread_key, started_at, ended_at,
                turn_count, channels, title, summary, status)
            VALUES ('mycroft', :person, :thread, now() - make_interval(mins => :started),
                now() - make_interval(mins => :minutes), 2, ARRAY['console']::text[], :title,
                'Fixture summary', 'ready')
            RETURNING id
        """), {"person": person, "thread": f"p:{person}:mycroft", "title": title,
               "minutes": minutes_ago, "started": minutes_ago + 30})

    async def _traced(self, connection, person: str, prompt: str) -> tuple[int, uuid.UUID]:
        """One logged turn, and the IDs both its ID-addressed routes accept."""
        turn_id = uuid.uuid4()
        ident = await connection.scalar(text("""
            INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
            VALUES (:turn_id, 'console', 'ok', 12, (SELECT min(id) FROM config_revisions),
                '[]'::jsonb, CAST(:messages AS json))
            RETURNING id
        """), {"turn_id": turn_id, "messages": json.dumps({
            "input": prompt, "output": "Fixture reply",
            "context": {"principal": {"person_key": person, "trust": "verified"}},
        })})
        self._traces.append(ident)
        return ident, turn_id

    async def _job(self, person: str, message: str, *, status: str) -> int:
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO jobs (owner, person_key, idempotency_key, request_hash, kind, message,
                    due_at, status, delivered_at)
                VALUES (:person, :person, :key, '\\x00'::bytea, 'reminder', :message,
                    now() + interval '1 hour', :status,
                    CASE WHEN :status = 'delivered' THEN now() END)
                RETURNING id
            """), {"person": person, "key": uuid.uuid4(), "message": message, "status": status})
        self._jobs.append(ident)
        return ident

    async def _schedule(self, person: str, message: str) -> int:
        schedule = await ScheduleStore(self.engine).create(NewSchedule(
            person_key=person, kind="reminder", title=message, message=message,
            dtstart=datetime.now(timezone.utc) + timedelta(hours=2), timezone="UTC",
            created_by="console",
        ))
        return schedule.id

    async def _watch(self, person: str, title: str) -> int:
        store = WatchStore(self.engine)
        watch = await store.create(NewWatch(
            person_key=person, title=title, instruction=f"{title} instruction",
        ))
        await store.record_run(watch.id, outcome="success", summary=f"{title} run")
        self._watches.append(watch.id)
        return watch.id

    async def _parcel(self, person: str, number: str, label: str) -> int:
        parcel = await PackageStore(self.engine).create(NewPackage(
            person_key=person, carrier="postnord", number=number, label=label, source="console",
        ))
        return parcel.id

    async def _memory(self, connection, person: str, content: str) -> int:
        return await connection.scalar(text("""
            INSERT INTO memories (person, scope, category, content, status)
            VALUES (:person, 'person', 'fact', :content, 'pending')
            RETURNING id
        """), {"person": person, "content": content})

    async def _research(self, person: str, question: str) -> str:
        """One queued research request, and the ID its own pages address it by."""
        event_id = "web:" + uuid.uuid4().hex
        assert await matrix_research.enqueue(
            self.engine, event_id=event_id, person_key=person, homeserver="", bot_user="",
            room_id="", sender="fixture", instruction=question,
        )
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT md5(event_id) FROM matrix_research WHERE event_id = :event"),
                {"event": event_id})

    async def _seed_colony(self) -> None:
        """Synthetic colony rows for two owners, the admin's own person and the pool aggregate."""
        base = datetime.now(timezone.utc)
        other_created = base - timedelta(seconds=1)
        async with self.engine.begin() as connection:
            self.pool = f"fixture_pool_{uuid.uuid4().hex[:8]}"
            self._pools = [self.pool]
            await connection.execute(text("""
                INSERT INTO colony_capacity_pools (pool_key, capacity, revision)
                VALUES (:pool, 4, 1)
            """), {"pool": self.pool})
            await connection.execute(text("""
                INSERT INTO colony_capacity_tickets (token, pool_key, lane, owner_key, created_at,
                    expires_at, state, revision)
                VALUES (:granted, :pool, 'foreground', '', now() - interval '1 minute',
                    now() + interval '1 hour', 'granted', 1),
                    (:waiting, :pool, 'foreground', '', now(), now() + interval '1 hour', 'waiting', 1)
            """), {"granted": uuid.uuid4(), "waiting": uuid.uuid4(), "pool": self.pool})

            # Basic account's own six missions: both modes, several statuses, newer foreign rows
            # exist outside this owner so a page cut before the owner filter would leak one.
            self.own_missions["newest_queued"] = await self._colony_mission(
                connection, self.own, "Own fixture mission queued newest", status="queued",
                created_at=base - timedelta(minutes=2),
            )
            self.own_missions["running"] = await self._colony_mission(
                connection, self.own, "Own fixture mission running with details", status="running",
                created_at=base - timedelta(minutes=6), plan_version=2,
            )
            self.own_missions["awaiting"] = await self._colony_mission(
                connection, self.own, "Own fixture mission awaiting approval",
                status="awaiting_approval", created_at=base - timedelta(minutes=10),
            )
            self.own_missions["succeeded"] = await self._colony_mission(
                connection, self.own, "Own fixture mission succeeded", status="succeeded",
                created_at=base - timedelta(minutes=20),
            )
            self.own_missions["shadow"] = await self._colony_mission(
                connection, self.own, None, mode="shadow", status="succeeded",
                created_at=base - timedelta(minutes=30),
            )
            self.own_missions["oldest_queued"] = await self._colony_mission(
                connection, self.own, "Own fixture mission queued oldest", status="queued",
                created_at=base - timedelta(minutes=40),
            )

            running_created = base - timedelta(minutes=6)
            retired = await self._colony_assignment(
                connection, self.own_missions["running"], plan_version=1, node_key="retired",
                role="scout", capability="public_search", objective="Retired fixture objective",
                status="cancelled", created_at=running_created + timedelta(seconds=5),
            )
            search = await self._colony_assignment(
                connection, self.own_missions["running"], plan_version=2, node_key="search",
                role="scout", capability="public_search", objective="Own fixture search objective",
                status="succeeded", created_at=running_created + timedelta(seconds=10),
            )
            verify = await self._colony_assignment(
                connection, self.own_missions["running"], plan_version=2, node_key="verify",
                role="verifier", capability="verify_evidence", objective="Own fixture verify objective",
                status="running", created_at=running_created + timedelta(seconds=20),
            )
            self.own_assignments = {"retired": retired, "search": search, "verify": verify}
            await self._colony_dependency(connection, self.own_missions["running"], verify, search)
            await self._colony_attempt(
                connection, self.own_missions["running"], retired, 1, "cancelled",
                started_at=running_created + timedelta(seconds=6),
            )
            await self._colony_attempt(
                connection, self.own_missions["running"], search, 1, "succeeded",
                started_at=running_created + timedelta(seconds=11),
                finished_at=running_created + timedelta(seconds=15),
            )
            self.own_finding = await self._colony_finding(
                connection, self.own_missions["running"], search, 1,
                "Own fixture finding public", "public_search",
                "own-fixture-reference-must-not-leak",
            )
            self.own_proposal = await self._colony_proposal(
                connection, self.own_missions["running"], search, "proposed",
            )
            await self._colony_attempt(
                connection, self.own_missions["running"], verify, 1, "running",
                started_at=base - timedelta(seconds=30), lease_until=base + timedelta(minutes=10),
                endpoint_label=self.pool,
            )

            # The other person's missions are newer than every own mission above.
            self.other_missions["queued_newest"] = await self._colony_mission(
                connection, self.other, f"{FOREIGN} mission queued newest", status="queued",
                created_at=other_created - timedelta(seconds=30),
            )
            self.other_missions["running"] = await self._colony_mission(
                connection, self.other, f"{FOREIGN} mission running", status="running",
                created_at=other_created, plan_version=1,
            )
            foreign_success = await self._colony_assignment(
                connection, self.other_missions["running"], plan_version=1, node_key="search",
                role="scout", capability="public_search", objective=f"{FOREIGN} search objective",
                status="succeeded", created_at=other_created + timedelta(seconds=5),
            )
            foreign_running = await self._colony_assignment(
                connection, self.other_missions["running"], plan_version=1, node_key="worker",
                role="worker", capability="summarize_evidence", objective=f"{FOREIGN} worker objective",
                status="running", created_at=other_created + timedelta(seconds=10),
            )
            self.other_assignments = {"search": foreign_success, "worker": foreign_running}
            await self._colony_dependency(connection, self.other_missions["running"],
                                          foreign_running, foreign_success)
            await self._colony_attempt(
                connection, self.other_missions["running"], foreign_success, 1, "succeeded",
                started_at=other_created + timedelta(seconds=6),
                finished_at=other_created + timedelta(seconds=9),
            )
            await self._colony_finding(
                connection, self.other_missions["running"], foreign_success, 1,
                f"{FOREIGN} finding public", "public_fetch", "foreign-reference-must-not-leak",
            )
            await self._colony_attempt(
                connection, self.other_missions["running"], foreign_running, 1, "running",
                started_at=base - timedelta(seconds=10), lease_until=base + timedelta(minutes=10),
                endpoint_label=self.pool,
            )

            # The linked admin owns these two missions and one running assignment.
            self.admin_missions["running"] = await self._colony_mission(
                connection, self.admin_person, "Admin fixture mission running", status="running",
                created_at=base - timedelta(minutes=12), plan_version=1,
            )
            self.admin_missions["succeeded"] = await self._colony_mission(
                connection, self.admin_person, "Admin fixture mission succeeded", status="succeeded",
                created_at=base - timedelta(minutes=15),
            )
            admin_running = await self._colony_assignment(
                connection, self.admin_missions["running"], plan_version=1, node_key="worker",
                role="worker", capability="summarize_evidence", objective="Admin fixture worker objective",
                status="running", created_at=base - timedelta(minutes=12) + timedelta(seconds=10),
            )
            self.admin_assignments = {"worker": admin_running}
            await self._colony_attempt(
                connection, self.admin_missions["running"], admin_running, 1, "running",
                started_at=base - timedelta(seconds=20), lease_until=base + timedelta(minutes=10),
                endpoint_label=self.pool,
            )

    async def _colony_mission(self, connection, owner: str, goal: str | None, *, mode: str = "read_only",
                              status: str = "queued", created_at: datetime, plan_version: int = 0) -> uuid.UUID:
        ident = uuid.uuid4()
        finished_at = created_at + timedelta(seconds=30) if status in (
            "succeeded", "partial", "failed", "cancelled", "timed_out") else None
        await connection.execute(text("""
            INSERT INTO colony_missions (id, owner_key, request_key, request_hash, initiator_trust,
                scope, persona_id, origin_channel, mode, status, goal, result_summary, plan_version,
                created_at, updated_at, deadline_at, expires_at, finished_at)
            VALUES (:id, :owner_key, :request_key, :request_hash, 'verified', '{}'::jsonb,
                'fixture-persona', 'web', :mode, :status, :goal, NULL, :plan_version, :created_at,
                :created_at, :deadline_at, :expires_at, :finished_at)
        """), {
            "id": ident, "owner_key": owner, "request_key": uuid.uuid4(), "request_hash": b"x" * 32,
            "mode": mode, "status": status, "goal": goal, "plan_version": plan_version,
            "created_at": created_at, "deadline_at": created_at + timedelta(days=1),
            "expires_at": created_at + timedelta(days=2), "finished_at": finished_at,
        })
        await connection.execute(text("""
            INSERT INTO colony_budgets (mission_id, max_model_calls, max_tool_calls,
                max_output_tokens, spent_model_calls, spent_tool_calls, spent_output_tokens)
            VALUES (:id, 8, 8, 512, 1, 1, 64)
        """), {"id": ident})
        return ident

    async def _colony_assignment(self, connection, mission_id: uuid.UUID, *, plan_version: int,
                                 node_key: str, role: str, capability: str, objective: str,
                                 status: str, created_at: datetime) -> uuid.UUID:
        ident = uuid.uuid4()
        terminal = status in ("blocked", "succeeded", "failed", "cancelled", "timed_out")
        finished_at = created_at + timedelta(seconds=8) if terminal else None
        await connection.execute(text("""
            INSERT INTO colony_assignments (mission_id, id, plan_version, node_key, role, capability,
                objective, required, priority, status, ready_at, finished_at, created_at, updated_at)
            VALUES (:mission_id, :id, :plan_version, :node_key, :role, :capability, :objective,
                true, 1, :status, :ready_at, :finished_at, :created_at, :created_at)
        """), {
            "mission_id": mission_id, "id": ident, "plan_version": plan_version,
            "node_key": node_key, "role": role, "capability": capability, "objective": objective,
            "status": status, "ready_at": created_at, "finished_at": finished_at,
            "created_at": created_at,
        })
        return ident

    async def _colony_attempt(self, connection, mission_id: uuid.UUID, assignment_id: uuid.UUID,
                              attempt_no: int, status: str, *, started_at: datetime,
                              finished_at: datetime | None = None, lease_until: datetime | None = None,
                              endpoint_label: str | None = None) -> None:
        if status != "running" and finished_at is None:
            finished_at = started_at + timedelta(seconds=2)
        if status == "running":
            finished_at = None
        lease = lease_until or started_at + timedelta(seconds=60)
        await connection.execute(text("""
            INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token,
                lease_until, heartbeat_at, started_at, finished_at, endpoint_label, status,
                work_started_at)
            VALUES (:mission_id, :assignment_id, :attempt_no, :lease_token, :lease_until,
                :started_at, :started_at, :finished_at, :endpoint_label, :status, :started_at)
        """), {
            "mission_id": mission_id, "assignment_id": assignment_id, "attempt_no": attempt_no,
            "lease_token": uuid.uuid4(), "lease_until": lease, "started_at": started_at,
            "finished_at": finished_at, "endpoint_label": endpoint_label, "status": status,
        })

    async def _colony_finding(self, connection, mission_id: uuid.UUID, assignment_id: uuid.UUID,
                              attempt_no: int, summary: str, kind: str, reference: str) -> uuid.UUID:
        ident = uuid.uuid4()
        await connection.execute(text("""
            INSERT INTO colony_findings (mission_id, id, assignment_id, attempt_no, ordinal,
                summary, provenance)
            VALUES (:mission_id, :id, :assignment_id, :attempt_no, 1, :summary,
                CAST(:provenance AS jsonb))
        """), {
            "mission_id": mission_id, "id": ident, "assignment_id": assignment_id,
            "attempt_no": attempt_no, "summary": summary,
            "provenance": json.dumps({"kind": kind, "reference": reference}),
        })
        return ident

    async def _colony_proposal(self, connection, mission_id: uuid.UUID, assignment_id: uuid.UUID,
                               status: str) -> uuid.UUID:
        ident = uuid.uuid4()
        await connection.execute(text("""
            INSERT INTO colony_proposals (mission_id, id, assignment_id, idempotency_key, tool_id,
                arguments, status)
            VALUES (:mission_id, :id, :assignment_id, :key, 'fixture.tool',
                CAST(:arguments AS jsonb), :status)
        """), {
            "mission_id": mission_id, "id": ident, "assignment_id": assignment_id,
            "key": uuid.uuid4(), "arguments": json.dumps({"target": "own-proposal-argument-must-not-leak"}),
            "status": status,
        })
        return ident

    async def _colony_dependency(self, connection, mission_id: uuid.UUID,
                                 assignment_id: uuid.UUID, needs_id: uuid.UUID) -> None:
        await connection.execute(text("""
            INSERT INTO colony_dependencies (mission_id, assignment_id, needs_id)
            VALUES (:mission_id, :assignment_id, :needs_id)
        """), {"mission_id": mission_id, "assignment_id": assignment_id, "needs_id": needs_id})

    # ------------------------------------------------------------------------------------
    # The console, as one account and as nobody
    # ------------------------------------------------------------------------------------

    @asynccontextmanager
    async def signed_in(self, account: str | None = None, role: str = "viewer"):
        """The console as one account; the default is the linked Basic account."""
        username = account or self.basic_account
        cookies = {auth.COOKIE: self.sessions[username]} if username in self.sessions else None
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": username, "role": role,
        }
        try:
            async with self.client(cookies) as api:
                yield api
        finally:
            self.app.dependency_overrides.pop(auth.session_user, None)

    @asynccontextmanager
    async def signed_out(self, cookies: dict | None = None):
        """The console as a browser that never signed in: no session, and nothing on the wire."""
        self.app.dependency_overrides.pop(auth.session_user, None)
        async with self.client(cookies) as api:
            yield api

    def client(self, cookies: dict | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://console.test",
            cookies=cookies or {},
        )

    # ------------------------------------------------------------------------------------
    # Reading rows back after a refused request
    # ------------------------------------------------------------------------------------

    async def schedule_message(self, schedule_id: int) -> str | None:
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT message FROM schedules WHERE id = :id"), {"id": schedule_id})

    async def job_row(self, job_id: int) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT status, delivered_at, acknowledged_at FROM jobs WHERE id = :id
            """), {"id": job_id})).mappings().one()
            return dict(row)

    async def parcel_status(self, package_id: int) -> str:
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT status FROM packages WHERE id = :id"), {"id": package_id})

    async def watch_status(self, watch_id: int) -> str:
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT status FROM automations WHERE id = :id"), {"id": watch_id})

    async def research_finished_at(self, research_id: str) -> Any:
        async with self.engine.connect() as connection:
            return await connection.scalar(text("""
                SELECT finished_at FROM matrix_research WHERE md5(event_id) = :id
            """), {"id": research_id})

    async def colony_rows_exist(self) -> bool:
        async with self.engine.connect() as connection:
            return bool(await connection.scalar(text("""
                SELECT EXISTS (
                    SELECT 1 FROM colony_missions
                    WHERE id = :own_running AND owner_key = :own
                ) AND EXISTS (
                    SELECT 1 FROM colony_missions
                    WHERE id = :other_running AND owner_key = :other
                ) AND EXISTS (
                    SELECT 1 FROM colony_assignments
                    WHERE mission_id = :other_running AND id = :other_assignment
                      AND status = 'running'
                ) AND EXISTS (
                    SELECT 1 FROM colony_attempts
                    WHERE mission_id = :other_running AND assignment_id = :other_assignment
                      AND status = 'running'
                )
            """), {
                "own": self.own, "other": self.other,
                "own_running": self.own_missions["running"],
                "other_running": self.other_missions["running"],
                "other_assignment": self.other_assignments["worker"],
            }))

    async def colony_mission_row(self, mission_id: uuid.UUID) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT status, goal, cancel_requested_at, updated_at, finished_at, plan_version
                FROM colony_missions WHERE id = :id
            """), {"id": mission_id})).mappings().one()
            return dict(row)

    async def foreign_rows_are_newer(self) -> bool:
        """Whether the foreign conversation really is newer than the whole of the caller's."""
        async with self.engine.connect() as connection:
            newer = await connection.scalar(text("""
                SELECT count(*) FROM conversation_turns o
                WHERE o.person_key = :other
                    AND o.created_at > (SELECT max(created_at) FROM conversation_turns
                                        WHERE person_key = :own)
            """), {"own": self.own, "other": self.other})
            return newer == 2

    async def foreign_records_exist(self) -> bool:
        """Whether the records the Basic account is refused really belong to the other person.

        Without this, a 404 could mean "scoped away" or "never written"; with it, the refused
        IDs are known to address live rows of another owner.
        """
        async with self.engine.connect() as connection:
            return bool(await connection.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM schedules
                               WHERE id = :schedule AND person_key = :other)
                   AND EXISTS (SELECT 1 FROM automations
                               WHERE kind = 'watch' AND id = :watch AND person_key = :other)
                   AND EXISTS (SELECT 1 FROM packages WHERE id = :parcel AND person_key = :other)
                   AND EXISTS (SELECT 1 FROM jobs WHERE id = :job AND person_key = :other)
                   AND EXISTS (SELECT 1 FROM matrix_research
                               WHERE md5(event_id) = :research AND person_key = :other)
            """), {"other": self.other, "schedule": self.other_schedule,
                   "watch": self.other_watch, "parcel": self.other_parcel,
                   "job": self.other_job, "research": self.other_research}))


def household(url: URL, case: Case) -> None:
    """Run one case against the fixture database, with an engine and an app of its own."""
    async def main() -> None:
        house = Household(url)
        try:
            async with house:
                await case(house)
        finally:
            await house.engine.dispose()
    asyncio.run(main())


# --------------------------------------------------------------------------------------------
# The guard, which needs no database
# --------------------------------------------------------------------------------------------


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
    accepted = database_url(
        "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/postgres")
    assert accepted.drivername == "postgresql+asyncpg"


# --------------------------------------------------------------------------------------------
# A Basic account reads its own pages, and a short page never reaches a foreign row
# --------------------------------------------------------------------------------------------


@requires_database
def test_a_linked_basic_account_reads_only_its_own_pages(database):
    """Every person page answers with the caller's own rows, and the foreign marker never returns."""
    async def case(house: Household) -> None:
        async with house.signed_in() as api:
            who = await api.get(ME)
            assert who.status_code == 200, who.text
            assert who.json() == {"person_key": house.own}

            pages = {
                "profile": f"{ME}/profile",
                "preferences": f"{ME}/preferences",
                "memories": f"{ME}/memories",
                "activity": f"{ME}/activity",
                "history": f"{ME}/history",
                "jobs": f"{ME}/jobs",
                "schedules": f"{ME}/schedules",
                "watches": f"{ME}/watches",
                "packages": f"{ME}/packages",
                "research": f"{ME}/research",
            }
            answers = {}
            for name, path in pages.items():
                response = await api.get(path)
                assert response.status_code == 200, (name, response.status_code, response.text)
                assert FOREIGN not in response.text, name
                answers[name] = response.json()

            assert answers["profile"]["key"] == house.own
            assert [row["id"] for row in answers["memories"]] == [house.own_memory]
            assert [row["turn_id"] for row in answers["activity"]] == [str(house.own_turn_id)]
            assert [(row["kind"], row["id"]) for row in answers["history"]] == [
                ("episode", house.own_episode),
                ("turn", house.own_newer),
                ("turn", house.own_older),
            ]
            assert [row["id"] for row in answers["jobs"]] == [house.own_job]
            assert [row["id"] for row in answers["schedules"]] == [house.own_schedule]
            assert [row["id"] for row in answers["watches"]] == [house.own_watch]
            assert [row["id"] for row in answers["packages"]] == [house.own_parcel]
            assert [row["id"] for row in answers["research"]] == [house.own_research]

            # A person page the Basic account owns is still theirs to read.
            own_named = await api.get(f"{ME}/profile", params={"person": house.own})
            assert own_named.status_code == 200
            assert own_named.json()["key"] == house.own
    household(database, case)


@requires_database
def test_a_page_limit_is_applied_after_the_owner_filter(database):
    """The other owner's rows are newer, so a page cut before the filter would hand them over."""
    async def case(house: Household) -> None:
        # The fixture proves itself first: every foreign conversation row is newer than ours.
        assert await house.foreign_rows_are_newer()

        async with house.signed_in() as api:
            first = await api.get(f"{ME}/history", params={"limit": 1})
            assert first.status_code == 200, first.text
            assert FOREIGN not in first.text
            assert [(row["kind"], row["id"]) for row in first.json()] == [
                ("episode", house.own_episode)]

            wider = await api.get(f"{ME}/history", params={"limit": 2})
            assert [(row["kind"], row["id"]) for row in wider.json()] == [
                ("episode", house.own_episode), ("turn", house.own_newer)]

            # The cursor walks the rest of the caller's own rows, and stops there.
            older = await api.get(f"{ME}/history",
                                  params={"limit": 2, "before": first.json()[0]["at"]})
            assert older.status_code == 200, older.text
            assert FOREIGN not in older.text
            assert [(row["kind"], row["id"]) for row in older.json()] == [
                ("turn", house.own_newer), ("turn", house.own_older)]

            # The same promise on the short pages the agent log serves: the newest turn in the
            # fixture belongs to the other person, and a one-row page is still the caller's.
            headers = {"Authorization": f"Bearer {house.limited_token}"}
            page = await api.get(f"{AGENT}/turns", params={"limit": 1}, headers=headers)
            assert page.status_code == 200, page.text
            assert [turn["id"] for turn in page.json()["turns"]] == [house.own_trace]
            assert FOREIGN not in page.text
    household(database, case)


# --------------------------------------------------------------------------------------------
# Another owner's record answers like a missing one
# --------------------------------------------------------------------------------------------


@requires_database
def test_a_foreign_record_answers_exactly_like_a_missing_one(database):
    """No 403, no different body, and nothing written: an inaccessible ID is a missing ID."""
    async def case(house: Household) -> None:
        # The refused IDs address live rows of another owner, so a 404 here means "scoped away".
        assert await house.foreign_records_exist()
        async with house.signed_in() as api:
            # Each mutating spelling sits beside the reading one: a scope check that only
            # guarded reads would fail here.
            calls = (
                ("read schedule", "GET",
                 f"{ME}/schedules/{house.other_schedule}", f"{ME}/schedules/{MISSING_ID}"),
                ("run schedule now", "POST",
                 f"{ME}/schedules/{house.other_schedule}/run-now",
                 f"{ME}/schedules/{MISSING_ID}/run-now"),
                ("pause schedule", "POST",
                 f"{ME}/schedules/{house.other_schedule}/pause",
                 f"{ME}/schedules/{MISSING_ID}/pause"),
                ("resume schedule", "POST",
                 f"{ME}/schedules/{house.other_schedule}/resume",
                 f"{ME}/schedules/{MISSING_ID}/resume"),
                ("delete schedule", "DELETE",
                 f"{ME}/schedules/{house.other_schedule}", f"{ME}/schedules/{MISSING_ID}"),
                ("watch runs", "GET",
                 f"{ME}/watches/{house.other_watch}/runs", f"{ME}/watches/{MISSING_ID}/runs"),
                ("delete watch", "DELETE",
                 f"{ME}/watches/{house.other_watch}", f"{ME}/watches/{MISSING_ID}"),
                ("read parcel", "GET",
                 f"{ME}/packages/{house.other_parcel}", f"{ME}/packages/{MISSING_ID}"),
                ("acknowledge job", "POST",
                 f"{ME}/jobs/{house.other_job}/acknowledge", f"{ME}/jobs/{MISSING_ID}/acknowledge"),
            )
            for name, method, path, absent_path in calls:
                foreign = await api.request(method, path)
                missing = await api.request(method, absent_path)
                assert foreign.status_code == 404, (name, foreign.status_code, foreign.text)
                assert foreign.status_code != 403, name
                assert missing.status_code == 404, (name, missing.text)
                assert foreign.json() == missing.json(), name

            # A record addressed by a hash answers like a hash that was never issued.
            research = await api.get(f"{ME}/research/{house.other_research}")
            unknown = await api.get(f"{ME}/research/{MISSING_RESEARCH}")
            assert research.status_code == 404, research.text
            assert research.json() == unknown.json()

        # Nothing the attempts touched moved.
        assert await house.schedule_message(house.other_schedule) == f"{FOREIGN} reminder"
        assert await house.watch_status(house.other_watch) == "active"
        assert await house.parcel_status(house.other_parcel) == "unknown"
        delivered = await house.job_row(house.other_job)
        assert delivered["status"] == "delivered"
        assert delivered["acknowledged_at"] is None
        assert await house.research_finished_at(house.other_research) is None
    household(database, case)


# --------------------------------------------------------------------------------------------
# A Basic account is refused by name and refused the household views
# --------------------------------------------------------------------------------------------


@requires_database
def test_a_basic_account_is_refused_another_person_by_name_and_the_household_views(database):
    """Naming somebody else is the documented refusal, and it names nobody."""
    async def case(house: Household) -> None:
        async with house.signed_in() as api:
            for page in ("profile", "preferences", "memories", "activity", "history", "jobs",
                         "schedules", "watches", "packages"):
                refused = await api.get(f"{ME}/{page}", params={"person": house.other})
                assert refused.status_code == 403, (page, refused.status_code, refused.text)
                assert NOT_YOURS in refused.text, page
                assert house.other not in refused.text, page
                assert "Fixture neighbour" not in refused.text, page

            # A page that takes no person at all ignores the parameter rather than serving it.
            research = await api.get(f"{ME}/research", params={"person": house.other})
            assert research.status_code == 200, research.text
            assert [row["id"] for row in research.json()] == [house.own_research]
            assert FOREIGN not in research.text

            for view in ("accounts", "traces", "jobs/owners", "people", "dashboards", "settings"):
                refused = await api.get(f"{CONSOLE}/{view}")
                assert refused.status_code == 403, (view, refused.status_code, refused.text)
                assert ADMIN_ONLY in refused.text, view
                # A refused household view carries no household.
                assert house.other not in refused.text, view
                assert "Fixture neighbour" not in refused.text, view
    household(database, case)


# --------------------------------------------------------------------------------------------
# An admin reads the household, and their own pages are still their own
# --------------------------------------------------------------------------------------------


@requires_database
def test_an_admin_gets_the_household_views_and_their_own_pages_by_default(database):
    """The household views need an administrator; nobody gets another person's page by default."""
    async def case(house: Household) -> None:
        async with house.signed_in(house.admin_account, role="admin") as api:
            for view in ("accounts", "traces", "jobs/owners", "people", "dashboards"):
                response = await api.get(f"{CONSOLE}/{view}")
                assert response.status_code == 200, (view, response.status_code, response.text)

            # The household view really is household-wide: every fixture person is listed.
            listed = {person["key"] for person in (await api.get(f"{CONSOLE}/people")).json()}
            assert set(house.people) <= listed

            # Their own pages stay their own: no ?person= means the account's linked person.
            profile = await api.get(f"{ME}/profile")
            assert profile.status_code == 200, profile.text
            assert profile.json()["key"] == house.admin_person
            history = await api.get(f"{ME}/history")
            assert history.json() == []
            assert FOREIGN not in history.text

            # Naming another person is the current policy, and only an administrator may.
            named = await api.get(f"{ME}/profile", params={"person": house.other})
            assert named.status_code == 200, named.text
            assert named.json()["key"] == house.other
            assert (await api.get(f"{ME}/profile",
                                  params={"person": "nobody-here"})).status_code == 404
            # The one key a person may never hold is reserved, so it is nobody's page.
            assert (await api.get(f"{ME}/profile",
                                  params={"person": "household"})).status_code == 404

        # An administrator account with no linked person gets nobody's pages, not somebody's.
        async with house.signed_in(house.unlinked_admin, role="admin") as api:
            unlinked = await api.get(f"{ME}/profile")
            assert unlinked.status_code == 404, unlinked.text
            assert house.own not in unlinked.text and house.other not in unlinked.text
            assert (await api.get(f"{ME}/history")).status_code == 404
            assert (await api.get(f"{ME}/profile",
                                  params={"person": house.other})).status_code == 200
    household(database, case)


# --------------------------------------------------------------------------------------------
# The mounted colony console: own data, admin capacity aggregates and the common 404
# --------------------------------------------------------------------------------------------

POOL_FIELDS = {
    "pool", "capacity", "used", "foreground", "background", "queued", "quarantined", "state",
}
MISSION_FIELDS = {
    "id", "mode", "status", "goal", "persona_id", "origin_channel", "created_at", "updated_at",
    "deadline_at", "finished_at",
}


def expected_pool(house: Household) -> dict:
    return {
        "pool": house.pool, "capacity": 4, "used": 1, "foreground": 1, "background": 0,
        "queued": 1, "quarantined": 0, "state": "busy",
    }


@requires_database
def test_colony_access_overview_and_slots_are_owner_and_role_scoped(database):
    """Basic reads its own counts and slot with no pools; admin gets pools and own rows only."""
    async def case(house: Household) -> None:
        assert await house.colony_rows_exist()

        async with house.signed_in() as api:
            access = await api.get(f"{COLONY}/access")
            assert access.status_code == 200, access.text
            assert access.headers["cache-control"] == "no-store"
            assert access.json() == {"colony": True, "missions": True, "capacity": False}

            overview = await api.get(f"{COLONY}/overview")
            assert overview.status_code == 200, overview.text
            assert overview.headers["cache-control"] == "no-store"
            body = overview.json()
            assert (body["queued"], body["active"]) == (2, 2)
            assert body["pools"] is None
            assert [item["id"] for item in body["recent_missions"]] == [
                str(house.own_missions[name])
                for name in ("newest_queued", "running", "awaiting", "succeeded", "shadow")
            ]
            assert all(set(item) == MISSION_FIELDS for item in body["recent_missions"])
            assert FOREIGN not in overview.text

            slots = await api.get(f"{COLONY}/slots")
            assert slots.status_code == 200, slots.text
            assert slots.headers["cache-control"] == "no-store"
            slots_body = slots.json()
            assert slots_body["pools"] is None
            slot, = slots_body["assignments"]
            assert slot["mission_id"] == str(house.own_missions["running"])
            assert slot["assignment_id"] == str(house.own_assignments["verify"])
            assert (slot["role"], slot["capability"]) == ("verifier", "verify_evidence")
            assert slot["pool"] is None and slot["trace_id"] is None
            assert FOREIGN not in slots.text
            assert str(house.other_missions["running"]) not in slots.text
            assert str(house.other_missions["queued_newest"]) not in slots.text

        async with house.signed_in(house.admin_account, role="admin") as api:
            access = await api.get(f"{COLONY}/access")
            assert access.json() == {"colony": True, "missions": True, "capacity": True}

            overview = await api.get(f"{COLONY}/overview")
            assert overview.status_code == 200, overview.text
            body = overview.json()
            assert (body["queued"], body["active"]) == (0, 1)
            assert [item["id"] for item in body["recent_missions"]] == [
                str(house.admin_missions["running"]), str(house.admin_missions["succeeded"]),
            ]
            assert body["pools"] == [expected_pool(house)]
            pool, = body["pools"]
            assert set(pool) == POOL_FIELDS
            assert FOREIGN not in overview.text
            assert "Own fixture mission" not in overview.text
            for mission_id in (*house.own_missions.values(), *house.other_missions.values()):
                assert str(mission_id) not in overview.text

            slots = await api.get(f"{COLONY}/slots")
            assert slots.status_code == 200, slots.text
            slots_body = slots.json()
            assert slots_body["pools"] == [expected_pool(house)]
            slot, = slots_body["assignments"]
            assert slot["mission_id"] == str(house.admin_missions["running"])
            assert slot["assignment_id"] == str(house.admin_assignments["worker"])
            assert (slot["role"], slot["capability"]) == ("worker", "summarize_evidence")
            assert slot["pool"] == house.pool and slot["trace_id"] is None
            assert FOREIGN not in slots.text
            assert str(house.own_missions["running"]) not in slots.text
            assert str(house.other_missions["running"]) not in slots.text
            pool_text = json.dumps(slots_body["pools"])
            for mission_id in (*house.own_missions.values(), *house.other_missions.values()):
                assert str(mission_id) not in pool_text

        async with house.signed_in(house.unlinked_admin, role="admin") as api:
            access = await api.get(f"{COLONY}/access")
            assert access.status_code == 200, access.text
            assert access.json() == {"colony": True, "missions": False, "capacity": True}
            overview = (await api.get(f"{COLONY}/overview")).json()
            assert (overview["queued"], overview["active"]) == (None, None)
            assert overview["recent_missions"] == []
            assert overview["pools"] == [expected_pool(house)]
            slots = (await api.get(f"{COLONY}/slots")).json()
            assert slots["pools"] == [expected_pool(house)]
            assert slots["assignments"] == []

        async with house.signed_out() as api:
            for credential in (None, house.limited_token, house.full_token, API_KEY):
                headers = {} if credential is None else {"Authorization": f"Bearer {credential}"}
                refused = await api.get(f"{COLONY}/access", headers=headers)
                assert refused.status_code == 401, refused.text
        async with house.signed_in() as api:
            assert (await api.get(f"{AGENT}/colony/missions")).status_code == 401
    household(database, case)


@requires_database
def test_colony_missions_filter_before_paging_and_scope_to_the_owner(database):
    """The foreign owner's newer missions neither leak nor consume a page of the own list."""
    async def case(house: Household) -> None:
        own_order = [
            house.own_missions[name]
            for name in ("newest_queued", "running", "awaiting", "succeeded", "shadow", "oldest_queued")
        ]
        async with house.signed_in() as api:
            listed = await api.get(f"{COLONY}/missions")
            assert listed.status_code == 200, listed.text
            assert listed.headers["cache-control"] == "no-store"
            page = listed.json()
            assert [item["id"] for item in page["items"]] == [str(item) for item in own_order]
            assert page["next_cursor"] is None
            assert all(set(item) == MISSION_FIELDS for item in page["items"])
            assert FOREIGN not in listed.text
            for mission_id in house.other_missions.values():
                assert str(mission_id) not in listed.text

            search = await api.get(f"{COLONY}/missions", params={"q": FOREIGN})
            assert search.status_code == 200, search.text
            assert search.json()["items"] == [] and search.json()["next_cursor"] is None
            assert FOREIGN not in search.text

            own_search = await api.get(f"{COLONY}/missions", params={"q": "RUNNING WITH DETAILS"})
            assert own_search.status_code == 200, own_search.text
            assert [item["id"] for item in own_search.json()["items"]] == [
                str(house.own_missions["running"])]

            queued = await api.get(f"{COLONY}/missions", params={"status": "queued"})
            assert queued.status_code == 200, queued.text
            assert [item["id"] for item in queued.json()["items"]] == [
                str(house.own_missions["newest_queued"]), str(house.own_missions["oldest_queued"])]
            assert FOREIGN not in queued.text

            seen: list[str] = []
            cursor = None
            pages = 0
            for _ in range(10):
                params = {"limit": 1}
                if cursor is not None:
                    params["cursor"] = cursor
                response = await api.get(f"{COLONY}/missions", params=params)
                assert response.status_code == 200, response.text
                assert FOREIGN not in response.text
                data = response.json()
                assert len(data["items"]) <= 1
                seen.extend(item["id"] for item in data["items"])
                pages += 1
                cursor = data["next_cursor"]
                if cursor is None:
                    break
            else:
                raise AssertionError("mission pagination did not terminate")
            assert seen == [str(item) for item in own_order]
            assert pages == len(own_order)

            for malformed in ("bad", "not-a-cursor", "!" * 8):
                refused = await api.get(f"{COLONY}/missions", params={"cursor": malformed})
                assert refused.status_code == 422, (malformed, refused.text)
                assert refused.headers["cache-control"] == "no-store"

        async with house.signed_in(house.admin_account, role="admin") as api:
            listed = await api.get(f"{COLONY}/missions")
            assert listed.status_code == 200, listed.text
            assert [item["id"] for item in listed.json()["items"]] == [
                str(house.admin_missions["running"]), str(house.admin_missions["succeeded"])]
            assert FOREIGN not in listed.text
            assert "Own fixture mission" not in listed.text
            for mission_id in house.own_missions.values():
                assert str(mission_id) not in listed.text

        async with house.signed_in(house.unlinked_admin, role="admin") as api:
            refused = await api.get(f"{COLONY}/missions")
            assert refused.status_code == 404, refused.text
            assert refused.json() == {"detail": "Colony resource not found"}
            assert refused.headers["cache-control"] == "no-store"
    household(database, case)


@requires_database
def test_colony_detail_trace_and_cancel_answer_foreign_like_missing(database):
    """Own children stay current-plan; foreign IDs answer 404 everywhere and change nothing."""
    async def case(house: Household) -> None:
        missing = uuid.uuid4()
        async with house.signed_in() as api:
            detail_response = await api.get(f"{COLONY}/missions/{house.own_missions['running']}")
            assert detail_response.status_code == 200, detail_response.text
            assert detail_response.headers["cache-control"] == "no-store"
            detail = detail_response.json()
            assert detail["mission"]["id"] == str(house.own_missions["running"])
            assert detail["mission"]["goal"] == "Own fixture mission running with details"
            assert detail["can_cancel"] is True
            assert detail["can_retry"] is False
            assert detail["trace_id"] is None
            assert [item["id"] for item in detail["assignments"]] == [
                str(house.own_assignments["search"]), str(house.own_assignments["verify"])]
            assert detail["dependencies"] == [{
                "assignment_id": str(house.own_assignments["verify"]),
                "needs_id": str(house.own_assignments["search"]),
            }]
            finding, = detail["findings"]
            assert finding["id"] == str(house.own_finding)
            assert finding["assignment_id"] == str(house.own_assignments["search"])
            assert (finding["summary"], finding["source"]) == (
                "Own fixture finding public", "public_search")
            assert {item["id"]: item["status"] for item in detail["proposals"]} == {
                str(house.own_proposal): "proposed"}
            assert str(house.own_assignments["retired"]) not in detail_response.text
            assert "own-fixture-reference-must-not-leak" not in detail_response.text
            assert "own-proposal-argument-must-not-leak" not in detail_response.text
            assert FOREIGN not in detail_response.text

            shadow = await api.get(f"{COLONY}/missions/{house.own_missions['shadow']}")
            assert shadow.status_code == 200, shadow.text
            shadow_body = shadow.json()
            assert shadow_body["mission"]["goal"] is None
            assert shadow_body["can_cancel"] is False
            assert shadow_body["assignments"] == shadow_body["findings"] == []

            trace_response = await api.get(f"{COLONY}/missions/{house.own_missions['running']}/trace")
            assert trace_response.status_code == 200, trace_response.text
            assert trace_response.headers["cache-control"] == "no-store"
            trace = trace_response.json()
            assert trace["mission_id"] == str(house.own_missions["running"])
            assert trace["origin"] is None
            assert [span["id"] for span in trace["spans"]] == [
                f"mission:{house.own_missions['running']}",
                f"assignment:{house.own_assignments['search']}",
                f"attempt:{house.own_assignments['search']}:1",
                f"assignment:{house.own_assignments['verify']}",
                f"attempt:{house.own_assignments['verify']}:1",
            ]
            assert "Own fixture finding public" not in trace_response.text
            assert "Own fixture mission running with details" not in trace_response.text
            assert str(house.own_assignments["retired"]) not in trace_response.text
            assert FOREIGN not in trace_response.text

            shadow_trace = await api.get(
                f"{COLONY}/missions/{house.own_missions['shadow']}/trace")
            assert shadow_trace.status_code == 200, shadow_trace.text
            assert [span["id"] for span in shadow_trace.json()["spans"]] == [
                f"mission:{house.own_missions['shadow']}"]

            for suffix in ("", "/trace"):
                foreign = await api.get(
                    f"{COLONY}/missions/{house.other_missions['running']}{suffix}")
                absent = await api.get(f"{COLONY}/missions/{missing}{suffix}")
                assert foreign.status_code == absent.status_code == 404
                assert foreign.json() == absent.json() == {"detail": "Colony resource not found"}
                assert foreign.status_code != 403
                assert foreign.headers["cache-control"] == absent.headers["cache-control"] == "no-store"
                assert FOREIGN not in foreign.text

            before_foreign = await house.colony_mission_row(house.other_missions["running"])
            foreign_cancel = await api.post(
                f"{COLONY}/missions/{house.other_missions['running']}/cancel")
            missing_cancel = await api.post(f"{COLONY}/missions/{missing}/cancel")
            assert foreign_cancel.status_code == missing_cancel.status_code == 404
            assert foreign_cancel.json() == missing_cancel.json() == {
                "detail": "Colony resource not found"}
            assert foreign_cancel.headers["cache-control"] == (
                missing_cancel.headers["cache-control"]) == "no-store"
            assert await house.colony_mission_row(house.other_missions["running"]) == before_foreign

            candidate = house.own_missions["newest_queued"]
            cancelled = await api.post(f"{COLONY}/missions/{candidate}/cancel")
            assert cancelled.status_code == 200, cancelled.text
            assert cancelled.headers["cache-control"] == "no-store"
            assert cancelled.json()["status"] == "cancelled"
            again = await api.post(f"{COLONY}/missions/{candidate}/cancel")
            assert again.status_code == 200, again.text
            assert again.json() == cancelled.json()
            assert (await house.colony_mission_row(candidate))["status"] == "cancelled"
            assert await house.colony_mission_row(house.other_missions["running"]) == before_foreign

        async with house.signed_in(house.admin_account, role="admin") as api:
            admin_detail = await api.get(f"{COLONY}/missions/{house.admin_missions['running']}")
            assert admin_detail.status_code == 200, admin_detail.text
            assert admin_detail.json()["mission"]["goal"] == "Admin fixture mission running"
            assert admin_detail.json()["trace_id"] is None
            admin_trace = await api.get(
                f"{COLONY}/missions/{house.admin_missions['running']}/trace")
            assert admin_trace.status_code == 200, admin_trace.text
            assert [span["id"] for span in admin_trace.json()["spans"]] == [
                f"mission:{house.admin_missions['running']}",
                f"assignment:{house.admin_assignments['worker']}",
                f"attempt:{house.admin_assignments['worker']}:1",
            ]

            for suffix in ("", "/trace"):
                denied = await api.get(f"{COLONY}/missions/{house.own_missions['running']}{suffix}")
                absent = await api.get(f"{COLONY}/missions/{missing}{suffix}")
                assert denied.status_code == absent.status_code == 404
                assert denied.json() == absent.json() == {"detail": "Colony resource not found"}
                assert denied.status_code != 403
                assert denied.headers["cache-control"] == absent.headers["cache-control"] == "no-store"
            before_own = await house.colony_mission_row(house.own_missions["running"])
            denied_cancel = await api.post(
                f"{COLONY}/missions/{house.own_missions['running']}/cancel")
            missing_cancel = await api.post(f"{COLONY}/missions/{missing}/cancel")
            assert denied_cancel.status_code == missing_cancel.status_code == 404
            assert denied_cancel.json() == missing_cancel.json() == {
                "detail": "Colony resource not found"}
            assert await house.colony_mission_row(house.own_missions["running"]) == before_own

        async with house.signed_in(house.unlinked_admin, role="admin") as api:
            for path in (
                f"{COLONY}/missions/{house.admin_missions['running']}",
                f"{COLONY}/missions/{house.admin_missions['running']}/trace",
            ):
                refused = await api.get(path)
                assert refused.status_code == 404, refused.text
                assert refused.json() == {"detail": "Colony resource not found"}
                assert refused.headers["cache-control"] == "no-store"
            refused_cancel = await api.post(
                f"{COLONY}/missions/{house.admin_missions['running']}/cancel")
            assert refused_cancel.status_code == 404, refused_cancel.text
            assert refused_cancel.json() == {"detail": "Colony resource not found"}
    household(database, case)


# --------------------------------------------------------------------------------------------
# An unauthenticated caller is refused by the existing handling
# --------------------------------------------------------------------------------------------


@requires_database
def test_an_unauthenticated_caller_is_refused_by_the_existing_handling(database):
    """No session, a forged session, the service key and an agent token all stop at 401."""
    async def case(house: Household) -> None:
        async with house.signed_out() as api:
            for path in (f"{ME}/profile", f"{ME}/history", f"{CONSOLE}/accounts",
                         f"{CONSOLE}/session", AGENT, f"{AGENT}/turns"):
                refused = await api.get(path)
                assert refused.status_code == 401, (path, refused.status_code, refused.text)
                assert house.own not in refused.text, path
                assert house.other not in refused.text, path
            assert SIGNED_OUT in (await api.get(f"{ME}/profile")).text

        # A cookie of the right shape that no session backs is refused like no cookie.
        async with house.signed_out(cookies={auth.COOKIE: "a" * 43}) as api:
            forged = await api.get(f"{ME}/profile")
            assert forged.status_code == 401, forged.text

        async with house.signed_out() as api:
            # An agent token opens no console page, and the service key is no session either.
            for credential in (house.limited_token, house.full_token, API_KEY):
                refused = await api.get(f"{ME}/profile",
                                        headers={"Authorization": f"Bearer {credential}"})
                assert refused.status_code == 401, refused.text

        # A console session is not an agent token, and the service key is not one either.
        async with house.signed_in() as api:
            assert (await api.get(AGENT)).status_code == 401
            assert (await api.get(f"{AGENT}/turns")).status_code == 401
            service_key = await api.get(AGENT, headers={"Authorization": f"Bearer {API_KEY}"})
            assert service_key.status_code == 401, service_key.text
    household(database, case)


# --------------------------------------------------------------------------------------------
# An agent token's scope
# --------------------------------------------------------------------------------------------


@requires_database
def test_a_limited_agent_token_reads_only_its_own_owner_metadata(database):
    """One person's log, no deployment state, and a foreign turn that answers like a missing one."""
    async def case(house: Household) -> None:
        limited = {"Authorization": f"Bearer {house.limited_token}"}
        full = {"Authorization": f"Bearer {house.full_token}"}
        async with house.signed_out() as api:
            index = await api.get(AGENT, headers=limited)
            assert index.status_code == 200, index.text
            assert index.json()["access"] == {
                "scope": "limited", "person": house.own, "can_write": False}

            turns = await api.get(f"{AGENT}/turns", params={"limit": 200}, headers=limited)
            assert [turn["id"] for turn in turns.json()["turns"]] == [house.own_trace]
            assert FOREIGN not in turns.text

            foreign = await api.get(f"{AGENT}/turns/{house.other_trace}", headers=limited)
            missing = await api.get(f"{AGENT}/turns/{MISSING_TURN}", headers=limited)
            assert foreign.status_code == 404, foreign.text
            assert foreign.status_code != 403
            assert foreign.json() == missing.json()

            jobs = (await api.get(f"{AGENT}/jobs", headers=limited)).json()["jobs"]
            assert [job["id"] for job in jobs] == [house.own_job]
            runs = (await api.get(f"{AGENT}/watches", headers=limited)).json()["runs"]
            assert [run["watch_id"] for run in runs] == [house.own_watch]

            overview = await api.get(f"{AGENT}/overview", headers=limited)
            assert overview.status_code == 200, overview.text
            assert overview.json()["access"] == {
                "scope": "limited", "person": house.own, "can_write": False}
            assert overview.json()["turns_24h"]["turns"] == 1
            # Deployment-wide state stays with a full token, so the limited answer has none.
            for withheld in ("settings", "channels", "release", "assistant"):
                assert withheld not in overview.json(), withheld
            assert house.other not in overview.text

            # A full token is the household contrast: every owner's log and the deployment state.
            every = await api.get(f"{AGENT}/turns", params={"limit": 200}, headers=full)
            assert {house.own_trace, house.other_trace} <= {
                turn["id"] for turn in every.json()["turns"]}
            household_view = (await api.get(f"{AGENT}/overview", headers=full)).json()
            assert "settings" in household_view and "channels" in household_view
    household(database, case)
