"""W2-12 probe kind tests: fixtures, MockTransport fetches, compares and validation.

Every test is offline: HTTP goes through ``httpx.MockTransport``, DNS is stubbed, and the
Home Assistant and Syndex clients are stubbed with synthetic fixtures.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
from mcp.types import TextContent
import pytest
from pydantic import ValidationError

from biflok import lists
from biflok.hive import probes
from biflok.hive.probes import KINDS
from biflok.hive.probes.base import Change, ProbeContext
from biflok.hive.probes.kinds import homelab
from biflok.hive.probes.kinds.common import MAX_RESPONSE_BYTES, TIMEOUT_SECONDS
from biflok.hive.schema import AutomationDef, HiveContext, ProbeSpec
from biflok.settings_store import HomeAssistantSettings
from biflok.tools import syndex, web_fetch
from biflok.tools.providers.mcp_client import McpServer

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "probes"
PUBLIC_URL = "https://93.184.216.34/"
HA_SETTINGS = HomeAssistantSettings(url="https://ha.example", token="fixture-token")
HUB = McpServer(
    transport="streamable-http", url="https://hub.example/mcp",
    headers={"Authorization": "Bearer fixture"},
    read_tools=syndex.READ_TOOLS,
)


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str) -> object:
    return json.loads(fixture_bytes(name))


def fixture_text(name: str) -> str:
    return fixture_bytes(name).decode("utf-8")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def fake_resolve(host: str, port: int):
        return ("93.184.216.34",)

    monkeypatch.setattr(web_fetch, "resolve", fake_resolve)
    probes.reset()


def context(**overrides) -> ProbeContext:
    values = {
        "settings": SimpleNamespace(web_fetch_user_agent="FixtureBot/1.0"),
        "person_key": "alice",
    }
    values.update(overrides)
    return ProbeContext(**values)


def mock_client(payload: bytes | str, *, status: int = 200, headers=None):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        content = payload.encode("utf-8") if isinstance(payload, str) else payload
        return httpx.Response(
            status, content=content,
            headers=headers or {"content-type": "application/json; charset=utf-8"},
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), requests


def run_fetch(kind: str, body: bytes | str, spec_data: dict, *, status: int = 200,
              headers=None, ctx: ProbeContext | None = None):
    spec = ProbeSpec.model_validate({"kind": kind, **spec_data})
    client, requests = mock_client(body, status=status, headers=headers)
    ctx = ctx or context()

    async def go():
        async with client:
            return await KINDS[kind].fetch(spec, client, ctx)

    return asyncio.run(go()), requests, spec


# ---------------------------------------------------------------------------
# Fetch tests: one per kind (plus HTTP modes and feed variants).
# ---------------------------------------------------------------------------


def test_http_status_fetch_uses_mock_transport_and_configured_user_agent():
    observation, requests, spec = run_fetch(
        "http", "down", {"url": PUBLIC_URL + "status", "mode": "status"}, status=503,
    )
    assert observation.value == {"status": 503}
    assert observation.display == "HTTP 503"
    assert str(requests[0].url) == PUBLIC_URL + "status"
    assert requests[0].headers["user-agent"] == "FixtureBot/1.0"
    assert KINDS["http"].compare(observation.value, observation.value, spec) is None


def test_http_hash_fetch_hashes_the_fixture_body():
    body = fixture_bytes("http_page.html")
    observation, _, _ = run_fetch(
        "http", body, {"url": PUBLIC_URL + "page", "mode": "hash"},
        headers={"content-type": "text/html"},
    )
    assert observation.value == {"sha256": hashlib.sha256(body).hexdigest()}
    assert observation.display.startswith("sha256 ")


def test_http_selector_fetch_extracts_html_text_with_the_documented_subset():
    body = fixture_text("http_page.html")
    for selector, expected in (
        ("#title", "Fixture Page"),
        ("h1.headline", "Fixture Page"),
        ("div.item span.name", "Alpha"),
        ("div.item.featured > span.name", "Alpha"),
        ("p.note", "Synthetic page for probe tests."),
    ):
        observation, _, _ = run_fetch(
            "http", body,
            {"url": PUBLIC_URL + "page", "mode": "selector", "selector": selector},
            headers={"content-type": "text/html"},
        )
        assert observation.value == {"text": expected}, selector


def test_http_selector_without_a_match_fails_clearly():
    spec = ProbeSpec.model_validate({
        "kind": "http", "url": PUBLIC_URL, "mode": "selector", "selector": "#missing",
    })
    client, _ = mock_client(fixture_text("http_page.html"), headers={"content-type": "text/html"})

    async def go():
        async with client:
            return await KINDS["http"].fetch(spec, client, context())

    with pytest.raises(LookupError, match="matched nothing"):
        asyncio.run(go())


def test_http_json_path_fetch_reads_dotted_indexed_and_quoted_paths():
    body = fixture_text("http_payload.json")
    for path, expected in (
        ("info.version", "1.2.3"),
        ("items.0.name", "alpha"),
        ("items[1].count", 5),
        ('["odd.key"].value', "works"),
    ):
        observation, _, _ = run_fetch(
            "http", body, {"url": PUBLIC_URL + "data", "mode": "json_path", "json_path": path},
        )
        assert observation.value == {"value": expected}, path


def test_http_json_path_missing_fails_and_invalid_json_fails():
    spec = ProbeSpec.model_validate({
        "kind": "http", "url": PUBLIC_URL, "mode": "json_path", "json_path": "info.missing",
    })
    client, _ = mock_client(fixture_text("http_payload.json"))

    async def go(spec_value):
        async with client:
            return await KINDS["http"].fetch(spec_value, client, context())

    with pytest.raises(LookupError, match="not found"):
        asyncio.run(go(spec))
    bad_json = ProbeSpec.model_validate({
        "kind": "http", "url": PUBLIC_URL, "mode": "json_path", "json_path": "info.version",
    })
    bad_client, _ = mock_client("not json")
    with pytest.raises(LookupError, match="valid JSON"):
        asyncio.run(_with_client(KINDS["http"].fetch, bad_json, bad_client, context()))


async def _with_client(method, spec, client, ctx):
    async with client:
        return await method(spec, client, ctx)


def test_http_regex_fetch_uses_first_group_or_full_match_and_handles_no_match():
    body = fixture_text("http_page.html")
    observation, _, _ = run_fetch(
        "http", body,
        {"url": PUBLIC_URL + "page", "mode": "regex", "pattern": r"<title>([^<]+)</title>"},
        headers={"content-type": "text/html"},
    )
    assert observation.value == {"match": "Fixture Page"}
    no_group, _, _ = run_fetch(
        "http", body,
        {"url": PUBLIC_URL + "page", "mode": "regex", "pattern": r"Fixture Page"},
        headers={"content-type": "text/html"},
    )
    assert no_group.value == {"match": "Fixture Page"}
    missing, _, _ = run_fetch(
        "http", body,
        {"url": PUBLIC_URL + "page", "mode": "regex", "pattern": r"not-there-([0-9]+)"},
        headers={"content-type": "text/html"},
    )
    assert missing.value == {"match": None}
    assert missing.display == "no match"


def test_rss_fetch_parses_rss_and_atom_and_orders_newest_first():
    observation, requests, _ = run_fetch(
        "rss", fixture_text("rss.xml"),
        {"url": PUBLIC_URL + "feed.xml"},
        headers={"content-type": "application/rss+xml"},
    )
    assert observation.value["ids"] == ["guide-2", "guide-1", "guide-3"]
    assert [item["title"] for item in observation.value["items"]] == [
        "Second story", "First story", "Third story",
    ]
    assert observation.display == "3 items; latest: Second story"
    assert requests[0].headers["user-agent"] == "FixtureBot/1.0"

    atom, _, _ = run_fetch(
        "rss", fixture_text("atom.xml"),
        {"url": PUBLIC_URL + "atom.xml"},
        headers={"content-type": "application/atom+xml"},
    )
    assert atom.value["ids"] == [
        "tag:example.test,2026:atom-2", "tag:example.test,2026:atom-1",
    ]
    assert [item["title"] for item in atom.value["items"]] == ["Atom newer", "Atom older"]


def test_rss_rejects_non_feed_documents():
    spec = ProbeSpec.model_validate({"kind": "rss", "url": PUBLIC_URL})
    client, _ = mock_client("<html><body>not a feed</body></html>")

    async def go():
        async with client:
            return await KINDS["rss"].fetch(spec, client, context())

    with pytest.raises(LookupError, match="neither RSS 2.0 nor Atom"):
        asyncio.run(go())
    bad_xml, _ = mock_client("<rss><channel>")
    spec2 = ProbeSpec.model_validate({"kind": "rss", "url": PUBLIC_URL})
    with pytest.raises(LookupError, match="valid XML"):
        asyncio.run(_with_client(KINDS["rss"].fetch, spec2, bad_xml, context()))


def test_github_release_fetch_uses_fixture_and_skips_drafts_and_prereleases():
    body = fixture_text("github_releases.json")
    observation, requests, _ = run_fetch(
        "github_release", body, {"repo": "owner/fixture"},
    )
    assert observation.value == {
        "tag": "v1.4.0", "name": "Stable release",
        "published_at": "2026-12-10T12:00:00Z",
    }
    assert observation.display == "v1.4.0 (Stable release)"
    assert str(requests[0].url) == (
        "https://api.github.com/repos/owner/fixture/releases?per_page=20"
    )
    assert requests[0].headers["accept"] == "application/vnd.github+json"
    assert requests[0].headers["user-agent"] == "FixtureBot/1.0"

    pre, _, _ = run_fetch(
        "github_release", body,
        {"repo": "owner/fixture", "include_prereleases": True},
    )
    assert pre.value["tag"] == "v2.0.0-rc1"


def test_pypi_fetch_reads_latest_version_from_fixture():
    observation, requests, _ = run_fetch(
        "pypi", fixture_text("pypi_package.json"), {"package": "fixture-pkg"},
    )
    assert observation.value == {"version": "3.2.1"}
    assert observation.display == "fixture-pkg 3.2.1"
    assert str(requests[0].url) == "https://pypi.org/pypi/fixture-pkg/json"


def test_npm_fetch_reads_latest_dist_tag_and_encodes_scoped_packages():
    observation, requests, _ = run_fetch(
        "npm", fixture_text("npm_package.json"), {"package": "fixture-pkg"},
    )
    assert observation.value == {"latest": "2.4.0"}
    assert str(requests[0].url) == "https://registry.npmjs.org/fixture-pkg"

    scoped, scoped_requests, _ = run_fetch(
        "npm", fixture_text("npm_package.json"), {"package": "@scope/fixture"},
    )
    assert scoped.value == {"latest": "2.4.0"}
    assert "%2F" in str(scoped_requests[0].url) or "%2f" in str(scoped_requests[0].url)
    assert "@scope" in str(scoped_requests[0].url)


def test_docker_tag_fetch_picks_the_highest_matching_semver_and_digest():
    body = fixture_text("docker_tags.json")
    observation, requests, _ = run_fetch(
        "docker_tag", body, {"image": "owner/fixture"},
    )
    assert observation.value == {
        "tag": "1.10.0",
        "digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    }
    assert observation.display.startswith("1.10.0 (sha256:aaaa")
    assert str(requests[0].url) == (
        "https://hub.docker.com/v2/repositories/owner/fixture/tags"
        "?page_size=100&ordering=last_updated"
    )

    custom, _, _ = run_fetch(
        "docker_tag", body,
        {"image": "owner/fixture", "tag_pattern": r"^v(\d+)\.(\d+)\.(\d+)$"},
    )
    assert custom.value == {
        "tag": "v1.9.0",
        "digest": "sha256:3333333333333333333333333333333333333333333333333333333333333333",
    }


def test_ha_state_fetch_reads_state_and_attribute_through_the_saved_connection(monkeypatch):
    fixture = fixture_json("ha_state.json")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=fixture)

    async def fake_connection(engine, box):
        return HA_SETTINGS

    monkeypatch.setattr(lists, "read_connection", fake_connection)
    state = SimpleNamespace(db=object(), ha_transport=httpx.MockTransport(handler))
    ctx = context(state=state, engine=object(), secret_box=None)

    state_obs, _, _ = run_fetch(
        "ha_state", b"", {"entity_id": "sensor.office_temperature"}, ctx=ctx,
    )
    assert state_obs.value == {"state": "21.4"}
    assert state_obs.display == "sensor.office_temperature: 21.4"

    attr_obs, _, _ = run_fetch(
        "ha_state", b"",
        {"entity_id": "sensor.office_temperature", "attribute": "temperature"}, ctx=ctx,
    )
    assert attr_obs.value == {"attribute": "temperature", "value": 21.4}
    assert attr_obs.display == "sensor.office_temperature temperature: 21.4"
    assert seen[0].url.path == "/api/states/sensor.office_temperature"
    assert seen[0].headers["authorization"] == "Bearer fixture-token"


class _FakeHub:
    def __init__(self, answers: dict[str, object]):
        self.answers = answers
        self.calls: list[tuple[str, dict]] = []

    @asynccontextmanager
    async def session(self, server):
        assert server is HUB
        yield self

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return SimpleNamespace(
            isError=False, structuredContent=None,
            content=[TextContent(type="text", text=json.dumps(self.answers[name]))],
        )


def _syndex_hub(monkeypatch, hub: _FakeHub):
    async def fake_hub_for_person(engine, box, person_key):
        assert person_key == "alice"
        return HUB

    monkeypatch.setattr(syndex, "hub_for_person", fake_hub_for_person)
    monkeypatch.setattr(homelab, "session", hub.session)


def test_syndex_incidents_fetch_reads_lab_brief_and_filters(monkeypatch):
    hub = _FakeHub({"lab_brief": fixture_json("syndex_brief.json")})
    _syndex_hub(monkeypatch, hub)
    ctx = context(state=SimpleNamespace(db=object()), engine=object())

    observation, _, spec = run_fetch(
        "syndex", b"", {"query": "incidents"}, ctx=ctx,
    )
    assert hub.calls == [("lab_brief", {})]
    assert observation.value["ids"] == ["INC-K-1", "INC-O-4", "INC-W-7"]
    assert [item["state"] for item in observation.value["items"]] == [
        "act_now", "needs_hugo", "in_progress",
    ]
    assert observation.display.startswith("3 open incidents")
    assert isinstance(spec, ProbeSpec)

    filtered_hub = _FakeHub({"lab_brief": fixture_json("syndex_brief.json")})
    _syndex_hub(monkeypatch, filtered_hub)
    filtered, _, _ = run_fetch(
        "syndex", b"", {"query": "incidents", "filter": "jellyfin"}, ctx=ctx,
    )
    assert filtered.value["ids"] == ["INC-K-1"]
    by_why, _, _ = run_fetch(
        "syndex", b"", {"query": "incidents", "filter": "kuma red"}, ctx=ctx,
    )
    assert by_why.value["ids"] == ["INC-K-1"]


def test_syndex_health_fetch_reads_infra_health_summary(monkeypatch):
    hub = _FakeHub({"infra_health": fixture_json("syndex_health.json")})
    _syndex_hub(monkeypatch, hub)
    ctx = context(state=SimpleNamespace(db=object()), engine=object())
    observation, _, _ = run_fetch(
        "syndex", b"", {"query": "health"}, ctx=ctx,
    )
    assert hub.calls == [("infra_health", {"kind": "summary"})]
    assert observation.value["ids"] == ["containers"]
    assert observation.value["items"][0]["state"] == "problem"
    assert observation.value["items"][0]["counts"] == {"problems": 1, "unhealthy": 1}
    assert observation.display == "1 health issue"


def test_syndex_without_a_hub_fails(monkeypatch):
    async def no_hub(engine, box, person_key):
        raise syndex.NoHub(syndex.MISSING)

    monkeypatch.setattr(syndex, "hub_for_person", no_hub)
    ctx = context(state=SimpleNamespace(db=object()), engine=object())
    with pytest.raises(LookupError, match="Syndex hub"):
        run_fetch("syndex", b"", {"query": "incidents"}, ctx=ctx)


# ---------------------------------------------------------------------------
# Compare tests: equal observations return None, changes are readable.
# ---------------------------------------------------------------------------


def test_http_compares_are_none_when_equal_and_readable_when_changed():
    cases = [
        ("status", {"status": 200}, {"status": 503}, "HTTP status: 200 → 503"),
        ("hash", {"sha256": "a" * 64}, {"sha256": "b" * 64}, "Body hash changed"),
        ("selector", {"text": "Old text"}, {"text": "New text"}, "Old text"),
        ("json_path", {"value": "1.2.3"}, {"value": "1.2.4"}, "info.version"),
        ("regex", {"match": "one"}, {"match": "two"}, "Match:"),
    ]
    for mode, before, after, expected in cases:
        extra = {}
        if mode == "selector":
            extra = {"selector": "#title"}
        elif mode == "json_path":
            extra = {"json_path": "info.version"}
        elif mode == "regex":
            extra = {"pattern": r"[a-z]+"}
        spec = ProbeSpec.model_validate({
            "kind": "http", "url": PUBLIC_URL, "mode": mode, **extra,
        })
        kind = KINDS["http"]
        assert kind.compare(before, dict(before), spec) is None, mode
        change = kind.compare(before, after, spec)
        assert isinstance(change, Change), mode
        assert expected in change.summary, (mode, change.summary)
        assert change.before == before and change.after == after
        initial = kind.compare(None, after, spec)
        assert isinstance(initial, Change), mode


def test_rss_compare_reports_only_new_ids_with_titles():
    spec = ProbeSpec.model_validate({"kind": "rss", "url": PUBLIC_URL})
    before = {
        "ids": ["a", "b"],
        "items": [{"id": "a", "title": "First"}, {"id": "b", "title": "Second"}],
    }
    after = {
        "ids": ["c", "a", "b"],
        "items": [
            {"id": "c", "title": "Third"}, {"id": "a", "title": "First"},
            {"id": "b", "title": "Second"},
        ],
    }
    kind = KINDS["rss"]
    assert kind.compare(before, dict(before), spec) is None
    change = kind.compare(before, after, spec)
    assert isinstance(change, Change)
    assert "1 new item(s): Third" == change.summary
    # Removing an old id changes nothing by itself: the rule is new ids only.
    assert kind.compare(after, before, spec) is None
    assert isinstance(kind.compare(None, after, spec), Change)


def test_registry_compares_are_none_when_equal_and_readable_when_changed():
    github_spec = ProbeSpec.model_validate({"kind": "github_release", "repo": "o/r"})
    old_release = {"tag": "v1.4.0", "name": "Stable", "published_at": "2026-12-10T12:00:00Z"}
    new_release = {"tag": "v1.5.0", "name": "Newer", "published_at": "2026-12-11T12:00:00Z"}
    kind = KINDS["github_release"]
    assert kind.compare(old_release, dict(old_release), github_spec) is None
    change = kind.compare(old_release, new_release, github_spec)
    assert isinstance(change, Change)
    assert "v1.4.0 → v1.5.0" in change.summary
    assert "v1.4.0" in change.summary and "v1.5.0" in change.summary

    pypi_spec = ProbeSpec.model_validate({"kind": "pypi", "package": "fixture-pkg"})
    kind = KINDS["pypi"]
    assert kind.compare({"version": "1.0"}, {"version": "1.0"}, pypi_spec) is None
    assert kind.compare({"version": "1.0"}, {"version": "2.0"}, pypi_spec).summary == "1.0 → 2.0"

    npm_spec = ProbeSpec.model_validate({"kind": "npm", "package": "fixture-pkg"})
    kind = KINDS["npm"]
    assert kind.compare({"latest": "1.0"}, {"latest": "1.0"}, npm_spec) is None
    assert kind.compare({"latest": "1.0"}, {"latest": "1.1"}, npm_spec).summary == "1.0 → 1.1"


def test_docker_tag_compare_handles_tag_and_digest_changes():
    spec = ProbeSpec.model_validate({"kind": "docker_tag", "image": "owner/fixture"})
    kind = KINDS["docker_tag"]
    before = {"tag": "1.0.0", "digest": "sha256:aaaa"}
    after_tag = {"tag": "1.1.0", "digest": "sha256:bbbb"}
    after_digest = {"tag": "1.0.0", "digest": "sha256:cccc"}
    assert kind.compare(before, dict(before), spec) is None
    tag_change = kind.compare(before, after_tag, spec)
    assert isinstance(tag_change, Change)
    assert tag_change.summary == "1.0.0 → 1.1.0"
    digest_change = kind.compare(before, after_digest, spec)
    assert isinstance(digest_change, Change)
    assert "digest changed" in digest_change.summary
    assert isinstance(kind.compare(None, after_tag, spec), Change)


def test_ha_state_compare_reports_state_and_attribute_changes():
    state_spec = ProbeSpec.model_validate({
        "kind": "ha_state", "entity_id": "sensor.office_temperature",
    })
    kind = KINDS["ha_state"]
    assert kind.compare({"state": "21.4"}, {"state": "21.4"}, state_spec) is None
    change = kind.compare({"state": "21.4"}, {"state": "21.5"}, state_spec)
    assert isinstance(change, Change)
    assert change.summary == "sensor.office_temperature: 21.4 → 21.5"
    assert kind.compare(None, {"state": "21.5"}, state_spec) is not None

    attr_spec = ProbeSpec.model_validate({
        "kind": "ha_state", "entity_id": "sensor.office_temperature",
        "attribute": "battery",
    })
    before = {"attribute": "battery", "value": 87}
    assert kind.compare(before, dict(before), attr_spec) is None
    attr_change = kind.compare(before, {"attribute": "battery", "value": 86}, attr_spec)
    assert isinstance(attr_change, Change)
    assert "battery: 87 → 86" in attr_change.summary


def test_syndex_compare_reports_item_and_state_changes():
    spec = ProbeSpec.model_validate({"kind": "syndex", "query": "incidents"})
    kind = KINDS["syndex"]
    before = {
        "ids": ["INC-K-1", "INC-O-4"],
        "items": [
            {"id": "INC-K-1", "state": "act_now", "title": "jellyfin down"},
            {"id": "INC-O-4", "state": "needs_hugo", "title": "disk"},
        ],
    }
    after = {
        "ids": ["INC-K-1", "INC-O-4", "INC-W-7"],
        "items": [
            {"id": "INC-K-1", "state": "act_now", "title": "jellyfin down"},
            {"id": "INC-O-4", "state": "needs_hugo", "title": "disk"},
            {"id": "INC-W-7", "state": "in_progress", "title": "patch nginx"},
        ],
    }
    assert kind.compare(before, dict(before), spec) is None
    change = kind.compare(before, after, spec)
    assert isinstance(change, Change)
    assert "2 open incidents" in change.summary and "3 open incidents" in change.summary
    assert "INC-K-1" in change.summary and "INC-W-7" in change.summary

    moved = json.loads(json.dumps(before))
    moved["items"][0]["state"] = "in_progress"
    state_change = kind.compare(before, moved, spec)
    assert isinstance(state_change, Change)
    assert "act_now → in_progress" in state_change.summary

    health_spec = ProbeSpec.model_validate({"kind": "syndex", "query": "health"})
    health_before = {
        "ids": ["containers"],
        "items": [{"id": "containers", "state": "problem", "counts": {"problems": 1}}],
    }
    assert kind.compare(health_before, dict(health_before), health_spec) is None
    health_after = {
        "ids": ["containers"],
        "items": [{"id": "containers", "state": "problem", "counts": {"problems": 2}}],
    }
    assert isinstance(kind.compare(health_before, health_after, health_spec), Change)


# ---------------------------------------------------------------------------
# Validation, rate limits and fetch safety.
# ---------------------------------------------------------------------------


VALID_SPECS = [
    {"kind": "http", "url": PUBLIC_URL, "mode": "status"},
    {"kind": "http", "url": PUBLIC_URL, "mode": "selector", "selector": "#title"},
    {"kind": "http", "url": PUBLIC_URL, "mode": "json_path", "json_path": "info.version"},
    {"kind": "http", "url": PUBLIC_URL, "mode": "regex", "pattern": r"v(\d+)"},
    {"kind": "rss", "url": PUBLIC_URL + "feed.xml"},
    {"kind": "github_release", "repo": "owner/name"},
    {"kind": "github_release", "repo": "owner/name", "include_prereleases": True},
    {"kind": "pypi", "package": "fixture-pkg"},
    {"kind": "npm", "package": "@scope/fixture"},
    {"kind": "docker_tag", "image": "owner/fixture"},
    {"kind": "docker_tag", "image": "owner/fixture", "tag_pattern": r"^v(\d+)\.(\d+)\.(\d+)$"},
    {"kind": "ha_state", "entity_id": "sensor.office_temperature"},
    {"kind": "ha_state", "entity_id": "sensor.office_temperature", "attribute": "temperature"},
    {"kind": "syndex", "query": "incidents", "filter": "jellyfin"},
    {"kind": "syndex", "query": "health"},
]


@pytest.mark.parametrize("data", VALID_SPECS)
def test_valid_kind_specs_validate_and_round_trip_a_stored_dump(data):
    parsed = ProbeSpec.model_validate(data)
    assert parsed.kind == data["kind"]
    reparsed = ProbeSpec.model_validate(parsed.model_dump(mode="python"))
    assert reparsed == parsed


@pytest.mark.parametrize("data", [
    {"kind": "http"},
    {"kind": "http", "url": PUBLIC_URL},
    {"kind": "http", "url": "ftp://93.184.216.34/file", "mode": "status"},
    {"kind": "http", "url": "https://user:pass@93.184.216.34/", "mode": "status"},
    {"kind": "http", "url": "https://93.184.216.34/", "mode": "selector"},
    {"kind": "http", "url": "https://93.184.216.34/", "mode": "json_path"},
    {"kind": "http", "url": "https://93.184.216.34/", "mode": "regex"},
    {"kind": "http", "url": PUBLIC_URL, "mode": "regex", "pattern": "["},
    {"kind": "http", "url": PUBLIC_URL, "mode": "status", "selector": "#title"},
    {"kind": "http", "url": PUBLIC_URL, "mode": "hash", "pattern": "x"},
    {"kind": "http", "url": PUBLIC_URL, "mode": "bogus"},
    {"kind": "rss"},
    {"kind": "rss", "url": "not a url"},
    {"kind": "github_release"},
    {"kind": "github_release", "repo": "not-a-repo"},
    {"kind": "github_release", "repo": "a/b/c"},
    {"kind": "pypi"},
    {"kind": "pypi", "package": "bad package"},
    {"kind": "npm"},
    {"kind": "npm", "package": "@scope/"},
    {"kind": "docker_tag"},
    {"kind": "docker_tag", "image": "nginx"},
    {"kind": "docker_tag", "image": "a/b/c"},
    {"kind": "docker_tag", "image": "owner/fixture", "tag_pattern": "["},
    {"kind": "docker_tag", "image": "owner/fixture", "tag_pattern": "  "},
    {"kind": "ha_state"},
    {"kind": "ha_state", "entity_id": "sensor"},
    {"kind": "ha_state", "entity_id": "Sensor.Upper"},
    {"kind": "ha_state", "entity_id": "sensor.ok", "attribute": "  "},
    {"kind": "syndex"},
    {"kind": "syndex", "query": "other"},
    {"kind": "syndex", "query": "health", "filter": " "},
    {"kind": "pypi", "package": "fixture-pkg", "repo": "o/r"},
    {"kind": "pypi", "package": "fixture-pkg", "unknown": True},
    {"kind": "pypi", "package": "fixture-pkg", "every_minutes": 4},
    {"kind": "http", "url": PUBLIC_URL, "mode": "status", "every_minutes": 0},
    {"kind": "../bad"},
    {"kind": "fixture", "url": PUBLIC_URL},
])
def test_invalid_kind_specs_are_rejected(data):
    with pytest.raises(ValidationError):
        ProbeSpec.model_validate(data)


def test_unknown_kind_fallback_still_accepts_common_fields_for_the_engine_tests():
    spec = ProbeSpec.model_validate({"kind": "fixture", "every_minutes": 10})
    assert spec.kind == "fixture" and spec.every_minutes == 10


def test_ha_state_rejects_a_blocklisted_entity_through_the_hive_context():
    context_with_block = HiveContext(ha_blocklist=frozenset({"sensor.blocked"}))
    with pytest.raises(ValidationError, match="blocklist"):
        ProbeSpec.model_validate(
            {"kind": "ha_state", "entity_id": "sensor.blocked"}, context=context_with_block,
        )
    with pytest.raises(ValidationError, match="blocklist"):
        AutomationDef.model_validate({
            "slug": "blocked-probe", "person_key": "alice", "title": "Blocked watch",
            "instruction": "Watch a synthetic sensor.", "trigger": {"type": "manual"},
            "probe": {"kind": "ha_state", "entity_id": "sensor.blocked"},
        }, context=context_with_block)
    allowed = ProbeSpec.model_validate(
        {"kind": "ha_state", "entity_id": "sensor.allowed"}, context=context_with_block,
    )
    assert allowed.entity_id == "sensor.allowed"
    # Without a validation context no blocklist is known; that path is for pure schema tests.
    assert ProbeSpec.model_validate(
        {"kind": "ha_state", "entity_id": "sensor.blocked"},
    ).entity_id == "sensor.blocked"


def test_builtin_rate_limits_match_the_spec_table():
    expected = {
        "http": (30, 3600, "host"),
        "rss": (12, 3600, "host"),
        "github_release": (50, 3600, "global"),
        "pypi": (60, 3600, "global"),
        "npm": (60, 3600, "global"),
        "docker_tag": (30, 3600, "global"),
        "ha_state": (60, 3600, "host"),
        "syndex": (12, 3600, "host"),
    }
    assert set(expected) <= set(KINDS)
    for name, (calls, per_seconds, scope) in expected.items():
        kind = KINDS[name]
        assert kind.spec is ProbeSpec
        assert (kind.rate.calls, kind.rate.per_seconds, kind.rate.scope) == (
            calls, per_seconds, scope,
        ), name


def test_private_addresses_are_refused_before_any_request():
    called = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request)
        return httpx.Response(200, content=b"secret")

    spec = ProbeSpec.model_validate({"kind": "http", "url": "http://127.0.0.1/secret", "mode": "hash"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await KINDS["http"].fetch(spec, client, context())

    with pytest.raises(LookupError, match=web_fetch.REFUSED_HOST):
        asyncio.run(go())
    assert called == []


def test_response_cap_and_timeout_are_enforced():
    assert TIMEOUT_SECONDS == 10.0
    body = b"x" * (MAX_RESPONSE_BYTES + 16)
    spec = ProbeSpec.model_validate({"kind": "http", "url": PUBLIC_URL, "mode": "hash"})

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
        ) as client:
            return await KINDS["http"].fetch(spec, client, context())

    with pytest.raises(LookupError, match="512 KB cap"):
        asyncio.run(go())
