"""W2-32 deep research reports: actions, console routes, delivery and worker.

Every fixture is synthetic. The worker and delivery tests use a patched run_report and
an inbox job on the disposable database; no live Home Assistant, Matrix, notification,
GitHub, registry, web, search or model call is made.
"""

from __future__ import annotations

import asyncio
import secrets
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.hive import actions
from biflok.hive.context import CallContext
from biflok.research import engine as research_engine
from biflok.research import stages as research_stages
from biflok.research import worker as research_worker

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    admin_context,
    database,
    hive_db,
    person_context,
    requires_database,
    run,
)


@pytest.fixture
def reports_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'rr-%'"))
            await connection.execute(text(
                "DELETE FROM research_reports WHERE person_key LIKE 'rr-%'"
            ))
            await connection.execute(text(
                "DELETE FROM admin_sessions WHERE username LIKE 'rr-%'"
            ))
            await connection.execute(text(
                "DELETE FROM person_identities WHERE person_key LIKE 'rr-%'"
            ))
            await connection.execute(text("DELETE FROM local_users WHERE username LIKE 'rr-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'rr-%'"))

    run(clean())
    yield hive_db
    run(clean())


async def make_person(engine, *, name: str = "Report fixture") -> str:
    key = f"rr-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind)
            VALUES (:key, :name, 'adult')
        """), {"key": key, "name": name})
    return key


async def make_console_user(engine, person_key: str, role: str) -> str:
    username = f"rr-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO local_users (username, password_hash, role)
            VALUES (:username, 'x', :role)
        """), {"username": username, "role": role})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:person, 'console_user', :username, 'verified')
        """), {"person": person_key, "username": username})
    return username


async def insert_source(engine, report_id: int, *, n: int = 1, url: str = "https://example.test/a"):
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO research_sources (report_id, n, url, title, fetched_at, notes)
            VALUES (:id, :n, :url, 'Example A', now(),
                    CAST(:notes AS jsonb))
        """), {
            "id": report_id, "n": n, "url": url,
            "notes": '[{"claim":"Alpha","quote":"Alpha fact."}]',
        })


