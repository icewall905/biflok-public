"""MT-15: the console's actions on one triaged item.

Every IMAP call is ``test_mail.py``'s :class:`FakeMailbox` through ``fake_imap`` and every model
call is an ``httpx.MockTransport`` on ``state.client``, so no test reaches a real mailbox, channel
or endpoint. The mailbox is opened through the profile's saved account with a real
:class:`SecretBox`, exactly as the worker opens it; each test proves the exact number of ``STORE``
commands the fake server saw.

The checks that touch the database skip unless ``POSTGRES_DB=biflok_tool_test``.
"""

from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import FakeMailbox, collected_logs, fake_imap
from test_mailtriage_processor import (
    DISMISSAL,
    IMPORTANT,
    MESSAGE,
    Model,
    mailbox_of,
    writes,
)

from biflok import llm, usage
from biflok.accounts import AccountStore, NewAccount
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.mailtriage import service, store
from biflok.mailtriage.models import ProfileCreate
from biflok.settings_store import SecretBox

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
UIDVALIDITY = 700_300
UID = 5
HOST = "imap.example"
USER = "me@example.dk"
PASSWORD = "fixture-mail-app-password"
PRIMARY_URL = "http://primary.test/v1"


@pytest.fixture(autouse=True)
def clean_llm():
    """A backend that refused in one test must not be passed over in the next."""
    llm.resting.clear()
    usage._calls.clear()
    usage._requests.clear()
    yield
    llm.resting.clear()
    usage._calls.clear()
    usage._requests.clear()


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class ServiceFixture(unittest.IsolatedAsyncioTestCase):
    """One person, one IMAP account and one profile per test, swept up afterwards."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"mailtriage-service-{uuid4().hex[:8]}"
        self.box = SecretBox(Fernet.generate_key().decode())
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM jobs WHERE owner LIKE :prefix"),
                {"prefix": "mailtriage-service-%"})
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"),
                {"prefix": "mailtriage-service-%"})
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:key, 'Service Fixture', 'adult', 'Europe/Copenhagen')"),
                {"key": self.person})
        account = await AccountStore(self.engine, self.box).create(NewAccount(
            person_key=self.person, kind="imap", label="Fixture",
            config={"host": HOST, "username": USER}, secret=PASSWORD,
        ))
        self.account_id = account.id
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM mail_triage_profiles WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(
                text("DELETE FROM person_accounts WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(text("DELETE FROM people WHERE key = :person"),
                                     {"person": self.person})
            await connection.execute(text("DELETE FROM jobs WHERE owner = :person"),
                                     {"person": self.person})

    async def profile(self, **overrides):
        data = ProfileCreate(account_id=self.account_id, name="Personal mail", **overrides)
        return await store.create_profile(self.engine, self.person, data, created_by="tester")

    async def state(self, primary: Model) -> SimpleNamespace:
        """The service's state: DB, model client, settings, real SecretBox."""
        settings = Settings(api_key="fixture", primary=Backend(url=PRIMARY_URL, model="primary-model"))
        client = httpx.AsyncClient(transport=httpx.MockTransport(primary.answer), trust_env=False)
        self.addAsyncCleanup(client.aclose)
        return SimpleNamespace(
            db=self.engine, client=client, settings=settings, model_overrides=None,
            model_role_endpoints=None, primary=primary, fallback=None,
            http_client=None, secret_box=self.box,
        )

    async def item(self, profile_id: int, *, state: str = "new", uid: int = UID, **values) -> int:
        async with self.engine.begin() as connection:
            item_id = await connection.scalar(text("""
                INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, state, attempts,
                    from_addr, from_name, subject, message_id
                ) VALUES (:profile, :uidvalidity, :uid, :state, 0, '<ann@example.dk>', 'Ann Person',
                    'Lunch today?', '<service-5@example.dk>')
                RETURNING id
            """), {"profile": profile_id, "uidvalidity": UIDVALIDITY, "uid": uid, "state": state})
        if values:
            await self.set(item_id, **values)
        return item_id

    async def set(self, item_id: int, /, **values) -> None:
        """Move one item to the state a test needs (positional id: ``user_note`` is a column)."""
        assignments = ", ".join(f"{key} = :{key}" for key in values)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                f"UPDATE mail_triage_items SET {assignments} WHERE id = :id"),
                {"id": item_id, **values})

    async def row(self, item_id: int) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(
                text("SELECT * FROM mail_triage_items WHERE id = :id"), {"id": item_id})
            ).mappings().one()
            return dict(row)

    async def events(self, profile_id: int, kind: str | None = None) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT item_id, kind, detail FROM mail_triage_events
                WHERE profile_id = :profile AND (CAST(:kind AS text) IS NULL OR kind = :kind)
                ORDER BY id
            """), {"profile": profile_id, "kind": kind})
            return [dict(row) for row in rows.mappings()]

    async def decisions(self, item_id: int) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(
                text("SELECT id, kind, applied, important FROM mail_triage_decisions "
                     "WHERE item_id = :id ORDER BY id"),
                {"id": item_id})
            return [dict(row) for row in rows.mappings()]

    async def jobs(self) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT id, kind, message, status FROM jobs WHERE owner = :owner ORDER BY id
            """), {"owner": self.person})
            return [dict(row) for row in rows.mappings()]

    async def delivered_item(self, action: str, *, important: bool = False) -> tuple[int, int]:
        """A done item with the given action (and matching decision), ready for a correction."""
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=important)
        await self.set(item_id, action=action)
        return profile.id, item_id


