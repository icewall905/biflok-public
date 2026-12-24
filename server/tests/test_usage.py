"""Usage telemetry: model-call metering, attribution, endpoint counts and the report."""

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import llm, usage
from biflok.config import Backend

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_usage_[0-9a-f]{12}")
BACKEND = Backend(url="http://model.test/v1", model="qwen-test")


@pytest.fixture(autouse=True)
def empty_buffers():
    usage._calls.clear()
    usage._requests.clear()
    yield
    usage._calls.clear()
    usage._requests.clear()


def reply(content: str, usage_counts: dict | None = None) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        body = {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]}
        if usage_counts is not None:
            body["usage"] = usage_counts
        return httpx.Response(200, json=body)
    return httpx.MockTransport(handle)


def test_complete_records_reported_tokens_under_its_scope():
    asyncio.run(_test_complete_records_reported_tokens_under_its_scope())


async def _test_complete_records_reported_tokens_under_its_scope():
    async with httpx.AsyncClient(transport=reply("hi there", {"prompt_tokens": 40, "completion_tokens": 3})) as client:
        with usage.scope("hive", "Scout", "board_turn:lounge", 12):
            assert await llm.complete(client, BACKEND, [{"role": "user", "content": "hello"}], 5) == "hi there"
    [call] = usage._calls
    assert (call["agent_kind"], call["agent"], call["detail"], call["run_id"]) == ("hive", "Scout", "board_turn:lounge", 12)
    assert (call["prompt_tokens"], call["completion_tokens"], call["estimated"], call["ok"]) == (40, 3, False, True)
    assert (call["endpoint"], call["model"], call["mode"]) == ("model.test", "qwen-test", "complete")


def test_missing_usage_is_estimated_and_failures_are_recorded():
    asyncio.run(_test_missing_usage_is_estimated_and_failures_are_recorded())


async def _test_missing_usage_is_estimated_and_failures_are_recorded():
    async with httpx.AsyncClient(transport=reply("a" * 40)) as client:
        await llm.complete(client, BACKEND, [{"role": "user", "content": "b" * 80}], 5)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
        with pytest.raises(llm.ModelError):
            await llm.complete(client, BACKEND, [{"role": "user", "content": "x"}], 5)
    estimated, failed = usage._calls
    assert (estimated["agent_kind"], estimated["estimated"]) == ("system", True)
    assert (estimated["prompt_tokens"], estimated["completion_tokens"]) == (20, 10)
    assert (failed["ok"], failed["error"]) == (False, failed["error"]) and failed["error"]


def test_stream_counts_what_was_written():
    asyncio.run(_test_stream_counts_what_was_written())


async def _test_stream_counts_what_was_written():
    lines = "\n".join([
        'data: {"choices":[{"delta":{"content":"Hello "}}]}',
        'data: {"choices":[{"delta":{"content":"world"},"finish_reason":"stop"}]}',
        "data: [DONE]", ""])
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=lines))
    async with httpx.AsyncClient(transport=transport) as client:
        with usage.scope("turn", "stream"):
            parts = [part async for part in llm.stream_backend(client, BACKEND, [{"role": "user", "content": "hey"}], 5)]
    assert "".join(parts) == "Hello world"
    [call] = usage._calls
    assert (call["mode"], call["agent_kind"], call["estimated"], call["ok"]) == ("stream", "turn", True, True)
    assert call["completion_tokens"] == 4  # about four characters a token, per part


def test_outer_scope_wins_when_asked():
    with usage.scope("hive", "Scout"):
        with usage.scope("standing_task", "owner", override=False):
            assert usage._scope.get().kind == "hive"
        with usage.scope("team", "Crew"):
            assert usage._scope.get().kind == "team"
    assert usage._scope.get() is None


def test_requests_are_counted_per_hour_route_and_status():
    usage.count_request("GET", "/admin/api/workbench/usage", 200, 12)
    usage.count_request("GET", "/admin/api/workbench/usage", 200, 30)
    usage.count_request("GET", "/admin/api/workbench/usage", 500, 5)
    counts = {key[2:]: value for key, value in usage._requests.items()}
    assert counts == {("/admin/api/workbench/usage", 200): [2, 42, 30], ("/admin/api/workbench/usage", 500): [1, 5, 5]}


# ---- Database ----------------------------------------------------------------------------

def maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        pytest.skip("no disposable database")
    return make_url(value).set(drivername="postgresql+asyncpg")


async def _admin(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def _alembic(url: URL, database: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"), "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "", "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "", "BIFLOK_DB_PORT": str(url.port or 5432), "POSTGRES_DB": database,
    }
    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=SERVER,
                            env=environment, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr


def test_flush_and_report_against_a_fresh_install():
    asyncio.run(_test_flush_and_report_against_a_fresh_install())


async def _test_flush_and_report_against_a_fresh_install():
    admin = maintenance_url()
    name = f"bf_usage_{uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    await _admin(admin, f'CREATE DATABASE "{name}" TEMPLATE template0')
    engine = create_async_engine(admin.set(database=name), poolclass=NullPool)
    try:
        _alembic(admin, name)
        with usage.scope("turn", "console"):
            usage.record_call(BACKEND, "complete", prompt_tokens=1000, completion_tokens=200,
                              estimated=False, ms=120, ok=True)
        usage.record_call(BACKEND, "tools", prompt_tokens=500, completion_tokens=0,
                          estimated=True, ms=40, ok=False, error="timeout")
        usage.count_request("GET", "/healthy", 200, 10)
        usage.count_request("POST", "/v1/turns", 502, 900)
        await usage.flush(engine)
        usage.count_request("GET", "/healthy", 200, 20)
        await usage.flush(engine)
        await usage.save_prices(engine, "tester", {"qwen-test": {"input": 1.0, "output": 10.0}})

        report = await usage.report(engine, 7)
        summary = report["summary"]
        assert (summary["calls"], summary["failures"], summary["prompt_tokens"], summary["completion_tokens"]) \
            == (2, 1, 1500, 200)
        assert summary["cost"] == pytest.approx((1500 * 1 + 200 * 10) / 1e6)
        assert (summary["api_calls"], summary["api_server_errors"]) == (3, 1)
        agents = {(row["agent_kind"], row["agent"]): row for row in report["agents"]}
        assert agents[("turn", "console")]["completion_tokens"] == 200
        endpoints = {row["route"]: row for row in report["endpoints"]}
        assert endpoints["/healthy"]["calls"] == 2 and endpoints["/healthy"]["max_ms"] == 20
        [failure] = report["failures"]
        assert (failure["error"], failure["mode"], failure["agent_kind"], failure["calls"]) == ("timeout", "tools", "system", 1)
        assert report["prices"] == {"qwen-test": {"input": 1.0, "output": 10.0}}
        assert report["bees"] and report["days"][0]["api_calls"] == 3
        async with engine.begin() as connection:
            await usage.prune(connection, 1)
    finally:
        await engine.dispose()
        await _admin(admin, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
