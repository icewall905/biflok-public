"""The mail-triage store against the disposable database (MT-03).

Every function here is exercised against real rows: the exactly-once insert, the exclusive
claim and its 30-minute stale window, the optimistic profile version, each item filter, the
keyset cursor, the overview counts and the two-stage purge. The checks that touch the database
skip unless ``POSTGRES_DB=biflok_tool_test``; the pure helpers run everywhere.
"""

from __future__ import annotations

import asyncio
import os
import unittest
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.mailtriage import notifier, store
from biflok.mailtriage.models import (
    Classification,
    ExtractedMail,
    ProfileCreate,
    ProfileUpdate,
)

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)


class CursorTests(unittest.TestCase):
    """The opaque keyset cursor round-trips a row's timestamp and id, and refuses junk."""

    def test_a_cursor_round_trips(self):
        at = datetime(2026, 12, 18, 9, 30, tzinfo=UTC)
        self.assertEqual(store.decode_cursor(store.encode_cursor(at, 41)), (at, 41))

    def test_a_cursor_keeps_sub_second_precision(self):
        at = datetime(2026, 12, 18, 9, 30, 0, 123_456, tzinfo=UTC)
        self.assertEqual(store.decode_cursor(store.encode_cursor(at, 7)), (at, 7))

    def test_junk_is_refused(self):
        for value in ("nope", "bm90LWpzb24", "e30", '{"a": 1}', "W10", '{"t": "x", "i": 1}'):
            with self.assertRaises(store.BadCursor, msg=value):
                store.decode_cursor(value)

    def test_an_absent_cursor_is_the_first_page(self):
        self.assertIsNone(store.decode_cursor(None))
        self.assertIsNone(store.decode_cursor(""))


class RangeTests(unittest.TestCase):
    def test_ranges_are_the_three_the_console_offers(self):
        self.assertEqual(store.range_hours("24h"), 24)
        self.assertEqual(store.range_hours("7d"), 168)
        self.assertEqual(store.range_hours("30d"), 720)
        with self.assertRaises(ValueError):
            store.range_hours("1y")


