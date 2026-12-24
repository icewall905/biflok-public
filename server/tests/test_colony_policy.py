"""The SOL-14 permission isolation matrix at the pure colony policy boundary.

``biflok/colony/policy.py`` is the one place a colony decision is made before any SQL, route
or provider call: ``may_admit`` turns a freshly resolved principal into an admission decision,
``may_access`` adds exact owner equality, and ``provider_allows`` decides whether one
classified field may reach one classified endpoint. This module holds each of those to the
matrix SOL-14 writes down.

* Identity: a verified, linked adult console principal is admitted, and so is the same
  principal with a restrictive or a permissive tool-rule set, because colony admission follows
  ownership rather than a tool permission. A basic and an admin console account get the same
  access to their own missions, and neither reaches the other's. Children, guests, recognized,
  probable and sticky identities, shared principals, unknown principals and verified non-console
  principals (agent, device, Matrix, console lab, API-token labels) are refused, as are ``None``
  and an empty person key. A revoked or disabled console mapping resolves to no principal at
  all, which is checked against the real ``identity.console_account`` below.
* Provider: every one of the three data classes against every one of the three provider
  classes, the two permitted pairings and no other, every pairing of an unclassified label with
  a classified one in either position, and endpoint, hostname and model strings, which are never
  an approval.

``evidence_message`` is not exercised here: SOL-14 gives its cases to SW-T24 in
``tests/test_colony_evidence_policy.py``, and two owners for one boundary would only duplicate
that work.

What is not here: owner-scoped SQL, list and stream filtering, the shared 404 shape for missing
and inaccessible ids, and every route-level check. SOL-14 defers those to the SOL-19/SOL-20
product and trace routes, which do not exist yet, so this file records the deferral rather than
offering a test that would always skip.

The ``console_account`` cases at the end need a real PostgreSQL, because the module checks the
mapping row, the person's ``enabled`` flag, the identity kind and its trust in SQL. They use the
sanctioned disposable runner and skip cleanly without it:

    cd server && uv run --offline --with pytest --with pytest-asyncio \\
        python ../tools/fresh_install_db.py -- -q tests/test_colony_policy.py

The household in them is invented: ``fixture-policy-*`` people and ``fixture-account-*`` console
accounts. No production database, Home Assistant instance or device is read or written.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields, replace
from ipaddress import IPv4Address, ip_address
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from types import SimpleNamespace
from typing import Any, Iterator, cast, get_args

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from biflok import identity
from biflok.colony.policy import (
    DataClass,
    ProviderClass,
    may_access,
    may_admit,
    provider_allows,
)
from biflok.identity import Principal

OWNER = "fixture-policy-owner"
BASIC_OWNER = "fixture-policy-basic"
ADMIN_OWNER = "fixture-policy-admin"
NEIGHBOUR = "fixture-policy-neighbour"


def console_principal(**changes: Any) -> Principal:
    """The admitted principal of the matrix; a case changes only the field it is about."""
    values: dict[str, Any] = {
        "person_key": OWNER,
        "trust": "verified",
        "source": "console_user",
        "kind": "adult",
    }
    values.update(changes)
    return Principal(**values)


# --------------------------------------------------------------------------------------------
# What may_admit admits
# --------------------------------------------------------------------------------------------

ADMITTED = (
    pytest.param(Principal(OWNER, "verified", "console_user", kind="adult"), id="linked-adult"),
    pytest.param(
        Principal(BASIC_OWNER, "verified", "console_user", kind="adult"), id="basic-console-account",
    ),
    pytest.param(
        Principal(ADMIN_OWNER, "verified", "console_user", kind="adult"), id="admin-console-account",
    ),
    pytest.param(
        console_principal(permissions={"verified": {
            "memory": False, "schedule": False, "device_writes": False,
        }}),
        id="adult-with-restrictive-tool-rules",
    ),
    pytest.param(
        console_principal(permissions={"verified": {
            "memory": True, "schedule": True, "device_writes": True,
        }}),
        id="adult-with-permissive-tool-rules",
    ),
)


@pytest.mark.parametrize("principal", ADMITTED)
def test_a_verified_linked_adult_console_principal_is_admitted(principal: Principal):
    assert may_admit(principal) is True
    assert may_access(principal, owner_key=principal.person_key) is True


def test_a_basic_and_an_admin_console_account_are_the_same_principal_for_the_policy():
    """The console role is in `local_users`, which this boundary never sees.

    Nothing is left for a role to change: the two accounts differ in the owner key and in
    nothing else, so no branch can hand an administrator another person's mission.
    """
    basic = Principal(BASIC_OWNER, "verified", "console_user", kind="adult")
    admin = Principal(ADMIN_OWNER, "verified", "console_user", kind="adult")
    assert replace(basic, person_key=ADMIN_OWNER) == admin
    assert may_admit(basic) is True
    assert may_admit(admin) is True
    assert may_access(basic, owner_key=BASIC_OWNER) is True
    assert may_access(admin, owner_key=ADMIN_OWNER) is True


def test_the_admission_decision_has_no_console_role_to_read():
    names = {field.name for field in fields(Principal)}
    assert "role" not in names
    assert "admin" not in names
    for attribute in ("role", "roles", "is_admin", "admin"):
        assert not hasattr(Principal(ADMIN_OWNER, "verified", "console_user", kind="adult"), attribute)


def test_a_console_admin_gets_no_access_to_another_persons_mission():
    basic = Principal(BASIC_OWNER, "verified", "console_user", kind="adult")
    admin = Principal(ADMIN_OWNER, "verified", "console_user", kind="adult")
    assert may_access(admin, owner_key=BASIC_OWNER) is False
    assert may_access(basic, owner_key=ADMIN_OWNER) is False
    # The same admin is admitted for its own key, so the refusal is the owner comparison.
    assert may_access(admin, owner_key=ADMIN_OWNER) is True


def test_tool_rules_do_not_admit_a_principal_the_identity_gate_refuses():
    """A rule set is a permission to run a tool later, never an identity of its own."""
    rules = {"verified": {"memory": True, "schedule": True, "device_writes": True}}
    for principal in (
        Principal(OWNER, "recognized", "matrix", kind="adult", permissions=rules),
        Principal(OWNER, "verified", "ha_user", kind="adult", permissions=rules),
        Principal(OWNER, "verified", "console_user", kind="child", permissions=rules),
        Principal(OWNER, "verified", "console_user", kind="adult", permissions=rules, shared=True),
    ):
        assert may_admit(principal) is False, principal


# --------------------------------------------------------------------------------------------
# What may_admit and may_access refuse
# --------------------------------------------------------------------------------------------

REFUSED: tuple[Any, ...] = (
    pytest.param(None, id="no-principal"),
    pytest.param(console_principal(person_key=""), id="empty-person-key"),
    pytest.param(console_principal(person_key=None), id="no-person-key"),
    pytest.param(Principal(None, "unknown", "none", ("no mapped identity",)), id="unknown-principal"),
    pytest.param(Principal(None, "household", "satellite", shared=True), id="shared-household-satellite"),
    pytest.param(console_principal(kind="child"), id="child"),
    pytest.param(console_principal(kind="guest"), id="guest"),
    pytest.param(console_principal(kind=None), id="no-kind"),
    pytest.param(console_principal(kind="Adult"), id="kind-capitalised"),
    pytest.param(console_principal(trust="recognized"), id="recognized-trust"),
    pytest.param(console_principal(trust="probable"), id="probable-trust"),
    pytest.param(console_principal(trust="household"), id="household-trust"),
    pytest.param(console_principal(trust="unknown"), id="unknown-trust"),
    pytest.param(Principal(OWNER, "recognized", "speaker_id", kind="adult"), id="recognized-voice"),
    pytest.param(Principal(OWNER, "probable", "speaker_id", kind="adult"), id="probable-voice"),
    pytest.param(console_principal(trust="probable", sticky=True), id="sticky-probable"),
    pytest.param(console_principal(sticky=True), id="sticky-verified"),
    pytest.param(console_principal(shared=True), id="shared-console"),
    pytest.param(console_principal(shared=True, sticky=True), id="shared-and-sticky"),
    pytest.param(Principal(OWNER, "verified", "ha_user", kind="adult"), id="ha-user"),
    pytest.param(Principal(OWNER, "verified", "matrix", kind="adult"), id="matrix-link"),
    pytest.param(identity.matrix_allowlist_principal("@fixture:matrix.test"), id="matrix-allowlist"),
    pytest.param(Principal(OWNER, "verified", "console_lab", kind="adult"), id="console-lab"),
    pytest.param(Principal(OWNER, "verified", "agent", kind="adult"), id="agent-token"),
    pytest.param(Principal(OWNER, "verified", "device", kind="adult"), id="device"),
    pytest.param(Principal(OWNER, "recognized", "device", kind="adult"), id="recognized-device"),
    # The merged token paths build no colony principal of their own, so these two labels are
    # synthetic names for "an account or agent credential that is not a console session". The
    # gate is an allow-list, so an unlisted label is refused whatever it is called.
    pytest.param(Principal(OWNER, "verified", "api_token", kind="adult"), id="api-token"),
    pytest.param(Principal(OWNER, "verified", "agent_token", kind="adult"), id="agent-token-label"),
    pytest.param(Principal(OWNER, "verified", "", kind="adult"), id="empty-source"),
    pytest.param(Principal(OWNER, "verified", "CONSOLE_USER", kind="adult"), id="source-capitalised"),
)


@pytest.mark.parametrize("principal", REFUSED)
def test_may_admit_refuses_every_other_identity(principal: Principal | None):
    assert may_admit(principal) is False


@pytest.mark.parametrize("principal", REFUSED)
def test_may_access_refuses_every_other_identity_even_for_its_own_key(principal: Principal | None):
    assert may_access(principal, owner_key=OWNER) is False
    key = principal.person_key if principal is not None else None
    if key:
        assert may_access(principal, owner_key=key) is False


WRONG_OWNERS: tuple[Any, ...] = (
    pytest.param(NEIGHBOUR, id="another-owner"),
    pytest.param("", id="empty"),
    pytest.param(" ", id="space"),
    pytest.param(OWNER[:-1], id="prefix"),
    pytest.param(OWNER + "x", id="suffix"),
    pytest.param(OWNER.upper(), id="upper-case"),
    pytest.param(OWNER + " ", id="trailing-space"),
    pytest.param(" " + OWNER, id="leading-space"),
    pytest.param(f"{OWNER}/{OWNER}", id="repeated"),
    pytest.param("household", id="household"),
)


@pytest.mark.parametrize("owner_key", WRONG_OWNERS)
def test_may_access_refuses_an_owner_that_is_not_exactly_the_person_key(owner_key: str):
    principal = console_principal()
    assert may_access(principal, owner_key=owner_key) is False
    # The same principal is admitted for its own key, so each case is the key comparison.
    assert may_access(principal, owner_key=OWNER) is True


def test_the_owner_key_has_to_be_named():
    """`may_access(principal, owner_key=...)` cannot be called with the owner in a position."""
    with pytest.raises(TypeError):
        may_access(console_principal(), OWNER)  # type: ignore[misc]


# --------------------------------------------------------------------------------------------
# The provider and data class matrix
# --------------------------------------------------------------------------------------------

DATA_CLASSES: tuple[DataClass, ...] = ("public", "owner_private", "restricted")
PROVIDER_CLASSES: tuple[ProviderClass, ...] = ("unapproved", "local_approved", "public_only_approved")

# SOL-14 permits public input and nothing else, and only on an endpoint a deployment has
# explicitly approved. Written out rather than computed, so the expectation is the spec and
# not a second copy of the implementation.
ALLOWED_PAIRS = frozenset({("public", "local_approved"), ("public", "public_only_approved")})

# Labels a classification is never allowed to be spelled like: a stray space or case, a
# near-miss, a tool or source name, or the other axis' own labels.
UNCLASSIFIED_DATA = (
    "", "unknown", "unclassified", "PUBLIC", "Public", " public", "public ", "owner-private",
    "owner_private ", "restricted ", "public_search", "evidence", "local_approved",
    "public_only_approved", "unapproved",
)
UNCLASSIFIED_PROVIDERS = (
    "", "unknown", "unclassified", "approved", "trusted", "allowlisted", "local-approved",
    "LOCAL_APPROVED", "Local_Approved", " local_approved", "local_approved ",
    "public_only-approved", "public_only_approved_endpoint", "public", "owner_private",
    "restricted",
)

# An endpoint, hostname or model name is never an approval, however trusted it looks.
ENDPOINT_LOOKALIKES = (
    "http://127.0.0.1:8080/v1",
    "https://inference.example.test/v1",
    "https://model.test/v1/chat/completions",
    "inference.example.test",
    "127.0.0.1",
    "unix:/run/fixture.sock",
    "fixture-model",
    "fixture-model:latest",
    "local",
)


@pytest.mark.parametrize("data_class", DATA_CLASSES)
@pytest.mark.parametrize("provider_class", PROVIDER_CLASSES)
def test_the_provider_matrix_permits_only_public_input_on_an_approved_endpoint(
    data_class: DataClass, provider_class: ProviderClass,
):
    expected = (data_class, provider_class) in ALLOWED_PAIRS
    assert provider_allows(data_class, provider_class) is expected, (data_class, provider_class)


def test_the_matrix_is_complete_and_permits_exactly_two_pairings():
    pairings = [(data_class, provider_class)
                for data_class in DATA_CLASSES for provider_class in PROVIDER_CLASSES]
    assert len(pairings) == len(set(pairings)) == 9
    assert {pair for pair in pairings if provider_allows(*pair)} == {
        ("public", "local_approved"), ("public", "public_only_approved"),
    }
    assert {data for data, provider in pairings if provider_allows(data, provider)} == {"public"}


@pytest.mark.parametrize("data_class", UNCLASSIFIED_DATA, ids=repr)
def test_an_unclassified_data_class_is_refused_with_every_provider_class(data_class: str):
    for provider_class in PROVIDER_CLASSES + UNCLASSIFIED_PROVIDERS:
        assert provider_allows(
            cast(Any, data_class), cast(Any, provider_class),
        ) is False, (data_class, provider_class)


@pytest.mark.parametrize("provider_class", UNCLASSIFIED_PROVIDERS, ids=repr)
def test_an_unclassified_provider_class_is_refused_with_every_data_class(provider_class: str):
    for data_class in DATA_CLASSES + UNCLASSIFIED_DATA:
        assert provider_allows(
            cast(Any, data_class), cast(Any, provider_class),
        ) is False, (data_class, provider_class)


def test_an_endpoint_hostname_or_model_is_never_an_approval():
    for lookalike in ENDPOINT_LOOKALIKES:
        assert lookalike not in get_args(ProviderClass)
        destination = cast(Any, lookalike)
        for data_class in DATA_CLASSES + UNCLASSIFIED_DATA:
            assert provider_allows(
                cast(Any, data_class), destination,
            ) is False, (data_class, lookalike)
            # Nor is it a data class: neither position accepts a destination for a label.
            assert provider_allows(
                destination, cast(Any, data_class),
            ) is False, (lookalike, data_class)
        assert provider_allows(destination, "local_approved") is False, lookalike


def test_the_classification_literals_are_the_closed_sets_sol_14_names():
    data_classes = set(get_args(DataClass))
    provider_classes = set(get_args(ProviderClass))
    assert data_classes == {"public", "owner_private", "restricted"}
    assert provider_classes == {"unapproved", "local_approved", "public_only_approved"}
    assert len(data_classes) == 3 and len(provider_classes) == 3
    # The two axes are disjoint, so no label can be read as both a field and an endpoint.
    assert not data_classes & provider_classes
    # `unapproved` is the failing classification an unclassified endpoint is kept in.
    assert provider_allows("public", "unapproved") is False


# --------------------------------------------------------------------------------------------
# The console mapping, resolved by `identity.console_account` against a disposable PostgreSQL
# --------------------------------------------------------------------------------------------

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE = "bf_t23_policy_"
DATABASE_NAME = re.compile(r"bf_t23_policy_[0-9a-f]{12}")
# The settings biflok.db.database_url() reads: the ones the migrations connect with.
DB_SETTINGS = ("POSTGRES_USER", "POSTGRES_PASSWORD", "BIFLOK_DB_HOST", "POSTGRES_DB")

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
    """A disposable database at head, empty but for the synthetic people a case writes."""
    if os.getenv(OFFERED) is None:
        pytest.skip(f"set {OFFERED} to a disposable PostgreSQL server "
                    "(tools/fresh_install_db.py offers one)")
    server = database_url(os.environ[OFFERED])
    name = DATABASE + uuid.uuid4().hex[:12]
    create_empty_database(server, name)
    try:
        applied = alembic_upgrade(server, name)
        assert applied.returncode == 0, (
            f"alembic upgrade head failed on the policy database ({name}):\n"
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


@dataclass(frozen=True)
class Mapping:
    """One synthetic console mapping and the decision it must reach.

    ``outcome`` is what the policy boundary must answer for the principal the query returns:
    ``admitted`` for a current, enabled, verified console mapping of an adult, ``refused`` for a
    mapping that resolves but names someone the first candidate excludes, and ``unresolved``
    for a mapping the query must not return at all.
    """

    label: str
    kind: str = "adult"
    enabled: bool = True
    identity_kind: str = "console_user"
    trust: str = "verified"
    revoke: bool = False
    unlinked: bool = False
    outcome: str = "admitted"


MAPPINGS = (
    Mapping("linked-basic"),
    Mapping("linked-admin"),
    Mapping("linked-child", kind="child", outcome="refused"),
    Mapping("linked-guest", kind="guest", outcome="refused"),
    Mapping("disabled-adult", enabled=False, outcome="unresolved"),
    Mapping("revoked-mapping", revoke=True, outcome="unresolved"),
    Mapping("default-trust", trust="default", outcome="unresolved"),
    Mapping("recognized-trust", trust="recognized", outcome="unresolved"),
    Mapping("matrix-not-console", identity_kind="matrix", outcome="unresolved"),
    Mapping("unlinked-account", unlinked=True, outcome="unresolved"),
)


async def write_mapping(
    engine: AsyncEngine, *, person: str, account: str, kind: str = "adult",
    enabled: bool = True, identity_kind: str = "console_user", trust: str = "verified",
) -> None:
    """Write one synthetic person and one identity row, the way the registry does."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, enabled)
            VALUES (:person, 'Fixture policy person', :kind, :enabled)
        """), {"person": person, "kind": kind, "enabled": enabled})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:person, :kind, :account, :trust)
        """), {"person": person, "kind": identity_kind, "account": account, "trust": trust})