def model_answers(*answers) -> Model:
    return Model(list(answers))


class Capturing(Model):
    """A fake endpoint that keeps each request body it answered, for prompt checks."""

    def __init__(self, answers: list) -> None:
        super().__init__(answers)
        self.requests: list[httpx.Request] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return super().answer(request)


def texts(request: httpx.Request) -> str:
    """The prompt text of one model request (the JSON body, as the backend reads it)."""
    body = json.loads(request.content.decode())
    return json.dumps(body, ensure_ascii=False)


def mailbox_at(uidvalidity: int = UIDVALIDITY, *, unseen: bool = False) -> FakeMailbox:
    """A fake INBOX holding the fixture message, in the UIDVALIDITY the item rows carry."""
    return mailbox_of(unseen=unseen, uidvalidity=uidvalidity)


class StoreDecisionTests(ServiceFixture):
    async def test_get_decision_answers_the_items_own_row_only(self):
        profile_id, item_id = await self.delivered_item("marked_read")
        other = await self.item(profile_id, uid=6)
        decision_id = await store.add_decision(
            self.engine, item_id, DISMISSAL, kind="rerun", applied=False)
        found = await store.get_decision(self.engine, item_id, decision_id)
        self.assertIsNotNone(found)
        self.assertEqual((found.id, found.kind, found.applied), (decision_id, "rerun", False))
        self.assertIsNone(await store.get_decision(self.engine, other, decision_id))
        self.assertIsNone(await store.get_decision(self.engine, item_id, decision_id + 1_000_000))

    async def test_mark_decision_applied_flips_the_named_row_only(self):
        _, item_id = await self.delivered_item("marked_read")
        first = await store.add_decision(self.engine, item_id, DISMISSAL, applied=False)
        second = await store.add_decision(self.engine, item_id, IMPORTANT, kind="rerun", applied=False)
        self.assertTrue(await store.mark_decision_applied(self.engine, item_id, second))
        self.assertTrue(await store.mark_decision_applied(self.engine, item_id, second))
        self.assertFalse(await store.mark_decision_applied(self.engine, item_id, decision_id=2**40))
        rows = {row["id"]: row["applied"] for row in await self.decisions(item_id)}
        self.assertEqual(rows, {first: False, second: True})


