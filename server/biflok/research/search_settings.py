"""Which SearXNG engines, categories, language and safe-search level research searches use.

Stored in ``settings`` under ``research_search``. Empty lists mean "SearXNG's own defaults".
The engine list for the picker comes from the configured SearXNG's ``/config`` endpoint.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text

from ..settings_store import timestamp, write_settings_row

KEY = "research_search"
MAX_ENGINES = 30
MAX_CATEGORIES = 10

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60,
                                        pattern=r"^[A-Za-z0-9 ._&'()-]+$")]
Language = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=16,
                                            pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$|^all$|^auto$")]


class ResearchSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engines: list[Name] = Field(default_factory=list, max_length=MAX_ENGINES)
    categories: list[Name] = Field(default_factory=list, max_length=MAX_CATEGORIES)
    language: Language | None = None
    safesearch: Literal[0, 1, 2] = 1

    def params(self) -> dict[str, str | int]:
        """SearXNG query parameters for these settings (only the ones that are set)."""
        params: dict[str, str | int] = {"safesearch": self.safesearch}
        if self.engines:
            params["engines"] = ",".join(dict.fromkeys(name.lower() for name in self.engines))
        if self.categories:
            params["categories"] = ",".join(dict.fromkeys(name.lower() for name in self.categories))
        if self.language:
            params["language"] = self.language
        return params


async def get(engine) -> ResearchSearch:
    if engine is None:
        return ResearchSearch()
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})
    try:
        return ResearchSearch.model_validate(value or {})
    except ValueError:
        return ResearchSearch()


def public_value(row) -> dict[str, Any]:
    try:
        value = ResearchSearch.model_validate(row["value"] if row else {})
    except ValueError:
        value = ResearchSearch()
    return {**value.model_dump(), "updated_at": timestamp(row["updated_at"]) if row else None,
            "updated_by": row["updated_by"] if row else None}


async def public(engine) -> dict[str, Any]:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    return public_value(row)


async def save(engine, author: str, value: ResearchSearch) -> dict[str, Any]:
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": KEY})
        row = await write_settings_row(connection, author, KEY, KEY, value.model_dump())
    return public_value(row)


async def available(client: httpx.AsyncClient, base_url: str) -> dict[str, Any]:
    """The SearXNG instance's enabled engines (name and categories) and its categories."""
    response = await client.get(base_url.rstrip("/") + "/config", follow_redirects=False, timeout=10)
    if not response.is_success:
        raise LookupError(f"The search service refused the request (HTTP {response.status_code})")
    data = response.json()
    engines = []
    for row in data.get("engines") or []:
        if not isinstance(row, dict) or not row.get("enabled") or not isinstance(row.get("name"), str):
            continue
        categories = [str(item) for item in row.get("categories") or [] if isinstance(item, str)]
        engines.append({"name": row["name"], "categories": categories[:6]})
    engines.sort(key=lambda item: item["name"])
    categories = [str(item) for item in data.get("categories") or [] if isinstance(item, str)]
    return {"engines": engines, "categories": categories}