@requires_database
class MailTriageStoreFixture(unittest.IsolatedAsyncioTestCase):
    """One person, an IMAP account and (per test) profiles, with cleanup after each test."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"mailtriage-store-{uuid4().hex[:8]}"
        # Sweep rows a failed earlier run left behind (they share this fixture's prefix).
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"), {"prefix": "mailtriage-store-%"})
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:key, 'Store Fixture', 'adult', 'Europe/Copenhagen')"), {"key": self.person})
            self.account_id = await connection.scalar(text("""
                INSERT INTO person_accounts (person_key, kind, label, config)
                VALUES (:person, 'imap', 'Fixture', CAST(:config AS jsonb)) RETURNING id
            """), {"person": self.person, "config": '{"host": "imap.example", "username": "me@example"}'})
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM mail_triage_profiles WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(
                text("DELETE FROM person_accounts WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(
                text("DELETE FROM people WHERE key = :person"), {"person": self.person})

    async def profile(self, name: str = "Personal mail", client: str | None = None, **overrides):
        data = ProfileCreate(account_id=self.account_id, name=name, **overrides)
        profile = await store.create_profile(self.engine, self.person, data, created_by=client or "tester")
        self.assertIsNotNone(profile.id)
        return profile

    async def item(self, profile_id: int, uid: int, **overrides) -> int:
        headers = {"subject": f"Subject {uid}", "from_addr": f"sender{uid}@example.com",
                   **overrides.pop("headers", {})}
        item_id = await store.insert_new(self.engine, profile_id, 1000, uid, headers)
        self.assertIsNotNone(item_id)
        if overrides:
            await self.update_item(item_id, **overrides)
        return item_id


    async def update_item(self, item_id: int, **values):
        assignments = ", ".join(f"{key} = :{key}" for key in values)
        async with self.engine.begin() as connection:
            await connection.execute(text(f"UPDATE mail_triage_items SET {assignments} WHERE id = :id"),
                                     {**values, "id": item_id})

    async def row(self, item_id: int) -> dict:
        async with self.engine.connect() as connection:
            return dict((await connection.execute(
                text("SELECT * FROM mail_triage_items WHERE id = :id"), {"id": item_id})).mappings().one())


@requires_database
class ProfileTests(MailTriageStoreFixture):
    async def test_create_reads_back_the_defaults_and_the_person(self):
        created = await self.profile()
        stored = await store.get_profile(self.engine, created.id)
        self.assertEqual(stored.person_key, self.person)
        self.assertEqual((stored.folder, stored.enabled, stored.dry_run, stored.poll_seconds),
                         ("INBOX", True, True, 60))
        self.assertEqual(stored.version, 1)
        self.assertEqual(stored.created_by, "tester")
        self.assertTrue(stored.important_rules)
        self.assertIsNotNone(stored.next_poll_at)

    async def test_create_then_expose_the_cursor_and_account(self):
        created = await self.profile()
        listed = await store.list_profiles(self.engine, self.person)
        self.assertEqual([p.id for p in listed], [created.id])
        self.assertIsNotNone(listed[0].account)
        self.assertEqual(listed[0].account.host, "imap.example")
        self.assertEqual(listed[0].cursor.uidvalidity, None)

    async def test_the_linked_account_id_round_trips(self):
        created = await self.profile()
        self.assertEqual(created.account_id, self.account_id)
        self.assertEqual(created.account.id, self.account_id)
        fetched = await store.get_profile(self.engine, created.id)
        self.assertEqual(fetched.account_id, self.account_id)
        listed = (await store.list_profiles(self.engine, self.person))[0]
        self.assertEqual(listed.account_id, self.account_id)
        await store.update_profile(self.engine, created.id, ProfileUpdate(version=1, account_id=None))
        unlinked = await store.get_profile(self.engine, created.id)
        self.assertIsNone(unlinked.account_id)
        self.assertIsNone(unlinked.account)

    async def test_a_name_is_unique_per_person(self):
        await self.profile()
        with self.assertRaises(store.ProfileNameTaken):
            await self.profile("Personal mail")

    async def test_an_account_of_another_person_is_refused(self):
        other = f"mailtriage-other-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Other', 'adult')"), {"key": other})
            foreign = await connection.scalar(text("""
                INSERT INTO person_accounts (person_key, kind, label) VALUES (:key, 'imap', 'Theirs')
                RETURNING id
            """), {"key": other})
        try:
            with self.assertRaises(store.AccountNotOwned):
                await store.create_profile(self.engine, self.person, ProfileCreate(account_id=foreign, name="X"))
        finally:
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM person_accounts WHERE person_key = :key"), {"key": other})
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": other})

    async def test_update_changes_what_was_sent_and_bumps_the_version(self):
        created = await self.profile()
        changed = await store.update_profile(
            self.engine, created.id, ProfileUpdate(version=1, enabled=False, poll_seconds=120))
        self.assertEqual((changed.enabled, changed.poll_seconds, changed.version), (False, 120, 2))
        self.assertEqual(changed.dry_run, True)

    async def test_an_update_on_a_stale_version_raises_and_changes_nothing(self):
        created = await self.profile()
        await store.update_profile(self.engine, created.id, ProfileUpdate(version=1, poll_seconds=120))
        with self.assertRaises(store.VersionConflict):
            await store.update_profile(self.engine, created.id, ProfileUpdate(version=1, poll_seconds=300))
        stored = await store.get_profile(self.engine, created.id)
        self.assertEqual((stored.poll_seconds, stored.version), (120, 2))

    async def test_update_returns_none_for_a_missing_profile(self):
        self.assertIsNone(await store.update_profile(self.engine, 0, ProfileUpdate(version=1, enabled=False)))

    async def test_delete_removes_the_profile_and_cascades(self):
        created = await self.profile()
        await self.item(created.id, 1)
        self.assertTrue(await store.delete_profile(self.engine, created.id))
        self.assertIsNone(await store.get_profile(self.engine, created.id))
        async with self.engine.connect() as connection:
            self.assertEqual(await connection.scalar(text(
                "SELECT count(*) FROM mail_triage_items WHERE profile_id = :id"), {"id": created.id}), 0)
        self.assertFalse(await store.delete_profile(self.engine, created.id))

    async def test_due_profiles_respects_enabled_and_next_poll(self):
        soon = await self.profile("Soon")
        later = await self.profile("Later")
        off = await self.profile("Off", enabled=False)
        await store.set_poll_result(self.engine, later.id, ok=True,
                                    next_poll_at=datetime.now(UTC) + timedelta(minutes=10))
        await store.set_poll_result(self.engine, off.id, ok=True,
                                    next_poll_at=datetime.now(UTC) - timedelta(minutes=10))
        due = await store.due_profiles(self.engine, datetime.now(UTC))
        ids = {profile.id for profile in due}
        self.assertIn(soon.id, ids)
        self.assertNotIn(later.id, ids)
        self.assertNotIn(off.id, ids)


@requires_database
class CursorProtocolTests(MailTriageStoreFixture):
    async def test_set_cursor_stores_the_mailbox_position(self):
        created = await self.profile()
        await store.set_cursor(self.engine, created.id, 555, 90)
        stored = await store.get_profile(self.engine, created.id)
        self.assertEqual((stored.cursor.uidvalidity, stored.cursor.last_seen_uid), (555, 90))

    async def test_a_successful_poll_clears_the_error_and_the_outage(self):
        created = await self.profile()
        await store.set_poll_result(self.engine, created.id, ok=False, error="Postmaster cannot reach your mailbox.",
                                    next_poll_at=datetime.now(UTC) + timedelta(minutes=1),
                                    outage_alerted=True)
        failed = await store.get_profile(self.engine, created.id)
        self.assertEqual(failed.last_error, "Postmaster cannot reach your mailbox.")
        self.assertIsNotNone(failed.error_since)
        self.assertTrue(failed.outage_alerted)
        await store.set_poll_result(self.engine, created.id, ok=True,
                                    next_poll_at=datetime.now(UTC) + timedelta(minutes=1))
        recovered = await store.get_profile(self.engine, created.id)
        self.assertIsNone(recovered.last_error)
        self.assertIsNone(recovered.error_since)
        self.assertFalse(recovered.outage_alerted)
        self.assertIsNotNone(recovered.last_poll_at)

    async def test_a_failed_poll_keeps_the_first_error_since(self):
        created = await self.profile()
        first = datetime.now(UTC) - timedelta(minutes=20)
        await store.set_poll_result(self.engine, created.id, ok=False, error="Cannot reach.",
                                    next_poll_at=first)
        earlier = await store.get_profile(self.engine, created.id)
        await store.set_poll_result(self.engine, created.id, ok=False, error="Cannot reach.",
                                    next_poll_at=datetime.now(UTC))
        again = await store.get_profile(self.engine, created.id)
        self.assertEqual(again.error_since, earlier.error_since)


@requires_database
class ItemTests(MailTriageStoreFixture):
    async def test_the_same_uid_twice_returns_none_the_second_time(self):
        created = await self.profile()
        first = await store.insert_new(self.engine, created.id, 7, 42, {"subject": "Hello"})
        second = await store.insert_new(self.engine, created.id, 7, 42, {"subject": "Hello again"})
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual((await self.row(first))["subject"], "Hello")

    async def test_inserted_headers_land_in_their_columns(self):
        created = await self.profile()
        sent = datetime(2026, 12, 18, 8, 0, tzinfo=UTC)
        item_id = await store.insert_new(self.engine, created.id, 7, 42, {
            "message_id": "<m@example>", "from_addr": "a@example.com", "from_name": "A",
            "reply_to": "r@example.com", "to_addr": "me@example.com", "subject": "Hi",
            "sent_at": sent, "has_attachments": True,
        })
        row = await self.row(item_id)
        self.assertEqual((row["from_addr"], row["from_name"], row["reply_to"], row["to_addr"]),
                         ("a@example.com", "A", "r@example.com", "me@example.com"))
        self.assertEqual(row["sent_at"], sent)
        self.assertTrue(row["has_attachments"])
        self.assertEqual(row["state"], "new")

    async def test_claim_is_exclusive(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        results = await asyncio.gather(
            store.claim(self.engine, item_id), store.claim(self.engine, item_id))
        self.assertEqual(sorted(results), [False, True])
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["attempts"]), ("processing", 1))

    async def test_a_stale_claim_can_be_reclaimed_after_thirty_minutes(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        self.assertTrue(await store.claim(self.engine, item_id))
        self.assertFalse(await store.claim(self.engine, item_id))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET claimed_at = now() - interval '31 minutes' WHERE id = :id
            """), {"id": item_id})
        self.assertTrue(await store.claim(self.engine, item_id))
        self.assertEqual((await self.row(item_id))["attempts"], 2)

    async def test_a_fresh_claim_within_thirty_minutes_is_not_reclaimable(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        self.assertTrue(await store.claim(self.engine, item_id))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET claimed_at = now() - interval '29 minutes' WHERE id = :id
            """), {"id": item_id})
        self.assertFalse(await store.claim(self.engine, item_id))

    async def test_due_items_waits_for_retry_at(self):
        created = await self.profile()
        ready = await self.item(created.id, 1)
        waiting = await self.item(created.id, 2)
        await self.update_item(waiting, state="retry_wait", retry_at=datetime.now(UTC) + timedelta(minutes=5))
        due = await store.due_items(self.engine, 10)
        self.assertIn(ready, due)
        self.assertNotIn(waiting, due)

    async def test_a_stale_classified_item_is_reclaimed_for_the_act_phase(self):
        # A decision stored but never acted on (worker stopped mid-act) must not be stranded.
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        self.assertTrue(await store.claim(self.engine, item_id))
        await self.update_item(item_id, state="classified", important=False, retry_phase=None)
        self.assertFalse(await store.claim(self.engine, item_id))
        self.assertNotIn(item_id, await store.due_items(self.engine, 100))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET updated_at = now() - interval '31 minutes',
                       claimed_at = now() - interval '31 minutes' WHERE id = :id
            """), {"id": item_id})
        self.assertIn(item_id, await store.due_items(self.engine, 100))
        self.assertTrue(await store.claim(self.engine, item_id))
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["retry_phase"], row["attempts"]),
                         ("processing", "act", 2))

    async def test_items_of_a_paused_or_unlinked_profile_are_not_due(self):
        paused = await self.profile("Paused", enabled=False)
        unlinked = await self.profile("Unlinked")
        await store.update_profile(self.engine, unlinked.id, ProfileUpdate(version=1, account_id=None))
        live = await self.profile("Live")
        waiting = await self.item(paused.id, 1)
        orphan = await self.item(unlinked.id, 2)
        ready = await self.item(live.id, 3)
        due = await store.due_items(self.engine, 100)
        self.assertIn(ready, due)
        self.assertNotIn(waiting, due)
        self.assertNotIn(orphan, due)
        self.assertEqual((await self.row(waiting))["attempts"], 0)

    async def test_changing_the_folder_rebases_the_cursor_and_skips_unfinished_items(self):
        created = await self.profile()
        await store.set_cursor(self.engine, created.id, 1000, 50)
        queued = await self.item(created.id, 1)
        waiting = await self.item(created.id, 2, state="retry_wait", retry_phase="act")
        classified = await self.item(created.id, 3, state="classified")
        alerting = await self.item(created.id, 4, state="done", action="none")
        finished = await self.item(created.id, 5, state="done", action="marked_read")
        job = await notifier.queue_alert(self.engine, self.person, (created.id, 1000, 4), "Alert")
        await self.update_item(alerting, job_id=job)
        try:
            changed = await store.update_profile(
                self.engine, created.id, ProfileUpdate(version=1, folder="Archive"))
            self.assertEqual(changed.folder, "Archive")
            self.assertIsNone(changed.cursor.uidvalidity)
            self.assertIsNone(changed.cursor.last_seen_uid)
            for item_id in (queued, waiting, classified, alerting):
                row = await self.row(item_id)
                self.assertEqual((row["state"], row["skip_reason"]),
                                 ("skipped", "uidvalidity_changed"), item_id)
            self.assertEqual((await self.row(finished))["state"], "done")
            async with self.engine.connect() as connection:
                kinds = (await connection.execute(text("""
                    SELECT kind FROM mail_triage_events WHERE profile_id = :id AND item_id IS NULL
                """), {"id": created.id})).scalars().all()
            self.assertEqual(kinds, ["uidvalidity_changed"])
            # A change that keeps the mailbox leaves the cursor alone.
            await store.set_cursor(self.engine, created.id, 2000, 9)
            same = await store.update_profile(
                self.engine, created.id, ProfileUpdate(version=2, folder="Archive", poll_seconds=120))
            self.assertEqual((same.cursor.uidvalidity, same.cursor.last_seen_uid), (2000, 9))
        finally:
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM mail_triage_items WHERE profile_id = :id"),
                                         {"id": created.id})
                await connection.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": job})

    async def test_changing_the_account_also_rebases_the_cursor(self):
        created = await self.profile()
        await store.set_cursor(self.engine, created.id, 1000, 50)
        item_id = await self.item(created.id, 1)
        changed = await store.update_profile(self.engine, created.id,
                                             ProfileUpdate(version=1, account_id=None))
        self.assertIsNone(changed.cursor.uidvalidity)
        self.assertEqual((await self.row(item_id))["state"], "skipped")

    async def test_the_retry_path_through_the_store(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        self.assertTrue(await store.claim(self.engine, item_id))
        await store.schedule_retry(self.engine, item_id, "classify", datetime.now(UTC) - timedelta(seconds=1),
                                   "The model did not answer.")
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["retry_phase"], row["last_error"]),
                         ("retry_wait", "classify", "The model did not answer."))
        await self.item(created.id, 2)
        self.assertIn(item_id, await store.due_items(self.engine, 10))
        await store.defer(self.engine, item_id, "Needs a person to look at it.")
        self.assertEqual((await self.row(item_id))["state"], "deferred")
        await store.skip(self.engine, item_id, "already_read")
        self.assertEqual(((await self.row(item_id))["state"], (await self.row(item_id))["skip_reason"]),
                         ("skipped", "already_read"))
        with self.assertRaises(ValueError):
            await store.skip(self.engine, item_id, "won't_compile")

    async def test_save_extract_accepts_an_extracted_mail(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        mail = ExtractedMail(from_addr="a@example.com", from_name="A", reply_to="r@example.com",
                             to="me@example.com", subject="Code", message_id="<m@example>",
                             has_attachments=True, text="your code 123456",
                             body_source="text_plain", link_hosts=["example.com"])
        await store.save_extract(self.engine, item_id, mail)
        row = await self.row(item_id)
        self.assertEqual((row["from_addr"], row["to_addr"], row["subject"], row["body_source"]),
                         ("a@example.com", "me@example.com", "Code", "text_plain"))
        self.assertEqual((row["body_excerpt"], row["link_hosts"], row["has_attachments"]),
                         ("your code 123456", ["example.com"], True))

    async def test_save_extract_keeps_an_extracted_mails_date(self):
        # ``extract.py`` answers an aware datetime; a naive one is read as UTC, not dropped.
        created = await self.profile()
        aware = datetime(2026, 12, 15, 9, 4, tzinfo=UTC)
        first = await self.item(created.id, 1)
        await store.save_extract(self.engine, first, ExtractedMail(subject="A", date=aware))
        self.assertEqual((await self.row(first))["sent_at"], aware)
        naive = await self.item(created.id, 2)
        await store.save_extract(self.engine, naive, ExtractedMail(
            subject="B", date=datetime(2026, 12, 15, 9, 4)))
        self.assertEqual((await self.row(naive))["sent_at"], aware)

    async def test_save_extract_stores_the_excerpt_and_hosts(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        fields = store.extracted_fields({"text": "x" * 5000, "body_source": "text_plain",
                                   "link_hosts": ["example.com"], "reply_to": "r@example.com",
                                   "from_addr": "a@example.com", "date": None, "message_id": "<m>"})
        images = {"sent": [{"n": 1, "host": "cdn.example", "alt": ""}], "skipped": {"tracker": 2}}
        await store.save_extract(self.engine, item_id, fields, images=images)
        row = await self.row(item_id)
        self.assertEqual(len(row["body_excerpt"]), 4000)
        self.assertEqual(row["body_source"], "text_plain")
        self.assertEqual(row["link_hosts"], ["example.com"])
        self.assertEqual(row["reply_to"], "r@example.com")
        self.assertEqual(row["images"]["skipped"], {"tracker": 2})

    async def test_save_classification_writes_the_decision_fields(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        await store.save_classification(
            self.engine, item_id,
            Classification(important=True, confidence=0.92, category="security", reason="A code.",
                           notification="Your code arrived.", suspicious=False, upgraded=False,
                           decided_by="model", model_name="m-1"),
            model_important=True, model_role="primary", latency_ms=1234, tokens_in=10, tokens_out=20,
            state="classified")
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["important"], row["model_important"], row["decided_by"]),
                         ("classified", True, True, "model"))
        self.assertEqual((row["category"], row["reason"], row["model_name"]), ("security", "A code.", "m-1"))
        self.assertEqual((row["latency_ms"], row["tokens_in"], row["tokens_out"]), (1234, 10, 20))
        self.assertIsNone(row["model_raw"])

    async def test_save_classification_keeps_invalid_raw_only_when_given(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        await store.save_classification(
            self.engine, item_id,
            Classification(important=False, confidence=0.6, category="other", reason="Unclear.",
                           notification="", decided_by="model", model_name="m-1"),
            model_important=None, model_role="primary", state="classified",
            model_raw="not json " * 1000)
        row = await self.row(item_id)
        self.assertEqual(len(row["model_raw"]), 4000)

    async def test_save_action_records_the_final_state(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        await store.save_action(self.engine, item_id, "notified", job_id=None, notify_detail={"matrix": "sent"})
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["action"]), ("done", "notified"))
        self.assertEqual(row["notify_detail"], {"matrix": "sent"})
        self.assertIsNotNone(row["finished_at"])

    async def test_add_decision_keeps_the_history(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        classification = Classification(important=True, confidence=0.9, category="work",
                                        reason="A deadline.", notification="", model_name="m-1")
        first = await store.add_decision(self.engine, item_id, classification, kind="initial", applied=True)
        second = await store.add_decision(self.engine, item_id, classification, kind="rerun", applied=False)
        self.assertNotEqual(first, second)
        detail = await store.get_item(self.engine, item_id)
        self.assertEqual([(d.kind, d.applied) for d in detail.decisions], [("initial", True), ("rerun", False)])

    async def test_events_are_written_and_read_back_on_the_item(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        await store.add_event(self.engine, created.id, item_id, "claimed", {"attempt": 1})
        await store.add_event(self.engine, created.id, None, "poll_failed", {"backoff_minutes": 2})
        detail = await store.get_item(self.engine, item_id)
        self.assertEqual([(e.kind, e.detail) for e in detail.events], [("claimed", {"attempt": 1})])
        async with self.engine.connect() as connection:
            stored = await connection.scalar(text("""
                SELECT count(*) FROM mail_triage_events WHERE profile_id = :id AND kind = 'poll_failed'
            """), {"id": created.id})
        self.assertEqual(stored, 1)
        with self.assertRaises(ValueError):
            await store.add_event(self.engine, created.id, item_id, "not_a_kind", {})

    async def test_recent_corrections_are_newest_first_and_limited(self):
        created = await self.profile()
        for uid in range(10):
            item_id = await self.item(created.id, uid, headers={"subject": f"Subject {uid}"})
            verdict = "important" if uid % 2 else "not_important"
            await store.add_correction(self.engine, item_id, verdict, "A note" if uid % 2 else None)
        corrections = await store.recent_corrections(self.engine, created.id, 8)
        self.assertEqual(len(corrections), 8)
        self.assertEqual([c["from_addr"] for c in corrections], [f"sender{uid}@example.com" for uid in range(9, 1, -1)])
        self.assertEqual(corrections[0]["verdict"], "important")
        self.assertNotIn("body_excerpt", corrections[0])

    async def test_a_correction_sets_the_verdict_and_the_note(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        await store.add_correction(self.engine, item_id, "not_important", "Just a newsletter.")
        row = await store.get_item(self.engine, item_id)
        self.assertEqual((row.user_verdict, row.user_note, row.corrected),
                         ("not_important", "Just a newsletter.", True))
        self.assertIsNotNone(row.corrected_at)
        # A correction with no note keeps the earlier note; only clear_note wipes it.
        await store.add_correction(self.engine, item_id, "important", None)
        row = await store.get_item(self.engine, item_id)
        self.assertEqual((row.user_verdict, row.user_note), ("important", "Just a newsletter."))
        await store.add_correction(self.engine, item_id, "important", "Second note.")
        self.assertEqual((await store.get_item(self.engine, item_id)).user_note, "Second note.")
        await store.add_correction(self.engine, item_id, "important", None, clear_note=True)
        self.assertIsNone((await store.get_item(self.engine, item_id)).user_note)
        with self.assertRaises(ValueError):
            await store.add_correction(self.engine, item_id, "maybe", None)

    async def test_reset_item_clears_the_retry_for_a_manual_rerun(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1)
        await self.update_item(item_id, state="deferred", attempts=12, last_error="Gave up.")
        self.assertTrue(await store.reset_item(self.engine, item_id))
        row = await self.row(item_id)
        self.assertEqual((row["state"], row["attempts"], row["retry_at"], row["retry_phase"],
                          row["last_error"], row["claimed_at"]),
                         ("new", 0, None, None, None, None))

    async def test_a_missing_item_reads_as_none(self):
        self.assertIsNone(await store.get_item(self.engine, 0))
        self.assertFalse(await store.claim(self.engine, 0))


@requires_database
class AlertEventLookupTests(MailTriageStoreFixture):
    """The lookup MC-11 uses: a Matrix event id finds only the same person's alert item."""

    async def test_the_event_id_finds_the_owners_item(self):
        created = await self.profile()
        item_id = await self.item(created.id, 1, headers={"from_addr": "sender@example.test"})
        await store.save_action(self.engine, item_id, "notified",
                                notify_detail={"matrix_event_id": "$mine"})
        found = await store.item_for_alert_event(self.engine, self.person, "$mine")
        self.assertEqual(found, {
            "id": item_id, "profile_id": created.id, "uid": 1, "uidvalidity": 1000,
            "from_name": None, "from_addr": "sender@example.test", "subject": "Subject 1",
        })

    async def test_another_persons_alert_an_unknown_and_an_empty_id_find_nothing(self):
        created = await self.profile()
        mine = await self.item(created.id, 1)
        await store.save_action(self.engine, mine, "notified",
                                notify_detail={"matrix_event_id": "$mine"})
        other_person = f"mailtriage-other-{uuid4().hex[:8]}"

        async def remove_other():
            async with self.engine.begin() as connection:
                await connection.execute(text(
                    "DELETE FROM mail_triage_profiles WHERE person_key = :person"),
                    {"person": other_person})
                await connection.execute(text(
                    "DELETE FROM people WHERE key = :person"), {"person": other_person})

        self.addAsyncCleanup(remove_other)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Other', 'adult', 'Europe/Copenhagen')
            """), {"key": other_person})
            other_profile = await connection.scalar(text("""
                INSERT INTO mail_triage_profiles (person_key, name)
                VALUES (:key, 'Theirs') RETURNING id
            """), {"key": other_person})
        theirs = await store.insert_new(self.engine, other_profile, 1000, 2, {
            "subject": "Their subject", "from_addr": "them@example.test"})
        await store.save_action(self.engine, theirs, "notified",
                                notify_detail={"matrix_event_id": "$theirs"})
        self.assertEqual((await store.item_for_alert_event(self.engine, self.person, "$mine"))["id"],
                         mine)
        self.assertIsNone(await store.item_for_alert_event(self.engine, self.person, "$theirs"))
        self.assertEqual((await store.item_for_alert_event(self.engine, other_person, "$theirs"))["id"],
                         theirs)
        self.assertIsNone(await store.item_for_alert_event(self.engine, self.person, "$unknown"))
        self.assertIsNone(await store.item_for_alert_event(self.engine, self.person, ""))
        self.assertIsNone(await store.item_for_alert_event(self.engine, self.person, None))


@requires_database
class ListItemTests(MailTriageStoreFixture):
    async def done(self, profile_id: int, uid: int, *, important: bool | None, action: str | None,
                   category: str = "other", upgraded: bool | None = None, verdict: str | None = None,
                   state: str = "done") -> int:
        values = {"state": state, "important": important, "upgraded": upgraded, "action": action,
                  "category": category, "user_verdict": verdict}
        item_id = await self.item(profile_id, uid)
        await self.update_item(item_id, **{key: value for key, value in values.items() if value is not None})
        return item_id

    async def test_each_filter_narrows_the_list(self):
        profile = await self.profile()
        other = await self.profile("Other mail")
        foreign = await self.done(other.id, 8, important=True, action="notified")
        important = await self.done(profile.id, 1, important=True, action="notified", category="security")
        not_important = await self.done(profile.id, 2, important=False, action="marked_read",
                                        category="marketing")
        upgraded = await self.done(profile.id, 3, important=True, action="notified", upgraded=True)
        deferred = await self.done(profile.id, 4, important=True, state="deferred", action=None)
        skipped = await self.done(profile.id, 5, important=False, state="skipped", action=None)
        pending = await self.item(profile.id, 6, headers={"subject": "An urgent invoice"})
        await self.update_item(pending, category="financial")

        async def ids(**filters) -> set[int]:
            # One page is 50; ask for as many as the fixtures to compare whole sets.
            items, _ = await store.list_items(self.engine, {"profile_id": profile.id, **filters}
                                              if "profile_id" not in filters and filters.get("person") is None
                                              and filters.get("q") is None else filters, None, 100)
            return {item.id for item in items}

        self.assertIn(important, await ids(decision="important"))
        self.assertNotIn(upgraded, await ids(decision="important"))
        self.assertEqual(await ids(decision="upgraded"), {upgraded})
        self.assertEqual(await ids(decision="not_important"), {not_important})
        self.assertEqual(await ids(decision="deferred"), {deferred})
        self.assertEqual(await ids(decision="skipped"), {skipped})
        self.assertEqual(await ids(decision="pending"), {pending})
        self.assertEqual(await ids(profile_id=profile.id),
                         {important, not_important, upgraded, deferred, skipped, pending})
        self.assertNotIn(foreign, await ids(profile_id=profile.id))
        self.assertEqual(await ids(person=self.person),
                         {important, not_important, upgraded, deferred, skipped, pending, foreign})
        self.assertEqual(await ids(category="security"), {important})
        self.assertEqual(await ids(action="marked_read"), {not_important})
        self.assertEqual(await ids(state="skipped"), {skipped})
        self.assertEqual(await ids(decision="important", corrected=False),
                         {i for i in await ids(decision="important")})
        await store.add_correction(self.engine, important, "not_important", None)
        # 05 §5.1: decision reads state/important/upgraded only; a verdict is the separate flag.
        self.assertEqual(await ids(corrected=True), {important})
        self.assertIn(important, await ids(decision="important"))
        self.assertIn(upgraded, await ids(decision="upgraded"))
        self.assertIn(important, await ids(decision="important"))
        self.assertNotIn(upgraded, await ids(decision="important"))
        self.assertIn(important, await ids(q="sender1@example.com"))
        self.assertEqual(await ids(q="URGENT"), {pending})
        self.assertEqual(await ids(profile_id=other.id), {foreign})

    async def test_decision_filters_follow_computed_decision(self):
        profile = await self.profile()
        upgraded_flag_only = await self.done(profile.id, 1, important=False, upgraded=True,
                                             action="notified")
        null_important = await self.done(profile.id, 2, important=None, action="marked_read")
        null_upgraded = await self.done(profile.id, 3, important=None, upgraded=True,
                                        action="notified")
        upgraded_and_important = await self.done(profile.id, 4, important=True, upgraded=True,
                                                 action="notified")

        async def ids(decision: str) -> set[int]:
            items, _ = await store.list_items(self.engine, {"profile_id": profile.id, "decision": decision})
            return {item.id for item in items}

        # models.computed_decision: done items split by the upgraded flag first, then important.
        self.assertNotIn(upgraded_and_important, await ids("important"))
        self.assertEqual(await ids("upgraded"), {upgraded_flag_only, null_upgraded, upgraded_and_important})
        # A NULL important counts as not important, as the model does.
        self.assertEqual(await ids("not_important"), {null_important})
        self.assertEqual(await ids("important"), set())

    async def test_since_and_until_bound_the_list(self):
        profile = await self.profile()
        item_id = await self.item(profile.id, 1)
        now = datetime.now(UTC)
        self.assertEqual(len((await store.list_items(self.engine, {"since": now - timedelta(minutes=1),
                                                                   "until": now + timedelta(minutes=1)}))[0]), 1)
        self.assertEqual(len((await store.list_items(self.engine, {"since": now + timedelta(minutes=1)}))[0]), 0)
        self.assertEqual(len((await store.list_items(self.engine, {"until": now - timedelta(minutes=1)}))[0]), 0)
        self.assertIsNotNone(item_id)

    async def test_the_keyset_cursor_pages_without_duplicates(self):
        profile = await self.profile()
        written = [await self.item(profile.id, uid) for uid in range(7)]
        seen: list[int] = []
        cursor = None
        for _ in range(4):
            items, cursor = await store.list_items(self.engine, {"profile_id": profile.id}, cursor, 3)
            seen.extend(item.id for item in items)
            if cursor is None:
                break
        self.assertEqual(sorted(seen), sorted(written))
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(seen, sorted(written, reverse=True))

    async def test_the_list_is_newest_first_and_summarised(self):
        profile = await self.profile()
        first = await self.item(profile.id, 1)
        second = await self.item(profile.id, 2)
        items, cursor = await store.list_items(self.engine, {"profile_id": profile.id})
        self.assertEqual([item.id for item in items], [second, first])
        self.assertIsNone(cursor)
        self.assertEqual(items[0].decision, "pending")

    async def test_list_items_clamps_a_large_limit(self):
        with self.assertRaises(ValueError):
            await store.list_items(self.engine, {}, None, 0)


@requires_database
class OverviewTests(MailTriageStoreFixture):
    async def test_counts_match_the_inserted_fixtures(self):
        profile = await self.profile()
        for uid, values in {
            1: {"state": "done", "important": True, "action": "notified", "category": "security",
                "latency_ms": 1000},
            2: {"state": "done", "important": False, "action": "marked_read", "category": "marketing",
                "latency_ms": 3000},
            3: {"state": "done", "important": True, "upgraded": True, "action": "notified",
                "category": "security", "latency_ms": 2000},
            4: {"state": "deferred", "category": "newsletter"},
            5: {"state": "skipped"},
            6: {"state": "done", "important": True, "action": "notified_failed", "category": "security"},
        }.items():
            item_id = await self.item(profile.id, uid)
            await self.update_item(item_id, **values)
        await self.update_item(await self.item(profile.id, 7), state="new")
        corrected = await self.item(profile.id, 8)
        await self.update_item(corrected, state="done", important=False, action="marked_read", category="marketing")
        await store.add_correction(self.engine, corrected, "important", None)

        overview = await store.overview(self.engine, [profile.id], "7d", "Europe/Copenhagen")
        totals = overview.totals
        self.assertEqual((totals.handled, totals.important, totals.not_important, totals.upgraded),
                         (5, 3, 2, 1))
        # done: security (1), marketing (2), security upgraded (3), security (6, alert failed),
        # marketing (8, corrected). Deferred (4) and skipped (5) never reached done.
        self.assertEqual((totals.deferred, totals.skipped, totals.alert_failed), (1, 1, 1))
        self.assertEqual(totals.corrections, 1)
        self.assertEqual(totals.median_latency_ms, 2000)
        self.assertEqual(totals.agreement_rate, pytest.approx(0.8))
        self.assertEqual([p.id for p in overview.profiles], [profile.id])
        self.assertEqual(overview.profiles[0].status, "dry_run")
        by_category = {(b.category, b.important, b.not_important) for b in overview.by_category}
        self.assertIn(("security", 3, 0), by_category)
        self.assertIn(("marketing", 0, 2), by_category)
        self.assertIn(("newsletter", 0, 0), by_category)
        self.assertTrue(overview.timeline)
        self.assertEqual(sum(b.important for b in overview.timeline), 3)
        senders = {s.from_addr: (s.count, s.important) for s in overview.top_senders}
        self.assertEqual(senders["sender2@example.com"], (1, 0))
        self.assertEqual(senders["sender1@example.com"], (1, 1))
        self.assertEqual(len(senders), 8)
        self.assertEqual(overview.range, "7d")

    async def test_the_timeline_labels_buckets_in_the_persons_zone(self):
        place = ZoneInfo("Europe/Copenhagen")
        today = datetime.now(UTC).astimezone(place).date()
        # Two instants straddling local midnight, both inside the 30-day window:
        # late yesterday is the local yesterday, early today is the local today. Offsets are
        # read from the zone itself, so the check holds in summer time and winter time.
        late = datetime.combine(today - timedelta(days=1), time(23, 30), place).astimezone(UTC)
        early = datetime.combine(today, time(0, 30), place).astimezone(UTC)
        profile = await self.profile()
        yesterday = await self.item(profile.id, 1)
        this_morning = await self.item(profile.id, 2)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET state = 'done', important = true, created_at = :at
                WHERE id = :id
            """), {"at": late, "id": yesterday})
            await connection.execute(text("""
                UPDATE mail_triage_items SET state = 'done', important = false, created_at = :at
                WHERE id = :id
            """), {"at": early, "id": this_morning})
        local_yesterday = (today - timedelta(days=1)).isoformat()
        local_today = today.isoformat()
        overview = await store.overview(self.engine, [profile.id], "30d", "Europe/Copenhagen")
        buckets = {b.bucket: (b.important, b.not_important) for b in overview.timeline}
        self.assertEqual(buckets, {local_yesterday: (1, 0), local_today: (0, 1)})
        # The UTC labels differ whenever local midnight is not UTC midnight; in Copenhagen the
        # 00:30 local message is still on the previous UTC day, so both rows share one UTC bucket.
        utc = await store.overview(self.engine, [profile.id], "30d", "UTC")
        utc_day = late.astimezone(UTC).date().isoformat()
        self.assertEqual({b.bucket: (b.important, b.not_important) for b in utc.timeline},
                         {utc_day: (1, 1)})

    async def test_an_empty_overview_has_a_null_agreement_rate(self):
        profile = await self.profile()
        overview = await store.overview(self.engine, [profile.id], "24h", "UTC")
        self.assertIsNone(overview.totals.agreement_rate)
        self.assertEqual(overview.totals.handled, 0)
        # An empty range has no buckets: the page draws the bands from the range, not the data.
        self.assertEqual(overview.timeline, [])

    async def test_nothing_older_than_the_range_is_counted(self):
        profile = await self.profile()
        old = await self.item(profile.id, 1)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET state = 'done', important = true,
                       created_at = now() - interval '40 days' WHERE id = :id
            """), {"id": old})
        self.assertEqual((await store.overview(self.engine, [profile.id], "30d", "UTC")).totals.handled, 0)
        self.assertEqual((await store.overview(self.engine, [profile.id], "24h", "UTC")).totals.handled, 0)


@requires_database
class PurgeOrderTests(MailTriageStoreFixture):
    async def test_the_excerpt_pass_clears_words_and_keeps_the_row_then_the_row_pass_removes_it(self):
        profile = await self.profile()
        item_id = await self.item(profile.id, 1)
        await self.update_item(item_id, body_excerpt="Old words", state="done")
        await store.add_event(self.engine, profile.id, item_id, "classified", {})
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET created_at = now() - interval '40 days' WHERE id = :id
            """), {"id": item_id})
        # A profile with a year of retention keeps the row; only its words age out.
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_profiles SET excerpt_retention_days = 30,
                       retention_days = 365, updated_at = now() - interval '31 days'
                WHERE id = :id
            """), {"id": profile.id})
        self.assertEqual(await store.clear_excerpts(self.engine, datetime.now(UTC)), 1)
        self.assertIsNone((await self.row(item_id))["body_excerpt"])
        self.assertEqual((await self.row(item_id))["state"], "done")
        self.assertIsNotNone(await store.get_item(self.engine, item_id))

        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_profiles SET retention_days = 7, updated_at = now() - interval '40 days'
                WHERE id = :id
            """), {"id": profile.id})
        await store.purge(self.engine, datetime.now(UTC))
        async with self.engine.connect() as connection:
            self.assertIsNone(await connection.scalar(
                text("SELECT id FROM mail_triage_items WHERE id = :id"), {"id": item_id}))
            self.assertEqual(await connection.scalar(
                text("SELECT count(*) FROM mail_triage_events WHERE item_id = :id"), {"id": item_id}), 0)