class CorrectTests(ServiceFixture):
    async def test_correct_sets_the_verdict_note_note_length_time_and_event(self):
        profile_id, item_id = await self.delivered_item("marked_read")
        state = await self.state(Model([]))
        await service.correct(state, item_id, "important", note="x" * 900)
        row = await self.row(item_id)
        self.assertEqual(row["user_verdict"], "important")
        self.assertEqual(len(row["user_note"]), service.CORRECTION_NOTE_CHARS)
        self.assertEqual(service.CORRECTION_NOTE_CHARS, 500)
        self.assertIsNotNone(row["corrected_at"])
        events = await self.events(profile_id, "corrected")
        # The trail carries the verdict only, never the note.
        self.assertEqual([event["detail"] for event in events], [{"verdict": "important"}])

    async def test_a_none_note_keeps_an_earlier_note_and_blank_text_clears_it(self):
        _, item_id = await self.delivered_item("marked_read")
        state = await self.state(Model([]))
        await service.correct(state, item_id, "not_important", note="first")
        await service.correct(state, item_id, "not_important", note=None)
        self.assertEqual((await self.row(item_id))["user_note"], "first")
        await service.correct(state, item_id, "not_important", note="   ")
        row = await self.row(item_id)
        self.assertEqual(row["user_verdict"], "not_important")
        self.assertIsNone(row["user_note"])

    async def test_mark_unread_on_a_dismissal_sends_one_minus_seen_store(self):
        profile_id, item_id = await self.delivered_item("marked_read")
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox):
            await service.correct(state, item_id, "important", mark_unread=True)
        self.assertEqual(mailbox.stores, [(str(UID), "-FLAGS.SILENT (\\Seen)")])
        self.assertEqual(writes(mailbox), [("uid", "STORE", str(UID), "-FLAGS.SILENT (\\Seen)")])
        self.assertIn(UID, mailbox.unseen)
        self.assertEqual((await self.row(item_id))["user_verdict"], "important")
        marked = await self.events(profile_id, "marked_unread")
        self.assertEqual([event["detail"] for event in marked], [{"uid": UID}])

    async def test_mark_unread_is_refused_on_an_important_item(self):
        _, item_id = await self.delivered_item("notified", important=True)
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox), self.assertRaises(service.GuardError):
            await service.correct(state, item_id, "not_important", mark_unread=True)
        self.assertEqual(mailbox.stores, [])
        self.assertIsNone((await self.row(item_id))["user_verdict"])

    async def test_mark_unread_is_refused_on_an_important_item_that_was_marked_read(self):
        """An important item can also carry action=marked_read (mark_important_read); refuse it."""
        _, item_id = await self.delivered_item("marked_read", important=True)
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox), self.assertRaises(service.GuardError):
            await service.correct(state, item_id, "not_important", mark_unread=True)
        self.assertEqual(mailbox.stores, [])
        self.assertIsNone((await self.row(item_id))["user_verdict"])

    async def test_mark_unread_is_refused_when_nothing_was_marked_read(self):
        _, item_id = await self.delivered_item("dry_run")
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox), self.assertRaises(service.GuardError):
            await service.correct(state, item_id, "not_important", mark_unread=True)
        self.assertEqual(mailbox.stores, [])

    async def test_a_bad_verdict_is_refused(self):
        _, item_id = await self.delivered_item("marked_read")
        state = await self.state(Model([]))
        with self.assertRaises(service.GuardError):
            await service.correct(state, item_id, "maybe")  # type: ignore[arg-type]
        self.assertIsNone((await self.row(item_id))["user_verdict"])

    async def test_a_missing_item_is_not_found(self):
        state = await self.state(Model([]))
        with self.assertRaises(service.NotFound):
            await service.correct(state, 2**40, "important")


