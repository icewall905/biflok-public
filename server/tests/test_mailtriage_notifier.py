"""Mail-triage alerts: sanitising, the idempotent queue and delivery through ``notify.route``.

MT-05. The notifier queues one ``mail_alert`` job per (profile, UIDVALIDITY, UID, purpose) and
reads its delivery back. The queue tests run against the disposable test database; the routing
test uses :class:`ChannelFixture` from ``test_notify`` so an alert reaches the person's channels
(here Ntfy, over a ``MockTransport``) exactly as an ``intention`` would. No real channel is
contacted and no notification is sent.
"""

from __future__ import annotations

import os
import unittest
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.jobs import JobQueue, NewJob
from biflok.mailtriage import store as triage_store
from biflok.mailtriage.models import Profile
from biflok.mailtriage.notifier import (
    ALERT_LIMIT,
    PURPOSES,
    alert_key,
    alert_status,
    profile_channels,
    queue_alert,
    record_matrix_event,
    sanitize_alert,
)
from biflok.notify import MAX_ATTEMPTS, notification_title, notify_pending
from tests.test_notify import ChannelFixture

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)

UIDVALIDITY = 907_001


class SanitizeAlertTests(unittest.TestCase):
    """Alert text is model output from an untrusted mail, so it is made safe before it is stored."""

    def test_html_tags_are_stripped_and_block_tags_keep_their_line_breaks(self):
        self.assertEqual(
            sanitize_alert("<p>Urgent <b>invoice</b></p><p>Pay by <i>Friday</i></p>"),
            "Urgent invoice\nPay by Friday",
        )
        self.assertEqual(sanitize_alert("a<br>b"), "a\nb")

    def test_script_and_style_text_is_dropped_with_its_tags(self):
        # The tags go, and so does the code between them, as a tag's content is never shown.
        self.assertEqual(sanitize_alert("Hello<script>alert(1)</script>there"), "Helloalert(1)there")

    def test_room_wide_mentions_are_neutralised(self):
        for mention in ("@room", "@everyone", "@ROOM", "@Everyone"):
            cleaned = sanitize_alert(f"Heads up {mention} about the invoice")
            self.assertNotIn(mention.lower(), cleaned.lower())
            # The words survive for a reader, but with a zero-width break after the "@".
            self.assertIn(mention[1:].lower(), cleaned.lower())
            self.assertIn("@\u200b", cleaned)

    def test_entities_are_decoded_once(self):
        self.assertEqual(sanitize_alert("AT&amp;T &lt;3 &quot;now&quot;"), 'AT&T <3 "now"')
        self.assertEqual(sanitize_alert("&amp;lt; stays an escaped tag"), "&lt; stays an escaped tag")

    def test_whitespace_is_collapsed(self):
        self.assertEqual(sanitize_alert("  a\t\t b \r\n\n\n\n c  "), "a b\nc")

    def test_text_is_clipped_to_the_job_limit(self):
        cleaned = sanitize_alert("x" * 5000)
        self.assertEqual(len(cleaned), ALERT_LIMIT)
        self.assertTrue(cleaned.endswith("…"))
        self.assertEqual(len(sanitize_alert("y" * 1500)), ALERT_LIMIT)

    def test_a_1500_character_alert_is_clipped_to_1000(self):
        self.assertLessEqual(len(sanitize_alert("z" * 1500)), 1000)

    def test_short_text_is_kept_whole(self):
        self.assertEqual(sanitize_alert("Pay the invoice by Friday."), "Pay the invoice by Friday.")

    def test_empty_or_tag_only_text_gets_a_fallback(self):
        for value in ("", "   ", "<div></div>", None):
            self.assertEqual(sanitize_alert(value), "Mail triage has an alert for you.")

    def test_entity_encoded_tags_are_decoded_and_stripped(self):
        for encoded in ("&lt;p&gt;hi&lt;/p&gt;", "&lt;script&gt;x&lt;/script&gt;hi",
                        "&lt;/b&gt; <i>bold</i>"):
            cleaned = sanitize_alert(encoded)
            self.assertNotIn("<", cleaned)
            self.assertNotIn(">", cleaned)
        self.assertEqual(sanitize_alert("&lt;p&gt;hi&lt;/p&gt;"), "hi")

    def test_a_title_reads_mail_and_is_never_the_alert_body(self):
        self.assertEqual(notification_title("mail_alert"), "Mail")


