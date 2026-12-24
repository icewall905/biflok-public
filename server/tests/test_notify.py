"""Notification targets, delivery outcomes and the reminder notify pass."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet
from pydantic import SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import broadcast
from biflok.db import database_url
from biflok.jobs import JobQueue, NewJob
from biflok.notify import (
    BOT_OFF,
    BOT_SIGNED_OUT,
    CLEARED,
    DEGRADED_AFTER,
    Delivery,
    HEALTH_KEY,
    MISSING_TARGET,
    NotificationSettings,
    Route,
    announcement_text,
    claim_pending,
    delivery_plan,
    http_account,
    matrix_mode,
    note_channel,
    notification_title,
    notify_pending,
    notify_services,
    public_channels,
    public_notifications,
    read_notifications,
    record,
    refused,
    route,
    save_notifications,
    send_gotify,
    send_matrix,
    send_matrix_dm,
    send_notification,
    send_ntfy,
    stored_health,
    stored_health_value,
)


class MatrixDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_matrix_reuses_the_transaction_id_for_a_retry(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={"event_id": "$fixture"})

        deliveries = []
        for _ in range(2):
            delivery = await send_matrix(
                "https://matrix.test", "fixture", "!room:matrix.test", 42, "A reminder",
                transport=httpx.MockTransport(respond),
            )
            deliveries.append(delivery)
        for delivery in deliveries:
            self.assertEqual((delivery.status, delivery.error, delivery.code), ("sent", None, None))
            self.assertEqual(delivery.detail, {"event_id": "$fixture"})
        first, second = requests
        self.assertEqual(first.method, "PUT")
        self.assertEqual(first.url, second.url)
        self.assertTrue(first.url.raw_path.endswith(b"/%21room%3Amatrix.test/send/m.room.message/biflok-42"))
        self.assertEqual(json.loads(first.content), {"msgtype": "m.text", "body": "A reminder"})
        self.assertEqual(first.headers["Authorization"], "Bearer fixture")

    async def test_a_matrix_success_without_an_event_id_keeps_the_plain_outcome(self):
        for answer in (
            lambda request: httpx.Response(200),
            lambda request: httpx.Response(200, json={}),
            lambda request: httpx.Response(200, json={"event_id": ""}),
            lambda request: httpx.Response(200, content=b"not json"),
        ):
            delivery = await send_matrix(
                "https://matrix.test", "fixture", "!room:matrix.test", 42, "A reminder",
                transport=httpx.MockTransport(answer),
            )
            self.assertEqual(delivery, Delivery("sent"))
            self.assertIsNone(delivery.detail)

    async def test_a_matrix_refusal_keeps_no_event_id(self):
        delivery = await send_matrix(
            "https://matrix.test", "fixture", "!room:matrix.test", 42, "A reminder",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(403, json={"event_id": "$refused"})),
        )
        self.assertEqual((delivery.status, delivery.code, delivery.detail), ("failed", 403, None))

    async def test_a_matrix_channel_that_names_a_person_is_refused_before_the_homeserver(self):
        # A user id in the room path is answered 403, which used to spend all three
        # attempts and leave a timer silent.
        asked = []

        def respond(request):
            asked.append(request)
            return httpx.Response(403, json={"errcode": "M_FORBIDDEN"})

        delivery = await send_matrix(
            "https://matrix.test", "fixture", "@ice:matrix.test", 42, "A reminder",
            transport=httpx.MockTransport(respond),
        )
        self.assertEqual((delivery.status, delivery.error),
                         ("failed", "The Matrix channel does not name a room."))
        self.assertEqual(asked, [])

    async def test_a_refusal_carries_the_status_the_homeserver_answered(self):
        for code in (403, 404):
            delivery = await send_matrix(
                "https://matrix.test", "fixture", "!room:matrix.test", 42, "A reminder",
                transport=httpx.MockTransport(lambda request: httpx.Response(code)),
            )
            self.assertEqual((delivery.status, delivery.code), ("failed", code))
from biflok.schedules import NewSchedule, ScheduleStore
from biflok.settings_store import SecretBox, recent_settings_revisions

TOKEN = "shared-secret"
MESSAGE = "take the bins out"
PUBLIC_FIELDS = {"enabled", "targets", "tts_entity", "all_speakers", "confirm_spoken", "excluded_speakers", "updated_at", "updated_by"}


def sender(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="https://ha.example:8123", transport=httpx.MockTransport(handler),
        headers={"Authorization": f"Bearer {TOKEN}"}, trust_env=False,
    )


class NtfyDeliveryTests(unittest.IsolatedAsyncioTestCase):
    """Publishing one message to an Ntfy topic, with or without a token."""

    async def test_a_message_posts_the_title_and_body_to_the_topic(self):
        seen = []

        def answer(request):
            seen.append(request)
            return httpx.Response(200, json={"id": "fixture"})

        self.assertEqual(await send_ntfy(
            "https://ntfy.test", None, "household-hugo", "Reminder", MESSAGE,
            transport=httpx.MockTransport(answer),
        ), ("sent", None))
        (request,) = seen
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://ntfy.test/household-hugo")
        self.assertEqual(request.content, MESSAGE.encode())
        self.assertEqual(request.headers["Title"], "Reminder")
        self.assertNotIn("Authorization", request.headers)

    async def test_a_saved_token_goes_in_the_authorization_header(self):
        seen = []
        await send_ntfy(
            "https://ntfy.test/", "tk_fixture", "household", "Reminder", MESSAGE,
            transport=httpx.MockTransport(lambda request: seen.append(request) or httpx.Response(200)),
        )
        self.assertEqual(str(seen[0].url), "https://ntfy.test/household")
        self.assertEqual(seen[0].headers["Authorization"], "Bearer tk_fixture")

    async def test_a_refusal_is_definite_and_carries_no_token(self):
        status, error = await send_ntfy(
            "https://ntfy.test", "tk_fixture", "household", "Reminder", MESSAGE,
            transport=httpx.MockTransport(lambda request: httpx.Response(403)),
        )
        self.assertEqual((status, error), ("failed", "The Ntfy server refused the notification (HTTP 403)."))
        self.assertNotIn("tk_fixture", error)

    async def test_a_server_error_is_uncertain_and_a_dead_server_is_a_failure(self):
        def status(handler):
            return httpx.MockTransport(handler)

        self.assertEqual(await send_ntfy(
            "https://ntfy.test", None, "household", "Reminder", MESSAGE,
            transport=status(lambda request: httpx.Response(502)),
        ), ("uncertain", "The Ntfy server accepted the request but did not confirm it (HTTP 502)."))
        self.assertEqual(await send_ntfy(
            "https://ntfy.test", None, "household", "Reminder", MESSAGE,
            transport=status(lambda request: (_ for _ in ()).throw(httpx.ConnectError("fixture"))),
        ), ("failed", "Could not reach the Ntfy server."))
        self.assertEqual(await send_ntfy(
            "https://ntfy.test", None, "household", "Reminder", MESSAGE,
            transport=status(lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("fixture"))),
        ), ("uncertain", "Ntfy did not confirm the notification in time."))


class GotifyDeliveryTests(unittest.IsolatedAsyncioTestCase):
    """Pushing one message through a Gotify app token."""

    async def test_a_message_posts_the_title_and_body_with_the_token_in_a_header(self):
        seen = []

        def answer(request):
            seen.append(request)
            return httpx.Response(200, json={"id": 1})

        self.assertEqual(await send_gotify(
            "https://gotify.test/", "app_fixture", "Reminder", MESSAGE,
            transport=httpx.MockTransport(answer),
        ), ("sent", None))
        (request,) = seen
        # The token is a header, never part of a URL a request log would keep.
        self.assertEqual(str(request.url), "https://gotify.test/message")
        self.assertNotIn("app_fixture", str(request.url))
        self.assertEqual(request.headers["X-Gotify-Key"], "app_fixture")
        self.assertEqual(json.loads(request.content),
                         {"title": "Reminder", "message": MESSAGE, "priority": 5})

    async def test_a_refusal_is_definite_and_a_dead_server_is_a_failure(self):
        self.assertEqual(await send_gotify(
            "https://gotify.test", "app_fixture", "Reminder", MESSAGE,
            transport=httpx.MockTransport(lambda request: httpx.Response(401)),
        ), ("failed", "Gotify refused the notification (HTTP 401)."))
        self.assertEqual(await send_gotify(
            "https://gotify.test", "app_fixture", "Reminder", MESSAGE,
            transport=httpx.MockTransport(lambda request: (_ for _ in ()).throw(httpx.ConnectError("x"))),
        ), ("failed", "Could not reach the Gotify server."))
        self.assertEqual(await send_gotify(
            "https://gotify.test", "app_fixture", "Reminder", MESSAGE,
            transport=httpx.MockTransport(lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("x"))),
        ), ("uncertain", "Gotify did not confirm the notification in time."))


class TargetValidationTests(unittest.TestCase):
    def test_a_target_is_a_notify_service_slug(self):
        for service in ("", "   ", "Notify Me", "Notify_Resident", "_leading", "-leading", "notify/x", "x" * 65):
            with self.assertRaises(ValidationError, msg=service):
                NotificationSettings(targets={"resident": service})

    def test_an_owner_key_is_stripped_and_never_blank(self):
        self.assertEqual(
            NotificationSettings(targets={" resident ": " notify_resident "}).targets,
            {"resident": "notify_resident"},
        )
        for owner in ("", "   ", "x" * 129):
            with self.assertRaises(ValidationError, msg=owner):
                NotificationSettings(targets={owner: "notify_resident"})

    def test_a_section_holds_at_most_sixty_four_owners_and_lists_each_once(self):
        accepted = NotificationSettings(targets={f"owner-{index}": "notify_all" for index in range(64)})
        self.assertEqual(len(accepted.targets), 64)
        with self.assertRaises(ValidationError):
            NotificationSettings(targets={f"owner-{index}": "notify_all" for index in range(65)})
        with self.assertRaises(ValidationError):
            NotificationSettings(targets={"resident": "notify_a", " resident": "notify_b"})

    def test_the_section_is_off_and_empty_by_default(self):
        settings = NotificationSettings()
        self.assertFalse(settings.enabled)
        self.assertEqual(settings.targets, {})
        self.assertIsNone(settings.tts_entity)
        self.assertFalse(settings.all_speakers)
        with self.assertRaises(ValidationError):
            NotificationSettings(enabled=True, targets={}, extra_field=True)

    def test_the_tts_entity_is_an_entity_id_and_a_blank_one_means_none(self):
        self.assertEqual(NotificationSettings(tts_entity=" tts.piper ").tts_entity, "tts.piper")
        self.assertIsNone(NotificationSettings(tts_entity="   ").tts_entity)
        for entity in ("tts", "TTS.Piper", "tts.", ".piper", "tts.piper.extra", "tts." + "x" * 252):
            with self.assertRaises(ValidationError, msg=entity):
                NotificationSettings(tts_entity=entity)


class AnnouncementTests(unittest.TestCase):
    def test_a_timer_says_time_is_up(self):
        self.assertEqual(announcement_text({"kind": "timer", "message": "Timer"}), "Time's up!")
        self.assertEqual(announcement_text({"kind": "timer", "message": "   "}), "Time's up!")

    def test_a_named_timer_says_what_it_was_for(self):
        self.assertEqual(announcement_text({"kind": "timer", "message": "pasta"}),
                         "Time's up! Pasta timer.")
        self.assertEqual(announcement_text({"kind": "timer", "message": "Kitchen timer"}),
                         "Time's up! Kitchen timer.")

    def test_a_reminder_keeps_its_own_words(self):
        self.assertEqual(announcement_text({"kind": "reminder", "message": MESSAGE}), MESSAGE)


class NotificationTitleTests(unittest.TestCase):
    def test_each_job_kind_has_its_own_title_and_anything_else_is_generic(self):
        for kind, title in (
            ("reminder", "Reminder"), ("timer", "Timer"), ("intention", "Intention"),
            ("unknown", "Biflok"), ("", "Biflok"),
        ):
            self.assertEqual(notification_title(kind), title, kind)


class SendNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_confirmed_notification_posts_the_title_and_message(self):
        seen: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        async with sender(answer) as client:
            outcome = await send_notification(client, "notify_resident", "Reminder", MESSAGE)
        self.assertEqual(outcome, ("sent", None))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].method, "POST")
        self.assertEqual(seen[0].url.path, "/api/services/notify/notify_resident")
        self.assertEqual(json.loads(seen[0].content), {"title": "Reminder", "message": MESSAGE})
        self.assertEqual(seen[0].headers["authorization"], f"Bearer {TOKEN}")

    async def test_a_refusal_is_definite_and_names_only_the_status(self):
        async with sender(lambda request: httpx.Response(400)) as client:
            self.assertEqual(
                await send_notification(client, "notify_resident", "Reminder", MESSAGE),
                ("failed", "Home Assistant refused the notification (HTTP 400)."),
            )

    async def test_a_server_error_is_uncertain(self):
        async with sender(lambda request: httpx.Response(503)) as client:
            self.assertEqual(
                await send_notification(client, "notify_resident", "Reminder", MESSAGE),
                ("uncertain", "Home Assistant accepted the request but did not confirm it (HTTP 503)."),
            )

    async def test_a_timeout_is_uncertain(self):
        def answer(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("fixture timeout", request=request)

        async with sender(answer) as client:
            self.assertEqual(
                await send_notification(client, "notify_resident", "Reminder", MESSAGE),
                ("uncertain", "Home Assistant did not confirm the notification in time."),
            )

    async def test_an_unreachable_instance_is_a_definite_failure(self):
        def answer(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("fixture refusal", request=request)

        async with sender(answer) as client:
            self.assertEqual(
                await send_notification(client, "notify_resident", "Reminder", MESSAGE),
                ("failed", "Could not reach Home Assistant."),
            )

    async def test_no_outcome_ever_carries_the_token_or_the_message(self):
        def timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("fixture timeout", request=request)

        def refusal(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("fixture refusal", request=request)

        for answer in (lambda request: httpx.Response(400), lambda request: httpx.Response(500), timeout, refusal):
            async with sender(answer) as client:
                status, error = await send_notification(client, "notify_resident", "Reminder", MESSAGE)
            self.assertIn(status, {"failed", "uncertain"})
            self.assertNotIn(TOKEN, error)
            self.assertNotIn(MESSAGE, error)
            self.assertNotIn("fixture", error)


class NotifyServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_notify_services_are_listed_and_sorted(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/api/services")
            self.assertEqual(request.headers["authorization"], f"Bearer {TOKEN}")
            return httpx.Response(200, json=[
                {"domain": "light", "services": {"turn_on": {}}},
                {"domain": "notify", "services": {"notify_pixel": {}, "notify_lounge": {}, "Bad Name": {}}},
                {"domain": "notify", "services": {}},
                "fixture",
            ])

        self.assertEqual(
            await notify_services("https://ha.example:8123", TOKEN, True, transport=httpx.MockTransport(answer)),
            ["notify_lounge", "notify_pixel"],
        )

    async def test_a_failing_instance_raises_a_transport_error(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(401))
        with self.assertRaises(httpx.HTTPError):
            await notify_services("https://ha.example:8123", TOKEN, True, transport=transport)

    async def test_an_unreadable_answer_raises_a_value_error(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"domain": "notify"}))
        with self.assertRaises(ValueError):
            await notify_services("https://ha.example:8123", TOKEN, True, transport=transport)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class SettingsDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = f"notify-fixture-{uuid4()}"
        self.owner = f"notify-fixture-{uuid4()}"
        self.other = f"{self.owner}-elsewhere"
        self.engine = create_async_engine(database_url())
        self.queue = JobQueue(self.engine)
        self.past = datetime.now(timezone.utc) - timedelta(hours=1)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_rows)
        await self.clear()

    async def clear(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'notifications'"))
            await connection.execute(text("DELETE FROM jobs WHERE owner IN (:owner, :other)"), {
                "owner": self.owner, "other": self.other,
            })

    async def remove_rows(self):
        await self.clear()
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = :author"), {"author": self.author},
            )

    async def enable(self, owner: str | None = None) -> dict:
        return await save_notifications(self.engine, self.author, NotificationSettings(
            enabled=True, targets={owner or self.owner: "notify_fixture"},
        ))

    async def delivered(self, *, due_at: datetime | None = None, message: str = "Synthetic fixture") -> int:
        job, _ = await self.queue.create(self.owner, NewJob(
            kind="reminder", message=message, due_at=due_at or self.past, idempotency_key=uuid4(),
        ))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now() WHERE id = :id
            """), {"id": job.id})
        return job.id

    async def row(self, job_id: int) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT notify_status, notify_attempts, notify_error, notified_at, notify_channel
                FROM jobs WHERE id = :id
            """), {"id": job_id})).mappings().one()
            return dict(row)

    async def my_revisions(self) -> list[dict]:
        revisions = await recent_settings_revisions(self.engine, limit=50)
        return [revision for revision in revisions if revision["author"] == self.author]

    async def send(self, handler: Callable[[httpx.Request], httpx.Response]) -> dict[str, int]:
        client = sender(handler)
        try:
            return await notify_pending(self.engine, lambda: client)
        finally:
            await client.aclose()

    async def test_an_unset_section_reads_as_configured_off(self):
        self.assertEqual(await public_notifications(self.engine), {
            "enabled": False, "targets": {}, "tts_entity": None, "all_speakers": False,
            "confirm_spoken": False, "excluded_speakers": [],
            "updated_at": None, "updated_by": None,
        })
        settings = await read_notifications(self.engine)
        self.assertFalse(settings.enabled)
        self.assertEqual(settings.targets, {})

    async def test_saving_appends_a_revision_and_the_public_view_stays_small(self):
        saved = await self.enable()
        self.assertEqual(set(saved), PUBLIC_FIELDS)
        self.assertEqual(saved["targets"], {self.owner: "notify_fixture"})
        self.assertTrue(saved["enabled"])
        self.assertEqual(saved["updated_by"], self.author)
        self.assertIsInstance(saved["updated_at"], str)
        self.assertEqual(await public_notifications(self.engine), saved)
        async with self.engine.connect() as connection:
            stored = await connection.scalar(text("SELECT value::text FROM settings WHERE key = 'notifications'"))
        self.assertEqual(set(json.loads(stored)), {"enabled", "targets", "tts_entity", "all_speakers",
                                                        "confirm_spoken", "excluded_speakers"})
        settings = await read_notifications(self.engine)
        self.assertTrue(settings.enabled)
        self.assertEqual(settings.targets, {self.owner: "notify_fixture"})
        revisions = await self.my_revisions()
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]["section"], "notifications")
        self.assertEqual(set(revisions[0]), {"id", "created_at", "author", "section"})

    async def test_claim_pending_retries_failures_until_the_cap(self):
        fresh = await self.delivered()
        later = await self.delivered(due_at=self.past + timedelta(minutes=1))
        retrying = await self.delivered()
        tried = await self.delivered()
        sent = await self.delivered()
        uncertain = await self.delivered()
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET notify_status = 'failed', notify_attempts = 1, notify_error = 'fixture'
                WHERE id = :id
            """), {"id": retrying})
            await connection.execute(text("UPDATE jobs SET notify_attempts = 3 WHERE id = :id"), {"id": tried})
            await connection.execute(text("""
                UPDATE jobs SET notify_status = 'sent', notified_at = now() WHERE id = :id
            """), {"id": sent})
            await connection.execute(text("""
                UPDATE jobs SET notify_status = 'uncertain', notify_attempts = 1 WHERE id = :id
            """), {"id": uncertain})
        claimed = await claim_pending(self.engine, limit=100)
        ids = [job["id"] for job in claimed]
        self.assertLess(ids.index(fresh), ids.index(later))
        self.assertIn(retrying, ids)
        self.assertNotIn(tried, ids)
        self.assertNotIn(sent, ids)
        self.assertNotIn(uncertain, ids)
        self.assertEqual(set(claimed[0]), {"id", "owner", "person_key", "kind", "message",
                                           "notify_attempts", "origin_satellite", "origin_area",
                                           "outbound_kind", "created_at", "due_at", "speaker_prompt_until",
                                           "acknowledged_at", "speaker_fallback_all",
                                       "notify_status", "reach_step", "reach_next_at", "bee_id"})

    async def test_record_moves_a_row_and_counts_only_unconfirmed_attempts(self):
        job = await self.delivered()
        await record(self.engine, job, "sent", None)
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_attempts"], row["notify_error"]), ("sent", 0, None))
        self.assertIsNotNone(row["notified_at"])
        failed = await self.delivered()
        await record(self.engine, failed, "failed", "Home Assistant refused the notification (HTTP 400).")
        row = await self.row(failed)
        self.assertEqual((row["notify_status"], row["notify_attempts"], row["notified_at"]), ("failed", 1, None))
        self.assertEqual(row["notify_error"], "Home Assistant refused the notification (HTTP 400).")
        uncertain = await self.delivered()
        for _ in range(2):
            await record(
                self.engine, uncertain, "uncertain", "Home Assistant did not confirm the notification in time.",
            )
        row = await self.row(uncertain)
        self.assertEqual((row["notify_status"], row["notify_attempts"], row["notified_at"]), ("uncertain", 2, None))
        skipped = await self.delivered()
        await record(self.engine, skipped, "skipped", "No notification service is configured for this owner.")
        row = await self.row(skipped)
        self.assertEqual((row["notify_status"], row["notify_attempts"], row["notified_at"]), ("skipped", 0, None))
        with self.assertRaises(ValueError):
            await record(self.engine, job, "bogus", None)

    async def test_record_names_the_channel_it_used(self):
        job = await self.delivered()
        await record(self.engine, job, "failed", "Home Assistant refused the notification (HTTP 400).",
                     channel="ha_notify:notify_fixture")
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_fixture")
        await record(self.engine, job, "skipped", "No notification service is configured for this owner.")
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_fixture")

    async def test_a_configured_target_marks_the_job_sent(self):
        job = await self.delivered(message=MESSAGE)
        await self.enable()
        self.assertEqual(
            await self.send(lambda request: httpx.Response(200)),
            {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0},
        )
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_attempts"], row["notify_error"]), ("sent", 0, None))
        self.assertIsNotNone(row["notified_at"])

    async def test_an_owner_without_a_target_is_skipped_once(self):
        job = await self.delivered()
        await self.enable(self.other)
        self.assertEqual(
            await self.send(lambda request: httpx.Response(200)),
            {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 1},
        )
        row = await self.row(job)
        self.assertEqual(row["notify_status"], "skipped")
        self.assertEqual(row["notify_attempts"], 0)
        self.assertEqual(row["notify_error"], "No notification service is configured for this owner.")
        self.assertEqual(
            await self.send(lambda request: httpx.Response(200)),
            {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0},
        )

    async def test_a_server_error_leaves_the_job_uncertain_and_is_not_retried(self):
        job = await self.delivered()
        await self.enable()
        self.assertEqual(
            await self.send(lambda request: httpx.Response(500)),
            {"sent": 0, "failed": 0, "uncertain": 1, "skipped": 0},
        )
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_attempts"], row["notified_at"]), ("uncertain", 1, None))
        self.assertEqual(row["notify_error"], "Home Assistant accepted the request but did not confirm it (HTTP 500).")
        self.assertEqual(
            await self.send(lambda request: httpx.Response(500)),
            {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0},
        )
        self.assertEqual((await self.row(job))["notify_attempts"], 1)

    async def test_a_disabled_section_touches_no_rows(self):
        job = await self.delivered()
        self.assertEqual(
            await notify_pending(self.engine, lambda: self.fail("no client should be built")),
            {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0},
        )
        self.assertIsNone((await self.row(job))["notify_status"])

    async def test_the_last_allowed_failure_records_that_it_gave_up(self):
        job = await self.delivered()
        async with self.engine.begin() as connection:
            await connection.execute(text("UPDATE jobs SET notify_attempts = 2 WHERE id = :id"), {"id": job})
        await self.enable()
        self.assertEqual(
            await self.send(lambda request: httpx.Response(400)),
            {"sent": 0, "failed": 1, "uncertain": 0, "skipped": 0},
        )
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_attempts"]), ("failed", 3))
        self.assertEqual(
            row["notify_error"],
            "Home Assistant refused the notification (HTTP 400). Giving up after 3 attempts.",
        )


