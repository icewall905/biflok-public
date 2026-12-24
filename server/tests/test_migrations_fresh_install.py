"""A brand-new, empty database migrates to the head of the migration history.

Every other database test in this suite runs against a database somebody migrated before the
run, so none of them would notice a fresh install that ends up with no schema at all. This
test asks a disposable server for an empty database, runs the same `alembic upgrade head`
that the `migrate` service in deploy/docker-compose.yml runs on a new volume, and then holds
Postgres to the schema the migration history declares.

The codebase carries no ORM models — its schema is raw SQL in migrations/versions — so the
expected tables and columns are read by replaying the `upgrade()` functions oldest revision
first with alembic's execute recorded, instead of being written down here: a new migration
is covered without touching this file, and an operation the replay does not record fails the
test instead of being passed over.

Offering a server is explicit and local. `BIFLOK_FRESH_INSTALL_URL` names the `postgres`
maintenance database of a disposable server on a loopback address at port 5432, which is the
port `biflok.db.database_url()` builds; tools/fresh_install_db.py starts such a container,
hands the URL to this file and removes the container again. The offered database is only
used to create and drop one randomly named empty database beside it: it is never migrated,
written to or dropped. Without the variable this file skips, like the rest of the database
tests.
"""

import asyncio
from ipaddress import IPv4Address, ip_address
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from alembic import op
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import db

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
FRESH_DATABASE = "bf_t13_fresh_"
# The settings biflok.db.database_url() reads: the ones the migrations connect with.
DB_SETTINGS = ("POSTGRES_USER", "POSTGRES_PASSWORD", "BIFLOK_DB_HOST", "POSTGRES_DB")
# The alembic operations a replay records. The two constraint calls only rewrite a check, so
# they cannot add or remove a table or a column; any other operation has to be taught here.
RECORDED_CALLS = ("execute", "create_check_constraint", "drop_constraint")
CONSTRAINT_WORDS = {"constraint", "primary", "unique", "foreign", "check", "exclude", "like"}

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def is_disposable_address(host: str | None) -> bool:
    try:
        address = ip_address(host or "")
    except ValueError:
        return False
    return isinstance(address, IPv4Address) and IPv4Address("127.0.0.5") <= address <= IPv4Address("127.0.0.59")


