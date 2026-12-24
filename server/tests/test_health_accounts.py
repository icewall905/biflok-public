"""The Health bee's account kinds: healthhub and lifehub_mcp (HB-04).

A healthhub account is one person's HealthHub agent API (base URL + bearer token); a
lifehub_mcp account is the Life Hub read-only MCP (endpoint URL + bearer token). The
connection check asks HealthHub ``GET /api/agent/v1/me`` and answers with the subject and
scopes it names, and walks the Life Hub MCP session through ``tools/list``. HTTPS is
required except towards an RFC1918 address; PantryNanny keeps its HTTPS-only rule. No
message ever carries the secret or the upstream answer's own text.
"""

import asyncio
import json
import os

import httpx
import pytest

from biflok.accounts import (
    HEALTH_ACCOUNT_KINDS, REQUIRED, TESTABLE_KINDS, AccountDraft, check_connection, checked_config,
)

HEALTHHUB = {"url": "https://health.example"}
LIFEHUB = {"url": "https://life.example/mcp"}
ME = {"subject": "@hugo:health.example", "display_name": "Hugo",
      "can_act_for": ["@mila:health.example"], "scopes": ["read", "write"], "api_version": "1"}
LIFEHUB_TOOL_NAMES = ("get_today_summary", "get_daily_logs", "get_health_events", "get_energy_events",
                      "get_metrics", "get_symptoms", "get_medications")
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


def lifehub_hub(seen, *, name="healthhub-readonly", tools=None, session=None):
    """A Life Hub MCP fake: initialize, the initialized notification, then tools/list."""
    tools = LIFEHUB_TOOL_NAMES if tools is None else tools

    def answer(request):
        seen.append(request)
        method = json.loads(request.content).get("method")
        if method == "initialize":
            headers = {"Mcp-Session-Id": session} if session else {}
            return httpx.Response(200, headers=headers, json={
                "jsonrpc": "2.0", "id": 1, "result": {
                    "protocolVersion": "2025-06-18", "capabilities": {},
                    "serverInfo": {"name": name, "version": "1.0"}}})
        if method == "notifications/initialized":
            return httpx.Response(202)
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": tool} for tool in tools]}})

    return answer


def test_the_health_kinds_are_known_testable_and_require_their_url():
    assert HEALTH_ACCOUNT_KINDS == ("healthhub", "lifehub_mcp")
    for kind in HEALTH_ACCOUNT_KINDS:
        assert kind in TESTABLE_KINDS
        assert REQUIRED[kind] == ("url",)
        assert AccountDraft(kind=kind, label="Health").kind == kind
    with pytest.raises(ValueError):
        AccountDraft(kind="sonarr", label="Nope")
    # A testable kind without a stored secret says so before any network call.
    result = asyncio.run(check_connection("healthhub", HEALTHHUB, None))
    assert result == {"ok": False, "message": "Store this account's secret before testing it."}


def test_a_healthhub_check_returns_the_subject_and_scopes():
    seen = []

    def hub(request):
        seen.append(request)
        return httpx.Response(200, json=ME)

    result = asyncio.run(check_connection(
        "healthhub", HEALTHHUB, "healthhub-fixture-token", transport=httpx.MockTransport(hub)))
    assert result == {"ok": True, "subject": "@hugo:health.example", "scopes": ["read", "write"],
                      "message": "Connected to HealthHub."}
    (request,) = seen
    assert request.method == "GET"
    assert str(request.url) == "https://health.example/api/agent/v1/me"
    assert request.headers["authorization"] == "Bearer healthhub-fixture-token"
    assert "healthhub-fixture-token" not in json.dumps(result)


def test_a_healthhub_check_says_token_rejected_and_names_no_secret():
    def refusing(request):
        return httpx.Response(401, json={"error": {
            "code": "unauthorized", "message": "healthhub-fixture-token is unknown"}})

    refused = asyncio.run(check_connection(
        "healthhub", HEALTHHUB, "healthhub-fixture-token", transport=httpx.MockTransport(refusing)))
    assert refused["ok"] is False
    assert "token rejected" in refused["message"]
    assert "healthhub-fixture-token" not in json.dumps(refused)

    def forbidden(request):
        return httpx.Response(403, json={"error": {"code": "missing_scope"}})

    scoped = asyncio.run(check_connection(
        "healthhub", HEALTHHUB, "healthhub-fixture-token", transport=httpx.MockTransport(forbidden)))
    assert scoped["ok"] is False
    assert "healthhub-fixture-token" not in json.dumps(scoped)