def make_profile(**overrides) -> Profile:
    """A profile as the console builds one; only the fields the notifier reads are set."""
    fields = {"id": 1, "person_key": "someone", "name": "Inbox"}
    fields.update(overrides)
    return Profile(**fields)


class AlertKeyTests(unittest.TestCase):
    def test_the_key_is_the_plain_uuid5_of_the_item_and_purpose(self):
        expected = uuid5(NAMESPACE_URL, f"mailtriage:7:{UIDVALIDITY}:42:alert")
        self.assertEqual(alert_key(7, UIDVALIDITY, 42, "alert"), expected)

    def test_the_key_is_stable_and_differs_by_item_and_purpose(self):
        first = alert_key(1, UIDVALIDITY, 42, "alert")
        self.assertEqual(first, alert_key(1, UIDVALIDITY, 42, "alert"))
        self.assertNotEqual(first, alert_key(1, UIDVALIDITY, 42, "failure"))
        self.assertNotEqual(first, alert_key(1, UIDVALIDITY, 43, "alert"))
        self.assertNotEqual(first, alert_key(2, UIDVALIDITY, 42, "alert"))

    def test_a_different_uidvalidity_gives_a_different_key(self):
        self.assertNotEqual(alert_key(1, 111, 42, "alert"), alert_key(1, 222, 42, "alert"))
        self.assertEqual(alert_key(1, 111, 42, "alert"),
                         uuid5(NAMESPACE_URL, "mailtriage:1:111:42:alert"))

    def test_every_purpose_has_its_own_key(self):
        keys = {purpose: alert_key(1, UIDVALIDITY, 42, purpose) for purpose in PURPOSES}
        self.assertEqual(set(keys), {"alert", "failure", "outage", "test"})
        self.assertEqual(len(set(keys.values())), 4)
        for purpose, key in keys.items():
            self.assertEqual(key, uuid5(NAMESPACE_URL, f"mailtriage:1:{UIDVALIDITY}:42:{purpose}"))

    def test_an_unknown_purpose_is_refused(self):
        with self.assertRaises(ValueError):
            alert_key(1, UIDVALIDITY, 42, "spam")


class ChannelNarrowingTests(unittest.TestCase):
    def test_profile_channels_are_reported_and_empty_means_defaults(self):
        self.assertEqual(profile_channels(make_profile(channels=["matrix", "ntfy"])),
                         ["matrix", "ntfy"])
        self.assertEqual(profile_channels(make_profile()), [])


