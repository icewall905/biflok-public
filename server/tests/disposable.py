"""What a test on the shared disposable database needs to itself, so leftovers cannot fail it.

A run that was killed leaves accounts, people and schedules behind in that database, and the
next run meets them.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
import os
import secrets
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth
from biflok.db import database_url

SERVER = Path(__file__).resolve().parents[1]


@asynccontextmanager
async def console_admin() -> AsyncIterator[dict[str, str]]:
    """The sign-in of an administrator of this test's own.

    ``BIFLOK_ADMIN_PASSWORD`` only counts on a database without an administrator, so it is
    not the password of one that an earlier run created.
    """
    login = {"username": f"admin-fixture-{uuid4().hex[:8]}", "password": secrets.token_urlsafe(24)}
    engine = create_async_engine(database_url())
    try:
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role) VALUES (:username, :hash, 'admin')
            """), {"username": login["username"], "hash": auth.passwords.hash(login["password"])})
        try:
            yield login
        finally:
            async with engine.begin() as connection:
                for statement in ("DELETE FROM jobs WHERE owner = :username",
                                  "DELETE FROM admin_sessions WHERE username = :username",
                                  "DELETE FROM local_users WHERE username = :username"):
                    await connection.execute(text(statement), {"username": login["username"]})
    finally:
        await engine.dispose()


def _administer(statement: str) -> None:
    async def run() -> None:
        with patch.dict(os.environ, {"POSTGRES_DB": "postgres"}):
            engine = create_async_engine(database_url(), isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as connection:
                await connection.execute(text(statement))
        finally:
            await engine.dispose()

    asyncio.run(run())


@contextmanager
def scratch_database() -> Iterator[None]:
    """An empty database at the newest schema, in ``POSTGRES_DB`` until the block ends.

    For tests that migrate far down and up again: on the shared database that throws away the
    rows of every other test, and fails on rows the old schema cannot hold.
    """
    name = f"bf_scratch_{uuid4().hex[:12]}"
    _administer(f'CREATE DATABASE "{name}"')
    try:
        with patch.dict(os.environ, {"POSTGRES_DB": name}):
            migrated = subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=SERVER, capture_output=True, text=True,
            )
            assert migrated.returncode == 0, migrated.stderr
            yield
    finally:
        _administer(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