def test_a_healthhub_check_answers_odd_replies_without_leaking():
    def broken(request):
        return httpx.Response(500, text="healthhub-fixture-token broke the server")

    answered = asyncio.run(check_connection(
        "healthhub", HEALTHHUB, "healthhub-fixture-token", transport=httpx.MockTransport(broken)))
    assert answered == {"ok": False, "message": "HealthHub answered 500."}

    def not_the_api(request):
        return httpx.Response(200, json={"hello": "world"})

    strange = asyncio.run(check_connection(
        "healthhub", HEALTHHUB, "healthhub-fixture-token", transport=httpx.MockTransport(not_the_api)))
    assert strange["ok"] is False
    assert "agent API" in strange["message"]

    def unreachable(request):
        raise httpx.ConnectError("fixture refusal", request=request)

    down = asyncio.run(check_connection(
        "healthhub", HEALTHHUB, "healthhub-fixture-token", transport=httpx.MockTransport(unreachable)))
    assert down == {"ok": False, "message": "Could not reach HealthHub."}
    assert "fixture refusal" not in down["message"]

    def slow(request):
        raise httpx.ReadTimeout("fixture timeout", request=request)

    late = asyncio.run(check_connection(
        "healthhub", HEALTHHUB, "healthhub-fixture-token", transport=httpx.MockTransport(slow)))
    assert late == {"ok": False, "message": "HealthHub did not answer in time."}

    missing = asyncio.run(check_connection("healthhub", {}, "healthhub-fixture-token"))
    assert missing == {"ok": False, "message": "Set the HealthHub URL before testing this account."}
    assert "healthhub-fixture-token" not in json.dumps(missing)


def test_health_urls_need_https_except_on_a_private_address():
    # Saving the account refuses a plain-HTTP public URL and one with a query or fragment.
    for bad in ("http://health.example", "https://health.example/?x=1", "https://health.example/#f"):
        for kind in HEALTH_ACCOUNT_KINDS:
            with pytest.raises(ValueError):
                checked_config(kind, {"url": bad})
    # A private address may keep plain HTTP, and HTTPS is always fine.
    assert checked_config("healthhub", {"url": "http://192.168.1.20:8000"}) == {
        "url": "http://192.168.1.20:8000"}
    assert checked_config("lifehub_mcp", {"url": "http://10.0.0.5/mcp"}) == {"url": "http://10.0.0.5/mcp"}
    assert checked_config("healthhub", HEALTHHUB) == HEALTHHUB

    # The check itself enforces the same rule.
    refused = asyncio.run(check_connection("healthhub", {"url": "http://health.example"}, "token"))
    assert refused["ok"] is False and "HTTPS" in refused["message"]
    private = asyncio.run(check_connection(
        "healthhub", {"url": "http://192.168.1.20:8000"}, "token",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=ME))))
    assert private["ok"] is True
    # PantryNanny keeps its HTTPS-only rule, with no private-address exception.
    pantry = asyncio.run(check_connection(
        "pantrynanny", {"url": "http://192.168.1.20/api/mcp"}, "token"))
    assert pantry == {"ok": False, "message": "The PantryNanny MCP URL must use HTTPS."}


def test_a_lifehub_check_walks_the_session_and_lists_tools():
    seen = []
    result = asyncio.run(check_connection(
        "lifehub_mcp", LIFEHUB, "lifehub-fixture-token",
        transport=httpx.MockTransport(lifehub_hub(seen, session="session-1"))))
    assert result == {"ok": True, "message": "Connected to the Life Hub MCP."}
    assert [json.loads(request.content).get("method") for request in seen] == [
        "initialize", "notifications/initialized", "tools/list"]
    for request in seen:
        assert str(request.url) == "https://life.example/mcp"
        assert request.headers["authorization"] == "Bearer lifehub-fixture-token"
        assert request.headers["accept"] == "application/json, text/event-stream"
    # The session the initialize answer named is carried on the follow-up posts.
    assert "mcp-session-id" not in seen[0].headers
    assert seen[1].headers["mcp-session-id"] == "session-1"
    assert seen[2].headers["mcp-session-id"] == "session-1"
    assert "lifehub-fixture-token" not in json.dumps(result)


