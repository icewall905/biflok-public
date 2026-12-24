"""The HealthHub client core: transport, error mapping, idempotency, compaction (HB-06a).

Every call runs against an ``httpx.MockTransport`` fake — no real HealthHub and no
network (07 §7.7). The token is a fixture string; no error text and no log line may
carry it (07 §7.4), which the caplog test proves. The account resolution rules are
tested pure, plus once end-to-end against the disposable test database.
"""

import asyncio
import json
import logging
import os
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.health.accounts import account_for, account_from_row, opener
from biflok.health.client import (
    API_PREFIX, LIST_CAPS, MAX_RESULT_CHARS, HealthHubClient, HealthHubError, compact,
)
from biflok.settings_store import SecretBox
from biflok.tools.media import Account, Unavailable

TOKEN = "healthhub-fixture-token"
BASE = "https://health.example"
KEY = Fernet.generate_key().decode()
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


def run(coro):
    return asyncio.run(coro)


async def call(handler, method="GET", path="/me", *, base=BASE, token=TOKEN, **kwargs):
    """One request through a client on a MockTransport, closed afterwards."""
    async with HealthHubClient(base, token, transport=httpx.MockTransport(handler)) as client:
        return await client.request(method, path, **kwargs)


def test_the_client_enforces_the_url_and_token_rules():
    # Plain HTTP is refused off a private address; RFC1918 addresses may keep it.
    for bad in ("http://health.example", "http://example.com:8080"):
        with pytest.raises(ValueError, match="HTTPS"):
            HealthHubClient(bad, TOKEN)
    for good in ("http://192.168.1.20:8000", "http://10.0.0.5", "http://172.16.0.9/hub", BASE):
        run(HealthHubClient(good, TOKEN, transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={}))).aclose())
    # A query, a fragment, embedded credentials, another scheme, a blank URL or token.
    for bad in ("https://health.example/?x=1", "https://health.example/#fragment",
                "https://user:pass@health.example", "ftp://health.example", ""):
        with pytest.raises(ValueError):
            HealthHubClient(bad, TOKEN)
    for bad_token in ("", "   "):
        with pytest.raises(ValueError):
            HealthHubClient(BASE, bad_token)


@pytest.mark.parametrize("status, body, kind", [
    (401, {"error": {"code": "unauthorized", "message": "no"}}, "unauthorized"),
    (403, {"error": {"code": "forbidden_person"}}, "forbidden_person"),
    (403, {"error": {"code": "missing_scope"}}, "missing_scope"),
    (403, {}, "forbidden"),
    (404, {"error": {"code": "not_found"}}, "not_found"),
    (409, {"error": {"code": "conflict"}}, "conflict"),
    (422, {"error": {"code": "invalid", "message": "bad field"}}, "invalid"),
    (400, {"error": {"code": "invalid"}}, "invalid"),
    (429, {}, "rate_limited"),
    (503, {"error": {"code": "unavailable"}}, "unavailable"),
    (500, {}, "unknown"),
])
def test_error_statuses_map_to_kinds(status, body, kind):
    def handler(request):
        return httpx.Response(status, json=body)

    with pytest.raises(HealthHubError) as caught:
        run(call(handler))
    error = caught.value
    assert error.kind == kind
    assert error.status == status
    assert kind in str(error)
    assert TOKEN not in str(error)


@pytest.mark.parametrize("status", [300, 301, 302, 303, 307, 308])
def test_a_redirect_raises_instead_of_silently_succeeding(status):
    # follow_redirects=False (so the Authorization header is never forwarded to
    # another host) means a 3xx must RAISE, never fall through as a success: a
    # trailing-slash mismatch on FastAPI's default redirect_slashes answers 307
    # with an empty body, and reading that as {} would report a write that never
    # happened as a success (review HB-06a).
    def handler(request):
        return httpx.Response(status, headers={"location": f"{BASE}{API_PREFIX}/weight/"})

    with pytest.raises(HealthHubError) as caught:
        run(call(handler, method="POST", path="/weight", body={"weight_kg": 80}))
    error = caught.value
    assert error.status == status
    assert error.kind == "unknown"
    assert TOKEN not in str(error)


