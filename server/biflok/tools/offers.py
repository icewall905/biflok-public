"""This week's Danish supermarket offers, from Life Hub's own offers search."""

import asyncio
import json
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any

import httpx
from pydantic import Field, StringConstraints

from .registry import Tool, ToolArguments, ToolOutput

TIMEOUT = 15.0
FITS = 3600  # A longer tool result is cut before the model sees it (pipeline.MAX_RESULT).
FETCH = 500  # Life Hub's own maximum; its rows come unsorted, so fetch all and sort here.
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=60)]


class OffersArgs(ToolArguments):
    queries: Annotated[list[Words], Field(
        min_length=1, max_length=10,
        description="Danish food words, one search each (laks, not salmon). A store name works too.")]
    limit: Annotated[int, Field(ge=1, le=25, description="Offers to return per search.")] = 8


def _price(row: dict[str, Any]) -> float | None:
    try:
        return float(row.get("price"))
    except (TypeError, ValueError):
        return None


def _day(value: Any) -> str | None:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def current_offers(rows: Any, today: date) -> list[dict[str, Any]]:
    """Offers that have not ended: those valid today first, then cheapest first."""
    offers: dict[tuple, dict[str, Any]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("product_name"):
            continue
        starts, ends = _day(row.get("validity_start")), _day(row.get("validity_end"))
        if ends is not None and ends < today.isoformat():
            continue
        offer = {
            "product": str(row["product_name"])[:90], "store": row.get("store_name"),
            "price": _price(row), "currency": currency if (currency := row.get("currency")) != "DKK" else None,
            "quantity": row.get("quantity"), "details": str(row.get("description") or "")[:60] or None,
            "starts": starts if starts and starts > today.isoformat() else None, "ends": ends,
        }
        offer = {key: value for key, value in offer.items() if value is not None}
        offers.setdefault((offer["product"], offer.get("store"), offer.get("price"), ends), offer)
    return sorted(offers.values(), key=lambda item: ("starts" in item, item.get("price", float("inf"))))


def fit(searches: list[dict[str, Any]], size: int = FITS) -> list[dict[str, Any]]:
    """Shorten the longest search until all fit, so no food loses its whole answer."""
    while len(json.dumps(searches, ensure_ascii=False)) > size:
        longest = max(searches, key=lambda search: len(search.get("offers", ())))
        if len(longest.get("offers", ())) < 2:
            break
        longest["offers"].pop()
    return searches


def offers_tool(client: httpx.AsyncClient, base_url: str, today: Callable[[], date]) -> Tool:
    url = base_url.rstrip("/") + "/api/offers/search"

    async def one(query: str, limit: int) -> dict[str, Any]:
        try:
            response = await client.get(url, params={"q": query, "limit": FETCH},
                                        follow_redirects=False, timeout=TIMEOUT)
            if not response.is_success:
                return {"query": query, "error": f"HTTP {response.status_code}"}
            found = current_offers(response.json().get("results"), today())
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            return {"query": query, "error": type(error).__name__}
        return {"query": query, "total": len(found), "offers": found[:limit]}

    async def handler(arguments: ToolArguments) -> ToolOutput:
        args = OffersArgs.model_validate(arguments.model_dump())
        searches = await asyncio.gather(*(one(query, args.limit) for query in dict.fromkeys(args.queries)))
        if all("error" in search for search in searches):
            raise LookupError("The offers search did not answer.")
        return ToolOutput({"searches": fit(list(searches))})

    return Tool(
        "health.offers",
        "Search this week's Danish supermarket offers, with price (DKK), amount, store and the day each ends. "
        "Search several foods in one call.",
        OffersArgs, handler, "read", frozenset({"adult"}),
        keywords=("offers", "deals", "on sale", "on offer", "supermarket", "tilbud", "tilbudsavis"),
        timeout=TIMEOUT + 5)