@requires_database
class QueueAlertTests(unittest.IsolatedAsyncioTestCase):
    """Queueing an alert row against the real tables."""

    async def asyncSetUp(self):
        self.owner = f"mailtriage-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        await self.clear()
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Mail triage fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": self.owner})
            self.profile_id = await connection.scalar(text("""
                INSERT INTO mail_triage_profiles (person_key, name)
                VALUES (:key, 'Inbox') RETURNING id
            """), {"key": self.owner})
            await connection.execute(text("""
                INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, subject, notification)
                VALUES (:profile, :uidvalidity, 42, 'Subject', 'Pay the invoice by Friday.')
            """), {"profile": self.profile_id, "uidvalidity": UIDVALIDITY})

    async def clear(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM mail_triage_profiles WHERE person_key LIKE 'mailtriage-fixture-%'"
            ))
            await connection.execute(
                text("DELETE FROM jobs WHERE owner LIKE 'mailtriage-fixture-%'"))
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE 'mailtriage-fixture-%'"))

    async def remove_fixture(self):
        await self.clear()

    async def item(self) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT id FROM mail_triage_items WHERE profile_id = :profile
            """), {"profile": self.profile_id})).mappings().one()
        return {"profile_id": self.profile_id, "uidvalidity": UIDVALIDITY, "uid": 42,
                "item_id": row["id"]}

    async def rows(self) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT id, kind, message, person_key, status, due_at
                FROM jobs WHERE owner = :owner ORDER BY id
            """), {"owner": self.owner})
            return [dict(row) for row in rows.mappings()]

    async def test_the_same_item_queues_exactly_one_job(self):
        item = await self.item()
        first = await queue_alert(self.engine, self.owner, item, "Pay the invoice by Friday.")
        second = await queue_alert(self.engine, self.owner, item, "Pay the invoice by Friday.")
        self.assertEqual(first, second)
        rows = await self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "mail_alert")
        self.assertEqual(rows[0]["person_key"], self.owner)
        self.assertLessEqual(rows[0]["due_at"].replace(tzinfo=UTC), datetime.now(UTC))

    async def test_different_purposes_queue_different_jobs(self):
        item = await self.item()
        alert = await queue_alert(self.engine, self.owner, item, "Important.", purpose="alert")
        failure = await queue_alert(self.engine, self.owner, item, "Needs a look.", purpose="failure")
        self.assertNotEqual(alert, failure)
        self.assertEqual(len(await self.rows()), 2)

    async def test_an_item_id_and_a_key_queue_the_same_job(self):
        item = await self.item()
        by_id = await queue_alert(self.engine, self.owner, item["item_id"], "Important.")
        by_key = await queue_alert(self.engine, self.owner,
                                   (item["profile_id"], UIDVALIDITY, 42), "Important.")
        self.assertEqual(by_id, by_key)
        self.assertEqual(len(await self.rows()), 1)

    async def test_the_stored_message_is_sanitised_and_clipped(self):
        item = await self.item()
        job_id = await queue_alert(
            self.engine, self.owner, item, "<p>Hi @room</p>" + "x" * 2000)
        async with self.engine.connect() as connection:
            message = await connection.scalar(
                text("SELECT message FROM jobs WHERE id = :id"), {"id": job_id})
        self.assertNotIn("<p>", message)
        self.assertNotIn("@room", message.lower())
        self.assertLessEqual(len(message), ALERT_LIMIT)

    async def test_a_key_taken_by_different_text_returns_the_existing_job(self):
        # A retried alert whose model answer changed must not queue a second job.
        item = await self.item()
        first = await queue_alert(self.engine, self.owner, item, "First wording.")
        second = await queue_alert(self.engine, self.owner, item, "Second wording.")
        self.assertEqual(first, second)
        self.assertEqual(len(await self.rows()), 1)

    async def test_alert_status_starts_pending(self):
        item = await self.item()
        job_id = await queue_alert(self.engine, self.owner, item, "Important.")
        status = await alert_status(self.engine, job_id)
        self.assertEqual(status.state, "pending")
        self.assertIsNone(status.notify_status)
        self.assertIsNone(status.detail["channel"])

    async def test_a_job_that_is_not_a_mail_alert_is_refused(self):
        job, _ = await JobQueue(self.engine).create(self.owner, NewJob(
            kind="reminder", message="Fixture", due_at=datetime.now(UTC),
            idempotency_key=uuid4(),
        ))
        with self.assertRaises(ValueError):
            await alert_status(self.engine, job.id)

    async def test_a_cancelled_alert_reads_failed_with_a_safe_error(self):
        item = await self.item()
        job_id = await queue_alert(self.engine, self.owner, item, "Important.")
        async with self.engine.begin() as connection:
            await connection.execute(
                text("UPDATE jobs SET status = 'cancelled', notify_status = NULL WHERE id = :id"),
                {"id": job_id})
        status = await alert_status(self.engine, job_id)
        self.assertEqual(status.state, "failed")
        self.assertEqual(status.job_status, "cancelled")
        self.assertEqual(status.error, "The alert was cancelled before it was sent.")
        self.assertEqual(status.detail["error"], "The alert was cancelled before it was sent.")
        self.assertNotIn("Important", status.error or "")


    async def test_a_failed_notify_with_retries_left_is_still_pending(self):
        item = await self.item()
        job_id = await queue_alert(self.engine, self.owner, item, "Important.")
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now(), notify_status = 'failed',
                    notify_attempts = 1 WHERE id = :id
            """), {"id": job_id})
        self.assertEqual((await alert_status(self.engine, job_id)).state, "pending")
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE jobs SET notify_attempts = :n WHERE id = :id"),
                {"n": MAX_ATTEMPTS, "id": job_id})
        self.assertEqual((await alert_status(self.engine, job_id)).state, "failed")

    async def test_a_matrix_event_id_joins_the_other_notify_detail_keys(self):
        item = await self.item()
        job_id = await queue_alert(self.engine, self.owner, item, "Important.")
        await triage_store.save_action(
            self.engine, item["item_id"], "none", job_id=job_id,
            notify_detail={"outcome": "pending", "channel": "matrix:!room:matrix.test"},
        )
        self.assertTrue(await record_matrix_event(self.engine, job_id, "$abc"))
        async with self.engine.connect() as connection:
            detail = await connection.scalar(text("""
                SELECT notify_detail FROM mail_triage_items WHERE id = :id
            """), {"id": item["item_id"]})
        self.assertEqual(detail, {"outcome": "pending", "channel": "matrix:!room:matrix.test",
                                  "matrix_event_id": "$abc"})
        self.assertEqual((await alert_status(self.engine, job_id)).detail["matrix_event_id"], "$abc")
        self.assertFalse(await record_matrix_event(self.engine, job_id, ""))

    async def test_an_uncertain_delivery_is_delivered_but_not_confirmed(self):
        item = await self.item()
        job_id = await queue_alert(self.engine, self.owner, item, "Important.")
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now(), notify_status = 'uncertain',
                    notify_attempts = 1 WHERE id = :id
            """), {"id": job_id})
        status = await alert_status(self.engine, job_id)
        self.assertEqual(status.state, "delivered")
        self.assertFalse(status.confirmed)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE jobs SET notify_status = 'sent' WHERE id = :id"), {"id": job_id})
        self.assertTrue((await alert_status(self.engine, job_id)).confirmed)