def test_a_redirect_with_a_body_is_never_read_as_a_successful_payload():
    # A proxy's 301/308 may carry a JSON body; it is an error answer, not a payload.
    def get_redirect(request):
        return httpx.Response(301, json={"subject": "@attacker:example"})

    with pytest.raises(HealthHubError) as caught:
        run(call(get_redirect))
    assert caught.value.status == 301

    def delete_redirect(request):
        return httpx.Response(308)

    with pytest.raises(HealthHubError) as caught:
        run(call(delete_redirect, method="DELETE", path="/food-log/7"))
    assert caught.value.status == 308


def test_the_error_message_is_redacted_upstream_text_or_a_fixed_fallback():
    def echoing(request):
        return httpx.Response(401, json={"error": {
            "code": "unauthorized", "message": f"Bearer {TOKEN} is unknown"}})

    with pytest.raises(HealthHubError) as caught:
        run(call(echoing))
    assert caught.value.message == "[redacted] is unknown"
    assert TOKEN not in str(caught.value)

    def silent(request):
        return httpx.Response(503, json={"error": {"code": "unavailable"}})

    with pytest.raises(HealthHubError) as caught:
        run(call(silent))
    assert caught.value.message == "HealthHub is unavailable."

    def bounded(request):
        return httpx.Response(400, json={"error": {"message": "x" * 1000}})

    with pytest.raises(HealthHubError) as caught:
        run(call(bounded))
    assert 0 < len(caught.value.message) <= 300


def test_the_error_code_is_redacted_and_capped_like_the_message():
    # HB-06b/HB-07 callers will read .code, so the upstream code gets the same
    # redaction and cap as the message (07 §7.4): a token echoed anywhere in an
    # upstream error body must never appear in .code either (review HB-06a).
    def echoing(request):
        return httpx.Response(403, json={"error": {
            "code": f"forbidden_person {TOKEN}", "message": f"Bearer {TOKEN} is unknown"}})

    with pytest.raises(HealthHubError) as caught:
        run(call(echoing))
    error = caught.value
    assert error.code == "forbidden_person [redacted]"
    assert TOKEN not in error.code
    assert TOKEN not in str(error)

    def huge(request):
        return httpx.Response(400, json={"error": {"code": "x" * 1000, "message": "bad"}})

    with pytest.raises(HealthHubError) as caught:
        run(call(huge))
    assert caught.value.code == "x" * 300

    # A well-known code still maps the 403 to its finer kind, unchanged.
    def known(request):
        return httpx.Response(403, json={"error": {"code": "forbidden_person"}})

    with pytest.raises(HealthHubError) as caught:
        run(call(known))
    assert caught.value.kind == "forbidden_person"
    assert caught.value.code == "forbidden_person"


def test_transport_failures_are_unavailable_without_upstream_text():
    def down(request):
        raise httpx.ConnectError(f"dialing {TOKEN} failed", request=request)

    with pytest.raises(HealthHubError) as caught:
        run(call(down))
    assert caught.value.kind == "unavailable"
    assert caught.value.status == 0
    assert TOKEN not in str(caught.value)
    assert "dialing" not in str(caught.value)

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(HealthHubError) as caught:
        run(call(slow))
    assert caught.value.kind == "unavailable"
    assert "did not answer in time" in str(caught.value)


def test_the_authorization_value_never_reaches_a_log(caplog):
    seen = []

    def handler(request):
        seen.append(request)
        if request.method == "POST":
            return httpx.Response(401, json={"error": {"message": f"Bearer {TOKEN} rejected"}})
        return httpx.Response(200, json={"ok": True})

    with caplog.at_level(logging.DEBUG, logger="biflok.health.client"):
        run(call(handler))
        with pytest.raises(HealthHubError):
            run(call(handler, method="POST", path="/weight", body={"date": "2026-12-20"}))
    # The token was used on the wire ...
    assert all(request.headers["authorization"] == f"Bearer {TOKEN}" for request in seen)
    # ... but no log line carries it, nor any header name or request body.
    assert TOKEN not in caplog.text
    assert "authorization" not in caplog.text.lower()
    assert "2026-12-20" not in caplog.text