class RerunTests(ServiceFixture):
    async def test_a_rerun_stores_an_unapplied_decision_and_does_not_act(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=False)
        await self.set(item_id, action="marked_read")
        mailbox = mailbox_at()
        primary = model_answers(IMPORTANT)
        state = await self.state(primary)
        with fake_imap(mailbox):
            decision = await service.rerun(state, item_id)
        self.assertEqual((decision.kind, decision.applied, decision.important),
                         ("rerun", False, True))
        self.assertEqual(await self.decisions(item_id),
                         [{"id": decision.id, "kind": "rerun", "applied": False, "important": True}])
        row = await self.row(item_id)
        self.assertFalse(row["important"])  # the item itself is untouched
        self.assertEqual(row["action"], "marked_read")
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(await self.jobs(), [])
        self.assertIn((UID, "(BODY.PEEK[])"), mailbox.fetched)
        kinds = [event["kind"] for event in await self.events(profile.id)]
        self.assertIn("rerun_requested", kinds)
        self.assertIn("model_called", kinds)
        self.assertEqual(primary.calls, 1)

    async def test_the_last_eight_corrections_reach_the_prompt(self):
        profile = await self.profile(dry_run=False)
        for index in range(9):
            await self.set(await self.item(profile.id, uid=100 + index,
                                           state="done", important=False),
                           user_verdict="not_important", user_note=f"note-{index}")
        item_id = await self.item(profile.id, uid=200, state="done", important=False)
        model = Capturing([DISMISSAL])
        state = await self.state(model)
        with fake_imap(mailbox_at()):
            decision = await service.rerun(state, item_id)
        self.assertEqual(decision.kind, "rerun")
        self.assertEqual(model.calls, 1)
        prompt = texts(model.requests[0])
        self.assertIn("PAST CORRECTIONS", prompt)
        for note in ("note-8", "note-7", "note-1"):
            self.assertIn(note, prompt)
        self.assertNotIn("note-0", prompt)  # the oldest of nine falls outside the last eight

    async def test_a_not_important_rule_decides_without_the_model(self):
        profile = await self.profile(dry_run=False, rules=[
            {"match": {"from": "ann@friend.example"}, "then": "not_important"}])
        item_id = await self.item(profile.id, state="done", important=True)
        primary = model_answers(IMPORTANT)
        state = await self.state(primary)
        with fake_imap(mailbox_at()):
            decision = await service.rerun(state, item_id)
        profile_after = await store.get_profile(self.engine, profile.id)
        self.assertFalse(decision.important, profile_after.rules)
        self.assertEqual(decision.decided_by, "rule:0")
        self.assertEqual(primary.calls, 0)

    async def test_a_message_gone_since_the_poll_reruns_from_the_stored_headers(self):
        """A re-run whose fetch returns nothing (the message was expunged) still classifies."""
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=False)
        primary = model_answers(DISMISSAL)
        state = await self.state(primary)
        # A mailbox at the item's UIDVALIDITY but without the message: fetch_raw answers None.
        with fake_imap(FakeMailbox({}, uidvalidity=UIDVALIDITY)):
            decision = await service.rerun(state, item_id)
        self.assertEqual(decision.kind, "rerun")
        self.assertFalse(decision.important)
        self.assertEqual(primary.calls, 1)  # classified from the stored headers, model still asked
        self.assertEqual(len(await self.decisions(item_id)), 1)

    async def test_no_mailbox_means_no_decision(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=False)
        state = await self.state(model_answers(IMPORTANT))
        async with self.engine.begin() as connection:
            await connection.execute(
                text("UPDATE mail_triage_profiles SET account_id = NULL WHERE id = :id"),
                {"id": profile.id})
        with fake_imap(mailbox_at()), self.assertRaises(service.Unavailable):
            await service.rerun(state, item_id)
        self.assertEqual(await self.decisions(item_id), [])