class ChannelHealthTests(unittest.TestCase):
    """When a channel's refusals take it out of the routing, and for how long."""

    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    refusal = "The Matrix homeserver refused the message (HTTP 403): the account is not in that room."

    def test_three_refusals_inside_an_hour_degrade_the_channel_for_an_hour(self):
        health = refused(CLEARED, self.now, self.refusal)
        self.assertEqual(health.refusals, 1)
        self.assertFalse(health.degraded(self.now))
        health = refused(health, self.now + timedelta(minutes=20), self.refusal)
        self.assertFalse(health.degraded(self.now + timedelta(minutes=20)))
        health = refused(health, self.now + timedelta(minutes=40), self.refusal)
        self.assertEqual(health.refusals, DEGRADED_AFTER)
        self.assertEqual(health.error, self.refusal)
        self.assertTrue(health.degraded(self.now + timedelta(minutes=40)))
        self.assertEqual(health.degraded_until, self.now + timedelta(minutes=40) + timedelta(hours=1))
        # The hour is up, so the channel is routed again.
        self.assertFalse(health.degraded(self.now + timedelta(minutes=40) + timedelta(hours=1)))

    def test_refusals_spread_over_more_than_an_hour_never_degrade(self):
        health = CLEARED
        for hours in (0, 2, 4, 6):
            health = refused(health, self.now + timedelta(hours=hours), self.refusal)
            self.assertEqual(health.refusals, 1, hours)
            self.assertFalse(health.degraded(self.now + timedelta(hours=hours)), hours)

    def test_bookkeeping_round_trips_through_the_stored_section(self):
        health = refused(refused(CLEARED, self.now, self.refusal),
                         self.now + timedelta(minutes=5), self.refusal)
        self.assertEqual(stored_health(stored_health_value(health)), health)

    def test_unreadable_bookkeeping_reads_as_healthy(self):
        for value in (None, {}, [], {"refusals": "three", "degraded_until": "soon"},
                      {"refusals": True, "since": "not a stamp"}):
            health = stored_health(value)
            self.assertEqual((health.refusals, health.degraded_until), (0, None), value)
            self.assertFalse(health.degraded(self.now), value)