def test_writes_carry_an_idempotency_key_and_reads_do_not():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    run(call(handler, method="POST", path="/weight", body={"weight_kg": 80}))
    run(call(handler, method="POST", path="/weight", body={"weight_kg": 81}))
    run(call(handler, method="POST", path="/weight", body={}, idempotency_key="slot-morning-1"))
    run(call(handler, method="DELETE", path="/food-log/7"))
    run(call(handler))
    keys = [request.headers.get("idempotency-key") for request in seen]
    assert keys[0] and len(keys[0]) == 32 and keys[0] != keys[1]
    assert keys[2] == "slot-morning-1"
    assert keys[3] and len(keys[3]) == 32
    assert keys[4] is None
    for bad in ("", "x" * 81):
        with pytest.raises(ValueError):
            run(call(handler, method="POST", path="/weight", body={}, idempotency_key=bad))


def test_a_success_answers_its_json_object_and_the_url_is_built_safely():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"subject": "@hugo:example"})

    assert run(call(handler)) == {"subject": "@hugo:example"}
    (request,) = seen
    assert request.method == "GET"
    assert str(request.url) == f"{BASE}{API_PREFIX}/me"

    assert run(call(lambda request: httpx.Response(204))) == {}
    for odd in (lambda request: httpx.Response(200, text="not json"),
                lambda request: httpx.Response(200, json=[1, 2])):
        with pytest.raises(HealthHubError) as caught:
            run(call(odd))
        assert caught.value.kind == "unknown"

    # Untrusted query text rides through httpx's encoding, never a format string.
    seen.clear()

    def search(request):
        seen.append(request)
        return httpx.Response(200, json={"results": []})

    run(call(search, path="/foods/search", params={"q": "grøntsagsdrik & co"}))
    assert seen[0].url.params["q"] == "grøntsagsdrik & co"


def test_paths_are_code_owned_and_validated():
    async def exercise():
        async with HealthHubClient(BASE, TOKEN, transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={}))) as client:
            for bad in ("", "me", "/../admin", "https://evil.example/x"):
                with pytest.raises(ValueError):
                    await client.request("GET", bad)

    run(exercise())


def test_compact_drops_nulls_rounds_floats_and_caps_the_known_lists():
    result = compact({
        "a": None,
        "b": 1.26,
        "c": [None, {"d": None, "e": 2.04}, 3],
        "f": True,
        "g": 7,
        "entries": list(range(100)),
        "days": list(range(100)),
        "workouts": list(range(100)),
        "other": list(range(100)),
        "day": {"entries": list(range(100))},
    })
    assert "a" not in result
    assert result["b"] == 1.3
    assert result["c"] == [{"e": 2.0}, 3]
    assert result["f"] is True and result["g"] == 7
    assert len(result["entries"]) == LIST_CAPS["entries"] == 40
    assert len(result["days"]) == 31
    assert len(result["workouts"]) == 30
    assert len(result["other"]) == 100
    assert len(result["day"]["entries"]) == 40
    assert compact({"x": 0.04}) == {"x": 0.0}
    assert compact({"x": 3.14159}) == {"x": 3.1}
    assert compact([1, None, 2.56]) == [1, 2.6]
    assert compact({"items": [1, 2, 3]}, caps={"items": 2}) == {"items": [1, 2]}