class ApplyTests(ServiceFixture):
    async def _decision(self, item_id: int, answer: dict) -> int:
        return await store.add_decision(self.engine, item_id, answer, kind="rerun", applied=False)

    async def test_apply_in_a_dry_run_copies_the_decision_and_writes_nothing(self):
        profile = await self.profile()  # dry_run defaults to true
        item_id = await self.item(profile.id, state="done", important=True)
        decision_id = await self._decision(item_id, DISMISSAL)
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, item_id, decision_id))
        row = await self.row(item_id)
        self.assertFalse(row["important"])
        self.assertEqual(row["action"], "dry_run")
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(await self.jobs(), [])
        self.assertTrue((await self.decisions(item_id))[0]["applied"])
        self.assertIn("classified", [event["kind"] for event in await self.events(profile.id)])

    async def test_apply_of_a_dismissal_marks_the_message_read(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=True)
        decision_id = await self._decision(item_id, DISMISSAL)
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, item_id, decision_id))
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "marked_read"))
        self.assertEqual(mailbox.stores, [(str(UID), "+FLAGS.SILENT (\\Seen)")])
        self.assertTrue((await self.decisions(item_id))[0]["applied"])

    async def test_apply_of_an_important_decision_queues_one_alert(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=False)
        await self.set(item_id, action="marked_read")
        decision_id = await self._decision(item_id, IMPORTANT)
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, item_id, decision_id))
        jobs = await self.jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["kind"], "mail_alert")
        self.assertEqual(writes(mailbox), [])
        row = await self.row(item_id)
        self.assertTrue(row["important"])
        self.assertEqual(row["job_id"], jobs[0]["id"])

    async def test_a_missing_mailbox_copies_the_decision_then_schedules_an_act_retry(self):
        """Aligned with processor._act: a copy is followed by an act retry, never a stuck row."""
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=True)
        await self.set(item_id, action="notified")
        decision_id = await self._decision(item_id, DISMISSAL)
        async with self.engine.begin() as connection:
            await connection.execute(
                text("UPDATE mail_triage_profiles SET account_id = NULL WHERE id = :id"),
                {"id": profile.id})
        state = await self.state(Model([]))
        with fake_imap(mailbox_at()), self.assertRaises(service.Unavailable):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, item_id, decision_id))
        row = await self.row(item_id)
        # The decision was copied and marked applied, then the act waits for the worker.
        self.assertFalse(row["important"])
        self.assertEqual((row["state"], row["retry_phase"]), ("retry_wait", "act"))
        self.assertIsNotNone(row["retry_at"])
        self.assertTrue((await self.decisions(item_id))[0]["applied"])

    async def test_a_dry_run_with_no_mailbox_also_schedules_an_act_retry(self):
        profile = await self.profile()  # dry run
        item_id = await self.item(profile.id, state="done", important=True)
        decision_id = await self._decision(item_id, DISMISSAL)
        async with self.engine.begin() as connection:
            await connection.execute(
                text("UPDATE mail_triage_profiles SET account_id = NULL WHERE id = :id"),
                {"id": profile.id})
        state = await self.state(Model([]))
        with fake_imap(mailbox_at()), self.assertRaises(service.Unavailable):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, item_id, decision_id))
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["retry_phase"]), ("retry_wait", "act"))
        self.assertFalse(row["important"])

    async def test_a_non_dry_run_whose_store_is_refused_schedules_an_act_retry(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=True)
        decision_id = await self._decision(item_id, DISMISSAL)
        state = await self.state(Model([]))
        with fake_imap(FakeMailbox({UID: MESSAGE}, unseen={UID}, uidvalidity=UIDVALIDITY,
                                   refuse="store")), self.assertRaises(service.Unavailable):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, item_id, decision_id))
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["retry_phase"]), ("retry_wait", "act"))
        self.assertIsNotNone(row["retry_at"])
        self.assertTrue((await self.decisions(item_id))[0]["applied"])
        self.assertEqual([event["kind"] for event in await self.events(profile.id, "retry_scheduled")],
                         ["retry_scheduled"])

    async def test_an_unreachable_mailbox_schedules_an_act_retry_for_a_dismissal(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=True)
        decision_id = await self._decision(item_id, DISMISSAL)
        state = await self.state(Model([]))
        state.secret_box = None  # the secret cannot be read: opening the mailbox fails
        with fake_imap(mailbox_at()), self.assertRaises(service.Unavailable):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, item_id, decision_id))
        row = await self.row(item_id)
        self.assertFalse(row["important"])
        self.assertEqual((row["state"], row["retry_phase"]), ("retry_wait", "act"))
        self.assertTrue((await self.decisions(item_id))[0]["applied"])

    async def test_an_unreachable_mailbox_schedules_an_act_retry_for_an_important_decision(self):
        """The important act path skips folder verification, so the retry is scheduled here."""
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=False)
        await self.set(item_id, action="marked_read")
        decision_id = await self._decision(item_id, IMPORTANT)
        state = await self.state(Model([]))
        state.secret_box = None
        with fake_imap(mailbox_at()), self.assertRaises(service.Unavailable):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, item_id, decision_id))
        row = await self.row(item_id)
        self.assertTrue(row["important"])
        self.assertEqual((row["state"], row["retry_phase"]), ("retry_wait", "act"))
        self.assertEqual(await self.jobs(), [])  # no alert was queued without a mailbox
        self.assertEqual([event["kind"] for event in await self.events(profile.id, "retry_scheduled")],
                         ["retry_scheduled"])

    async def test_a_decision_of_another_item_is_refused(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done")
        other = await self.item(profile.id, uid=7, state="done")
        decision_id = await self._decision(other, DISMISSAL)
        state = await self.state(Model([]))
        with self.assertRaises(service.GuardError):
            await service.apply_decision(state, item_id, await store.get_decision(
                self.engine, other, decision_id))


class RetryTests(ServiceFixture):
    async def test_a_deferred_item_is_put_back_in_new(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="deferred")
        await self.set(item_id, attempts=12)
        state = await self.state(Model([]))
        await service.retry(state, item_id)
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["attempts"], row["retry_at"]), ("new", 0, None))
        self.assertEqual([event["kind"] for event in await self.events(profile.id, "retry_scheduled")],
                         ["retry_scheduled"])

    async def test_a_waiting_item_is_put_back_in_new(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="retry_wait")
        await self.set(item_id, attempts=3)
        state = await self.state(Model([]))
        await service.retry(state, item_id)
        self.assertEqual((await self.row(item_id))["state"], "new")

    async def test_a_stale_state_cannot_be_reset_twice(self):
        """reset_item re-checks the state itself: a second call on the now-new item does nothing."""
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="deferred")
        self.assertTrue(await store.reset_item(self.engine, item_id))
        self.assertFalse(await store.reset_item(self.engine, item_id))  # already 'new'
        self.assertEqual((await self.row(item_id))["state"], "new")

    async def test_anything_else_is_refused(self):
        profile = await self.profile(dry_run=False)
        state = await self.state(Model([]))
        for offset, value in enumerate(("new", "processing", "done", "skipped", "classified")):
            item_id = await self.item(profile.id, state=value, uid=400 + offset)
            with self.assertRaises(service.GuardError):
                await service.retry(state, item_id)
            self.assertEqual((await self.row(item_id))["state"], value)


