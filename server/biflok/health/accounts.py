"""Resolve a person's HealthHub / Life Hub account into an ``OpenAccount`` (HB-06a).

A ``healthhub`` account is the person's HealthHub agent API (base URL + bearer token);
a ``lifehub_mcp`` account is the Life Hub read-only MCP. Both live in
``person_accounts`` with the secret sealed by ``SecretBox`` (HB-04). This module reads
one back the way ``tools/media.py`` reads the media accounts — the same ``Account``
shape and ``OpenAccount`` callable the tools bind to — and re-checks the HTTPS-except-
RFC1918 rule on the stored URL. ``None`` means not connected; an unreadable account
raises ``Unavailable`` with words, never with the secret.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ..accounts import HEALTH_ACCOUNT_KINDS, https_required
from ..settings_store import SecretBox, SecretStorageUnavailable
from ..tools.media import Account, OpenAccount, Unavailable


def _checked_kind(kind: str) -> str:
    if kind not in HEALTH_ACCOUNT_KINDS:
        raise ValueError(f"Not a health account kind: {kind}")
    return kind


async def account_for(
    engine: AsyncEngine, box: SecretBox | None, person_key: str, kind: str,
) -> Account | None:
    """The person's own enabled account of this health kind, decrypted; None when absent."""
    kind = _checked_kind(kind)
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT config, secret FROM person_accounts
            WHERE person_key = :person_key AND kind = :kind AND enabled
            ORDER BY verified_at DESC NULLS LAST, id LIMIT 1
        """), {"person_key": person_key, "kind": kind})).mappings().first()
    return account_from_row(None if row is None else dict(row), box, kind)


def account_from_row(
    row: Mapping[str, Any] | None, box: SecretBox | None, kind: str,
) -> Account | None:
    """One ``person_accounts`` row as an ``Account``; None when it cannot be used.

    Pure so the resolution rules are testable without a database. The secret leaves
    the box only inside the returned account, which no log line or error names.
    """
    if row is None:
        return None
    config = row["config"] or {}
    url = str(config.get("url") or "").strip().rstrip("/")
    if not url or not row["secret"]:
        return None
    if https_required(url):
        raise Unavailable(
            f"Your {kind} account's URL must use HTTPS, except towards a private RFC1918 address."
        )
    if box is None:
        raise Unavailable(f"Your {kind} account is saved but cannot be read right now.")
    try:
        secret = box.decrypt(row["secret"])
    except SecretStorageUnavailable:
        raise Unavailable(f"Your {kind} account is saved but cannot be read right now.") from None
    if not secret:
        return None
    return Account(url=url, secret=secret, username=None)


def opener(
    engine: AsyncEngine, box: SecretBox | None, person_key: str, kind: str,
) -> OpenAccount:
    """An ``OpenAccount`` for tools and routines: resolved fresh on every call."""
    kind = _checked_kind(kind)

    async def open_account() -> Account | None:
        return await account_for(engine, box, person_key, kind)

    return open_account