COPENHAGEN = ZoneInfo("Europe/Copenhagen")


def clock(local: datetime, minutes: int) -> str:
    """Name a local time so many minutes from now, the way quiet_hours stores it."""
    return (local + timedelta(minutes=minutes)).strftime("%H:%M")


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class ChannelFixture(unittest.IsolatedAsyncioTestCase):
    """A person with channels, the saved section and a due job, ready for a notify pass."""

    async def asyncSetUp(self):
        self.owner = f"notify-fixture-{uuid4()}"
        self.author = f"notify-fixture-{uuid4()}"
        self.box = SecretBox(Fernet.generate_key().decode())
        self.engine = create_async_engine(database_url())
        self.queue = JobQueue(self.engine)
        self.local = datetime.now(COPENHAGEN)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        await self.clear()
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Notify fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": self.owner})

    async def clear(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM settings WHERE key IN ('notifications', :health)"
            ), {"health": HEALTH_KEY})
            await connection.execute(text("""
                DELETE FROM jobs WHERE owner LIKE 'notify-fixture-%'
            """))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'notify-fixture-%'"))

    async def remove_fixture(self):
        await self.clear()
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = :author"), {"author": self.author},
            )

    async def channel(
        self, kind: str, target: str, priority: int, quiet: dict | None = None,
        presence: str | None = None,
    ) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_channels
                    (person_key, kind, target, priority, quiet_hours, presence_entity)
                VALUES (:person, :kind, :target, :priority, CAST(:quiet AS jsonb), :presence)
            """), {"person": self.owner, "kind": kind, "target": target, "priority": priority,
                   "quiet": json.dumps(quiet) if quiet is not None else None, "presence": presence})

    async def default(self, value: str) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'default_channel', CAST(:value AS jsonb), 'explicit', 1)
            """), {"person": self.owner, "value": json.dumps(value)})

    async def legacy(self, target: str = "notify_fixture") -> dict:
        return await save_notifications(self.engine, self.author, NotificationSettings(
            enabled=True, targets={self.owner: target},
        ))

    async def enabled(self) -> dict:
        """Switch the adapter on with no Home Assistant target at all."""
        return await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))

    async def delivered(
        self, *, channel: str | None = None, kind: str = "reminder",
        origin_satellite: str | None = None, origin_area: str | None = None,
        message: str | None = None,
    ) -> int:
        schedule_id = None
        if channel is not None:
            schedule = await ScheduleStore(self.engine).create(NewSchedule(
                person_key=self.owner, kind="reminder", title="Fixture", message=MESSAGE,
                dtstart=datetime.now(timezone.utc) + timedelta(hours=1),
                timezone="Europe/Copenhagen", channel=channel, created_by="voice",
            ))
            schedule_id = schedule.id
        job, _ = await self.queue.create(self.owner, NewJob(
            kind=kind, message=message or (MESSAGE if kind == "reminder" else "Timer"),
            due_at=datetime.now(timezone.utc) - timedelta(hours=1),
            idempotency_key=uuid4(), schedule_id=schedule_id,
            origin_satellite=origin_satellite, origin_area=origin_area,
        ))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now() WHERE id = :id
            """), {"id": job.id})
        return job.id

    async def planned(self, job_id: int) -> list[Route]:
        return await route(self.engine, self.owner, {
            "id": job_id, "owner": self.owner, "person_key": self.owner,
            "kind": "reminder", "message": MESSAGE,
        })

    async def row(self, job_id: int) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT notify_status, notify_attempts, notify_error, notified_at, notify_channel
                FROM jobs WHERE id = :id
            """), {"id": job_id})).mappings().one()
            return dict(row)

    async def send(self, handler: Callable[[httpx.Request], httpx.Response]) -> dict[str, int]:
        client = sender(handler)
        try:
            return await notify_pending(self.engine, lambda: client)
        finally:
            await client.aclose()

    async def account(self, kind: str, url: str, token: str | None = None) -> int:
        """Connect a fixture account the way the console does, sealing its secret."""
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO person_accounts (person_key, kind, label, config, secret)
                VALUES (:person, :kind, 'Fixture', CAST(:config AS jsonb), :secret) RETURNING id
            """), {"person": self.owner, "kind": kind, "config": json.dumps({"url": url}),
                   "secret": self.box.encrypt(token) if token else None})

    async def send_http(
        self, handler: Callable[[httpx.Request], httpx.Response], *, box: SecretBox | None = None,
    ) -> dict[str, int]:
        """One pass with no Home Assistant client at all, as an HTTP-only household runs it."""
        return await notify_pending(self.engine, lambda: None, box=box or self.box,
                                    transport=httpx.MockTransport(handler))

    async def three_channels(self) -> None:
        await self.channel("speaker_area", "media_player.office", 1)
        await self.channel("ha_notify", "notify_phone", 2)
        await self.channel("matrix", "!home:matrix", 3)


class DegradedChannelTests(ChannelFixture):
    """A room that keeps refusing is out of the routing for an hour."""

    async def refusals(self, times: int, target: str = "!broken:matrix") -> None:
        for _ in range(times):
            await note_channel(
                self.engine, "matrix", target,
                refusal=("The Matrix homeserver refused the message (HTTP 403): the account "
                         "is not in that room."),
            )

    async def test_a_degraded_channel_is_skipped_in_routing(self):
        await self.channel("matrix", "!broken:matrix", 1)
        await self.channel("ha_notify", "notify_phone", 2)
        await self.enabled()
        await self.refusals(DEGRADED_AFTER)
        self.assertEqual(await self.planned(await self.delivered()),
                         [Route("ha_notify", "notify_phone")])

    async def test_a_channel_that_refused_twice_is_still_routed(self):
        await self.channel("matrix", "!broken:matrix", 1)
        await self.enabled()
        await self.refusals(DEGRADED_AFTER - 1)
        self.assertEqual(await self.planned(await self.delivered()),
                         [Route("matrix", "!broken:matrix")])

    async def test_the_channel_is_named_with_its_refusals_and_its_hour(self):
        await self.refusals(DEGRADED_AFTER)
        channels = await public_channels(self.engine)
        self.assertEqual([item["channel"] for item in channels["degraded"]],
                         ["matrix:!broken:matrix"])
        self.assertEqual(channels["refusing"], [])
        self.assertEqual(channels["degraded"][0]["refusals"], DEGRADED_AFTER)
        self.assertIn("HTTP 403", channels["degraded"][0]["error"])
        self.assertIsNotNone(channels["degraded"][0]["degraded_until"])

    async def test_a_streak_older_than_its_hour_is_routed_again(self):
        await self.channel("matrix", "!broken:matrix", 1)
        await self.enabled()
        two_hours_ago = datetime.now(timezone.utc) - timedelta(hours=2)
        for _ in range(DEGRADED_AFTER):
            await note_channel(self.engine, "matrix", "!broken:matrix",
                               refusal="The Matrix homeserver refused the message (HTTP 403).",
                               now=two_hours_ago)
        self.assertEqual(await public_channels(self.engine), {"degraded": [], "refusing": []})
        self.assertEqual(await self.planned(await self.delivered()),
                         [Route("matrix", "!broken:matrix")])

    async def test_the_pass_itself_counts_the_refusals(self):
        await self.channel("matrix", "!home:matrix", 1)
        await self.enabled()
        await self.account("matrix", "https://matrix.test", "person-token")
        for _ in range(DEGRADED_AFTER):
            await self.delivered()
            await notify_pending(
                self.engine, lambda: None, box=self.box,
                transport=httpx.MockTransport(lambda request: httpx.Response(403)),
            )
        channels = await public_channels(self.engine)
        self.assertEqual([item["channel"] for item in channels["degraded"]],
                         ["matrix:!home:matrix"])

    async def test_a_degraded_channel_is_not_tried_by_the_pass(self):
        await self.channel("matrix", "!broken:matrix", 1)
        await self.channel("ha_notify", "notify_phone", 2)
        await self.enabled()
        await self.refusals(DEGRADED_AFTER)
        seen: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200)

        client = sender(answer)
        job = await self.delivered()
        try:
            counts = await notify_pending(
                self.engine, lambda: client, box=self.box,
                transport=httpx.MockTransport(lambda request: httpx.Response(500)),
            )
        finally:
            await client.aclose()
        self.assertEqual((counts["sent"], counts["failed"]), (1, 0))
        self.assertEqual(seen, ["/api/services/notify/notify_phone"])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_phone")

    async def test_a_send_clears_the_refusal_streak(self):
        await self.channel("matrix", "!home:matrix", 1)
        await self.enabled()
        await self.account("matrix", "https://matrix.test", "person-token")
        await self.refusals(DEGRADED_AFTER - 1, target="!home:matrix")
        await self.delivered()
        counts = await notify_pending(
            self.engine, lambda: None, box=self.box,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"event_id": "$fixture"})),
        )
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(await public_channels(self.engine), {"degraded": [], "refusing": []})


class MatrixDmTests(unittest.IsolatedAsyncioTestCase):
    """Delivery through the bot's own direct room, which is what a Matrix ID asks for."""

    def bot(self, **overrides):
        values = {"url": "https://matrix.test", "token": SecretStr("bot-token"), "enabled": True,
                  "verify_tls": True, "user_id": "@bot:matrix.test"}
        return SimpleNamespace(**(values | overrides))

    def room_transport(self, requests, *, names=None, send=None):
        def answer(request):
            requests.append(request)
            if request.url.path.endswith("/joined_rooms"):
                return httpx.Response(200, json={"joined_rooms": ["!dm:matrix.test"]})
            if "/joined_members" in request.url.path:
                return httpx.Response(200, json={"joined": names or {
                    "@bot:matrix.test": {}, "@ice:matrix.test": {}}})
            return send or httpx.Response(200, json={"event_id": "$fixture"})
        return httpx.MockTransport(answer)

    async def test_a_matrix_target_is_a_room_or_a_person_and_nothing_else(self):
        self.assertEqual(matrix_mode("!home:matrix.test"), "room")
        self.assertEqual(matrix_mode("@ice:matrix.test"), "dm")
        # A room id without a server name (room version 12) and an alias are rooms too.
        self.assertEqual(matrix_mode("!home"), "room")
        self.assertEqual(matrix_mode("#home:matrix.test"), "room")
        self.assertEqual(matrix_mode("@ice:matrix.test:8448"), "dm")
        for value in ("matrix.test", "@ice", ""):
            self.assertIsNone(matrix_mode(value), value)

    async def test_a_direct_message_goes_to_the_room_the_bot_already_shares(self):
        requests = []
        detail: dict[str, str] = {}
        with patch("biflok.matrix_bot.read_matrix_bot", AsyncMock(return_value=self.bot())):
            status, error = await send_matrix_dm(
                None, None, "@ice:matrix.test", 42, "A reminder",
                transport=self.room_transport(requests), detail=detail,
            )
        self.assertEqual((status, error), ("sent", None))
        self.assertEqual(detail, {"event_id": "$fixture"})
        sent = requests[-1]
        self.assertEqual(sent.method, "PUT")
        self.assertTrue(sent.url.raw_path.endswith(
            b"/rooms/%21dm%3Amatrix.test/send/m.room.message/biflok-42"))
        self.assertEqual(json.loads(sent.content), {"msgtype": "m.text", "body": "A reminder"})
        self.assertEqual(sent.headers["Authorization"], "Bearer bot-token")

    async def test_a_direct_message_opens_a_room_when_there_is_none(self):
        requests = []

        def answer(request):
            requests.append(request)
            if request.url.path.endswith("/joined_rooms"):
                return httpx.Response(200, json={"joined_rooms": []})
            if request.url.path.endswith("/createRoom"):
                return httpx.Response(200, json={"room_id": "!new:matrix.test"})
            return httpx.Response(200, json={"event_id": "$fixture"})

        with patch("biflok.matrix_bot.read_matrix_bot", AsyncMock(return_value=self.bot())):
            status, _ = await send_matrix_dm(
                None, None, "@ice:matrix.test", 7, "A reminder",
                transport=httpx.MockTransport(answer),
            )
        self.assertEqual(status, "sent")
        created = next(r for r in requests if r.url.path.endswith("/createRoom"))
        self.assertEqual(json.loads(created.content)["invite"], ["@ice:matrix.test"])

    async def test_a_bot_that_is_off_is_skipped_and_writes_nothing(self):
        requests = []
        with patch("biflok.matrix_bot.read_matrix_bot",
                   AsyncMock(return_value=self.bot(enabled=False))):
            self.assertEqual(await send_matrix_dm(
                None, None, "@ice:matrix.test", 1, "A reminder",
                transport=self.room_transport(requests)), ("skipped", BOT_OFF))
        self.assertEqual(requests, [])

    async def test_a_bot_that_never_signed_in_is_skipped(self):
        with patch("biflok.matrix_bot.read_matrix_bot",
                   AsyncMock(return_value=self.bot(user_id=None))):
            self.assertEqual(await send_matrix_dm(
                None, None, "@ice:matrix.test", 1, "A reminder",
                transport=self.room_transport([])), ("skipped", BOT_SIGNED_OUT))

    async def test_a_refusal_is_recorded_with_its_status(self):
        with patch("biflok.matrix_bot.read_matrix_bot", AsyncMock(return_value=self.bot())):
            status, error = await send_matrix_dm(
                None, None, "@ice:matrix.test", 1, "A reminder",
                transport=self.room_transport([], send=httpx.Response(403)),
            )
        self.assertEqual(status, "failed")
        self.assertIn("403", error)

    async def test_a_refused_direct_message_joins_the_room_once_and_retries(self):
        requests: list[httpx.Request] = []
        sends = {"count": 0}

        def answer(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            path = request.url.path
            if path.endswith("/joined_rooms"):
                return httpx.Response(200, json={"joined_rooms": ["!dm:matrix.test"]})
            if "/joined_members" in path:
                return httpx.Response(200, json={"joined": {
                    "@bot:matrix.test": {}, "@ice:matrix.test": {}}})
            if path.endswith("/account_data/m.direct"):
                return httpx.Response(200, json={})
            if path.endswith("/join"):
                return httpx.Response(200, json={"room_id": "!dm:matrix.test"})
            sends["count"] += 1
            return httpx.Response(403 if sends["count"] == 1 else 200,
                                  json={"event_id": "$fixture"})

        with patch("biflok.matrix_bot.read_matrix_bot", AsyncMock(return_value=self.bot())):
            status, error = await send_matrix_dm(
                None, None, "@ice:matrix.test", 7, "A reminder",
                transport=httpx.MockTransport(answer),
            )
        self.assertEqual((status, error), ("sent", None))
        self.assertEqual(sends["count"], 2)
        joins = [request for request in requests if request.url.path.endswith("/join")]
        self.assertEqual([request.method for request in joins], ["POST"])
        self.assertEqual(joins[0].url.path,
                         "/_matrix/client/v3/rooms/!dm:matrix.test/join")

    async def test_the_room_is_resolved_once_for_a_batch(self):
        requests = []
        rooms: dict[str, str] = {}
        with patch("biflok.matrix_bot.read_matrix_bot", AsyncMock(return_value=self.bot())):
            for job_id in (1, 2):
                await send_matrix_dm(None, None, "@ice:matrix.test", job_id, "A reminder",
                                     transport=self.room_transport(requests), rooms=rooms)
        self.assertEqual(sum(1 for request in requests if request.url.path.endswith("/joined_rooms")), 1)
        # One lookup (joined_rooms, m.direct, joined_members) and then one send for each reminder.
        self.assertEqual(len(requests), 5)


class SelfHealingDmTests(ChannelFixture):
    """A direct message the bot was refused in: join the room once, then send it."""

    def bot(self, **overrides):
        values = {"url": "https://matrix.test", "token": SecretStr("bot-token"), "enabled": True,
                  "verify_tls": True, "user_id": "@bot:matrix.test"}
        return SimpleNamespace(**(values | overrides))

    async def test_a_refused_direct_message_is_joined_and_sent_in_the_same_pass(self):
        await self.channel("matrix", "@ice:matrix.test", 1)
        await self.enabled()
        sends = {"count": 0}

        def answer(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.endswith("/joined_rooms"):
                return httpx.Response(200, json={"joined_rooms": ["!dm:matrix.test"]})
            if "/joined_members" in path:
                return httpx.Response(200, json={"joined": {
                    "@bot:matrix.test": {}, "@ice:matrix.test": {}}})
            if path.endswith("/account_data/m.direct"):
                return httpx.Response(200, json={})
            if path.endswith("/join"):
                return httpx.Response(200, json={"room_id": "!dm:matrix.test"})
            sends["count"] += 1
            return httpx.Response(403 if sends["count"] == 1 else 200,
                                  json={"event_id": "$fixture"})

        job = await self.delivered()
        with patch("biflok.matrix_bot.read_matrix_bot", AsyncMock(return_value=self.bot())):
            counts = await self.send_http(answer)
        self.assertEqual((counts["sent"], counts["failed"]), (1, 0))
        self.assertEqual(sends["count"], 2)
        row = await self.row(job)
        # A refusal the bot healed from spends none of the job's attempts.
        self.assertEqual((row["notify_status"], row["notify_channel"], row["notify_attempts"]),
                         ("sent", "matrix:@ice:matrix.test", 0))


class DeliveryPlanTests(ChannelFixture):
    """The answer to "where do my reminders go", taken from the delivery code itself."""

    async def test_the_plan_names_the_matrix_direct_message_first(self):
        await self.channel("matrix", "@ice:matrix", 1)
        await self.channel("ha_notify", "notify_phone", 2)
        await self.default("matrix")
        await self.enabled()
        plan = await delivery_plan(self.engine, self.box, self.owner)
        self.assertEqual(plan["default_channel"], "matrix")
        first = plan["routes"][0]
        self.assertEqual((first["kind"], first["target"], first["mode"], first["source"]),
                         ("matrix", "@ice:matrix", "dm", "default"))
        self.assertEqual(first["label"], "Matrix direct message from the bot to @ice:matrix")

    async def test_the_plan_says_why_a_matrix_direct_message_cannot_send(self):
        await self.channel("matrix", "@ice:matrix", 1)
        await self.enabled()
        plan = await delivery_plan(self.engine, self.box, self.owner)
        route = plan["routes"][0]
        self.assertIs(route["usable"], False)
        self.assertEqual(route["reason"], BOT_OFF)

    async def test_the_plan_says_when_the_default_has_no_channel(self):
        await self.channel("ha_notify", "notify_phone", 1)
        await self.default("matrix")
        await self.enabled()
        plan = await delivery_plan(self.engine, self.box, self.owner)
        self.assertTrue(any("no channel of that kind" in note for note in plan["notes"]), plan["notes"])

    async def test_the_plan_is_empty_and_says_so_without_channels(self):
        await self.enabled()
        plan = await delivery_plan(self.engine, self.box, self.owner)
        self.assertEqual(plan["routes"], [])
        self.assertTrue(plan["notes"])


class ChannelRouteTests(ChannelFixture):
    """The plan's order of channels, and the pass that walks it."""

    async def test_the_schedules_own_channel_comes_first(self):
        await self.three_channels()
        await self.default("matrix")
        await self.legacy()
        planned = await self.planned(await self.delivered(channel="speaker"))
        self.assertEqual(planned, [
            Route("speaker_area", "media_player.office"),
            Route("matrix", "!home:matrix"),
            Route("ha_notify", "notify_phone"),
            Route("ha_notify", "notify_fixture"),
        ])

    async def test_the_default_channel_comes_before_the_priority_order(self):
        await self.three_channels()
        await self.default("phone")
        await self.legacy()
        planned = await self.planned(await self.delivered())
        self.assertEqual(planned, [
            Route("ha_notify", "notify_phone"),
            Route("speaker_area", "media_player.office"),
            Route("matrix", "!home:matrix"),
            Route("ha_notify", "notify_fixture"),
        ])

    async def test_the_priority_order_applies_when_nothing_is_chosen(self):
        await self.three_channels()
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        planned = await self.planned(await self.delivered())
        self.assertEqual(planned, [
            Route("speaker_area", "media_player.office"),
            Route("ha_notify", "notify_phone"),
            Route("matrix", "!home:matrix"),
        ])

    async def test_a_matrix_id_is_a_candidate_the_bot_can_write_to(self):
        # A Matrix ID is how a person asks for a direct message from the bot.
        await self.channel("matrix", "@ice:matrix", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        self.assertEqual(await self.planned(await self.delivered()),
                         [Route("matrix", "@ice:matrix")])

    async def test_a_matrix_row_that_names_neither_a_room_nor_a_person_is_dropped(self):
        await self.channel("matrix", "matrix.example", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        self.assertEqual(await self.planned(await self.delivered()), [])

    async def test_the_legacy_target_comes_last_and_only_once(self):
        await self.channel("ha_notify", "notify_phone", 1)
        await self.legacy()
        planned = await self.planned(await self.delivered())
        self.assertEqual(planned, [Route("ha_notify", "notify_phone"),
                                   Route("ha_notify", "notify_fixture")])
        await self.channel("ha_notify", "notify_fixture", 2)
        planned = await self.planned(await self.delivered())
        self.assertEqual(planned, [Route("ha_notify", "notify_phone"),
                                   Route("ha_notify", "notify_fixture")])

    async def test_an_exact_target_names_the_persons_own_channel(self):
        await self.three_channels()
        planned = await self.planned(await self.delivered(channel="media_player.office"))
        self.assertEqual(planned[0], Route("speaker_area", "media_player.office"))
        self.assertEqual(len(planned), 3)

    async def test_the_console_token_needs_no_channel_row(self):
        await self.three_channels()
        planned = await self.planned(await self.delivered(channel="console"))
        self.assertEqual(planned[0], Route("console", "inbox"))

    async def test_quiet_hours_mark_the_candidate_that_is_deferred(self):
        await self.channel("ha_notify", "notify_quiet", 1,
                           {"start": clock(self.local, -1), "end": clock(self.local, 2)})
        await self.channel("ha_notify", "notify_awake", 2,
                           {"start": clock(self.local, 120), "end": clock(self.local, 180)})
        planned = await self.planned(await self.delivered())
        self.assertEqual([(candidate.target, candidate.quiet) for candidate in planned],
                         [("notify_quiet", True), ("notify_awake", False)])

    async def test_a_job_without_a_person_falls_straight_to_the_legacy_target(self):
        await self.legacy()
        job = await self.delivered()
        for person in (None, "notify-fixture-nobody"):
            self.assertEqual(
                await route(self.engine, person, {"id": job, "owner": self.owner}),
                [Route("ha_notify", "notify_fixture")], person,
            )

    async def test_quiet_hours_fall_through_to_the_next_channel(self):
        await self.channel("ha_notify", "notify_quiet", 1,
                           {"start": clock(self.local, -1), "end": clock(self.local, 2)})
        await self.channel("ha_notify", "notify_awake", 2)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        seen: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200)

        job = await self.delivered()
        self.assertEqual(await self.send(answer),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(seen, ["/api/services/notify/notify_awake"])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]),
                         ("sent", "ha_notify:notify_awake"))

    async def test_a_fully_quiet_list_leaves_the_job_pending(self):
        await self.channel("ha_notify", "notify_quiet", 1,
                           {"start": clock(self.local, -1), "end": clock(self.local, 2)})
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        job = await self.delivered()
        self.assertEqual(await self.send(self.fail),
                         {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0})
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"], row["notified_at"]),
                         (None, None, None))
        self.assertEqual(await self.send(self.fail),
                         {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0})

    async def test_console_delivery_needs_no_http(self):
        await self.default("console")
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        job = await self.delivered()
        self.assertEqual(await self.send(self.fail),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]), ("sent", "console:inbox"))
        self.assertIsNotNone(row["notified_at"])

    async def test_an_unavailable_kind_falls_through(self):
        await self.default("speaker")
        await self.channel("speaker_area", "media_player.office", 1)
        await self.channel("ha_notify", "notify_phone", 2)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        seen: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200)

        job = await self.delivered()
        self.assertEqual(await self.send(answer),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(seen, ["/api/services/notify/notify_phone"])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_phone")

    async def test_the_schedules_channel_wins_over_the_default_in_delivery(self):
        await self.default("console")
        await self.channel("ha_notify", "notify_phone", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        seen: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200)

        job = await self.delivered(channel="phone")
        self.assertEqual(await self.send(answer),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(seen, ["/api/services/notify/notify_phone"])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_phone")

    async def test_nothing_usable_is_skipped_with_the_existing_message(self):
        await self.channel("matrix", "!home:matrix", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        job = await self.delivered()
        self.assertEqual(await self.send(self.fail),
                         {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 1})
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]), ("skipped", None))
        # The skip names its cause instead of the generic message.
        self.assertEqual(row["notify_error"], "Matrix delivery needs BIFLOK_SECRET_KEY in the worker.")

    async def test_a_refusal_records_the_channel_it_tried(self):
        await self.channel("ha_notify", "notify_phone", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        job = await self.delivered()
        self.assertEqual(await self.send(lambda request: httpx.Response(400)),
                         {"sent": 0, "failed": 1, "uncertain": 0, "skipped": 0})
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]),
                         ("failed", "ha_notify:notify_phone"))
        self.assertIn("HTTP 400", row["notify_error"])

    async def test_a_refused_room_falls_through_to_the_next_channel(self):
        # A 403 or 404 from one room used to end the pass, so the next channel never ran.
        await self.channel("matrix", "!first:matrix", 1)
        await self.channel("matrix", "!second:matrix", 2)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        await self.account("matrix", "https://matrix.test", "person-token")
        for refusal in (403, 404):
            with self.subTest(refusal=refusal):
                seen: list[str] = []

                def answer(request: httpx.Request, refusal=refusal) -> httpx.Response:
                    seen.append(request.url.path)
                    return httpx.Response(refusal if "!first" in request.url.path else 200,
                                          json={"event_id": "$fixture"})

                job = await self.delivered()
                with self.assertLogs("biflok.notify", level="INFO") as logs:
                    counts = await notify_pending(
                        self.engine, lambda: None, box=self.box,
                        transport=httpx.MockTransport(answer),
                    )
                # A pass may claim another fixture's job, so only this job's outcome is asserted.
                self.assertEqual((counts["sent"], counts["failed"], counts["uncertain"]),
                                 (1, 0, 0))
                row = await self.row(job)
                self.assertEqual((row["notify_status"], row["notify_channel"]),
                                 ("sent", "matrix:!second:matrix"))
                # A refusal that the pass walked past spends none of the job's attempts.
                self.assertEqual(row["notify_attempts"], 0)
                self.assertTrue(any(request.endswith("/biflok-%d" % job) for request in seen), seen)
                # Each attempt is recorded, including the room the pass walked past.
                attempts = [line for line in logs.output if "biflok.delivery.attempt" in line]
                self.assertEqual(len(attempts), 1, logs.output)
                self.assertIn("!first:matrix", attempts[0])
                self.assertIn(f"\"http_status\": {refusal}", attempts[0])

    async def test_a_room_that_refuses_the_only_channel_leaves_the_job_failed(self):
        await self.channel("matrix", "!home:matrix", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))
        await self.account("matrix", "https://matrix.test", "person-token")
        job = await self.delivered()
        counts = await notify_pending(
            self.engine, lambda: None, box=self.box,
            transport=httpx.MockTransport(lambda request: httpx.Response(403)),
        )
        self.assertEqual((counts["sent"], counts["failed"], counts["uncertain"]), (0, 1, 0))
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"], row["notify_attempts"]),
                         ("failed", "matrix:!home:matrix", 1))
        self.assertIn("HTTP 403", row["notify_error"])

    async def test_a_person_without_channels_still_uses_the_legacy_target(self):
        await self.legacy()
        seen: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200)

        job = await self.delivered()
        with self.assertLogs("biflok.notify", level="WARNING") as logs:
            counts = await self.send(answer)
        self.assertEqual(counts, {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(seen, ["/api/services/notify/notify_fixture"])
        self.assertIn("Using a legacy notification target for an unmapped job", logs.output[0])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_fixture")


ANNOUNCE = "/api/services/assist_satellite/announce"
TTS_SPEAK = "/api/services/tts/speak"


class SpeakerTransport:
    """Answer every Home Assistant request a speaker pass makes, and remember it."""

    def __init__(
        self, *, states: dict[str, str] | None = None, status: int = 200,
        speaker_status: int | None = None, satellites: list[str] | None = None,
        states_status: int = 200, refuse: set[str] | None = None,
    ) -> None:
        self.seen: list[tuple[str, str, dict]] = []
        self.states = states or {}
        self.status = status
        self.speaker_status = speaker_status
        self.satellites = satellites or []
        self.states_status = states_status
        self.refuse = refuse or set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.seen.append((request.method, request.url.path, body))
        if request.method == "GET":
            if request.url.path == "/api/states":
                return httpx.Response(self.states_status, json=[
                    {"entity_id": "person.hugo", "state": "home"},
                    *({"entity_id": entity, "state": "idle"} for entity in self.satellites),
                ])
            entity = request.url.path.removeprefix("/api/states/")
            return httpx.Response(200, json={"entity_id": entity, "state": self.states.get(entity, "not_home")})
        if request.url.path in (ANNOUNCE, TTS_SPEAK):
            if body.get("entity_id") in self.refuse:
                return httpx.Response(400)
            if self.speaker_status is not None:
                return httpx.Response(self.speaker_status)
        return httpx.Response(self.status)

    @property
    def paths(self) -> list[str]:
        return [path for _, path, _ in self.seen]


class SpeakerDeliveryTests(ChannelFixture):
    """A reminder spoken in the room, and the presence gate that keeps it quiet."""

    async def section(self, tts_entity: str | None = None) -> None:
        await save_notifications(self.engine, self.author, NotificationSettings(
            enabled=True, tts_entity=tts_entity,
        ))

    async def test_an_area_speaker_announces_in_that_area(self):
        await self.channel("speaker_area", "office", 1)
        await self.section()
        transport = SpeakerTransport()
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.seen, [("POST", ANNOUNCE, {"area_id": "office", "message": MESSAGE})])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]), ("sent", "speaker_area:office"))
        self.assertEqual(row["notify_error"], None)
        self.assertIsNotNone(row["notified_at"])

    async def test_a_satellite_speaker_announces_on_that_entity(self):
        await self.channel("speaker_area", "assist_satellite.office", 1)
        await self.section()
        transport = SpeakerTransport()
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.seen, [
            ("POST", ANNOUNCE, {"entity_id": "assist_satellite.office", "message": MESSAGE}),
        ])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]),
                         ("sent", "speaker_area:assist_satellite.office"))

    async def test_a_media_player_speaks_through_the_configured_tts_entity(self):
        await self.channel("speaker_area", "media_player.office", 1)
        await self.section(tts_entity="tts.piper")
        transport = SpeakerTransport()
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.seen, [("POST", TTS_SPEAK, {
            "entity_id": "tts.piper", "media_player_entity_id": "media_player.office", "message": MESSAGE,
        })])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]),
                         ("sent", "speaker_area:media_player.office"))

    async def test_a_home_person_hears_the_reminder(self):
        await self.channel("speaker_area", "office", 1, presence="person.hugo")
        await self.section()
        transport = SpeakerTransport(states={"person.hugo": "home"})
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.seen, [
            ("GET", "/api/states/person.hugo", {}),
            ("POST", ANNOUNCE, {"area_id": "office", "message": MESSAGE}),
        ])
        self.assertEqual((await self.row(job))["notify_channel"], "speaker_area:office")

    async def test_an_away_person_falls_through_to_the_next_channel(self):
        await self.channel("speaker_area", "office", 1, presence="person.hugo")
        await self.channel("ha_notify", "notify_phone", 2)
        await self.section()
        transport = SpeakerTransport(states={"person.hugo": "not_home"})
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/states/person.hugo", "/api/services/notify/notify_phone"])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]), ("sent", "ha_notify:notify_phone"))
        self.assertIsNotNone(row["notified_at"])

    async def test_an_unreadable_presence_entity_is_never_a_request_path(self):
        await self.channel("speaker_area", "office", 1, presence="Not An Entity")
        await self.channel("ha_notify", "notify_phone", 2)
        await self.section()
        transport = SpeakerTransport()
        await self.delivered()
        with self.assertLogs("biflok.notify", level="WARNING") as logs:
            counts = await self.send(transport)
        self.assertEqual(counts, {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/services/notify/notify_phone"])
        self.assertIn("presence entity Home Assistant cannot serve", logs.output[0])

    async def test_an_away_person_with_nothing_else_is_skipped_without_speaking(self):
        await self.channel("speaker_area", "office", 1, presence="person.hugo")
        await self.section()
        transport = SpeakerTransport(states={"person.hugo": "not_home"})
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 1})
        self.assertEqual(transport.paths, ["/api/states/person.hugo"])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"], row["notified_at"]),
                         ("skipped", None, None))
        self.assertEqual(row["notify_error"], MISSING_TARGET)

    async def test_quiet_hours_still_defer_a_speaker_to_another_channel(self):
        await self.channel("speaker_area", "office", 1,
                           {"start": clock(self.local, -1), "end": clock(self.local, 2)})
        await self.channel("ha_notify", "notify_awake", 2)
        await self.section()
        transport = SpeakerTransport()
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/services/notify/notify_awake"])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_awake")

    async def test_a_quiet_speaker_alone_leaves_the_job_pending(self):
        await self.channel("speaker_area", "office", 1,
                           {"start": clock(self.local, -1), "end": clock(self.local, 2)})
        await self.section()
        job = await self.delivered()
        self.assertEqual(await self.send(self.fail),
                         {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0})
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"], row["notified_at"]), (None, None, None))

    async def test_a_media_player_without_a_tts_entity_skips_the_speaker(self):
        await self.channel("speaker_area", "media_player.office", 1)
        await self.channel("ha_notify", "notify_phone", 2)
        await self.section()
        transport = SpeakerTransport()
        job = await self.delivered()
        with self.assertLogs("biflok.notify", level="WARNING") as logs:
            counts = await self.send(transport)
        self.assertEqual(counts, {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/services/notify/notify_phone"])
        self.assertIn("needs a TTS entity", logs.output[0])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_phone")

    async def test_a_refused_announcement_is_recorded_then_falls_through(self):
        await self.channel("speaker_area", "office", 1)
        await self.channel("ha_notify", "notify_phone", 2)
        await self.section()
        transport = SpeakerTransport(speaker_status=400)
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 1, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, [ANNOUNCE, "/api/services/notify/notify_phone"])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]), ("sent", "ha_notify:notify_phone"))
        self.assertEqual(row["notify_attempts"], 1)
        self.assertIsNone(row["notify_error"])
        self.assertIsNotNone(row["notified_at"])

    async def test_a_server_error_on_the_speaker_is_uncertain(self):
        await self.channel("speaker_area", "office", 1)
        await self.section()
        transport = SpeakerTransport(speaker_status=503)
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 0, "failed": 0, "uncertain": 1, "skipped": 0})
        self.assertEqual(transport.paths, [ANNOUNCE])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"], row["notify_attempts"]),
                         ("uncertain", "speaker_area:office", 1))
        self.assertIn("HTTP 503", row["notify_error"])


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class OriginPlaybackTests(ChannelFixture):
    """A timer or reminder answers on the speaker that asked, unless every speaker is asked for."""

    async def section(self, *, all_speakers: bool = False) -> None:
        await save_notifications(self.engine, self.author, NotificationSettings(
            enabled=True, all_speakers=all_speakers,
        ))

    async def test_a_timer_answers_on_the_satellite_that_took_the_request(self):
        await self.section()
        transport = SpeakerTransport(satellites=["assist_satellite.office"])
        job = await self.delivered(kind="timer", origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.seen, [
            ("GET", "/api/states", {}),
            ("POST", ANNOUNCE, {"entity_id": "assist_satellite.office", "message": "Time's up!"}),
        ])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]),
                         ("sent", "speaker_area:assist_satellite.office"))

    async def test_a_named_timer_says_what_it_was_for(self):
        await self.section()
        transport = SpeakerTransport(satellites=["assist_satellite.office"])
        job = await self.delivered(kind="timer", message="pasta",
                                   origin_satellite="assist_satellite.office")
        await self.send(transport)
        self.assertEqual(transport.seen[-1][2], {
            "entity_id": "assist_satellite.office", "message": "Time's up! Pasta timer.",
        })
        self.assertEqual((await self.row(job))["notify_status"], "sent")

    async def test_a_reminder_without_a_satellite_answers_in_the_room_that_asked(self):
        await self.section()
        transport = SpeakerTransport()
        job = await self.delivered(origin_area="office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.seen, [
            ("POST", ANNOUNCE, {"area_id": "office", "message": MESSAGE}),
        ])
        self.assertEqual((await self.row(job))["notify_channel"], "speaker_area:office")

    async def test_a_missing_satellite_falls_back_to_its_room(self):
        await self.section()
        transport = SpeakerTransport(satellites=["assist_satellite.kitchen"])
        job = await self.delivered(kind="timer",
                                   origin_satellite="assist_satellite.office",
                                   origin_area="office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/states", ANNOUNCE])
        self.assertEqual(transport.seen[-1][2], {"area_id": "office", "message": "Time's up!"})
        self.assertEqual((await self.row(job))["notify_channel"], "speaker_area:office")

    async def test_a_satellite_home_assistant_does_not_list_is_never_recorded_as_sent(self):
        await self.section()
        await self.channel("ha_notify", "notify_fixture", 1)
        transport = SpeakerTransport(satellites=["assist_satellite.kitchen"])
        job = await self.delivered(kind="timer", origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/states", "/api/services/notify/notify_fixture"])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_fixture")

    async def test_a_house_wide_announcement_stops_at_the_cap(self):
        await self.section(all_speakers=True)
        transport = SpeakerTransport(
            satellites=[f"assist_satellite.room{index}" for index in range(40)])
        await self.delivered(origin_satellite="assist_satellite.room0")
        await self.send(transport)
        self.assertEqual(transport.paths.count(ANNOUNCE), broadcast.MAX_SATELLITES)

    async def test_a_channel_the_schedule_names_wins_over_the_room(self):
        await self.section()
        job = await self.delivered(channel="console", origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(self.fail),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]), ("sent", "console:inbox"))

    async def test_quiet_hours_never_silence_the_speaker_that_asked(self):
        await self.section()
        local = datetime.now(COPENHAGEN)
        await self.channel("speaker_area", "living_room", 1,
                           quiet={"start": clock(local, -60), "end": clock(local, 60)})
        transport = SpeakerTransport(satellites=["assist_satellite.office"])
        job = await self.delivered(kind="timer", origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/states", ANNOUNCE])
        self.assertEqual((await self.row(job))["notify_channel"],
                         "speaker_area:assist_satellite.office")

    async def test_every_speaker_when_the_toggle_is_on(self):
        await self.section(all_speakers=True)
        transport = SpeakerTransport(satellites=["assist_satellite.kitchen", "assist_satellite.office"])
        job = await self.delivered(origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/states", ANNOUNCE, ANNOUNCE])
        self.assertEqual([entry[2] for entry in transport.seen[1:]], [
            {"entity_id": "assist_satellite.kitchen", "message": MESSAGE},
            {"entity_id": "assist_satellite.office", "message": MESSAGE},
        ])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]),
                         ("sent", "speaker_area:assist_satellite.office"))

    async def test_a_refused_room_falls_back_to_the_persons_channels(self):
        await self.section()
        await self.channel("ha_notify", "notify_fixture", 1)
        transport = SpeakerTransport(speaker_status=400,
                                      satellites=["assist_satellite.office"])
        job = await self.delivered(kind="timer", origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 1, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths,
                         ["/api/states", ANNOUNCE, "/api/services/notify/notify_fixture"])
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]),
                         ("sent", "ha_notify:notify_fixture"))

    async def test_every_speaker_falls_back_when_the_room_list_is_unreadable(self):
        await self.section(all_speakers=True)
        await self.channel("ha_notify", "notify_fixture", 1)
        transport = SpeakerTransport(states_status=500)
        job = await self.delivered(origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/states", "/api/services/notify/notify_fixture"])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_fixture")


    async def test_a_job_nobody_asked_aloud_keeps_channel_routing(self):
        await self.section(all_speakers=True)
        await self.channel("ha_notify", "notify_fixture", 1)
        transport = SpeakerTransport(satellites=["assist_satellite.office"])
        job = await self.delivered()
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/services/notify/notify_fixture"])
        self.assertEqual((await self.row(job))["notify_channel"], "ha_notify:notify_fixture")

    async def test_a_house_wide_announcement_names_the_rooms_that_did_not_hear_it(self):
        await self.section(all_speakers=True)
        transport = SpeakerTransport(
            satellites=["assist_satellite.kitchen", "assist_satellite.office"],
            refuse={"assist_satellite.kitchen"},
        )
        job = await self.delivered(origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        row = await self.row(job)
        self.assertEqual(row["notify_status"], "sent")
        self.assertIn("assist_satellite.kitchen", row["notify_error"])
        self.assertIn("did not confirm", row["notify_error"])

    async def test_a_quiet_room_still_answers_the_timer_it_was_asked_for(self):
        await self.section()
        local = datetime.now(COPENHAGEN)
        await self.channel("speaker_area", "assist_satellite.office", 1,
                           quiet={"start": clock(local, -60), "end": clock(local, 60)})
        transport = SpeakerTransport(satellites=["assist_satellite.office"])
        job = await self.delivered(kind="timer", origin_satellite="assist_satellite.office")
        self.assertEqual(await self.send(transport),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual(transport.paths, ["/api/states", ANNOUNCE])
        self.assertEqual((await self.row(job))["notify_channel"],
                         "speaker_area:assist_satellite.office")

    async def test_a_failed_room_is_not_tried_again_on_the_next_pass(self):
        await self.section()
        local = datetime.now(COPENHAGEN)
        await self.channel("speaker_area", "living_room", 1,
                           quiet={"start": clock(local, -60), "end": clock(local, 60)})
        transport = SpeakerTransport(speaker_status=400,
                                      satellites=["assist_satellite.office"])
        job = await self.delivered(kind="timer", origin_satellite="assist_satellite.office")
        await self.send(transport)
        tried = list(transport.paths)
        self.assertEqual(tried, ["/api/states", ANNOUNCE])
        await self.send(transport)
        self.assertEqual(transport.paths, tried)
        self.assertEqual((await self.row(job))["notify_status"], "failed")


class HttpChannelTests(ChannelFixture):
    """Ntfy and Gotify delivery, without Home Assistant and without leaving the machine."""

    async def test_an_ntfy_topic_publishes_the_reminder(self):
        await self.channel("ntfy", "household-hugo", 1)
        await self.account("ntfy", "https://ntfy.test")
        await self.enabled()
        requests = []

        def answer(request):
            requests.append(request)
            return httpx.Response(200)

        job = await self.delivered()
        self.assertEqual(await self.send_http(answer),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        (request,) = requests
        self.assertEqual(str(request.url), "https://ntfy.test/household-hugo")
        self.assertEqual(request.headers["Title"], notification_title("reminder"))
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_channel"]), ("sent", "ntfy:household-hugo"))
        self.assertIsNotNone(row["notified_at"])

    async def test_an_ntfy_account_token_is_sealed_and_used(self):
        await self.channel("ntfy", "household", 1)
        await self.account("ntfy", "https://ntfy.test", "tk_fixture")
        await self.enabled()
        await self.delivered()
        seen = []
        await self.send_http(lambda request: seen.append(request) or httpx.Response(200))
        self.assertEqual(seen[0].headers["Authorization"], "Bearer tk_fixture")
        async with self.engine.connect() as connection:
            stored = await connection.scalar(text(
                "SELECT secret FROM person_accounts WHERE person_key = :person AND kind = 'ntfy'"),
                {"person": self.owner})
        self.assertNotIn("tk_fixture", stored)

    async def test_a_gotify_app_token_posts_the_reminder(self):
        await self.channel("gotify", "phone", 1)
        await self.account("gotify", "https://gotify.test", "app_fixture")
        await self.enabled()
        requests = []

        def answer(request):
            requests.append(request)
            return httpx.Response(200)

        job = await self.delivered()
        self.assertEqual(await self.send_http(answer),
                         {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        (request,) = requests
        self.assertEqual(str(request.url), "https://gotify.test/message")
        self.assertEqual(request.headers["X-Gotify-Key"], "app_fixture")
        self.assertEqual(json.loads(request.content)["message"], MESSAGE)
        self.assertEqual((await self.row(job))["notify_channel"], "gotify:phone")

    async def test_a_channel_without_an_account_is_skipped(self):
        await self.channel("ntfy", "household", 1)
        await self.enabled()
        job = await self.delivered()
        self.assertEqual(await self.send_http(self.fail),
                         {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 1})
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_error"]),
                         ("skipped", "No connected ntfy account for this person."))

    async def test_a_gotify_account_without_a_readable_token_is_missing(self):
        await self.channel("gotify", "phone", 1)
        await self.account("gotify", "https://gotify.test", "app_fixture")
        await self.enabled()
        job = await self.delivered()
        # No box means the sealed token cannot be opened, and Gotify cannot answer without it.
        self.assertEqual(await self.send_http(self.fail, box=SecretBox(None)),
                         {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 1})
        self.assertEqual((await self.row(job))["notify_status"], "skipped")

    async def test_a_refused_push_is_recorded_and_retried(self):
        await self.channel("ntfy", "household", 1)
        await self.account("ntfy", "https://ntfy.test")
        await self.enabled()
        job = await self.delivered()
        self.assertEqual(await self.send_http(lambda request: httpx.Response(400)),
                         {"sent": 0, "failed": 1, "uncertain": 0, "skipped": 0})
        row = await self.row(job)
        self.assertEqual((row["notify_status"], row["notify_attempts"]), ("failed", 1))
        self.assertEqual(row["notify_error"], "The Ntfy server refused the notification (HTTP 400).")

    async def test_the_last_allowed_push_failure_says_it_gave_up(self):
        await self.channel("ntfy", "household", 1)
        await self.account("ntfy", "https://ntfy.test")
        await self.enabled()
        job = await self.delivered()
        async with self.engine.begin() as connection:
            await connection.execute(text("UPDATE jobs SET notify_attempts = 2 WHERE id = :id"), {"id": job})
        await self.send_http(lambda request: httpx.Response(400))
        self.assertEqual(
            (await self.row(job))["notify_error"],
            "The Ntfy server refused the notification (HTTP 400). Giving up after 3 attempts.",
        )

    async def test_a_schedule_can_ask_for_ntfy_by_name(self):
        await self.channel("ha_notify", "notify_phone", 2)
        await self.channel("ntfy", "household", 1)
        planned = await self.planned(await self.delivered(channel="ntfy"))
        self.assertEqual(planned, [Route("ntfy", "household"), Route("ha_notify", "notify_phone")])

    async def test_a_topic_that_could_become_a_path_is_not_a_candidate(self):
        await self.channel("ntfy", "household/../elsewhere", 1)
        await self.channel("ha_notify", "notify_phone", 2)
        self.assertEqual(await self.planned(await self.delivered()),
                         [Route("ha_notify", "notify_phone")])


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class SpeakerFeedbackDeliveryTests(ChannelFixture):
    async def test_confirmation_records_receipt_without_sending_the_phone_fallback(self):
        await self.channel("ha_notify", "notify_phone", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(
            enabled=True, confirm_spoken=True,
        ))
        office = "assist_satellite.office"
        job = await self.delivered(kind="timer", message="spaghetti", origin_satellite=office)
        async with self.engine.begin() as conn:
            await conn.execute(text("UPDATE jobs SET created_at=due_at - interval '12 minutes' WHERE id=:id"),
                               {"id": job})
        speaker = SpeakerTransport(satellites=[office])
        questions = []

        def handler(request):
            if request.url.path.endswith("/ask_question"):
                questions.append(json.loads(request.content))
                self.assertIn("return_response", request.url.params)
                return httpx.Response(200, json={"service_response": {office: {"id": "received"}}})
            return speaker(request)

        counts = await self.send(handler)
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(speaker.paths, ["/api/states"])
        self.assertEqual(questions[0]["question"], "Your 12-minute spaghetti timer is up. Please confirm.")
        self.assertEqual(questions[0]["entity_id"], office)
        self.assertIn("on it", questions[0]["answers"][0]["sentences"])
        async with self.engine.connect() as conn:
            self.assertIsNotNone(await conn.scalar(text("SELECT acknowledged_at FROM jobs WHERE id=:id"), {"id": job}))

    async def test_no_response_broadcasts_once_without_the_kids_room_and_tries_private_channel(self):
        await self.channel("ha_notify", "notify_phone", 1)
        office, kitchen, kids = ("assist_satellite.office", "assist_satellite.kitchen", "assist_satellite.kids")
        await save_notifications(self.engine, self.author, NotificationSettings(
            enabled=True, confirm_spoken=True, excluded_speakers=[kids],
        ))
        async with self.engine.begin() as conn:
            await conn.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'speaker_fallback_all', 'true', 'explicit', 1)
            """), {"person": self.owner})
        await self.delivered(kind="timer", message="spaghetti", origin_satellite=office)
        speaker = SpeakerTransport(satellites=[office, kitchen, kids])
        prompts = []

        def handler(request):
            if request.url.path.endswith("/ask_question"):
                prompts.append(json.loads(request.content)["entity_id"])
                return httpx.Response(200, json={"service_response": {office: {"id": None}}})
            return speaker(request)

        await self.send(handler)
        await self.send(handler)
        self.assertEqual(prompts, [office])
        self.assertEqual(speaker.paths, ["/api/states", ANNOUNCE, "/api/services/notify/notify_phone"])
        self.assertEqual(speaker.seen[1][2]["entity_id"], kitchen)
        self.assertIn("Unconfirmed on the speaker", json.dumps(speaker.seen[-1][2]))

    async def test_expired_prompt_does_not_play_again_after_restart(self):
        await self.channel("ha_notify", "notify_phone", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True, confirm_spoken=True))
        job = await self.delivered(kind="timer", origin_satellite="assist_satellite.office")
        async with self.engine.begin() as conn:
            await conn.execute(text("UPDATE jobs SET speaker_prompt_until=now() - interval '1 second' WHERE id=:id"),
                               {"id": job})
        speaker = SpeakerTransport(satellites=["assist_satellite.office"])
        await self.send(speaker)
        self.assertEqual(speaker.paths, ["/api/services/notify/notify_phone"])

    async def test_manual_receipt_during_speaker_question_skips_the_phone_fallback(self):
        await self.channel("ha_notify", "notify_phone", 1)
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True, confirm_spoken=True))
        office = "assist_satellite.office"
        job = await self.delivered(kind="timer", origin_satellite=office)
        speaker = SpeakerTransport(satellites=[office])

        async def handler(request):
            if request.url.path.endswith("/ask_question"):
                async with self.engine.begin() as conn:
                    await conn.execute(text("UPDATE jobs SET acknowledged_at=now() WHERE id=:id"), {"id": job})
                return httpx.Response(200, json={"service_response": {office: {"id": None}}})
            return speaker(request)

        await self.send(handler)
        await self.send(handler)
        self.assertEqual(speaker.paths, ["/api/states"])
        self.assertNotIn(job, {row["id"] for row in await claim_pending(self.engine)})


class SpeakerChannelTest(unittest.IsolatedAsyncioTestCase):
    async def test_test_uses_single_saved_satellite_and_skips_blocked_or_away(self):
        from biflok.notify import test_speaker_channel

        calls = []

        def respond(request):
            calls.append((request.url.path, json.loads(request.content) if request.content else None))
            return httpx.Response(200, json={"state": "not_home"} if request.method == "GET" else [])

        target = "assist_satellite.office"
        async with httpx.AsyncClient(base_url="http://ha.test", transport=httpx.MockTransport(respond)) as client:
            assert (await test_speaker_channel(client, Route("speaker_area", target), None, {target})).status == "skipped"
            assert not calls
            away = Route("speaker_area", target, presence_entity="person.fixture")
            assert (await test_speaker_channel(client, away, None, set())).status == "skipped"
            assert calls == [("/api/states/person.fixture", None)]
            assert (await test_speaker_channel(client, Route("speaker_area", target), None, set())).status == "sent"
            assert calls[-1] == (broadcast.ANNOUNCE, {
                "entity_id": target, "message": "This is a test notification from Biflok.",
            })

    async def test_area_filters_blocked_satellites_and_reports_unconfirmed_delivery(self):
        from biflok.notify import test_speaker_channel

        targets = []

        def respond(request):
            body = json.loads(request.content)
            if request.url.path == "/api/template":
                assert 'area_entities("office")' in body["template"]
                return httpx.Response(200, json=[
                    "assist_satellite.office", "assist_satellite.spare", "assist_satellite.blocked", "light.office",
                ])
            assert request.url.path == broadcast.ANNOUNCE
            targets.append(body["entity_id"])
            return httpx.Response(200 if body["entity_id"] == "assist_satellite.office" else 503)

        async with httpx.AsyncClient(base_url="http://ha.test", transport=httpx.MockTransport(respond)) as client:
            outcome = await test_speaker_channel(client, Route("speaker_area", "office"), None,
                                                 {"assist_satellite.blocked"})
        assert set(targets) == {"assist_satellite.office", "assist_satellite.spare"}
        assert outcome == Delivery("uncertain", "Home Assistant confirmed 1 of 2 speaker tests.")


class RoomTimerJobs:
    """The jobs table, as far as a room timer's speaker questions read and write it."""

    def __init__(self, *jobs: dict) -> None:
        self.rows = {job["id"]: {"acknowledged": False, "status": None, "channel": None,
                                 "error": None, "fallback": False, "prompted": False} for job in jobs}
        self.jobs = list(jobs)

    def patches(self, settings: NotificationSettings, *, fallback: list[str], quiet: bool = False,
                blocklist: list[str] | None = None):
        rows = self.rows
        now = datetime.now(timezone.utc)

        async def begin(_engine, job_id):
            row = rows[job_id]
            if row["prompted"] or row["acknowledged"]:
                return None
            row["prompted"] = True
            return now

        async def begin_fallback(_engine, job_id):
            row = rows[job_id]
            if row["fallback"] or row["acknowledged"]:
                return None
            row["fallback"] = True
            return now

        async def finish(_engine, job_id, _deadline, satellite, *, received):
            row = rows[job_id]
            if row["acknowledged"]:
                return False
            if received:
                row.update(acknowledged=True, status="sent", channel=f"speaker_area:{satellite}")
            return True

        async def still(_engine, job_id):
            return not rows[job_id]["acknowledged"]

        async def recorded(_engine, job_id, status, error, *, channel=None):
            rows[job_id].update(status=status, error=error, channel=channel or rows[job_id]["channel"])

        return (
            patch("biflok.notify.read_notifications", AsyncMock(return_value=settings)),
            patch("biflok.notify.claim_pending", AsyncMock(return_value=self.jobs)),
            patch("biflok.notify.route", AsyncMock(return_value=[])),
            patch("biflok.notify.job_rule", AsyncMock(return_value=None)),
            patch("biflok.notify.scheduled_placement", AsyncMock(return_value=(None, None))),
            patch("biflok.notify.public_home_assistant_sections",
                  AsyncMock(return_value=({}, {"blocklist": blocklist or []}))),
            patch("biflok.notify.room_timer_preferences", AsyncMock(return_value=(fallback, quiet))),
            patch("biflok.notify.speaker_feedback.begin", side_effect=begin),
            patch("biflok.notify.speaker_feedback.finish", side_effect=finish),
            patch("biflok.notify.begin_room_fallback", side_effect=begin_fallback),
            patch("biflok.notify.still_unacknowledged", side_effect=still),
            patch("biflok.notify.record", side_effect=recorded),
            patch("biflok.notify.remember_sent", AsyncMock()),
        )


def room_timer_job(job_id: int = 1, satellite: str = "assist_satellite.kitchen", **extra) -> dict:
    due = datetime.now(timezone.utc)
    return {"id": job_id, "owner": f"household:{satellite}", "person_key": None, "kind": "timer",
            "message": "Timer", "notify_attempts": 0, "origin_satellite": satellite,
            "origin_area": "kitchen", "created_at": due - timedelta(minutes=10), "due_at": due,
            "speaker_prompt_until": None, "acknowledged_at": None, "speaker_fallback_all": False,
            **extra}


class RoomTimerHouse:
    """Home Assistant for a room-timer pass: satellites, areas and who answers a question."""

    KITCHEN = "assist_satellite.kitchen"
    LIVING = "assist_satellite.living_room"
    BATH = "assist_satellite.bathroom"
    BED = "assist_satellite.bedroom"

    def __init__(self, *, answers: dict[str, object] | None = None, unavailable: set[str] | None = None):
        self.answers = answers or {}
        self.unavailable = unavailable or set()
        self.areas = {"living_room": [self.LIVING, "light.sofa"], "bathroom": [self.BATH],
                      "bedroom": [self.BED, "media_player.bedroom"], "kitchen": [self.KITCHEN]}
        self.questions: list[str] = []
        self.announced: list[str] = []
        self.seen: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((request.method, request.url.path))
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/api/states":
            return httpx.Response(200, json=[{"entity_id": entity, "state": "idle"} for entity in (
                self.KITCHEN, self.LIVING, self.BATH, self.BED)])
        if request.url.path == "/api/template":
            area = body["template"].split('"')[1]
            return httpx.Response(200, json=self.areas.get(area, []))
        if request.url.path.endswith("/ask_question"):
            satellite = body["entity_id"]
            self.questions.append(satellite)
            if satellite in self.unavailable:
                return httpx.Response(404)
            return httpx.Response(200, json={"service_response": {satellite: {"id": self.answers.get(satellite)}}})
        if request.url.path == "/api/services/assist_satellite/announce":
            self.announced.append(body.get("entity_id") or body.get("area_id"))
            return httpx.Response(200)
        return httpx.Response(404)


class RoomTimerDeliveryTests(unittest.IsolatedAsyncioTestCase):
    """A room timer asks its own speaker, then the fallback speakers, and never a person's channels."""

    FALLBACK = ["living_room", "bathroom", "bedroom"]

    async def run_pass(self, jobs: RoomTimerJobs, house: RoomTimerHouse, *,
                       settings: NotificationSettings | None = None, quiet: bool = False,
                       fallback: list[str] | None = None, blocklist: list[str] | None = None):
        settings = settings or NotificationSettings(enabled=True)
        client = httpx.AsyncClient(transport=httpx.MockTransport(house), base_url="http://ha.test")
        self.addAsyncCleanup(client.aclose)
        patches = jobs.patches(settings, fallback=self.FALLBACK if fallback is None else fallback,
                               quiet=quiet, blocklist=blocklist)
        for patcher in patches:
            patcher.start()
        try:
            return await notify_pending(object(), lambda: client)
        finally:
            for patcher in patches:
                patcher.stop()

    async def test_the_origin_speaker_hears_the_yes_and_nobody_else_is_asked(self):
        jobs = RoomTimerJobs(room_timer_job())
        house = RoomTimerHouse(answers={RoomTimerHouse.KITCHEN: "received"})
        counts = await self.run_pass(jobs, house)
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(house.questions, [RoomTimerHouse.KITCHEN])
        self.assertEqual(jobs.rows[1]["channel"], "speaker_area:assist_satellite.kitchen")

    async def test_owner_ask_unanswered_kitchen_asks_living_room_bathroom_and_bedroom_at_once(self):
        # Even without confirm_spoken: a room timer has no phone to fall back to.
        jobs = RoomTimerJobs(room_timer_job())
        house = RoomTimerHouse(answers={RoomTimerHouse.BATH: "received"})
        counts = await self.run_pass(jobs, house)
        self.assertEqual(house.questions[0], RoomTimerHouse.KITCHEN)
        self.assertEqual(sorted(house.questions[1:]),
                         sorted([RoomTimerHouse.LIVING, RoomTimerHouse.BATH, RoomTimerHouse.BED]))
        self.assertEqual(counts, {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0})
        self.assertEqual((jobs.rows[1]["acknowledged"], jobs.rows[1]["channel"]),
                         (True, "speaker_area:assist_satellite.bathroom"))

    async def test_nobody_answers_anywhere_ends_uncertain_and_stops(self):
        jobs = RoomTimerJobs(room_timer_job())
        house = RoomTimerHouse()
        counts = await self.run_pass(jobs, house)
        self.assertEqual(counts, {"sent": 0, "failed": 0, "uncertain": 1, "skipped": 0})
        self.assertEqual(jobs.rows[1]["status"], "uncertain")
        self.assertEqual(len(house.questions), 4)
        # A second pass asks nobody again.
        jobs.jobs[0]["speaker_prompt_until"] = datetime.now(timezone.utc)
        house.questions.clear()
        await self.run_pass(jobs, house)
        self.assertEqual(house.questions, [])

    async def test_quiet_hours_keep_the_fallback_speakers_silent_but_the_origin_rings(self):
        jobs = RoomTimerJobs(room_timer_job())
        house = RoomTimerHouse()
        counts = await self.run_pass(jobs, house, quiet=True)
        self.assertEqual(house.questions, [RoomTimerHouse.KITCHEN])
        self.assertEqual(counts["uncertain"], 1)
        self.assertIn("quiet hours", jobs.rows[1]["error"])

    async def test_blocked_and_excluded_speakers_are_never_asked(self):
        jobs = RoomTimerJobs(room_timer_job())
        house = RoomTimerHouse()
        settings = NotificationSettings(enabled=True, excluded_speakers=[RoomTimerHouse.BED])
        await self.run_pass(jobs, house, settings=settings, blocklist=[RoomTimerHouse.LIVING])
        self.assertEqual(house.questions, [RoomTimerHouse.KITCHEN, RoomTimerHouse.BATH])

    async def test_a_blocked_origin_goes_straight_to_the_fallback_speakers(self):
        jobs = RoomTimerJobs(room_timer_job())
        house = RoomTimerHouse(answers={RoomTimerHouse.LIVING: "received"})
        counts = await self.run_pass(jobs, house, blocklist=[RoomTimerHouse.KITCHEN],
                                     fallback=["assist_satellite.living_room", "kitchen"])
        self.assertEqual(house.questions, [RoomTimerHouse.LIVING])
        self.assertEqual(counts["sent"], 1)

    async def test_a_speaker_that_cannot_ask_still_plays_the_alert(self):
        jobs = RoomTimerJobs(room_timer_job())
        house = RoomTimerHouse(unavailable={RoomTimerHouse.KITCHEN, RoomTimerHouse.BED})
        counts = await self.run_pass(jobs, house)
        self.assertEqual(sorted(house.announced), [RoomTimerHouse.BED, RoomTimerHouse.KITCHEN])
        self.assertEqual(counts["uncertain"], 1)

    async def test_two_room_timers_never_ask_the_same_speaker_at_once(self):
        jobs = RoomTimerJobs(room_timer_job(1), room_timer_job(2, satellite="assist_satellite.office"))
        house = RoomTimerHouse()
        await self.run_pass(jobs, house)
        fallbacks = [satellite for satellite in house.questions
                     if satellite not in {RoomTimerHouse.KITCHEN, "assist_satellite.office"}]
        self.assertEqual(sorted(fallbacks),
                         sorted([RoomTimerHouse.LIVING, RoomTimerHouse.BATH, RoomTimerHouse.BED]))
        # The second timer waits for the next pass instead of asking over the first.
        self.assertFalse(jobs.rows[2]["fallback"])
        self.assertIsNone(jobs.rows[2]["status"])

    async def test_a_persons_timer_is_left_to_the_persons_own_routing(self):
        person = room_timer_job(owner="hugo", person_key="hugo")
        jobs = RoomTimerJobs(person)
        house = RoomTimerHouse()
        await self.run_pass(jobs, house)
        self.assertEqual(house.questions, [])


class RoomTimerSettingTests(unittest.TestCase):
    def test_the_default_fallback_is_living_room_bathroom_and_bedroom(self):
        from biflok.conversation_settings import ConversationSettings
        self.assertEqual(ConversationSettings().room_timer_fallback_speakers,
                         ["living_room", "bathroom", "bedroom"])
        self.assertEqual(ConversationSettings(room_timer_fallback_speakers=[
            "assist_satellite.hall", "office"]).room_timer_fallback_speakers,
            ["assist_satellite.hall", "office"])
        for bad in (["media_player.tv"], ["Living Room"], ["light.sofa"]):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                ConversationSettings(room_timer_fallback_speakers=bad)


class RoomTimerPreferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_quiet_hours_are_read_on_the_households_clock(self):
        from biflok import notify
        from biflok.conversation_settings import ConversationSettings, QuietHours
        from biflok.locale_settings import LocaleSettings
        local = datetime.now(ZoneInfo("Europe/Copenhagen"))
        cases = ((QuietHours(start=clock(local, -30), end=clock(local, 30)), True),
                 (QuietHours(start=clock(local, 30), end=clock(local, 90)), False),
                 (None, False))
        for hours, quiet in cases:
            preferences = ConversationSettings(quiet_hours=hours, room_timer_fallback_speakers=["office"])
            with (self.subTest(hours=hours),
                  patch("biflok.notify.conversation_settings.get", AsyncMock(return_value=(preferences, None))),
                  patch("biflok.notify.locale_settings.get",
                        AsyncMock(return_value=LocaleSettings(timezone="Europe/Copenhagen")))):
                self.assertEqual(await notify.room_timer_preferences(object()), (["office"], quiet))