@requires_database
class PurgeWindowTests(MailTriageStoreFixture):
    async def test_the_excerpt_pass_uses_the_profile_excerpt_retention(self):
        profile = await self.profile("Short excerpts", excerpt_retention_days=7)
        old = await self.item(profile.id, 1)
        fresh = await self.item(profile.id, 2)
        await self.update_item(old, body_excerpt="Old words")
        await self.update_item(fresh, body_excerpt="Fresh words")
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET created_at = now() - interval '10 days' WHERE id = :id
            """), {"id": old})
        cleared = await store.clear_excerpts(self.engine, datetime.now(UTC))
        self.assertEqual(cleared, 1)
        self.assertIsNone((await self.row(old))["body_excerpt"])
        self.assertEqual((await self.row(fresh))["body_excerpt"], "Fresh words")
        self.assertEqual((await self.row(old))["state"], "new")

    async def test_a_recent_write_does_not_extend_the_excerpt_window(self):
        # The window is measured from arrival: a correction or alert refresh touching
        # updated_at must not keep the mail's words past excerpt_retention_days.
        profile = await self.profile("Arrival aged", excerpt_retention_days=7)
        item_id = await self.item(profile.id, 1)
        await self.update_item(item_id, body_excerpt="Old words")
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET created_at = now() - interval '10 days',
                       updated_at = now() WHERE id = :id
            """), {"id": item_id})
        self.assertEqual(await store.clear_excerpts(self.engine, datetime.now(UTC)), 1)
        self.assertIsNone((await self.row(item_id))["body_excerpt"])

    async def test_purge_runs_both_passes(self):
        profile = await self.profile("Both passes", excerpt_retention_days=7, retention_days=7)
        item_id = await self.item(profile.id, 1)
        await self.update_item(item_id, body_excerpt="Words")
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE mail_triage_items SET created_at = now() - interval '10 days',
                       updated_at = now() - interval '10 days' WHERE id = :id
            """), {"id": item_id})
        await store.purge(self.engine, datetime.now(UTC))
        self.assertIsNone(await store.get_item(self.engine, item_id))

    async def test_a_row_younger_than_its_retention_survives_the_purge(self):
        profile = await self.profile("Keeps history", retention_days=365)
        young = await self.item(profile.id, 1)
        await store.purge(self.engine, datetime.now(UTC))
        self.assertIsNotNone(await store.get_item(self.engine, young))