async def mark_report(
    engine, report_id: int, status: str, *, summary: str | None = "Done summary.",
    body: str | None = "Report body [1].",
) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE research_reports
            SET status = :status, body = :body, summary = :summary,
                finished_at = CASE WHEN :terminal THEN now() ELSE finished_at END
            WHERE id = :id
        """), {
            "id": report_id, "status": status, "body": body, "summary": summary,
            "terminal": status in research_engine.TERMINAL,
        })


# ---------------------------------------------------------------------------
# Actions.
# ---------------------------------------------------------------------------


@requires_database
def test_research_start_validation_origin_and_reason(reports_db):
    run(_start_scenario(reports_db))


async def _start_scenario(engine):
    alice = await make_person(engine)
    ctx = person_context(engine, alice)
    started = await actions.call("research.start", {
        "question": "  What is the test fact?  ", "depth": "quick",
    }, ctx)
    assert set(started) == {"report_id", "status"}
    assert started["status"] == "queued"
    report = await research_engine.get_report(engine, started["report_id"])
    assert report["person_key"] == alice
    assert report["question"] == "What is the test fact?"
    assert report["depth"] == "quick"
    assert report["status"] == "queued"
    assert report["stats"]["origin"] == "console"

    voice = CallContext.for_person(alice, via="voice", engine=engine)
    voiced = await actions.call("research.start", {"question": "Spoken question?"}, voice)
    voice_report = await research_engine.get_report(engine, voiced["report_id"])
    assert voice_report["depth"] == "normal"
    assert voice_report["stats"]["origin"] == "voice"

    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.start", {"question": "   "}, ctx)
    assert error.value.code == "invalid"
    with pytest.raises(ValidationError):
        await actions.call("research.start", {"question": "x" * 1001}, ctx)
    with pytest.raises(ValidationError):
        await actions.call("research.start", {"question": "q", "depth": "extreme"}, ctx)

    token = CallContext.for_person(
        alice, via="mcp", author_kind="token", author_ref="token:1",
        token_name="fixture-token", engine=engine,
    )
    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.start", {"question": "Agent question"}, token)
    assert error.value.code == "invalid"
    allowed = await actions.call("research.start", {
        "question": "Agent question", "reason": "Owner asked",
    }, token)
    assert allowed["status"] == "queued"

    anonymous = CallContext.for_person(None, is_admin=True, engine=engine)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.start", {"question": "No owner"}, anonymous)
    assert error.value.code == "forbidden"

    # A failed run keeps the recorded origin in its final stats.
    async def exhausted(*_args, **_kwargs):
        raise research_stages.BudgetExhausted("model_calls")

    original_plan = research_stages.plan
    research_stages.plan = exhausted
    try:
        failed_id = await research_engine.create_report(
            engine, alice, "Origin survives failure?", "quick", origin="voice",
        )
        await research_engine.run_report(SimpleNamespace(db=engine), failed_id)
    finally:
        research_stages.plan = original_plan
    failed = await research_engine.get_report(engine, failed_id)
    assert failed["status"] == "failed"
    assert failed["stats"]["origin"] == "voice"


@requires_database
def test_research_visibility_status_get_list_and_pagination(reports_db):
    run(_visibility_scenario(reports_db))


async def _visibility_scenario(engine):
    alice = await make_person(engine)
    bob = await make_person(engine)
    admin = await make_person(engine)
    alice_ctx = person_context(engine, alice)
    bob_ctx = person_context(engine, bob)
    admin_ctx = admin_context(engine, admin)

    alice_reports = [
        (await actions.call("research.start", {"question": f"Alice question {n}"}, alice_ctx))
        ["report_id"]
        for n in range(3)
    ]
    bob_report = (
        await actions.call("research.start", {"question": "Bob question"}, bob_ctx)
    )["report_id"]
    target = alice_reports[-1]
    await insert_source(engine, target, n=1, url="https://example.test/a")
    await mark_report(engine, target, "done")

    status = await actions.call("research.status", {"report_id": target}, alice_ctx)
    assert set(status) == {"status", "stats"}
    assert status["status"] == "done" and status["stats"]["origin"] == "console"

    fetched = await actions.call("research.get", {"report_id": target}, alice_ctx)
    assert set(fetched) == {"report", "sources"}
    report = fetched["report"]
    assert report["id"] == target
    assert report["question"] == "Alice question 2"
    assert report["body"] == "Report body [1]." and report["summary"] == "Done summary."
    assert "lease_until" not in report
    assert fetched["sources"] == [{
        "n": 1, "url": "https://example.test/a", "title": "Example A",
        "fetched_at": fetched["sources"][0]["fetched_at"],
        "notes": [{"claim": "Alpha", "quote": "Alpha fact."}],
    }]

    for verb in ("research.status", "research.get"):
        with pytest.raises(actions.ActionError) as error:
            await actions.call(verb, {"report_id": target}, bob_ctx)
        assert error.value.code == "forbidden"
        with pytest.raises(actions.ActionError) as error:
            await actions.call(verb, {"report_id": 999999}, alice_ctx)
        assert error.value.code == "not_found"
    # Admins see every owner's reports.
    admin_seen = await actions.call("research.get", {"report_id": target}, admin_ctx)
    assert admin_seen["report"]["person_key"] == alice

    listed = await actions.call("research.list", {"limit": 2}, alice_ctx)
    assert listed["more"] is True
    assert [item["id"] for item in listed["reports"]] == list(reversed(alice_reports))[:2]
    assert set(listed["reports"][0]) == {
        "id", "question", "depth", "status", "created_at", "finished_at", "stats",
    }
    older = await actions.call("research.list", {
        "limit": 2, "before": listed["reports"][-1]["id"],
    }, alice_ctx)
    assert [item["id"] for item in older["reports"]] == [alice_reports[0]]
    assert older["more"] is False
    assert all(item["id"] != bob_report for item in listed["reports"])

    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.list", {"person": bob}, alice_ctx)
    assert error.value.code == "forbidden"
    own = await actions.call("research.list", {"person": alice}, alice_ctx)
    assert {item["id"] for item in own["reports"]} == set(alice_reports)

    all_reports = await actions.call("research.list", {"limit": 50}, admin_ctx)
    assert {item["id"] for item in all_reports["reports"]} >= {
        *alice_reports, bob_report,
    }
    by_person = await actions.call("research.list", {
        "limit": 50, "person": alice,
    }, admin_ctx)
    assert {item["id"] for item in by_person["reports"]} == set(alice_reports)


@requires_database
def test_research_cancel_delete_visibility_and_reasons(reports_db):
    run(_cancel_delete_scenario(reports_db))


async def _cancel_delete_scenario(engine):
    alice = await make_person(engine)
    bob = await make_person(engine)
    alice_ctx = person_context(engine, alice)
    bob_ctx = person_context(engine, bob)

    async def report(question: str) -> int:
        return (await actions.call(
            "research.start", {"question": question}, alice_ctx,
        ))["report_id"]

    queued = await report("Queued question")
    cancelled = await actions.call("research.cancel", {"report_id": queued}, alice_ctx)
    assert cancelled == {"status": "cancelled"}
    row = await research_engine.get_report(engine, queued)
    assert row["status"] == "cancelled" and row["finished_at"] is not None
    again = await actions.call("research.cancel", {"report_id": queued}, alice_ctx)
    assert again == {"status": "cancelled"}

    for status in ("planning", "gathering"):
        report_id = await report(f"Active {status}")
        await mark_report(engine, report_id, status, summary=None, body=None)
        result = await actions.call("research.cancel", {"report_id": report_id}, alice_ctx)
        assert result == {"status": "cancelled"}

    for status in ("done", "partial", "failed"):
        report_id = await report(f"Terminal {status}")
        await mark_report(engine, report_id, status)
        result = await actions.call("research.cancel", {"report_id": report_id}, alice_ctx)
        assert result == {"status": status}

    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.cancel", {"report_id": queued}, bob_ctx)
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.cancel", {"report_id": 999999}, alice_ctx)
    assert error.value.code == "not_found"

    token = CallContext.for_person(
        alice, via="mcp", author_kind="token", author_ref="token:1",
        token_name="fixture-token", engine=engine,
    )
    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.cancel", {"report_id": queued}, token)
    assert error.value.code == "invalid"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.delete", {"report_id": queued}, token)
    assert error.value.code == "invalid"

    doomed = await report("Delete me")
    await insert_source(engine, doomed)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.delete", {"report_id": doomed}, bob_ctx)
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.delete", {"report_id": 999999}, alice_ctx)
    assert error.value.code == "not_found"
    deleted = await actions.call("research.delete", {"report_id": doomed}, alice_ctx)
    assert deleted == {"ok": True}
    assert await research_engine.get_report(engine, doomed) is None
    async with engine.connect() as connection:
        sources = await connection.scalar(text(
            "SELECT count(*) FROM research_sources WHERE report_id = :id"
        ), {"id": doomed})
    assert sources == 0
    with pytest.raises(actions.ActionError) as error:
        await actions.call("research.get", {"report_id": doomed}, alice_ctx)
    assert error.value.code == "not_found"


# ---------------------------------------------------------------------------
# Console routes.
# ---------------------------------------------------------------------------


@requires_database
def test_research_console_routes_sessions_and_shapes(reports_db):
    run(_console_scenario(reports_db))


async def _console_scenario(engine):
    admin_person = await make_person(engine, name="Admin Fixture")
    alice = await make_person(engine, name="Alice Fixture")
    bob = await make_person(engine, name="Bob Fixture")
    admin_user = await make_console_user(engine, admin_person, "admin")
    alice_user = await make_console_user(engine, alice, "viewer")
    bob_user = await make_console_user(engine, bob, "viewer")
    tokens = {}
    async with engine.begin() as connection:
        for key, username in (("admin", admin_user), ("alice", alice_user), ("bob", bob_user)):
            token = secrets.token_urlsafe(32)
            tokens[key] = token
            await connection.execute(text("""
                INSERT INTO admin_sessions (token_hash, username, expires_at)
                VALUES (:hash, :username, now() + interval '1 day')
            """), {"hash": auth.digest(token), "username": username})

    app = create_app()
    app.state.db = engine
    app.state.configured_tools = []
    app.state.settings = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        console_url="https://console.test",
    )
    cookies = {key: {"cookie": f"biflok_session={value}"} for key, value in tokens.items()}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
    ) as client:
        assert (await client.get("/admin/api/hive/research")).status_code == 401

        started = await client.post(
            "/admin/api/hive/research", headers=cookies["alice"],
            json={"question": "Console question", "depth": "quick"},
        )
        assert started.status_code == 200, started.text
        body = started.json()
        assert set(body) == {"report_id", "status"} and body["status"] == "queued"
        report_id = body["report_id"]
        await insert_source(engine, report_id)
        await mark_report(engine, report_id, "done")

        blank = await client.post(
            "/admin/api/hive/research", headers=cookies["alice"],
            json={"question": "   "},
        )
        assert blank.status_code == 422
        bad_depth = await client.post(
            "/admin/api/hive/research", headers=cookies["alice"],
            json={"question": "Question", "depth": "extreme"},
        )
        assert bad_depth.status_code == 422

        listed = await client.get("/admin/api/hive/research", headers=cookies["alice"])
        assert listed.status_code == 200, listed.text
        reports = listed.json()["reports"]
        assert [item["id"] for item in reports] == [report_id]
        assert "more" in listed.json()
        assert (await client.get(
            "/admin/api/hive/research", headers=cookies["bob"],
        )).json()["reports"] == []
        assert len((await client.get(
            "/admin/api/hive/research", headers=cookies["admin"],
        )).json()["reports"]) == 1
        forbidden_filter = await client.get(
            "/admin/api/hive/research", headers=cookies["bob"], params={"person": alice},
        )
        assert forbidden_filter.status_code == 403
        assert forbidden_filter.json()["detail"]["code"] == "forbidden"

        got = await client.get(
            f"/admin/api/hive/research/{report_id}", headers=cookies["alice"],
        )
        assert got.status_code == 200, got.text
        data = got.json()
        assert set(data) == {"report", "sources"}
        assert data["report"]["id"] == report_id
        assert data["report"]["body"] == "Report body [1]."
        assert data["sources"][0]["n"] == 1
        hidden = await client.get(
            f"/admin/api/hive/research/{report_id}", headers=cookies["bob"],
        )
        assert hidden.status_code == 403
        assert hidden.json()["detail"]["code"] == "forbidden"
        admin_get = await client.get(
            f"/admin/api/hive/research/{report_id}", headers=cookies["admin"],
        )
        assert admin_get.status_code == 200
        missing = await client.get(
            "/admin/api/hive/research/999999", headers=cookies["alice"],
        )
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "not_found"

        second = await client.post(
            "/admin/api/hive/research", headers=cookies["alice"],
            json={"question": "Cancel me"},
        )
        assert second.status_code == 200
        second_id = second.json()["report_id"]
        cancelled = await client.post(
            f"/admin/api/hive/research/{second_id}/cancel", headers=cookies["alice"],
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json() == {"status": "cancelled"}

        forbidden_delete = await client.delete(
            f"/admin/api/hive/research/{report_id}", headers=cookies["bob"],
        )
        assert forbidden_delete.status_code == 403
        assert forbidden_delete.json()["detail"]["code"] == "forbidden"
        deleted = await client.delete(
            f"/admin/api/hive/research/{report_id}", headers=cookies["alice"],
        )
        assert deleted.status_code == 200 and deleted.json() == {"ok": True}
        after = await client.get(
            f"/admin/api/hive/research/{report_id}", headers=cookies["alice"],
        )
        assert after.status_code == 404


# ---------------------------------------------------------------------------
# Delivery and worker.
# ---------------------------------------------------------------------------


@requires_database
def test_deliver_report_message_voice_only_and_idempotent(reports_db):
    run(_delivery_scenario(reports_db))


async def _delivery_scenario(engine):
    alice = await make_person(engine)
    state = SimpleNamespace(
        db=engine, settings=SimpleNamespace(console_url="https://console.test"),
    )
    report_id = await research_engine.create_report(
        engine, alice, "Delivery question", "quick", origin="console",
    )
    await mark_report(engine, report_id, "done", summary="Short answer.", body="Body [1].")
    assert await research_worker.deliver_report(state, report_id) is True
    assert await research_worker.deliver_report(state, report_id) is True
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT kind, message, status, notify_status, delivered_at
            FROM jobs WHERE owner = :owner ORDER BY id
        """), {"owner": alice})).mappings().all()
    assert len(rows) == 1
    job = rows[0]
    assert job["kind"] == "intention"
    assert job["message"] == (
        f"Short answer.\n\nFull report: https://console.test/#/hive/research/{report_id}"
    )
    assert job["status"] == "delivered" and job["notify_status"] == "skipped"
    assert job["delivered_at"] is not None

    voice_id = await research_engine.create_report(
        engine, alice, "Voice question", "quick", origin="voice",
    )
    await mark_report(engine, voice_id, "done", summary="Voice answer.", body="Body [2].")
    assert await research_worker.deliver_report(state, voice_id) is True
    async with engine.connect() as connection:
        messages = (await connection.execute(text("""
            SELECT message FROM jobs WHERE owner = :owner ORDER BY id
        """), {"owner": alice})).scalars().all()
    assert messages[-1] == "Voice answer."

    queued_id = await research_engine.create_report(
        engine, alice, "Still queued", "quick", origin="console",
    )
    assert await research_worker.deliver_report(state, queued_id) is False
    async with engine.connect() as connection:
        count = await connection.scalar(text(
            "SELECT count(*) FROM jobs WHERE owner = :owner"
        ), {"owner": alice})
    assert count == 2


