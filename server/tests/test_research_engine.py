"""W2-31 deep research engine: stubbed-model pipeline, budget, cancel and resume.

Every model, search and page response comes from ``httpx.MockTransport`` and synthetic
HTML. No live Home Assistant, Matrix, notification, GitHub, registry, web, search or
model call is made. Database tests run on the disposable PostgreSQL server offered by
``tools/fresh_install_db.py``.
"""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from biflok.config import Backend, Settings
from biflok.research import depth as research_depth
from biflok.research import engine as research_engine
from biflok.research import stages
from biflok.research.stages import normalize_url

from test_hive_guardrails import database, requires_database, run  # noqa: F401

PAGE_HOST = "93.184.216.34"


@pytest.fixture
def research_db(database):
    async def clean():
        async with database.begin() as connection:
            await connection.execute(text(
                "DELETE FROM research_reports WHERE person_key LIKE 'research-%'"
            ))
            await connection.execute(text(
                "DELETE FROM people WHERE key LIKE 'research-%'"
            ))

    run(clean())
    yield database
    run(clean())


@pytest.fixture(autouse=True)
def clear_fetch_caches():
    from biflok.tools.web_fetch import reset_cache

    reset_cache()
    yield
    reset_cache()


async def make_person(engine) -> str:
    key = f"research-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone)
            VALUES (:key, 'Research fixture', 'adult', 'UTC')
        """), {"key": key})
    return key


def make_settings(**overrides) -> Settings:
    values = dict(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        web_search_url="http://search.test",
    )
    values.update(overrides)
    return Settings(**values)


def page_html(title: str, body: str) -> str:
    return (
        f"<html><head><title>{title}</title></head>"
        f"<body><p>{body}</p></body></html>"
    )


def llm_response(content) -> httpx.Response:
    if not isinstance(content, str):
        content = json.dumps(content)
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": content},
                     "finish_reason": "stop"}],
    })


class Harness:
    """Scripted model plus SearXNG/page MockTransport and request logs."""

    def __init__(self, *, search_map=None, pages=None, plan=None, note=None,
                 write=None, verify=None):
        self.search_map = search_map or {}
        self.pages = pages or {}
        self.plan = plan or {"sub_questions": ["What does the test say?"],
                             "queries": ["test query"]}
        self.note_handler = note
        self.write_handler = write
        self.write = write
        self.verify_handler = verify
        self.search_requests: list[str] = []
        self.page_requests: list[str] = []
        self.model_requests: list[dict] = []
        self.model_prompts: list[str] = []

    def respond(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.host == "search.test":
            self.search_requests.append(str(request.url))
            query = request.url.params.get("q", "")
            return httpx.Response(200, json={"results": self.search_map.get(query, [])})
        if request.method == "GET" and request.url.host == PAGE_HOST:
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            self.page_requests.append(request.url.path)
            page = self.pages.get(request.url.path)
            if page is None:
                return httpx.Response(404)
            title, body = page
            return httpx.Response(
                200, headers={"content-type": "text/html"},
                content=page_html(title, body),
            )
        if request.method == "POST" and request.url.host == "model.test":
            body = json.loads(request.content)
            self.model_requests.append(body)
            messages = body["messages"]
            system = messages[0]["content"]
            self.model_prompts.append(system)
            user = messages[-1]["content"]
            if system.startswith("Break the question"):
                return llm_response(self.plan)
            if system.startswith("Here is one fetched page"):
                url_match = re.search(r"URL: (\S+)", user)
                path = urlsplit(url_match.group(1)).path if url_match else ""
                payload = (self.note_handler(path, user) if callable(self.note_handler)
                           else (self.note_handler or {}).get(path,
                                 {"relevant": False, "notes": []}))
                return llm_response(payload)
            if system.startswith("Write a clear report"):
                payload = (self.write_handler(user) if callable(self.write_handler)
                           else self.write)
                return llm_response(payload)
            if system.startswith("For each claim"):
                if callable(self.verify_handler):
                    payload = self.verify_handler(user)
                else:
                    payload = self.verify_handler
                    if payload is None:
                        payload = []
                return llm_response(payload)
            raise AssertionError(f"Unknown research prompt: {system[:60]}")
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")


async def run_scenario(engine, harness: Harness, report_id: int, settings=None):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(harness.respond),
    ) as client:
        state = SimpleNamespace(db=engine, client=client,
                                settings=settings or make_settings())
        await research_engine.run_report(state, report_id)


def verify_predicate(predicate):
    def handler(user: str):
        claims = []
        for line in user.splitlines():
            match = re.match(r"Claim (\d+): (.*)", line)
            if match:
                claims.append(match.group(2))
        return [{"i": index, "supported": bool(predicate(claim))}
                for index, claim in enumerate(claims)]
    return handler


async def assert_g19(engine, report_id: int) -> None:
    async with engine.connect() as connection:
        missing = await connection.scalar(text("""
            SELECT count(*) FROM (
                SELECT DISTINCT (m[1])::int AS n
                FROM research_reports r,
                     LATERAL regexp_matches(r.body, '\\[(\\d+)\\]', 'g') AS m
                WHERE r.id = :id
            ) cited
            WHERE NOT EXISTS (
                SELECT 1 FROM research_sources s
                WHERE s.report_id = :id AND s.n = cited.n
            )
        """), {"id": report_id})
        body = await connection.scalar(
            text("SELECT body FROM research_reports WHERE id = :id"), {"id": report_id},
        )
        numbers = {int(row[0]) for row in await connection.execute(
            text("SELECT n FROM research_sources WHERE report_id = :id"), {"id": report_id},
        )}
    assert missing == 0, "G19: a citation in the report body has no stored source"
    cited = {int(number) for number in re.findall(r"\[(\d+)\]", body or "")}
    assert cited <= numbers


def test_depth_presets_match_the_spec():
    assert (research_depth.DEPTHS["quick"].queries,
            research_depth.DEPTHS["quick"].sources_fetched,
            research_depth.DEPTHS["quick"].sources_used,
            research_depth.DEPTHS["quick"].model_calls,
            research_depth.DEPTHS["quick"].seconds) == (3, 5, 3, 10, 90)
    assert (research_depth.DEPTHS["normal"].queries,
            research_depth.DEPTHS["normal"].sources_fetched,
            research_depth.DEPTHS["normal"].sources_used,
            research_depth.DEPTHS["normal"].model_calls,
            research_depth.DEPTHS["normal"].seconds) == (6, 12, 8, 25, 300)
    assert (research_depth.DEPTHS["deep"].queries,
            research_depth.DEPTHS["deep"].sources_fetched,
            research_depth.DEPTHS["deep"].sources_used,
            research_depth.DEPTHS["deep"].model_calls,
            research_depth.DEPTHS["deep"].seconds) == (12, 30, 20, 60, 900)


def test_normalize_url_removes_www_utm_trailing_slash_and_fragment():
    assert normalize_url(
        "HTTPS://WWW.Example.COM:443/Path/?utm_source=news&b=2&a=1#part"
    ) == "https://example.com/Path?b=2&a=1"
    assert normalize_url("http://example.com/") == "http://example.com"
    assert normalize_url("http://example.com/page/?utm_medium=x") == "http://example.com/page"


@requires_database
def test_whole_pipeline_cites_stored_sources_dedups_and_enforces_g19(
    research_db, monkeypatch,
):
    async def scenario():
        engine = research_db
        person = await make_person(engine)
        events = []

        async def publish(_engine, kind, data, *, person_key=None):
            events.append((kind, data["status"], person_key))

        monkeypatch.setattr(research_engine.events, "publish", publish)
        harness = Harness(
            search_map={"test query": [
                {"url": f"http://{PAGE_HOST}/a?utm_source=news", "title": "Page A"},
                {"url": f"http://{PAGE_HOST}/a/", "title": "Page A duplicate"},
                {"url": f"http://{PAGE_HOST}/b", "title": "Page B"},
            ]},
            pages={"/a": ("Page A", "Alpha fact is true."),
                   "/b": ("Page B", "Beta fact is true.")},
            note={
                "/a": {"relevant": True, "notes": [
                    {"claim": "Alpha fact is true", "quote": "Alpha fact is true."},
                ]},
                "/b": {"relevant": True, "notes": [
                    {"claim": "Beta fact is true", "quote": "Beta fact is true."},
                ]},
            },
            write={
                "body_md": (
                    "Alpha fact is true [1]. Beta fact is true [2]. "
                    "Invented detail [99]."
                ),
                "claims": [
                    {"text": "Alpha fact is true", "sources": [1]},
                    {"text": "Beta fact is true", "sources": [2]},
                ],
            },
            verify=verify_predicate(lambda claim: True),
        )
        report_id = await research_engine.create_report(
            engine, person, "What is the test fact?", "quick",
        )
        await run_scenario(engine, harness, report_id)
        report = await research_engine.get_report(engine, report_id)
        assert report["status"] == "done"
        assert "[1]" in report["body"] and "[2]" in report["body"]
        assert "[99]" not in report["body"]
        assert report["summary"]
        assert len(re.split(r"(?<=[.!?])\s+", report["summary"].strip())) <= 2
        assert report["error"] is None and report["finished_at"] is not None
        assert report["stats"]["sources_found"] == 2
        assert report["stats"]["sources_used"] == 2
        assert report["stats"]["model_calls"] == 5
        assert report["stats"]["tool_calls"] == 3
        assert report["stats"]["claims"] == 2
        assert report["stats"]["claims_dropped"] == 0
        assert report["plan"] == {
            "sub_questions": ["What does the test say?"], "queries": ["test query"],
        }
        sources = await research_engine.get_sources(engine, report_id)
        assert [(row["n"], row["url"]) for row in sources] == [
            (1, f"http://{PAGE_HOST}/a"), (2, f"http://{PAGE_HOST}/b"),
        ]
        # Dedup: the duplicate /a variants produced one page fetch and one source.
        assert len(harness.search_requests) == 1
        assert sorted(harness.page_requests) == ["/a", "/b"]
        assert len(harness.page_requests) == 2
        await assert_g19(engine, report_id)
        assert [status for kind, status, _ in events if kind == "research.status"] == [
            "queued", "planning", "gathering", "writing", "verifying", "done",
        ]

    asyncio.run(scenario())


@requires_database
def test_fabricated_quote_is_dropped_from_source_notes(research_db):
    async def scenario():
        engine = research_db
        person = await make_person(engine)
        harness = Harness(
            search_map={"test query": [
                {"url": f"http://{PAGE_HOST}/a", "title": "Page A"},
            ]},
            pages={"/a": ("Page A", "Real quote is here.")},
            note={
                "/a": {"relevant": True, "notes": [
                    {"claim": "Real claim", "quote": "Real quote is here."},
                    {"claim": "Fake claim", "quote": "Not present in the page at all."},
                ]},
            },
            write={
                "body_md": "Real claim [1].",
                "claims": [{"text": "Real claim", "sources": [1]}],
            },
            verify=verify_predicate(lambda claim: True),
        )
        report_id = await research_engine.create_report(
            engine, person, "Is the quote real?", "quick",
        )
        await run_scenario(engine, harness, report_id)
        report = await research_engine.get_report(engine, report_id)
        assert report["status"] == "done"
        sources = await research_engine.get_sources(engine, report_id)
        assert len(sources) == 1
        notes = sources[0]["notes"]
        assert notes == [{"claim": "Real claim", "quote": "Real quote is here."}]
        assert "Fake claim" not in json.dumps(notes)
        await assert_g19(engine, report_id)

    asyncio.run(scenario())


@requires_database
def test_unsupported_claim_is_removed_or_marked_unverified(research_db):
    async def scenario():
        engine = research_db
        person = await make_person(engine)
        harness = Harness(
            search_map={"test query": [
                {"url": f"http://{PAGE_HOST}/a", "title": "Page A"},
            ]},
            pages={"/a": ("Page A", (
                "Supported fact is true. Unsupported fact is false. Only this matters."
            ))},
            note={"/a": {"relevant": True, "notes": [
                {"claim": "Supported fact is true", "quote": "Supported fact is true."},
                {"claim": "Unsupported fact is false", "quote": "Unsupported fact is false."},
                {"claim": "this", "quote": "Only this matters."},
            ]}},
            write={
                "body_md": (
                    "Supported fact is true [1]. Unsupported fact is false [1]. "
                    "Only this [1]."
                ),
                "claims": [
                    {"text": "Supported fact is true", "sources": [1]},
                    {"text": "Unsupported fact is false", "sources": [1]},
                    {"text": "this", "sources": [1]},
                ],
            },
            verify=verify_predicate(lambda claim: claim == "Supported fact is true"),
        )
        report_id = await research_engine.create_report(
            engine, person, "Which claims are supported?", "quick",
        )
        await run_scenario(engine, harness, report_id)
        report = await research_engine.get_report(engine, report_id)
        assert report["status"] == "done"
        body = report["body"]
        assert "Supported fact is true" in body
        assert "Unsupported fact is false" not in body
        assert "(unverified)" in body
        assert report["stats"]["claims"] == 3
        assert report["stats"]["claims_dropped"] == 2
        await assert_g19(engine, report_id)

    asyncio.run(scenario())


@requires_database
def test_budget_cap_stops_with_partial_report(research_db, monkeypatch):
    async def scenario():
        engine = research_db
        person = await make_person(engine)
        monkeypatch.setitem(
            research_depth.DEPTHS, "quick",
            research_depth.Preset(queries=1, sources_fetched=2, sources_used=2,
                                  model_calls=3, seconds=90),
        )
        harness = Harness(
            search_map={"test query": [
                {"url": f"http://{PAGE_HOST}/a", "title": "Page A"},
                {"url": f"http://{PAGE_HOST}/b", "title": "Page B"},
            ]},
            pages={"/a": ("Page A", "Alpha fact is true."),
                   "/b": ("Page B", "Beta fact is true.")},
            note={
                "/a": {"relevant": True, "notes": [
                    {"claim": "Alpha fact is true", "quote": "Alpha fact is true."},
                ]},
                "/b": {"relevant": True, "notes": [
                    {"claim": "Beta fact is true", "quote": "Beta fact is true."},
                ]},
            },
            write=lambda _user: (_ for _ in ()).throw(
                AssertionError("writing must not run after the model cap")
            ),
            verify=lambda _user: [],
        )
        report_id = await research_engine.create_report(
            engine, person, "What fits in the budget?", "quick",
        )
        await run_scenario(engine, harness, report_id)
        report = await research_engine.get_report(engine, report_id)
        assert report["status"] == "partial"
        assert "(partial)" in report["body"]
        assert "[1]" in report["body"] and "[2]" in report["body"]
        assert report["summary"]
        assert report["stats"]["model_calls"] == 3
        assert report["stats"]["sources_used"] == 2
        assert report["stats"]["tool_calls"] == 3
        assert report["finished_at"] is not None
        assert len(harness.model_prompts) == 3
        await assert_g19(engine, report_id)

    asyncio.run(scenario())


@requires_database
def test_cancel_stops_before_gather_and_refuses_after_writing(research_db, monkeypatch):
    async def scenario():
        engine = research_db
        person = await make_person(engine)
        harness = Harness(
            search_map={"test query": [
                {"url": f"http://{PAGE_HOST}/a", "title": "Page A"},
            ]},
            pages={"/a": ("Page A", "Alpha fact is true.")},
            note={"/a": {"relevant": True, "notes": [
                {"claim": "Alpha fact is true", "quote": "Alpha fact is true."},
            ]}},
            write={"body_md": "Alpha fact is true [1].",
                   "claims": [{"text": "Alpha fact is true", "sources": [1]}]},
            verify=verify_predicate(lambda claim: True),
        )
        report_id = await research_engine.create_report(
            engine, person, "Cancel me mid planning", "quick",
        )
        original_plan = stages.plan

        async def cancelling_plan(state, report, budget, preset=None):
            result = await original_plan(state, report, budget, preset)
            await research_engine.cancel_report(state.db, report_id)
            return result

        monkeypatch.setattr(stages, "plan", cancelling_plan)
        await run_scenario(engine, harness, report_id)
        report = await research_engine.get_report(engine, report_id)
        assert report["status"] == "cancelled"
        assert report["finished_at"] is not None
        assert harness.search_requests == []
        assert harness.page_requests == []
        assert len(harness.model_prompts) == 1

        # Cancelled before run: no model or web call happens.
        second = await research_engine.create_report(
            engine, person, "Cancelled before start", "quick",
        )
        assert await research_engine.cancel_report(engine, second) == "cancelled"
        before = len(harness.model_requests)
        await run_scenario(engine, harness, second)
        assert len(harness.model_requests) == before
        assert (await research_engine.get_report(engine, second))["status"] == "cancelled"

        # Once writing has started the report is no longer cancellable.
        third = await research_engine.create_report(
            engine, person, "Already writing", "quick",
        )
        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE research_reports SET status = 'writing' WHERE id = :id"),
                {"id": third},
            )
        assert await research_engine.cancel_report(engine, third) == "writing"
        assert (await research_engine.get_report(engine, third))["status"] == "writing"

    asyncio.run(scenario())


@requires_database
def test_restart_at_writing_resumes_without_planning_gathering_or_fetching(research_db):
    async def scenario():
        engine = research_db
        person = await make_person(engine)
        report_id = await research_engine.create_report(
            engine, person, "Resume from writing", "quick",
        )
        async with engine.begin() as connection:
            await connection.execute(text("""
                UPDATE research_reports
                SET status = 'writing', plan = CAST(:plan AS jsonb)
                WHERE id = :id
            """), {
                "id": report_id,
                "plan": json.dumps({
                    "sub_questions": ["Resume?"], "queries": ["test query"],
                }),
            })
            await connection.execute(text("""
                INSERT INTO research_sources (report_id, n, url, title, fetched_at, notes)
                VALUES (:report_id, 1, :url, 'Page A', now(), CAST(:notes AS jsonb))
            """), {
                "report_id": report_id,
                "url": f"http://{PAGE_HOST}/a",
                "notes": json.dumps([
                    {"claim": "Stored fact", "quote": "Stored quote."},
                ]),
            })
        harness = Harness(
            write={
                "body_md": "Stored fact [1].",
                "claims": [{"text": "Stored fact", "sources": [1]}],
            },
            verify=verify_predicate(lambda claim: claim == "Stored fact"),
        )
        await run_scenario(engine, harness, report_id)
        report = await research_engine.get_report(engine, report_id)
        assert report["status"] == "done"
        assert report["body"] == "Stored fact [1]."
        assert harness.search_requests == []
        assert harness.page_requests == []
        assert not any(prompt.startswith("Break the question")
                       for prompt in harness.model_prompts)
        assert not any(prompt.startswith("Here is one fetched page")
                       for prompt in harness.model_prompts)
        assert len(harness.model_prompts) == 2
        sources = await research_engine.get_sources(engine, report_id)
        assert len(sources) == 1 and sources[0]["n"] == 1
        assert report["stats"]["model_calls"] == 2
        await assert_g19(engine, report_id)

    asyncio.run(scenario())


@requires_database
def test_lease_claim_renew_and_release(research_db):
    async def scenario():
        engine = research_db
        person = await make_person(engine)
        report_id = await research_engine.create_report(
            engine, person, "Lease this report", "quick",
        )
        claimed = await research_engine.claim_report(engine)
        assert claimed is not None and claimed["id"] == report_id
        assert claimed["lease_until"] is not None
        assert await research_engine.claim_report(engine) is None
        assert await research_engine.renew_report(engine, report_id, None)
        assert await research_engine.release_report(engine, report_id, None)
        reclaimed = await research_engine.claim_report(engine)
        assert reclaimed is not None and reclaimed["id"] == report_id
        await research_engine.release_report(engine, report_id, None)
        assert await research_engine.cancel_report(engine, report_id) == "cancelled"

    asyncio.run(scenario())


def test_verify_reply_accepts_the_object_wrappers_models_send():
    # Live W2-92: with response_format=json_object the model replied
    # {"supported": [true, false]} and the report failed with model_error:invalid_json.
    from biflok.research.stages import _verify_items

    expected = [{"i": 0, "supported": True}, {"i": 1, "supported": False}]
    assert _verify_items(expected) == expected
    assert _verify_items({"results": expected}) == expected
    assert _verify_items({"supported": [True, False]}) == expected
    with pytest.raises(ValueError):
        _verify_items({"a": [], "b": []})
    with pytest.raises(ValueError):
        _verify_items("yes")


def test_synthesis_budget_grows_with_sources() -> None:
    from biflok.research import stages

    assert stages.synthesis_tokens(1) == 2400
    assert stages.synthesis_tokens(20) > 6000
    assert stages.synthesis_tokens(200) == 8000


def test_research_attempt_waits_for_its_output() -> None:
    from biflok.research import stages

    assert stages.attempt_seconds(1600) >= 60
    assert stages.attempt_seconds(stages.synthesis_tokens(20)) >= 150