class MarkUnreadTests(ServiceFixture):
    async def test_a_marked_read_message_is_made_unread_again(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done")
        await self.set(item_id, action="marked_read")
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox):
            await service.mark_unread(state, item_id)
        self.assertEqual(mailbox.stores, [(str(UID), "-FLAGS.SILENT (\\Seen)")])
        self.assertIn(UID, mailbox.unseen)
        self.assertEqual([event["detail"] for event in await self.events(profile.id, "marked_unread")],
                         [{"uid": UID}])

    async def test_an_important_item_is_refused(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=True)
        await self.set(item_id, action="notified")
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox), self.assertRaises(service.GuardError):
            await service.mark_unread(state, item_id)
        self.assertEqual(mailbox.stores, [])
        self.assertEqual(await self.events(profile.id, "marked_unread"), [])

    async def test_an_important_item_marked_read_is_refused(self):
        """Discriminating guard: important=True *and* action='marked_read' is refused."""
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done", important=True)
        await self.set(item_id, action="marked_read")
        mailbox = mailbox_at()
        state = await self.state(Model([]))
        with fake_imap(mailbox), self.assertRaises(service.GuardError):
            await service.mark_unread(state, item_id)
        self.assertEqual(mailbox.stores, [])
        self.assertEqual(await self.events(profile.id, "marked_unread"), [])

    async def test_a_changed_uidvalidity_writes_nothing(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done")
        await self.set(item_id, action="marked_read")
        mailbox = mailbox_at(UIDVALIDITY + 1)  # the folder's UID sequence changed
        state = await self.state(Model([]))
        with fake_imap(mailbox), self.assertRaises(service.Unavailable):
            await service.mark_unread(state, item_id)
        self.assertEqual(mailbox.stores, [])
        self.assertEqual(await self.events(profile.id, "marked_unread"), [])

    async def test_a_refused_store_is_reported_as_unavailable(self):
        profile = await self.profile(dry_run=False)
        item_id = await self.item(profile.id, state="done")
        await self.set(item_id, action="marked_read")
        state = await self.state(Model([]))
        refused = FakeMailbox({UID: MESSAGE}, unseen=set(), uidvalidity=UIDVALIDITY, refuse="store")
        with fake_imap(refused), self.assertRaises(service.Unavailable):
            await service.mark_unread(state, item_id)
        self.assertEqual(refused.stores, [(str(UID), "-FLAGS.SILENT (\\Seen)")])
        self.assertEqual(await self.events(profile.id, "marked_unread"), [])


class TestClassifyTests(ServiceFixture):
    async def test_a_uid_is_read_with_a_peek_and_nothing_is_written(self):
        profile = await self.profile(dry_run=False)
        mailbox = mailbox_at()
        primary = model_answers(IMPORTANT)
        state = await self.state(primary)
        with fake_imap(mailbox):
            result = await service.test_classify(state, profile, uid=UID)
        self.assertTrue(result.classification.important)
        self.assertEqual(result.model_name, "primary-model")
        self.assertIn((UID, "(BODY.PEEK[])"), mailbox.fetched)
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(await self.jobs(), [])
        self.assertEqual(await self.events(profile.id), [])
        async with self.engine.connect() as connection:
            count = await connection.scalar(text(
                "SELECT count(*) FROM mail_triage_items WHERE profile_id = :id"), {"id": profile.id})
        self.assertEqual(count, 0)

    async def test_raw_text_is_classified_without_the_mailbox(self):
        profile = await self.profile(dry_run=False)
        primary = model_answers(DISMISSAL)
        state = await self.state(primary)
        result = await service.test_classify(
            state, profile, raw={"from": "Shop <shop@example.dk>",
                                 "subject": "Offer today", "body": "Today only"})
        self.assertFalse(result.classification.important)
        self.assertEqual(primary.calls, 1)
        self.assertEqual(await self.events(profile.id), [])

    async def test_a_test_reports_an_unreachable_model_instead_of_a_decision(self):
        profile = await self.profile(dry_run=False)
        state = await self.state(model_answers(500, 500))
        with self.assertRaises(service.Unavailable):
            await service.test_classify(state, profile, raw={"from": "a@b.dk", "subject": "Hi",
                                                             "body": "Hello there"})
        self.assertEqual(await self.events(profile.id), [])

    async def test_the_body_never_reaches_the_logs(self):
        profile = await self.profile(dry_run=False)
        state = await self.state(model_answers(DISMISSAL))
        body = "secret-token-in-the-body-9f2c"
        with collected_logs() as records:
            await service.test_classify(
                state, profile, raw={"from": "a@b.dk", "subject": "Hello", "body": body})
        message = " ".join(record.getMessage() for record in records)
        self.assertNotIn(body, message)
        self.assertNotIn(PASSWORD, message)
        self.assertFalse(any(body in json.dumps(record.args, default=str)
                             for record in records if record.args))


if __name__ == "__main__":
    unittest.main()