@requires_database
def test_research_worker_claims_renews_delivers_and_releases(reports_db, monkeypatch):
    run(_worker_scenario(reports_db, monkeypatch))


async def _worker_scenario(engine, monkeypatch):
    alice = await make_person(engine)
    state = SimpleNamespace(
        db=engine, settings=SimpleNamespace(console_url="https://console.test"),
    )
    report_id = await research_engine.create_report(
        engine, alice, "Worker question", "quick", origin="console",
    )
    calls = 0
    original_renew = research_engine.renew_report

    async def counting_renew(db, report, token=None):
        nonlocal calls
        calls += 1
        return await original_renew(db, report, token)

    monkeypatch.setattr(research_engine, "renew_report", counting_renew)
    monkeypatch.setattr(research_worker, "HEARTBEAT_SECONDS", 0.01)
    stopping = asyncio.Event()

    async def fake_run(worker_state, report):
        assert worker_state is state
        async with engine.connect() as connection:
            lease = await connection.scalar(text(
                "SELECT lease_until FROM research_reports WHERE id = :id"
            ), {"id": report})
        assert lease is not None
        await asyncio.sleep(0.05)
        await mark_report(engine, report, "done", summary="Worker answer.")
        stopping.set()

    monkeypatch.setattr(research_engine, "run_report", fake_run)
    await research_worker.run(state, stopping)
    assert calls >= 1
    report = await research_engine.get_report(engine, report_id)
    assert report["status"] == "done"
    async with engine.connect() as connection:
        job = (await connection.execute(text("""
            SELECT message, status, notify_status FROM jobs WHERE owner = :owner
        """), {"owner": alice})).mappings().one()
    assert job["message"] == (
        f"Worker answer.\n\nFull report: https://console.test/#/hive/research/{report_id}"
    )
    assert (job["status"], job["notify_status"]) == ("delivered", "skipped")

    # A failing attempt releases its lease with a retry delay.
    failed_id = await research_engine.create_report(
        engine, alice, "Failing worker question", "quick", origin="console",
    )
    stopping = asyncio.Event()

    async def failing_run(worker_state, report):
        stopping.set()
        raise RuntimeError("synthetic worker failure")

    monkeypatch.setattr(research_engine, "run_report", failing_run)
    await research_worker.run(state, stopping)
    async with engine.connect() as connection:
        delayed = await connection.scalar(text("""
            SELECT lease_until > now() + interval '20 seconds'
            FROM research_reports WHERE id = :id
        """), {"id": failed_id})
    assert delayed is True

    # Cancellation while running releases the lease and re-raises.
    cancelled_id = await research_engine.create_report(
        engine, alice, "Cancelled worker question", "quick", origin="console",
    )
    started = asyncio.Event()

    async def sleeping_run(worker_state, report):
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(research_engine, "run_report", sleeping_run)
    task = asyncio.create_task(
        research_worker.run(state, asyncio.Event())
    )
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with engine.connect() as connection:
        lease = await connection.scalar(text(
            "SELECT lease_until FROM research_reports WHERE id = :id"
        ), {"id": cancelled_id})
    assert lease is None