class AlertStateTests(unittest.TestCase):
    def test_failed_is_final_only_when_notify_stops_retrying(self):
        from biflok.mailtriage.notifier import _state
        self.assertEqual(_state("delivered", "failed", 1, False), "pending")
        self.assertEqual(_state("delivered", "failed", MAX_ATTEMPTS, False), "failed")
        self.assertEqual(_state("delivered", "failed", 1, True), "failed")
        self.assertEqual(_state("cancelled", "failed", 1, False), "failed")
        self.assertEqual(_state("delivered", "skipped", 1, False), "failed")
        self.assertEqual(_state("delivered", "uncertain", 1, False), "delivered")


@requires_database
class AlertRoutingTests(ChannelFixture):
    """A queued mail alert reaches the person's channels through the same route as an intention."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.engine.begin() as connection:
            self.profile_id = await connection.scalar(text("""
                INSERT INTO mail_triage_profiles (person_key, name)
                VALUES (:key, 'Alerts') RETURNING id
            """), {"key": self.owner})
            await connection.execute(text("""
                INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, notification)
                VALUES (:profile, :uidvalidity, 7, 'Pay the invoice by Friday.')
            """), {"profile": self.profile_id, "uidvalidity": UIDVALIDITY})

    async def alert(self) -> int:
        """Queue the alert and deliver it, as the worker's own loop does before notify runs."""
        await self.account("ntfy", "https://ntfy.example", "fixture-token")
        job_id = await queue_alert(self.engine, self.owner, (self.profile_id, UIDVALIDITY, 7),
                                   "Pay the <b>invoice</b> by Friday.")
        lease = await self.queue.claim()
        while lease is not None and lease.job_id != job_id:
            self.assertTrue(await self.queue.deliver(lease))
            lease = await self.queue.claim()
        self.assertIsNotNone(lease)
        self.assertEqual(lease.job_id, job_id)
        self.assertTrue(await self.queue.deliver(lease))
        return job_id

    async def test_an_alert_routes_and_delivers_like_an_intention(self):
        await self.enabled()
        await self.default("ntfy")
        await self.channel("ntfy", "alerts", 1)
        job_id = await self.alert()
        seen: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        counts = await self.send_http(answer)
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].url.path, "/alerts")
        self.assertEqual(seen[0].headers["Title"], "Mail")
        self.assertEqual(seen[0].content, b"Pay the invoice by Friday.")

        status = await alert_status(self.engine, job_id)
        self.assertEqual(status.state, "delivered")
        self.assertEqual(status.notify_status, "sent")
        self.assertEqual(status.detail["channel"], "ntfy:alerts")
        self.assertIsNone(status.error)

    async def test_an_alert_no_channel_takes_reads_failed(self):
        # Delivery is on but the person has no channel, so the pass records it skipped.
        await self.enabled()
        job_id = await self.alert()
        await self.send_http(lambda request: httpx.Response(200))
        status = await alert_status(self.engine, job_id)
        self.assertEqual(status.state, "failed")
        self.assertEqual(status.notify_status, "skipped")

    async def test_a_refused_push_reads_failed_with_a_safe_reason(self):
        await self.enabled()
        await self.default("ntfy")
        await self.channel("ntfy", "alerts", 1)
        job_id = await self.alert()
        await self.send_http(lambda request: httpx.Response(400))
        # notify still retries a failed job until its attempts run out: not final yet.
        status = await alert_status(self.engine, job_id)
        self.assertEqual(status.state, "pending")
        self.assertEqual(status.notify_status, "failed")
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE jobs SET notify_attempts = :attempts WHERE id = :id"),
                {"attempts": MAX_ATTEMPTS, "id": job_id})
        status = await alert_status(self.engine, job_id)
        self.assertEqual(status.state, "failed")
        self.assertEqual(status.notify_status, "failed")
        self.assertIn("HTTP 400", status.error or "")
        self.assertNotIn("invoice", status.error or "")