@pytest.mark.parametrize("mapping", MAPPINGS, ids=lambda mapping: mapping.label)
def test_a_console_mapping_resolves_only_while_it_is_current_verified_and_enabled(
    database: URL, mapping: Mapping,
):
    person = f"fixture-policy-{mapping.label}"
    account = f"fixture-account-{mapping.label}"
    assert re.fullmatch(r"fixture-policy-[a-z0-9-]{1,40}", person)

    async def case(engine: AsyncEngine) -> None:
        state = SimpleNamespace(db=engine)
        if mapping.unlinked:
            # No row at all: the username was never linked to anybody.
            assert await identity.console_account(state, account) is None
            return
        await write_mapping(
            engine, person=person, account=account, kind=mapping.kind,
            enabled=mapping.enabled, identity_kind=mapping.identity_kind, trust=mapping.trust,
        )
        resolved = await identity.console_account(state, account)
        if mapping.revoke:
            # A mapping that answered a moment ago, revoked in the registry, answers nothing now.
            assert resolved is not None
            assert may_admit(resolved) is True
            async with engine.begin() as connection:
                await connection.execute(text(
                    "DELETE FROM person_identities WHERE kind = :kind AND value = :account"),
                    {"kind": mapping.identity_kind, "account": account})
            assert await identity.console_account(state, account) is None
            assert may_admit(None) is False
            assert may_access(None, owner_key=person) is False
            return
        if mapping.outcome == "unresolved":
            assert resolved is None, mapping
            assert may_admit(resolved) is False
            assert may_access(resolved, owner_key=person) is False
            return
        assert resolved is not None, mapping
        assert resolved.person_key == person
        assert (resolved.source, resolved.trust) == ("console_user", "verified")
        assert resolved.kind == mapping.kind
        assert resolved.shared is False and resolved.sticky is False
        if mapping.outcome == "admitted":
            assert may_admit(resolved) is True
            assert may_access(resolved, owner_key=person) is True
            assert may_access(resolved, owner_key=NEIGHBOUR) is False
        else:
            assert may_admit(resolved) is False
            assert may_access(resolved, owner_key=person) is False

    scenario(database, case)


def test_two_linked_console_accounts_reach_their_own_missions_only(database: URL):
    """The basic and the admin account of a synthetic household, both resolved for real."""
    people = {"basic": "fixture-policy-pair-basic", "admin": "fixture-policy-pair-admin"}
    accounts = {"basic": "fixture-account-pair-basic", "admin": "fixture-account-pair-admin"}

    async def case(engine: AsyncEngine) -> None:
        for role, person in people.items():
            await write_mapping(engine, person=person, account=accounts[role])
        principals = {
            role: await identity.console_account(SimpleNamespace(db=engine), account)
            for role, account in accounts.items()
        }
        basic, admin = principals["basic"], principals["admin"]
        assert basic is not None and admin is not None
        assert basic.person_key == people["basic"]
        assert admin.person_key == people["admin"]
        assert may_admit(basic) is True
        assert may_admit(admin) is True
        assert may_access(basic, owner_key=people["basic"]) is True
        assert may_access(admin, owner_key=people["admin"]) is True
        assert may_access(admin, owner_key=people["basic"]) is False
        assert may_access(basic, owner_key=people["admin"]) is False
        assert may_access(basic, owner_key=NEIGHBOUR) is False

    scenario(database, case)
