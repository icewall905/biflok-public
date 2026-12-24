"""Shared HTTP, formatting and comparison helpers for the built-in probe kinds."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
from typing import Any
from urllib.parse import urljoin

import httpx

from ....tools import web_fetch
from ..base import Change, ProbeContext

DEFAULT_USER_AGENT = web_fetch.DEFAULT_USER_AGENT
MAX_RESPONSE_BYTES = 512 * 1024
TIMEOUT_SECONDS = 10.0
MAX_REDIRECTS = 3
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True)
class Fetched:
    """One bounded HTTP response read through :func:`safe_get`."""

    status_code: int
    headers: dict[str, str]
    body: bytes
    encoding: str | None
    url: str

    @property
    def is_success(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def text(self) -> str:
        return web_fetch.decode(self.body, self.encoding)

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except ValueError as error:
            raise LookupError("The response did not contain valid JSON.") from error


def user_agent(ctx: ProbeContext | None) -> str:
    """The configured BIFLOK_WEB_FETCH_USER_AGENT, falling back to the default."""
    settings = getattr(ctx, "settings", None) if ctx is not None else None
    if settings is None and ctx is not None:
        settings = getattr(getattr(ctx, "state", None), "settings", None)
    value = getattr(settings, "web_fetch_user_agent", None) if settings is not None else None
    return str(value) if value else DEFAULT_USER_AGENT


def headers_for(ctx: ProbeContext | None, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    headers = {"User-Agent": user_agent(ctx)}
    if extra:
        headers.update(extra)
    return headers


async def safe_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    ctx: ProbeContext | None = None,
    headers: Mapping[str, str] | None = None,
    check_address: bool = True,
    require_success: bool = True,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> Fetched:
    """GET a URL with the 10 s timeout, 512 KB cap, UA and public-address check.

    Redirects are followed manually so every hop passes the same address approval as
    ``tools/web_fetch.py`` (private, loopback and reserved addresses are refused).
    """
    current = url
    request_headers = headers_for(ctx, headers)
    for hop in range(MAX_REDIRECTS + 1):
        if check_address:
            await web_fetch.approve(current)
        async with client.stream(
            "GET", current, headers=request_headers, follow_redirects=False,
            timeout=TIMEOUT_SECONDS,
        ) as response:
            if response.status_code in REDIRECT_STATUSES:
                location = response.headers.get("location")
                if not location:
                    raise LookupError(f"{current} redirected without naming a destination.")
                if hop >= MAX_REDIRECTS:
                    raise LookupError(f"{current} redirected too many times.")
                current = urljoin(current, location)
                continue
            chunks: list[bytes] = []
            received = 0
            async for chunk in response.aiter_bytes():
                received += len(chunk)
                if received > max_bytes:
                    raise LookupError(
                        f"The response from {current} exceeded the {max_bytes // 1024} KB cap."
                    )
                chunks.append(chunk)
            fetched = Fetched(
                status_code=response.status_code,
                headers={key.casefold(): value for key, value in response.headers.items()},
                body=b"".join(chunks),
                encoding=response.encoding,
                url=current,
            )
            if require_success and not fetched.is_success:
                raise LookupError(
                    f"{current} answered HTTP {fetched.status_code}."
                )
            return fetched
    raise LookupError(f"{url} redirected too many times.")


async def fetch_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    ctx: ProbeContext | None = None,
    headers: Mapping[str, str] | None = None,
    check_address: bool = True,
) -> Any:
    fetched = await safe_get(
        client, url, ctx=ctx, headers=headers, check_address=check_address,
        require_success=True,
    )
    return fetched.json()


def truncated(value: Any, limit: int = 120) -> str:
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def shown(value: Any, limit: int = 100) -> str:
    """A compact, single-line description of a probe value for a change summary."""
    if isinstance(value, str):
        text = json.dumps(value, ensure_ascii=False)
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            text = str(value)
    return truncated(text, limit)


def changed(before: Mapping[str, Any] | None, after: dict[str, Any], summary: str) -> Change | None:
    if before == after:
        return None
    return Change(before=dict(before) if before is not None else None, after=after, summary=summary)


def compare_field(
    before: Mapping[str, Any] | None,
    after: dict[str, Any],
    key: str,
    *,
    label: str | None = None,
) -> Change | None:
    previous = before.get(key) if before is not None else None
    current = after.get(key)
    if before is not None and previous == current:
        return None
    name = label or key
    return Change(
        before=dict(before) if before is not None else None,
        after=after,
        summary=f"{name}: {shown(previous)} → {shown(current)}",
    )


__all__ = [
    "DEFAULT_USER_AGENT",
    "Fetched",
    "MAX_RESPONSE_BYTES",
    "TIMEOUT_SECONDS",
    "changed",
    "compare_field",
    "fetch_json",
    "headers_for",
    "safe_get",
    "shown",
    "truncated",
    "user_agent",
]