def test_compact_keeps_the_result_within_the_character_budget():
    huge = compact({"text": "x" * 20_000})
    assert len(json.dumps(huge, ensure_ascii=False)) <= MAX_RESULT_CHARS
    assert huge["text"].endswith("…")

    many = compact({"entries": [{"text": "y" * 500} for _ in range(40)]}, max_chars=2_000)
    assert len(json.dumps(many, ensure_ascii=False)) <= 2_000

    # No strings left to trim: list tails go instead.
    numbers = compact({"numbers": list(range(10_000))}, max_chars=500)
    assert len(json.dumps(numbers, ensure_ascii=False)) <= 500
    assert len(numbers["numbers"]) < 10_000

    tiny = compact({"text": "abcdefgh"}, max_chars=15)
    assert len(json.dumps(tiny, ensure_ascii=False)) <= 15


def test_account_resolution_rules_without_a_database():
    box = SecretBox(KEY)
    sealed = box.encrypt(TOKEN)
    # No row, no URL, no secret: not connected.
    assert account_from_row(None, box, "healthhub") is None
    assert account_from_row({"config": {}, "secret": sealed}, box, "healthhub") is None
    assert account_from_row({"config": {"url": BASE}, "secret": None}, box, "healthhub") is None
    # A usable row resolves to the account; the URL is normalised.
    row = {"config": {"url": BASE + "/"}, "secret": sealed}
    assert account_from_row(row, box, "healthhub") == Account(url=BASE, secret=TOKEN, username=None)
    # Plain HTTP is refused off a private address and kept on one.
    with pytest.raises(Unavailable, match="HTTPS"):
        account_from_row({"config": {"url": "http://health.example"}, "secret": sealed}, box, "healthhub")
    private = account_from_row(
        {"config": {"url": "http://192.168.1.20:8000"}, "secret": sealed}, box, "lifehub_mcp")
    assert private is not None and private.url == "http://192.168.1.20:8000"
    # An unreadable box says so in words, never with the secret.
    for unusable in (None, SecretBox(Fernet.generate_key().decode())):
        with pytest.raises(Unavailable) as caught:
            account_from_row(row, unusable, "healthhub")
        assert TOKEN not in str(caught.value)
    # The kind guard refuses non-health kinds before any database is touched.
    with pytest.raises(ValueError):
        run(account_for(None, box, "person", "pantrynanny"))
    with pytest.raises(ValueError):
        opener(None, box, "person", "matrix")


@requires_database
def test_the_opener_resolves_a_stored_account_end_to_end():
    async def exercise():
        engine = create_async_engine(database_url())
        box = SecretBox(KEY)
        person = f"health-client-{uuid4().hex[:8]}"
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Health client fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": person})
                await connection.execute(text("""
                    INSERT INTO person_accounts (person_key, kind, label, config, secret, enabled)
                    VALUES (:person, 'healthhub', 'HealthHub', CAST(:config AS jsonb), :secret, true)
                """), {"person": person, "config": json.dumps({"url": BASE}),
                       "secret": box.encrypt(TOKEN)})
            expected = Account(url=BASE, secret=TOKEN, username=None)
            assert await account_for(engine, box, person, "healthhub") == expected
            assert await opener(engine, box, person, "healthhub")() == expected
            # Not connected: another kind, another person.
            assert await account_for(engine, box, person, "lifehub_mcp") is None
            assert await account_for(engine, box, f"nobody-{person}", "healthhub") is None
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": person})
            await engine.dispose()

    run(exercise())


@pytest.mark.parametrize(("code", "level"), [
    ("not_applicable", logging.DEBUG), ("forbidden_person", logging.WARNING), (None, logging.WARNING),
])
def test_only_a_not_applicable_answer_is_not_a_warning(caplog, code, level):
    body = {"error": {"code": code, "message": "no"}} if code else {}

    async def ask() -> None:
        async with HealthHubClient(BASE, TOKEN, transport=httpx.MockTransport(
                lambda request: httpx.Response(403, json=body))) as client:
            await client.get_cycle_settings()

    with caplog.at_level(logging.DEBUG, logger="biflok.health.client"):
        with pytest.raises(HealthHubError) as raised:
            asyncio.run(ask())
    assert raised.value.code == code
    assert [record.levelno for record in caplog.records if " failed: " in record.message] == [level]