def maintenance_url(offered: str) -> URL:
    """The offered URL with the asyncpg driver, checked to be a disposable local server.

    A fresh install can only be published on port 5432, because the migrations take their
    address from biflok.db.database_url(), which reads a host but no port. And the test
    creates its own empty database beside the offered one, so the URL must name the
    `postgres` maintenance database rather than the household's database.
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
        f"{OFFERED} must name a disposable PostgreSQL server: " + ", ".join(complaints)
        + "."
    )
    return url.set(drivername="postgresql+asyncpg")


def script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(SERVER / "alembic.ini")))


def head_revisions() -> list[str]:
    return script_directory().get_heads()


def split_top_level(text_of: str) -> list[str]:
    """The comma-separated parts of a SQL list, ignoring commas inside quotes or brackets."""
    parts, depth, quote, start = [], 0, None, 0
    for at, character in enumerate(text_of):
        if quote is not None:
            if character == quote:
                quote = None
        elif character in "'\"":
            quote = character
        elif character in "([":
            depth += 1
        elif character in ")]":
            depth -= 1
        elif character == "," and depth == 0:
            parts.append(text_of[start:at])
            start = at + 1
    parts.append(text_of[start:])
    return [part for part in (part.strip() for part in parts) if part]


def bracketed(sql: str, opened: int) -> tuple[str, int]:
    """The text between the bracket at `opened` and its match, and the index after it."""
    depth, quote = 0, None
    for at in range(opened, len(sql)):
        character = sql[at]
        if quote is not None:
            if character == quote:
                quote = None
        elif character in "'\"":
            quote = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0:
                return sql[opened + 1:at], at + 1
    raise AssertionError(f"unbalanced brackets in {sql[:80]!r}")


def column_names(declaration: str) -> set[str]:
    """The columns of one CREATE TABLE body: the table-wide constraints are not columns."""
    names = set()
    for item in split_top_level(declaration):
        first = re.match(r'"?([A-Za-z_][\w$]*)"?', item)
        if first is None or first.group(1).lower() in CONSTRAINT_WORDS:
            continue
        names.add(first.group(1))
    return names


def alter_table(table: str, actions: str, tables: dict[str, set[str]]) -> None:
    """Apply the column changes of one ALTER TABLE; a constraint or a type keeps every name."""
    for action in split_top_level(actions):
        words = [word.upper() for word in action.split()]
        verb, rest = words[0], words[1:]
        if verb == "ADD":
            if rest[:1] == ["COLUMN"]:
                rest = rest[1:]
            if rest[:1] == ["IF"] and rest[1:2] == ["NOT"]:
                rest = rest[3:]
            if rest[:1] == ["CONSTRAINT"]:
                continue
            tables[table].add(rest[0].strip('"').lower())
        elif verb == "DROP":
            if rest[:1] == ["COLUMN"]:
                rest = rest[1:]
            if rest[:1] == ["IF"] and rest[1:2] == ["EXISTS"]:
                rest = rest[2:]
            if rest[:1] == ["CONSTRAINT"]:
                continue
            tables[table].discard(rest[0].strip('"').lower())
        elif verb == "RENAME":
            if rest[:1] == ["COLUMN"]:
                tables[table].discard(rest[1].strip('"').lower())
                tables[table].add(rest[3].strip('"').lower())
            elif rest[:1] == ["TO"]:
                tables[rest[1].strip('"').lower()] = tables.pop(table)
        elif verb in {"ALTER", "SET", "RESET", "OWNER", "VALIDATE", "ENABLE", "DISABLE", "INHERIT", "NO"}:
            continue  # a type, a default or a nullability: the column keeps its name
        else:
            raise AssertionError(f"unreadable ALTER TABLE {table} action {action!r}")


def apply_sql(sql: str, tables: dict[str, set[str]], extensions: set[str]) -> None:
    """Read one migration statement into the schema it declares."""
    statement = re.compile(r"CREATE\s+TABLE|ALTER\s+TABLE|DROP\s+TABLE|CREATE\s+EXTENSION", re.IGNORECASE)
    position = 0
    while found := statement.search(sql, position):
        kind = " ".join(found.group(0).upper().split())
        if kind == "CREATE TABLE":
            opened = re.compile(
                r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?([A-Za-z_]\w*)\"?\s*\(", re.IGNORECASE,
            ).match(sql, found.start())
            if opened is None:
                raise AssertionError(f"unreadable CREATE TABLE in {sql[found.start():found.start() + 80]!r}")
            declaration, position = bracketed(sql, opened.end() - 1)
            tables[opened.group(1)] = column_names(declaration)
        elif kind == "ALTER TABLE":
            altered = re.compile(
                r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?\"?([A-Za-z_]\w*)\"?\s+([^;]*)",
                re.IGNORECASE,
            ).match(sql, found.start())
            if altered is None or altered.group(1) not in tables:
                raise AssertionError(f"ALTER TABLE for a table no migration created: {sql[found.start():][:80]!r}")
            alter_table(altered.group(1), altered.group(2), tables)
            position = altered.end()
        elif kind == "DROP TABLE":
            dropped = re.compile(
                r"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?([^;]*?)(?:\s+CASCADE)?(?=$|;)", re.IGNORECASE,
            ).match(sql, found.start())
            if dropped is None:
                raise AssertionError(f"unreadable DROP TABLE in {sql[found.start():found.start() + 80]!r}")
            for name in dropped.group(1).split(","):
                tables.pop(name.strip().strip('"'), None)
            position = dropped.end()
        else:
            created = re.compile(
                r"CREATE\s+EXTENSION\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?([A-Za-z_]\w*)\"?", re.IGNORECASE,
            ).match(sql, found.start())
            if created is None:
                raise AssertionError(f"unreadable CREATE EXTENSION in {sql[found.start():]!r}")
            extensions.add(created.group(1))
            position = created.end()


def record_upgrades() -> list[tuple[str, str]]:
    """Every statement the upgrade path of the whole history hands to alembic, in order.

    Each `upgrade()` is replayed with alembic's execute and constraint hooks replaced by
    recorders, so the statements are the ones the migrations really issue — including those a
    revision passes through a local helper — and nothing touches a database. A revision that
    reaches for an operation this test does not record fails here, naming the revision: a
    schema read out of a half-understood history would be worth less than nothing.
    """
    revisions = list(reversed(list(script_directory().walk_revisions())))
    for revision, earlier in zip(revisions[1:], revisions[:-1]):
        assert revision.down_revision == earlier.revision, (
            f"the migration history is not a single line at {revision.revision} (down_revision "
            f"{revision.down_revision!r}, following {earlier.revision}): this test replays the history in "
            f"revision order and has to be taught how to order a branch or a merge")
    recorded: list[tuple[str, str]] = []

    def execute(sql):
        assert isinstance(sql, str), f"{revision.revision} executes {sql!r}, which this test cannot read"
        recorded.append(("execute", sql))

    def constraint(*arguments, **keywords):
        # A check constraint is not a table or a column: there is nothing here to read.
        recorded.append(("constraint", repr((arguments, keywords))))

    original = {name: getattr(op, name) for name in RECORDED_CALLS}
    for name in RECORDED_CALLS:
        setattr(op, name, execute if name == "execute" else constraint)
    try:
        for revision in revisions:
            try:
                revision.module.upgrade()
            except Exception as error:  # noqa: BLE001 - the message is the point
                raise AssertionError(
                    f"{revision.revision} could not be replayed without a database: {error!r}. It probably "
                    f"uses an alembic operation this test does not record ({', '.join(RECORDED_CALLS)}), "
                    f"which has to be taught here before a fresh install can be checked") from error
    finally:
        for name, call in original.items():
            setattr(op, name, call)
    return recorded


def declared_schema() -> tuple[dict[str, set[str]], set[str]]:
    """The tables, their columns and the extensions the migration history declares."""
    tables: dict[str, set[str]] = {}
    extensions: set[str] = set()
    for kind, sql in record_upgrades():
        if kind == "execute":
            apply_sql(sql, tables, extensions)
    return tables, extensions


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
    assert re.fullmatch(r"bf_t13_fresh_[0-9a-f]{12}", name), f"unexpected database name {name!r}"
    # template0 holds no user objects at all, so the new database is empty rather than
    # "empty except for what a previous run left in template1".
    asyncio.run(admin_call(url, (f'CREATE DATABASE "{name}" TEMPLATE template0', None)))


def drop_database(url: URL, name: str) -> None:
    # WITH (FORCE) is PostgreSQL 13 and newer, as the image in deploy/ is.
    remaining = asyncio.run(admin_call(
        url,
        (f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', None),
        ("SELECT count(*) FROM pg_database WHERE datname = :name", {"name": name}),
    ))
    assert remaining[-1] == 0, f"the disposable database {name} was not removed"


def alembic_upgrade(url: URL, database: str) -> subprocess.CompletedProcess:
    """`alembic upgrade head` against one database, as the deploy's migrate service runs it.

    The child gets the database settings and nothing else, so a migration run cannot see a
    model endpoint, a provider key or any other application setting.
    """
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


async def read_schema(url: URL) -> dict:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            tables = {row[0] for row in await connection.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
            return {
                "versions": [row[0] for row in await connection.execute(text(
                    "SELECT version_num FROM alembic_version"))],
                "tables": tables,
                "columns": {
                    table: {row[0] for row in await connection.execute(text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :table"), {"table": table})}
                    for table in tables
                },
                "extensions": {row[0] for row in await connection.execute(text(
                    "SELECT extname FROM pg_extension"))},
                "indexes": {row[0]: row[1] for row in await connection.execute(text(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'"))},
                "constraints": {row[0]: row[1] for row in await connection.execute(text(
                    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE connamespace = 'public'::regnamespace"))},
            }
    finally:
        await engine.dispose()


async def app_reads(url: URL) -> dict:
    """The app's own reads, run against the freshly migrated schema."""
    engine = create_async_engine(url)
    try:
        return {
            "config": await db.recent_config(engine),
            "active": await db.active_config(engine),
            "routing": await db.routing_revision(engine, None),
            "traces": await db.traces(engine, 10, 10 ** 9),
            "trace": await db.trace_detail(engine, 1, include_messages=False),
        }
    finally:
        await engine.dispose()