def test_a_lifehub_check_refuses_a_stranger_server_or_missing_tools():
    wrong = asyncio.run(check_connection(
        "lifehub_mcp", LIFEHUB, "lifehub-fixture-token",
        transport=httpx.MockTransport(lifehub_hub([], name="some-other-server"))))
    assert wrong == {"ok": False,
                     "message": "The URL did not answer as the Life Hub MCP. Use its /mcp endpoint."}

    thin = asyncio.run(check_connection(
        "lifehub_mcp", LIFEHUB, "lifehub-fixture-token",
        transport=httpx.MockTransport(lifehub_hub([], tools=["get_metrics"]))))
    assert thin["ok"] is False
    assert "did not list the tools" in thin["message"]

    def refusing(request):
        return httpx.Response(401, json={"error": "lifehub-fixture-token is unknown"})

    refused = asyncio.run(check_connection(
        "lifehub_mcp", LIFEHUB, "lifehub-fixture-token", transport=httpx.MockTransport(refusing)))
    assert refused == {"ok": False, "message": "The Life Hub MCP rejected that token."}
    assert "lifehub-fixture-token" not in json.dumps(refused)


def test_a_lifehub_check_survives_non_text_tool_names():
    # A tools/list answer is untrusted upstream text: a tool whose name is a list or a
    # dict is read as no name at all, and the check answers its fixed message, not a raise.
    result = asyncio.run(check_connection(
        "lifehub_mcp", LIFEHUB, "lifehub-fixture-token",
        transport=httpx.MockTransport(lifehub_hub([], tools=[
            ["get_metrics"], {"nested": "get_symptoms"},
            "get_medications", "get_today_summary"]))))
    assert result == {"ok": False, "message": "The Life Hub MCP did not list the tools Biflok reads; "
                                              "check the endpoint and the token."}
    assert "lifehub-fixture-token" not in json.dumps(result)


def test_the_mcp_service_parameter_keeps_the_syndex_answers():
    def hub(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "serverInfo": {"name": "syndex-hub", "version": "0.4.2"}}})

    # Syndex keeps answering over plain HTTP and names itself as before.
    result = asyncio.run(check_connection(
        "syndex", {"url": "http://syndex.example/mcp"}, "syndex-api-key",
        transport=httpx.MockTransport(hub)))
    assert result == {"ok": True, "message": "Reached the Syndex hub syndex-hub (version 0.4.2)."}

    refused = asyncio.run(check_connection(
        "syndex", {"url": "https://syndex.example/mcp"}, "syndex-api-key",
        transport=httpx.MockTransport(lambda request: httpx.Response(401))))
    assert refused == {"ok": False, "message": "The Syndex hub rejected that API key."}


@requires_database
def test_the_health_kinds_are_stored_and_tested_through_the_console():
    from test_accounts_api import Console

    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"/admin/api/people/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "healthhub", "label": "HealthHub", "config": HEALTHHUB,
                    "secret": "healthhub-fixture-token"})
                assert created.status_code == 201, created.text
                assert created.json()["kind"] == "healthhub"
                assert created.json()["configured"] is True
                assert "healthhub-fixture-token" not in created.text

                # The URL is required, and plain HTTP is refused off a private address.
                missing = await api.post(root, json={"kind": "healthhub", "label": "No URL"})
                assert missing.status_code == 422
                refused = await api.post(root, json={
                    "kind": "healthhub", "label": "Plain", "config": {"url": "http://health.example"}})
                assert refused.status_code == 422
                private = await api.post(root, json={
                    "kind": "lifehub_mcp", "label": "Life Hub", "secret": "lifehub-fixture-token",
                    "config": {"url": "http://192.168.1.20:8000/mcp"}})
                assert private.status_code == 201, private.text

                seen = []

                def hub(request):
                    seen.append(request)
                    return httpx.Response(200, json=ME)

                console.app.state.account_transport = httpx.MockTransport(hub)
                tested = await api.post(f"{root}/{created.json()['id']}/test")
                assert tested.status_code == 200, tested.text
                assert tested.json()["message"] == "Connected to HealthHub."
                assert tested.json()["account"]["verified_at"] is not None
                assert "healthhub-fixture-token" not in tested.text
                (request,) = seen
                assert str(request.url) == "https://health.example/api/agent/v1/me"

                life_seen = []
                console.app.state.account_transport = httpx.MockTransport(lifehub_hub(life_seen))
                life_tested = await api.post(f"{root}/{private.json()['id']}/test")
                assert life_tested.status_code == 200, life_tested.text
                assert life_tested.json()["message"] == "Connected to the Life Hub MCP."
                assert "lifehub-fixture-token" not in life_tested.text

    asyncio.run(exercise())