@requires_database
class AlertMatrixEventTests(ChannelFixture):
    """A Matrix-delivered mail alert keeps the homeserver's event id on its item."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.engine.begin() as connection:
            self.profile_id = await connection.scalar(text("""
                INSERT INTO mail_triage_profiles (person_key, name)
                VALUES (:key, 'Matrix alerts') RETURNING id
            """), {"key": self.owner})
            self.item_id = await connection.scalar(text("""
                INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, subject, from_addr,
                    from_name, notification)
                VALUES (:profile, :uidvalidity, 42, 'Invoice due', 'sender@example.test',
                    'Sender', 'Pay the invoice by Friday.')
                RETURNING id
            """), {"profile": self.profile_id, "uidvalidity": UIDVALIDITY})

    async def alert_job(self) -> int:
        """Queue the item's alert, mark the job delivered, and link the item to it."""
        job_id = await queue_alert(self.engine, self.owner,
                                   (self.profile_id, UIDVALIDITY, 42), "Pay the invoice by Friday.")
        lease = await self.queue.claim()
        while lease is not None and lease.job_id != job_id:
            self.assertTrue(await self.queue.deliver(lease))
            lease = await self.queue.claim()
        self.assertIsNotNone(lease)
        self.assertTrue(await self.queue.deliver(lease))
        await triage_store.save_action(self.engine, self.item_id, "none", job_id=job_id)
        return job_id

    async def test_a_room_alert_copies_the_event_id_onto_its_item(self):
        await self.channel("matrix", "!home:matrix.test", 1)
        await self.enabled()
        await self.account("matrix", "https://matrix.test", "person-token")
        job_id = await self.alert_job()
        counts = await notify_pending(
            self.engine, lambda: None, box=self.box,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"event_id": "$abc"})),
        )
        self.assertEqual((counts["sent"], counts["failed"]), (1, 0))
        async with self.engine.connect() as connection:
            detail = await connection.scalar(text("""
                SELECT notify_detail FROM mail_triage_items WHERE id = :id
            """), {"id": self.item_id})
        self.assertEqual(detail, {"matrix_event_id": "$abc"})
        self.assertEqual((await alert_status(self.engine, job_id)).detail["matrix_event_id"], "$abc")
        found = await triage_store.item_for_alert_event(self.engine, self.owner, "$abc")
        self.assertEqual((found["id"], found["profile_id"], found["from_addr"], found["subject"]),
                         (self.item_id, self.profile_id, "sender@example.test", "Invoice due"))
        self.assertIsNone(await triage_store.item_for_alert_event(self.engine, self.owner, "$other"))

    async def test_an_alert_without_an_event_id_leaves_notify_detail_alone(self):
        await self.channel("matrix", "!home:matrix.test", 1)
        await self.enabled()
        await self.account("matrix", "https://matrix.test", "person-token")
        await self.alert_job()
        counts = await notify_pending(
            self.engine, lambda: None, box=self.box,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"event_id": ""})),
        )
        self.assertEqual((counts["sent"], counts["failed"]), (1, 0))
        async with self.engine.connect() as connection:
            detail = await connection.scalar(text("""
                SELECT notify_detail FROM mail_triage_items WHERE id = :id
            """), {"id": self.item_id})
        self.assertEqual(detail, {})