@pytest.mark.parametrize("offered", [
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@db.example.invalid:5432/postgres",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/biflok",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:6543/postgres",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/biflok_tool_test",
    "postgresql+asyncpg://fixture@127.0.0.5:5432/postgres",
    "sqlite+aiosqlite:///tmp/biflok.sqlite",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/postgres?host=placeholder-not-a-secret",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.1:5432/postgres",
    "placeholder-not-a-secret",
])
def test_only_a_disposable_local_maintenance_database_is_accepted(offered):
    with pytest.raises(AssertionError) as refused:
        maintenance_url(offered)
    assert OFFERED in str(refused.value)
    # The URL is named back in the failure, but never with its password in it.
    assert "placeholder-not-a-secret" not in str(refused.value)


def test_the_history_has_one_head_and_declares_the_schema_of_a_fresh_install():
    heads = head_revisions()
    assert len(heads) == 1, f"the migration directory has more than one head: {heads}"
    tables, extensions = declared_schema()
    assert len(tables) > 20, f"the migrations declare only {sorted(tables)}"
    assert all(columns for columns in tables.values()), "a declared table has no columns"
    assert extensions, "the migrations declare no extension"


@requires_database
def test_an_empty_database_migrates_to_the_single_head_and_upgrading_again_changes_nothing():
    server = maintenance_url(os.environ[OFFERED])
    name = FRESH_DATABASE + uuid.uuid4().hex[:12]
    create_empty_database(server, name)
    try:
        fresh = server.set(database=name)
        first = alembic_upgrade(server, name)
        assert first.returncode == 0, (
            f"alembic upgrade head failed on an empty database ({name}):\n{first.stdout}\n{first.stderr}")
        installed = asyncio.run(read_schema(fresh))

        heads = head_revisions()
        assert len(heads) == 1, f"the migration directory has more than one head: {heads}"
        assert installed["versions"] == [heads[0]], f"head is {installed['versions']}, expected {heads}"

        tables, extensions = declared_schema()
        assert installed["tables"] == tables.keys() | {"alembic_version"}, (
            f"tables missing: {sorted(tables.keys() - installed['tables'])}, "
            f"unexpected: {sorted(installed['tables'] - tables.keys() - {'alembic_version'})}")
        for table, columns in tables.items():
            assert installed["columns"][table] == columns, (
                f"{table}: missing {sorted(columns - installed['columns'][table])}, "
                f"unexpected {sorted(installed['columns'][table] - columns)}")
        assert extensions <= installed["extensions"], (
            f"extensions missing: {sorted(extensions - installed['extensions'])}")
        assert installed["indexes"] and installed["constraints"]

        reads = asyncio.run(app_reads(fresh))
        assert reads["config"] and reads["active"]["assistant_name"] == "Biflok"
        assert reads["active"]["system_prompt"].startswith("You are Biflok,")
        assert reads["routing"] is None and reads["traces"] == [] and reads["trace"] is None

        # Nothing is left to apply: the second upgrade runs, applies no revision and leaves
        # the schema exactly as it found it.
        second = alembic_upgrade(server, name)
        assert second.returncode == 0, (
            f"the second alembic upgrade head failed on a migrated database:\n{second.stdout}\n{second.stderr}")
        assert "Running upgrade" not in second.stdout + second.stderr, second.stdout + second.stderr
        assert asyncio.run(read_schema(fresh)) == installed, "a second upgrade head changed the schema"
    finally:
        drop_database(server, name)
