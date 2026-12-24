"""Hale's Danish supermarket offers: Life Hub's search, and the MCP source ``tilbud``."""
import asyncio
import json
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.health import chat, guard
from biflok.hive import bee_console, seeds
from biflok.hive.runner import tool_granted
from biflok.identity import Principal
from biflok.pipeline import MAX_RESULT, turn_registry
from biflok.tools.offers import OffersArgs, offers_tool

OFFERS = "mcp.tilbud.tilbud_get_offers"


def test_hale_is_granted_only_the_tilbud_source():
    pack = next(row for row in seeds.TOOL_PACK_SEEDS if row["id"] == "health")
    for grants in (chat.DEFAULT_GRANTS, pack["grants"]):
        assert tool_granted(grants, OFFERS)
        assert not tool_granted(grants, "mcp.other.lookup")
    granted, _ = bee_console.allowed_ids(
        list(chat.DEFAULT_GRANTS), "health", {OFFERS: None, "mcp.other.lookup": None})
    assert granted == {OFFERS}


def test_an_offers_lookup_does_not_back_a_claimed_write():
    call = guard.ToolCallRecord(tool_id=OFFERS, ok=True, verified=True, args={"query": "laks"},
                                result_ref="")
    assert not guard.is_write(OFFERS, {"query": "laks"})
    assert not call.write_ok


TODAY = date(2026, 12, 23)


def row(name, price, ends, starts="2026-12-19", store="Netto"):
    return {"product_name": name, "price": price, "currency": "DKK", "quantity": "600 g", "store_name": store,
            "description": "Pr. kg 131,67", "validity_start": f"{starts}T00:00:00.000Z",
            "validity_end": f"{ends}T00:00:00.000Z", "image_url": "http://img"}


def search(queries, reply, **more):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            tool = offers_tool(client, "http://life.test/", lambda: TODAY)
            assert tool.access == "read" and tool.roles == {"adult"}
            return (await tool.handler(OffersArgs(queries=queries, **more))).data["searches"]
    return asyncio.run(run())


def test_offers_leave_out_ended_ones_and_put_todays_cheapest_first():
    seen = []

    def reply(request):
        seen.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={"results": [
            row("Kommende laks", "10.00", "2026-12-31", starts="2026-12-27"),
            row("Dyr laks", "79.00", "2026-12-23"), row("Gammel laks", "5.00", "2026-12-22"),
            row("Billig laks", "35.00", "2026-12-31"), row("Billig laks", "35.00", "2026-12-31"),
            row("Laks uden pris", None, "2026-12-31")]})

    [found] = search(["laks"], reply, limit=3)
    assert seen == [("/api/offers/search", {"q": "laks", "limit": "500"})]
    assert found["total"] == 4
    assert [offer["product"] for offer in found["offers"]] == ["Billig laks", "Dyr laks", "Laks uden pris"]
    assert found["offers"][0] == {
        "product": "Billig laks", "store": "Netto", "price": 35.0, "quantity": "600 g",
        "details": "Pr. kg 131,67", "ends": "2026-12-31"}


def test_ten_foods_still_fit_in_one_tool_result():
    def reply(request):
        return httpx.Response(200, json={"results": [
            row(f"{request.url.params['q']} med et ret langt produktnavn fra tilbudsavisen {n}", str(n), "2026-12-31")
            for n in range(40)]})

    found = search([f"vare {n}" for n in range(10)], reply, limit=25)
    assert len(json.dumps({"status": "ok", "data": {"searches": found}}, ensure_ascii=False)) < MAX_RESULT
    assert all(item["total"] == 40 and item["offers"] for item in found)


def test_one_failed_search_is_reported_and_all_failed_is_an_error():
    def reply(request):
        return httpx.Response(200, json={"results": []}) if request.url.params["q"] == "ost" else \
            httpx.Response(500)

    assert search(["ost", "laks"], reply) == [
        {"query": "ost", "total": 0, "offers": []}, {"query": "laks", "error": "HTTP 500"}]
    with pytest.raises(LookupError):
        search(["laks"], reply)


def test_hale_has_the_offers_search_and_it_is_a_read():
    for grants in (chat.DEFAULT_GRANTS, next(r for r in seeds.TOOL_PACK_SEEDS if r["id"] == "health")["grants"]):
        assert tool_granted(grants, "health.offers")
    assert not guard.is_write("health.offers", {"queries": ["laks"]})


def test_the_offers_search_is_registered_only_when_life_hub_is_configured():
    def ids(**more):
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="m"), **more),
            client=object(), db=object(), secret_box=None, configured_tools=[])
        turn = Turn(text="hello")
        turn._principal, turn._bee_console = Principal("mila", "verified", "health", kind="adult"), True
        return set(turn_registry(state, turn, channel="chat").tools)

    assert "health.offers" in ids(lifehub_url="http://life.test")
    assert "health.offers" not in ids()
