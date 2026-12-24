"""The signed-in person's own pages serve their own data and nothing else."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from typing import get_type_hints
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from cryptography.fernet import Fernet

from biflok import auth, me_api, people_api
from biflok.api import create_app
from biflok.notify import NotificationSettings, save_notifications
from biflok.settings_store import SecretBox
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.package_store import NewPackage, PackageStore
from biflok.schedules import NewSchedule, ScheduleStore
from biflok.tools.watches import DEFAULT_RULE, create_pair, first_start
from biflok.watch_templates import MAIL_RULE
from biflok.watches import WatchStore

COPENHAGEN = ZoneInfo("Europe/Copenhagen")
ME = "/admin/api/me"
API_KEY = "me-api-fixture-key"
PROFILE_FIELDS = ("display_name", "kind", "birthday", "language", "timezone", "gender", "enabled")
SECRET_WORDS = ("secret", "token", "password", "api_key", "hash", "credential", "private_key")
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


def keys_in(payload):
    """Every key in a JSON payload, however deeply it is nested."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            yield key
            yield from keys_in(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from keys_in(item)


class Console:
    """The console over the disposable database, with two linked people and a stray name."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key=API_KEY, primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        # The lifespan sets this on a running app; a chat turn reads it for the lamp list.
        self.app.state.secret_box = SecretBox(None)
        self.people = [f"me-person-{uuid4().hex[:8]}" for _ in range(2)]
        self.usernames = [f"me-account-{uuid4().hex[:8]}" for _ in range(3)]
        self.turns = []

    @property
    def own(self):
        return self.people[0]

    @property
    def other(self):
        return self.people[1]

    @property
    def stray(self):
        return self.usernames[2]

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            for key, username in zip(self.people, self.usernames):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone, language)
                    VALUES (:key, 'Me fixture', 'adult', 'Europe/Copenhagen', 'da')
                """), {"key": key})
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:key, 'console_user', :username, 'verified')
                """), {"key": key, "username": username})
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            params = {"keys": self.people}
            await connection.execute(text(
                "DELETE FROM memories WHERE person = ANY(CAST(:keys AS text[]))"), params)
            await connection.execute(text(
                "DELETE FROM memory_events WHERE person = ANY(CAST(:keys AS text[]))"), params)
            await connection.execute(text(
                "DELETE FROM jobs WHERE owner = ANY(CAST(:keys AS text[]))"), params)
            await connection.execute(text(
                "DELETE FROM open_loops WHERE person_key = ANY(CAST(:keys AS text[]))"), params)
            await connection.execute(text(
                "DELETE FROM conversation_turns WHERE person_key = ANY(CAST(:keys AS text[]))"), params)
            await connection.execute(text(
                "DELETE FROM episodes WHERE person_key = ANY(CAST(:keys AS text[]))"), params)
            if self.turns:
                await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:turns)"),
                                         {"turns": self.turns})
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"), params)
        await self.engine.dispose()

    @asynccontextmanager
    async def signed_in(self, username=None, role="viewer"):
        """The console as one account; the default is the linked viewer."""
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.usernames[0] if username is None else username, "role": role,
        }
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            yield api

    async def schedule_rows(self):
        async with self.engine.connect() as connection:
            rows = (await connection.execute(text("""
                SELECT id, person_key, kind, title, message, rrule, next_run_at, channel, area_id,
                    created_by, enabled
                FROM schedules WHERE person_key = ANY(CAST(:keys AS text[])) ORDER BY id
            """), {"keys": self.people})).mappings()
            return [dict(row) for row in rows]

    async def jobs_of(self, key):
        async with self.engine.connect() as connection:
            rows = (await connection.execute(text("""
                SELECT id, owner, kind, message, status, due_at, schedule_id FROM jobs
                WHERE owner = :key ORDER BY id
            """), {"key": key})).mappings()
            return [dict(row) for row in rows]

    async def turn_for(self, key, prompt="What is on my calendar?"):
        """Record one turn as this person's, the way the pipeline stores it."""
        turn_id = uuid4()
        messages = {"input": prompt, "output": "Fixture reply",
                    "context": {"principal": {"person_key": key, "trust": "verified"}}}
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
                VALUES (:turn_id, 'console', 'ok', 12, (SELECT min(id) FROM config_revisions),
                    '[]'::jsonb, CAST(:messages AS json))
            """), {"turn_id": turn_id, "messages": json.dumps(messages)})
        self.turns.append(turn_id)
        return str(turn_id)

    async def pending_memory(self, key, content):
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO memories (person, category, content, status) VALUES (:key, 'fact', :content, 'pending')
                RETURNING id
            """), {"key": key, "content": content})

    async def spoke(self, key, thread, question, *, channel="console", minutes_ago=0):
        """Record one conversation turn the way the transcript stores it."""
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO conversation_turns (created_at, assistant_id, person_key, trust, thread_key,
                    channel, source, user_text, reply_text)
                VALUES (now() - make_interval(mins => :minutes), 'mycroft', :key, 'verified', :thread,
                    :channel, 'console', :question, 'Fixture reply')
                RETURNING id
            """), {"minutes": minutes_ago, "key": key, "thread": thread, "channel": channel,
                   "question": question})

    async def summed_up(self, key, title, *, minutes_ago=0):
        """Record one episode over the person's own thread, the way the worker stores it."""
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO episodes (assistant_id, person_key, thread_key, started_at, ended_at,
                    turn_count, channels, title, summary, status)
                VALUES ('mycroft', :key, :thread,
                    now() - make_interval(mins => :started), now() - make_interval(mins => :minutes),
                    2, ARRAY['console']::text[], :title, 'Fixture summary', 'ready')
                RETURNING id
            """), {"key": key, "thread": f"p:{key}:mycroft", "title": title, "minutes": minutes_ago,
                   "started": minutes_ago + 30})


QWEN = "Do a daily search and tell me when Qwen4 27B is released on Hugging Face"
EMAIL = "Tell me when a new email arrives from the bank"


async def their_watch(console):
    """A watch that belongs to the other person, made the way the tools make one."""
    now = datetime.now(timezone.utc)
    _, watch = await create_pair(
        ScheduleStore(console.engine), WatchStore(console.engine), person_key=console.other,
        instruction=QWEN, rrule=DEFAULT_RULE,
        dtstart=first_start(DEFAULT_RULE, now, "Europe/Copenhagen"),
        timezone_name="Europe/Copenhagen", created_by="console",
    )
    return watch


async def theirs(console):
    """A schedule that belongs to the other person, made the way the store makes one."""
    return await ScheduleStore(console.engine).create(NewSchedule(
        person_key=console.other, kind="reminder", title="Their reminder", message="Their reminder",
        dtstart=datetime(2026, 1, 8, 8, 0, tzinfo=COPENHAGEN), timezone="Europe/Copenhagen",
        created_by="console",
    ))


@requires_database
def test_a_viewer_reads_and_writes_their_own_profile():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                profile = await api.get(f"{ME}/profile")
                assert profile.status_code == 200, profile.text
                assert profile.json()["key"] == console.own

                draft = {field: profile.json()[field] for field in PROFILE_FIELDS}
                draft.update(display_name="Renamed owner", gender="female",
                             updated_at=profile.json()["updated_at"])
                saved = await api.put(f"{ME}/profile", json=draft)
                assert saved.status_code == 200, saved.text
                assert saved.json()["display_name"] == "Renamed owner"
                assert saved.json()["gender"] == "female"
                assert (await api.get(f"{ME}/profile")).json()["display_name"] == "Renamed owner"

                # Only name, language, timezone and gender are the person's own to change.
                for protected in ({"kind": "child"}, {"enabled": False}, {"birthday": "1990-01-01"}):
                    refused = await api.put(f"{ME}/profile", json={
                        **draft, "updated_at": saved.json()["updated_at"], **protected,
                    })
                    assert refused.status_code == 403, protected
    asyncio.run(exercise())


def memory_routes(router, prefix):
    """The memory routes of a router, keyed by HTTP method and the path below its prefix."""
    return {
        (method, route.path.removeprefix(prefix))
        for route in router.routes if isinstance(route, APIRoute) and "memories" in route.path
        for method in route.methods
    }


def test_a_me_scope_memory_list_needs_no_people_call():
    """Each memory shape the household pages use has the same one for the signed-in person."""
    assert memory_routes(me_api.router, ME) == memory_routes(people_api.router, "/admin/api/people/{key}")


def test_every_memory_body_is_the_one_the_household_pages_send():
    """A me-scope list posts the same models, so one form serves both scopes."""
    assert get_type_hints(me_api.add_memory)["data"] is get_type_hints(people_api.add_person_memory)["data"]
    assert get_type_hints(me_api.edit_memory)["data"] is people_api.MemoryEdit
    assert get_type_hints(me_api.change_memory)["data"] is people_api.MemoryChange


@requires_database
def test_a_viewer_keeps_their_own_preferences_memories_and_channels():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                preferences = (await api.get(f"{ME}/preferences")).json()
                written = await api.put(f"{ME}/preferences", json={
                    "updated_at": preferences["updated_at"], "values": {"units": "metric"},
                })
                assert written.status_code == 200, written.text
                rows = (await api.get(f"{ME}/preferences")).json()["preferences"]
                assert [(row["key"], row["value"]) for row in rows] == [("units", "metric")]

                assert (await api.post(f"{ME}/memories", json={
                    "category": "fact", "content": "My own fact",
                })).status_code == 201
                assert [row["content"] for row in (await api.get(f"{ME}/memories")).json()] == ["My own fact"]
                row = (await api.get(f"{ME}/memories")).json()[0]
                assert row["sensitivity"] == "private"
                assert (await api.put(f"{ME}/memories", json={
                    "memory_id": row["id"], "updated_at": row["updated_at"], "category": "fact",
                    "content": "An edited fact", "sensitivity": "private",
                })).status_code == 200
                row = (await api.get(f"{ME}/memories")).json()[0]
                assert row["content"] == "An edited fact"
                assert (await api.post(f"{ME}/memories/forget", json={
                    "memory_id": row["id"], "updated_at": row["updated_at"],
                })).status_code == 200
                forgotten = (await api.get(f"{ME}/memories", params={"status": "forgotten"})).json()[0]
                assert (await api.get(f"{ME}/memories", params={"status": "active"})).json() == []
                assert (await api.post(f"{ME}/memories/restore", json={
                    "memory_id": forgotten["id"], "updated_at": forgotten["updated_at"],
                })).status_code == 200
                restored = (await api.get(f"{ME}/memories", params={"status": "active"})).json()
                assert [row["content"] for row in restored] == ["An edited fact"]

                pending = await console.pending_memory(console.own, "A suggestion")
                current = next(row for row in (await api.get(f"{ME}/memories")).json()
                               if row["id"] == pending)
                assert (await api.post(f"{ME}/memories/approve", json={
                    "memory_id": pending, "updated_at": current["updated_at"],
                })).json()["status"] == "active"
                rejected = await console.pending_memory(console.own, "A wrong suggestion")
                current = next(row for row in (await api.get(f"{ME}/memories")).json()
                               if row["id"] == rejected)
                assert (await api.post(f"{ME}/memories/reject", json={
                    "memory_id": rejected, "updated_at": current["updated_at"],
                })).json()["status"] == "rejected"

                channels = (await api.get(f"{ME}/channels")).json()
                assert channels["channels"] == []
                # Only an administrator points a person at a new phone or speaker.
                new = await api.put(f"{ME}/channels", json={
                    "updated_at": channels["updated_at"],
                    "channels": [{"kind": "ha_notify", "target": "owner_phone", "priority": 1,
                                  "enabled": True}],
                })
                assert new.status_code == 403, new.text
                async with console.engine.begin() as connection:
                    await connection.execute(text("""
                        INSERT INTO person_channels (person_key, kind, target, priority)
                        VALUES (:key, 'ha_notify', 'owner_phone', 1), (:key, 'speaker_area', 'office', 2)
                    """), {"key": console.own})
                channels = (await api.get(f"{ME}/channels")).json()
                speaker = await api.put(f"{ME}/channels", json={
                    "updated_at": channels["updated_at"],
                    "channels": [{"kind": "ha_notify", "target": "owner_phone", "priority": 2, "enabled": True},
                                 {"kind": "speaker_area", "target": "office", "priority": 1,
                                  "enabled": True, "presence_entity": "person.hugo"}],
                })
                assert speaker.status_code == 200, speaker.text
                tested = await api.post(f"{ME}/channels/test", json={"target": "owner_phone"})
                assert tested.status_code != 403, "a viewer may test their own channel"
                listed = (await api.get(f"{ME}/channels")).json()["channels"]
                assert [(channel["kind"], channel["target"], channel["presence_entity"])
                        for channel in listed] == [("speaker_area", "office", "person.hugo"),
                                                   ("ha_notify", "owner_phone", None)]
                refused = await api.put(f"{ME}/channels", json={
                    "updated_at": speaker.json()["updated_at"],
                    "channels": [{"kind": "speaker_area", "target": "office", "priority": 1,
                                  "presence_entity": "Not an entity"}],
                })
                assert refused.status_code == 422, refused.text
                assert isinstance((await api.get(f"{ME}/jobs")).json(), list)
    asyncio.run(exercise())


@requires_database
def test_a_viewer_sees_only_their_own_activity():
    async def exercise():
        async with Console() as console:
            mine = await console.turn_for(console.own, "Book the dentist")
            await console.turn_for(console.other, "Their private question")
            async with console.signed_in() as api:
                activity = await api.get(f"{ME}/activity")
                assert activity.status_code == 200, activity.text
                assert [str(row["turn_id"]) for row in activity.json()] == [mine]
    asyncio.run(exercise())


@requires_database
def test_a_viewer_reads_only_their_own_history():
    """Their own thread with their assistant, newest first: not another person's, not the kitchen."""

    async def exercise():
        async with Console() as console:
            mine = await console.spoke(console.own, f"p:{console.own}:mycroft", "What did we plan?",
                                       minutes_ago=30)
            await console.spoke(console.own, "s:kitchen", "Kitchen chatter", channel="voice",
                                minutes_ago=20)
            await console.spoke(console.other, f"p:{console.other}:mycroft", "Their question",
                                minutes_ago=10)
            episode = await console.summed_up(console.own, "Own episode", minutes_ago=5)
            await console.summed_up(console.other, "Their episode", minutes_ago=1)
            async with console.signed_in() as api:
                history = await api.get(f"{ME}/history")
                assert history.status_code == 200, history.text
                rows = history.json()
                assert [(row["kind"], row["id"]) for row in rows] == [
                    ("episode", episode), ("turn", mine)]
                assert rows[1]["user_text"] == "What did we plan?"
                assert (await api.get(f"{ME}/history", params={"limit": 1})).json() == rows[:1]
                older = (await api.get(f"{ME}/history", params={"before": rows[0]["at"]})).json()
                assert [(row["kind"], row["id"]) for row in older] == [("turn", mine)]
                assert "Kitchen chatter" not in history.text
    asyncio.run(exercise())


@requires_database
def test_a_viewer_manages_their_own_schedules():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                created = await api.post(f"{ME}/schedules", json={
                    "message": "Take the bins out", "when": "tomorrow at 08:00", "channel": "",
                })
                assert created.status_code == 201, created.text
                body = created.json()
                assert (body["kind"], body["created_by"], body["channel"]) == ("reminder", "console", None)
                assert body["title"] == "Take the bins out"
                assert body["enabled"] is True
                first = datetime.fromisoformat(body["next_run_at"]).astimezone(COPENHAGEN)
                tomorrow = datetime.now(timezone.utc).astimezone(COPENHAGEN).date() + timedelta(days=1)
                assert (first.hour, first.minute, first.date()) == (8, 0, tomorrow)
                assert body["echo"].startswith("Take the bins out is due ")
                stored = await console.schedule_rows()
                assert [(row["person_key"], row["created_by"]) for row in stored] == [
                    (console.own, "console")]

                schedule_id = body["id"]
                listed = await api.get(f"{ME}/schedules")
                assert listed.status_code == 200
                assert [row["id"] for row in listed.json()] == [schedule_id]
                assert (await api.get(f"{ME}/schedules/{schedule_id}")).json()["id"] == schedule_id

                changed = await api.patch(f"{ME}/schedules/{schedule_id}", json={
                    "message": "Take out the recycling", "enabled": False,
                    "area_id": "office", "channel": "speaker",
                })
                assert changed.status_code == 200, changed.text
                assert changed.json()["message"] == "Take out the recycling"
                assert (changed.json()["enabled"], changed.json()["channel"]) == (False, "speaker")
                assert changed.json()["area_id"] == "office"

                paused = await api.post(f"{ME}/schedules/{schedule_id}/pause",
                                        json={"until": "2026-01-01T00:00:00Z"})
                assert paused.status_code == 200, paused.text
                assert paused.json()["paused_until"] == "2026-01-01T01:00:00+01:00"
                resumed = await api.post(f"{ME}/schedules/{schedule_id}/resume")
                assert resumed.status_code == 200
                assert (resumed.json()["paused_until"], resumed.json()["enabled"]) == (None, True)

                stopped = await api.post(f"{ME}/schedules/{schedule_id}/pause")
                assert stopped.status_code == 200, stopped.text
                assert stopped.json()["enabled"] is False
                restarted = await api.post(f"{ME}/schedules/{schedule_id}/resume")
                assert (restarted.json()["enabled"], restarted.json()["paused_until"]) == (True, None)

                assert (await api.delete(f"{ME}/schedules/{schedule_id}")).status_code == 204
                assert (await api.get(f"{ME}/schedules/{schedule_id}")).status_code == 404
                assert await console.schedule_rows() == []
    asyncio.run(exercise())


@requires_database
def test_a_weekly_schedule_keeps_its_rule_and_next_run():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                created = await api.post(f"{ME}/schedules", json={
                    "message": "Change the litterbox", "title": "Litterbox",
                    "when": "2026-01-07T08:00", "repeat": "every Thursday morning",
                })
                assert created.status_code == 201, created.text
                body = created.json()
                assert body["rrule"] == "FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0"
                assert body["repeats"] == "every Thursday at 08:00"
                assert body["dtstart"] == "2026-01-07T08:00:00+01:00"
                assert body["next_run_at"] == "2026-01-08T08:00:00+01:00"
                assert body["echo"].endswith(", repeating every Thursday at 08:00.")
                assert body["timezone"] == "Europe/Copenhagen"

                unreadable = await api.post(f"{ME}/schedules", json={
                    "message": "Nothing in particular", "when": "whenever you like",
                })
                assert unreadable.status_code == 422
                nonsense = await api.post(f"{ME}/schedules", json={
                    "message": "Nothing in particular", "when": "tomorrow", "repeat": "every blue moon",
                })
                assert nonsense.status_code == 422
    asyncio.run(exercise())


@requires_database
def test_run_now_sends_one_job_without_moving_the_schedule():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                created = await api.post(f"{ME}/schedules", json={
                    "message": "Water the plants", "when": "tomorrow at 08:00",
                })
                schedule_id = created.json()["id"]
                before = created.json()["next_run_at"]
                first = await api.post(f"{ME}/schedules/{schedule_id}/run-now")
                assert first.status_code == 200, first.text
                assert first.json()["created"] is True
                assert first.json()["job"]["status"] == "queued"
                jobs = await console.jobs_of(console.own)
                assert [(job["kind"], job["schedule_id"], job["message"]) for job in jobs] == [
                    ("reminder", schedule_id, "Water the plants")]
                after = (await api.get(f"{ME}/schedules/{schedule_id}")).json()["next_run_at"]
                assert after == before

                # A second run-now in the same minute is the same job: no way to spam a device.
                again = await api.post(f"{ME}/schedules/{schedule_id}/run-now")
                assert again.status_code == 200
                assert len(await console.jobs_of(console.own)) == 1
                assert (await api.get(f"{ME}/schedules/{schedule_id}")).json()["next_run_at"] == before
    asyncio.run(exercise())


@requires_database
def test_a_viewer_is_refused_another_person():
    async def exercise():
        async with Console() as console:
            schedule = await theirs(console)
            async with console.signed_in() as api:
                for path in ("profile", "preferences", "memories", "channels", "activity", "history", "jobs",
                             "schedules", "watches", "packages"):
                    refused = await api.get(f"{ME}/{path}", params={"person": console.other})
                    assert refused.status_code == 403, path
                    assert "Me fixture" not in refused.text
                parsed = await api.get(f"{ME}/parse-when",
                                       params={"person": console.other, "text": "tomorrow"})
                assert parsed.status_code == 403
                assert (await api.patch(f"{ME}/schedules/{schedule.id}",
                                       json={"message": "Mine now"})).status_code == 404
                for call in (
                    api.get(f"{ME}/schedules/{schedule.id}"),
                    api.delete(f"{ME}/schedules/{schedule.id}"),
                    api.post(f"{ME}/schedules/{schedule.id}/pause"),
                    api.post(f"{ME}/schedules/{schedule.id}/resume"),
                    api.post(f"{ME}/schedules/{schedule.id}/run-now"),
                ):
                    assert (await call).status_code == 404
                assert await console.jobs_of(console.other) == []
                assert (await console.schedule_rows())[0]["message"] == "Their reminder"
                # Their own key is theirs to name.
                assert (await api.get(f"{ME}/profile", params={"person": console.own})).status_code == 200
    asyncio.run(exercise())


@requires_database
def test_an_admin_acts_for_the_person_they_name():
    async def exercise():
        async with Console() as console:
            async with console.signed_in(console.stray, role="admin") as api:
                # An administrator is a person too: without ?person= they need a link.
                assert (await api.get(f"{ME}/profile")).status_code == 404
                profile = await api.get(f"{ME}/profile", params={"person": console.other})
                assert profile.status_code == 200, profile.text
                assert profile.json()["key"] == console.other
                created = await api.post(f"{ME}/schedules", params={"person": console.other}, json={
                    "message": "Their reminder from the console", "when": "tomorrow at 08:00",
                })
                assert created.status_code == 201, created.text
                stored = await console.schedule_rows()
                assert [row["person_key"] for row in stored] == [console.other]
                listed = await api.get(f"{ME}/schedules", params={"person": console.other})
                assert [row["id"] for row in listed.json()] == [created.json()["id"]]
                assert (await api.get(f"{ME}/schedules", params={"person": console.own})).json() == []
                assert (await api.get(f"{ME}/profile", params={"person": "nobody-here"})).status_code == 404
                assert (await api.get(f"{ME}/profile", params={"person": "household"})).status_code == 404
    asyncio.run(exercise())


@requires_database
def test_a_viewer_keeps_their_own_parcels_and_never_another_persons():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                created = await api.post(f"{ME}/packages", json={"number": "RR123456789DK"})
                assert created.status_code == 201, created.text
                parcel = created.json()
                assert (parcel["carrier"], parcel["number"], parcel["source"]) == (
                    "PostNord", "RR123456789DK", "console")
                assert parcel["url"] == (
                    "https://www.postnord.dk/track-and-trace/?shipmentId=RR123456789DK")
                assert (parcel["status"], parcel["label"], parcel["last_event"]) == (
                    "unknown", None, None)
                assert (parcel["eta"], parcel["delivered_at"]) == (None, None)

                # The same parcel asked for twice is the row that is already there.
                again = await api.post(f"{ME}/packages", json={"number": "rr 123456789 dk"})
                assert again.status_code == 200, again.text
                assert again.json()["id"] == parcel["id"]
                assert [row["id"] for row in (await api.get(f"{ME}/packages")).json()] == [
                    parcel["id"]]

                # A length two carriers share takes the one the person names, and a number
                # no carrier owns is refused rather than kept as a parcel nobody can check.
                named = await api.post(f"{ME}/packages", json={
                    "number": "1234567890", "carrier": "DHL", "label": "The shoes",
                })
                assert named.status_code == 201, named.text
                assert (named.json()["carrier"], named.json()["label"]) == ("DHL", "The shoes")
                for refused in ({"number": "123456789"}, {"number": "1234567890"},
                                {"number": "12345678", "carrier": "Pigeon Post"}):
                    assert (await api.post(f"{ME}/packages", json=refused)).status_code == 422, refused

                assert (await api.get(f"{ME}/packages/{parcel['id']}")).json()["number"] == (
                    "RR123456789DK")
                changed = await api.patch(f"{ME}/packages/{named.json()['id']}", json={
                    "label": "The running shoes", "status": "out_for_delivery",
                })
                assert changed.status_code == 200, changed.text
                assert (changed.json()["label"], changed.json()["status"]) == (
                    "The running shoes", "out_for_delivery")
                assert (await api.patch(f"{ME}/packages/{named.json()['id']}",
                                        json={})).status_code == 200

                # Another person's parcel is not this viewer's to read, change or forget.
                withheld = await PackageStore(console.engine).create(NewPackage(
                    person_key=console.other, carrier="Bring", number="370412345678",
                    source="console",
                ))
                assert [row["id"] for row in (await api.get(f"{ME}/packages")).json()] == [
                    named.json()["id"], parcel["id"]]
                for call in (api.get(f"{ME}/packages/{withheld.id}"),
                             api.patch(f"{ME}/packages/{withheld.id}", json={"label": "Mine now"}),
                             api.delete(f"{ME}/packages/{withheld.id}")):
                    assert (await call).status_code == 404
                assert (await api.get(f"{ME}/packages",
                                      params={"person": console.other})).status_code == 403
                assert (await api.get(f"{ME}/packages/{withheld.id}")).status_code == 404

                assert (await api.delete(f"{ME}/packages/{parcel['id']}")).status_code == 204
                assert (await api.get(f"{ME}/packages/{parcel['id']}")).status_code == 404
                assert (await api.delete(f"{ME}/packages/{parcel['id']}")).status_code == 404
                assert [row["id"] for row in (await api.get(f"{ME}/packages")).json()] == [
                    named.json()["id"]]

            async with console.signed_in(console.stray, role="admin") as admin:
                theirs = await admin.get(f"{ME}/packages", params={"person": console.other})
                assert [row["id"] for row in theirs.json()] == [withheld.id]
                mine = await admin.get(f"{ME}/packages", params={"person": console.own})
                assert [row["id"] for row in mine.json()] == [named.json()["id"]]
    asyncio.run(exercise())


@requires_database
def test_parse_when_answers_in_the_persons_timezone():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                before = datetime.now(timezone.utc).astimezone(COPENHAGEN)
                parsed = await api.get(f"{ME}/parse-when", params={"text": "tomorrow morning"})
                assert parsed.status_code == 200, parsed.text
                assert parsed.json()["echo"] == "tomorrow at 08:00"
                assert parsed.json()["timezone"] == "Europe/Copenhagen"
                at = datetime.fromisoformat(parsed.json()["at"]).astimezone(COPENHAGEN)
                assert (at.hour, at.minute) == (8, 0)
                assert at.date() == before.date() + timedelta(days=1)
                assert (await api.get(f"{ME}/parse-when", params={"text": "no idea"})).status_code == 422
    asyncio.run(exercise())


@requires_database
def test_an_unlinked_account_is_told_to_ask_an_administrator():
    async def exercise():
        async with Console() as console:
            async with console.signed_in(console.stray) as api:
                for path in ("profile", "preferences", "memories", "channels", "schedules", "activity", "history",
                             "jobs", "watches"):
                    refused = await api.get(f"{ME}/{path}")
                    assert refused.status_code == 404, path
                    assert "ask an administrator to link your account" in refused.json()["detail"].lower()
                assert (await api.get(f"{ME}/profile", params={"person": console.own})).status_code == 404
                assert (await api.get(f"{ME}/parse-when", params={"text": "tomorrow"})).status_code == 404
    asyncio.run(exercise())


@requires_database
def test_no_secret_is_selectable_here():
    async def exercise():
        async with Console() as console:
            await api_seed(console)
            async with console.signed_in() as api:
                payloads = []
                for path in ("profile", "preferences", "memories", "channels", "activity", "history", "jobs",
                             "schedules", "watches", "packages"):
                    response = await api.get(f"{ME}/{path}")
                    assert response.status_code == 200, path
                    payloads.append(response.json())
                payloads.append((await api.get(f"{ME}/parse-when",
                                               params={"text": "tomorrow"})).json())
            async with console.signed_in(console.stray, role="admin") as api:
                response = await api.get(f"{ME}/profile", params={"person": console.own})
                assert response.status_code == 200
                payloads.append(response.json())
            for payload in payloads:
                for key in keys_in(payload):
                    assert not any(word in key.lower() for word in SECRET_WORDS), key
                assert API_KEY not in str(payload)
    asyncio.run(exercise())


@requires_database
def test_a_viewer_keeps_standing_tasks_of_their_own():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                created = await api.post(f"{ME}/watches", json={"instruction": QWEN})
                assert created.status_code == 201, created.text
                body = created.json()
                assert (body["status"], body["condition"]) == ("active", "change")
                assert (body["tools"], body["rrule"]) == (["web_search", "web.fetch"], DEFAULT_RULE)
                assert (body["repeats"], body["enabled"]) == ("every day at 09:00", True)
                assert body["instruction"] == QWEN and body["title"] == QWEN[:80]
                assert body["match_hint"] is None and body["runs"] == 0
                first = datetime.fromisoformat(body["next_run_at"]).astimezone(COPENHAGEN)
                assert (first.hour, first.minute, first.second) == (9, 0, 0)
                watch_id, schedule_id = body["id"], body["schedule_id"]
                stored = await console.schedule_rows()
                assert [(row["person_key"], row["kind"], row["created_by"]) for row in stored] == [
                    (console.own, "automation", "console")]

                listed = await api.get(f"{ME}/watches")
                assert listed.status_code == 200, listed.text
                assert [row["id"] for row in listed.json()] == [watch_id]
                assert listed.json()[0]["next_run_at"] == body["next_run_at"]
                assert listed.json()[0]["enabled"] is True

                changed = await api.patch(f"{ME}/watches/{watch_id}", json={
                    "instruction": "Check the Qwen4 release page",
                    "tools": ["hf.search_models", "web.fetch"], "condition": "match",
                    "match_hint": "27B",
                })
                assert changed.status_code == 200, changed.text
                assert changed.json()["instruction"] == "Check the Qwen4 release page"
                assert changed.json()["title"] == "Check the Qwen4 release page"
                assert changed.json()["tools"] == ["hf.search_models", "web.fetch"]
                assert (changed.json()["condition"], changed.json()["match_hint"]) == ("match", "27B")
                cleared = await api.patch(f"{ME}/watches/{watch_id}", json={"match_hint": None})
                assert cleared.status_code == 200, cleared.text
                assert cleared.json()["match_hint"] is None

                paused = await api.patch(f"{ME}/watches/{watch_id}", json={"status": "paused"})
                assert paused.status_code == 200, paused.text
                assert (paused.json()["status"], paused.json()["enabled"]) == ("paused", False)
                resumed = await api.patch(f"{ME}/watches/{watch_id}", json={"status": "active"})
                assert (resumed.json()["status"], resumed.json()["enabled"]) == ("active", True)
                finished = await api.patch(f"{ME}/watches/{watch_id}", json={"status": "done"})
                assert (finished.json()["status"], finished.json()["enabled"]) == ("done", False)
                assert (await api.patch(f"{ME}/watches/{watch_id}", json={
                    "status": "active"})).json()["enabled"] is True

                # The history of a watch is what the worker recorded, newest first.
                store = WatchStore(console.engine)
                started = datetime.now(timezone.utc) - timedelta(minutes=5)
                await store.record_run(watch_id, outcome="success", summary="Not released yet.",
                                       changed=False, duration_ms=1200.0, started_at=started)
                await store.record_run(watch_id, outcome="success", summary="Qwen4 27B is out.",
                                       changed=True, duration_ms=800.0)
                runs = await api.get(f"{ME}/watches/{watch_id}/runs")
                assert runs.status_code == 200, runs.text
                assert [(run["outcome"], run["summary"], run["changed"]) for run in runs.json()] == [
                    ("success", "Qwen4 27B is out.", True),
                    ("success", "Not released yet.", False)]
                assert runs.json()[1]["started_at"] == started.astimezone(COPENHAGEN).isoformat()
                assert runs.json()[1]["duration_ms"] == 1200.0
                counted = (await api.get(f"{ME}/watches")).json()[0]
                assert (counted["runs"], counted["last_result"]) == (2, "Qwen4 27B is out.")

                # Running it now brings the schedule forward without touching its rule.
                now = datetime.now(timezone.utc)
                due = await api.post(f"{ME}/watches/{watch_id}/run-now")
                assert due.status_code == 200, due.text
                assert (due.json()["watch_id"], due.json()["schedule_id"]) == (watch_id, schedule_id)
                assert due.json()["enabled"] is True
                assert abs((datetime.fromisoformat(due.json()["next_run_at"]) - now).total_seconds()) < 60
                assert (await api.get(f"{ME}/watches")).json()[0]["rrule"] == DEFAULT_RULE

                assert (await api.delete(f"{ME}/watches/{watch_id}")).status_code == 204
                assert await console.schedule_rows() == []
                async with console.engine.connect() as connection:
                    assert await connection.scalar(text(
                        "SELECT count(*) FROM watches WHERE person_key = :key"),
                        {"key": console.own}) == 0
                    assert await connection.scalar(text(
                        "SELECT count(*) FROM watch_runs WHERE watch_id = :id"),
                        {"id": watch_id}) == 0
                    assert await connection.scalar(text(
                        "SELECT status FROM automations WHERE id = :id"),
                        {"id": watch_id}) == "done"
                assert (await api.get(f"{ME}/watches/{watch_id}/runs")).status_code == 404
    asyncio.run(exercise())


@requires_database
def test_a_viewer_keeps_a_mail_watch_that_reads_their_own_mailbox():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                created = await api.post(f"{ME}/watches", json={"instruction": EMAIL})
                assert created.status_code == 201, created.text
                body = created.json()
                assert body["tools"] == ["mail.search", "mail.read"]
                assert (body["rrule"], body["repeats"]) == (MAIL_RULE, "every 15 minutes")
                assert body["condition"] == "change"
                first = datetime.fromisoformat(body["next_run_at"])
                assert first.second == 0
                # Every fifteen minutes from the minute it was made, never on the moment.
                assert datetime.now(timezone.utc) < first <= (datetime.now(timezone.utc)
                                                              + timedelta(minutes=16))
                # A tools list the person names themselves is still exactly what is kept.
                named = await api.post(f"{ME}/watches", json={
                    "instruction": EMAIL, "tools": ["web_search", "web.fetch"],
                })
                assert named.status_code == 201, named.text
                assert named.json()["tools"] == ["web_search", "web.fetch"]
                # The mailbox tools cannot be named by hand, so the server binds the pair.
                refused = await api.post(f"{ME}/watches", json={
                    "instruction": EMAIL, "tools": ["mail.read"],
                })
                assert refused.status_code == 422, refused.text
    asyncio.run(exercise())


@requires_database
def test_standing_task_timing_and_tools_are_checked():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                every = await api.post(f"{ME}/watches", json={
                    "instruction": QWEN, "every": "every 6 hours", "until": "2026-12-31T09:00",
                })
                assert every.status_code == 201, every.text
                assert every.json()["rrule"] == "FREQ=HOURLY;INTERVAL=6"
                assert every.json()["repeats"] == "every 6 hours"
                assert every.json()["until"] == "2026-12-31T09:00:00+01:00"
                spoken = await api.post(f"{ME}/watches", json={
                    "instruction": QWEN, "every": "every Thursday morning",
                })
                assert spoken.json()["rrule"] == "FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0"
                unreadable = await api.post(f"{ME}/watches", json={
                    "instruction": QWEN, "every": "every blue moon",
                })
                assert unreadable.status_code == 422, unreadable.text
                nonsense = await api.post(f"{ME}/watches", json={
                    "instruction": QWEN, "until": "some day",
                })
                assert nonsense.status_code == 422
                assert (await api.post(f"{ME}/watches", json={
                    "instruction": QWEN, "condition": "sometimes"})).status_code == 422

                # A tool a standing task could not use is refused, and eight is the cap.
                unknown = await api.post(f"{ME}/watches", json={
                    "instruction": QWEN, "tools": ["web_search", "mail.search"],
                })
                assert unknown.status_code == 422, unknown.text
                assert "mail.search" in unknown.json()["detail"]
                too_many = await api.post(f"{ME}/watches", json={
                    "instruction": QWEN, "tools": [f"hf.search_models{i}" for i in range(9)],
                })
                assert too_many.status_code == 422
                chosen = await api.post(f"{ME}/watches", json={
                    "instruction": QWEN, "tools": ["hf.search_models", "web.fetch", "hf.search_models"],
                })
                assert chosen.status_code == 201, chosen.text
                assert chosen.json()["tools"] == ["hf.search_models", "web.fetch"]

                # A known tool list can be changed later, and checked the same way again.
                refused = await api.patch(f"{ME}/watches/{chosen.json()['id']}", json={
                    "tools": ["nothing.here"],
                })
                assert refused.status_code == 422
                assert (await api.get(f"{ME}/watches")).json()[0]["tools"] == [
                    "hf.search_models", "web.fetch"]
    asyncio.run(exercise())


@requires_database
def test_a_viewer_is_refused_another_persons_watch():
    async def exercise():
        async with Console() as console:
            watch = await their_watch(console)
            async with console.signed_in() as api:
                assert (await api.get(f"{ME}/watches")).json() == []
                assert (await api.get(f"{ME}/watches",
                                      params={"person": console.other})).status_code == 403
                for call in (
                    api.patch(f"{ME}/watches/{watch.id}", json={"instruction": "Mine now"}),
                    api.delete(f"{ME}/watches/{watch.id}"),
                    api.post(f"{ME}/watches/{watch.id}/run-now"),
                    api.get(f"{ME}/watches/{watch.id}/runs"),
                ):
                    assert (await call).status_code == 404
                async with console.engine.connect() as connection:
                    assert await connection.scalar(text(
                        "SELECT instruction FROM automations WHERE id = :id"),
                        {"id": watch.id}) == QWEN
                    assert await connection.scalar(text(
                        "SELECT status FROM automations WHERE id = :id"), {"id": watch.id}) == "active"

            # An administrator may act for the person they name, and only for them.
            async with console.signed_in(console.stray, role="admin") as api:
                listed = await api.get(f"{ME}/watches", params={"person": console.other})
                assert listed.status_code == 200, listed.text
                assert [row["id"] for row in listed.json()] == [watch.id]
                created = await api.post(f"{ME}/watches", params={"person": console.other}, json={
                    "instruction": "Their standing task",
                })
                assert created.status_code == 201, created.text
                assert created.json()["status"] == "active"
                assert (await api.get(f"{ME}/watches", params={"person": console.own})).json() == []
                assert (await api.post(f"{ME}/watches", json={
                    "instruction": "Nobody's task"})).status_code == 404
    asyncio.run(exercise())


async def api_seed(console):
    """Give the payloads something to hold, so an empty answer cannot hide a leak."""
    async with console.signed_in() as api:
        await api.post(f"{ME}/memories", json={"category": "fact", "content": "A private fact"})
        await api.post(f"{ME}/schedules", json={"message": "A reminder", "when": "tomorrow at 08:00"})
        await api.post(f"{ME}/watches", json={"instruction": "Check the release page"})
        await console.turn_for(console.own)


@requires_database
def test_a_person_picks_who_answers_them():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                listed = (await api.get(f"{ME}/assistant")).json()
                ids = [option["id"] for option in listed["options"]]
                assert listed["choice"] == "biflok"
                assert ids[0] == "biflok" and {"mycroft", "bob", "archer"} <= set(ids)

                saved = await api.put(f"{ME}/assistant", json={"choice": "bob"})
                assert saved.status_code == 200, saved.text
                assert (await api.get(f"{ME}/assistant")).json()["choice"] == "bob"
                # A profile that is not one of the offered ones is refused, not stored.
                assert (await api.put(f"{ME}/assistant", json={"choice": "nobody"})).status_code == 404
                assert (await api.get(f"{ME}/assistant")).json()["choice"] == "bob"
                # The pick is the person's, so a viewer cannot set somebody else's.
                assert (await api.put(f"{ME}/assistant", params={"person": console.other},
                                      json={"choice": "archer"})).status_code == 403
                assert (await api.get(f"{ME}/assistant", params={"person": console.other})).status_code == 403

            # An administrator may pick for another person, and only they change.
            async with console.signed_in(console.stray, role="admin") as api:
                assert (await api.put(f"{ME}/assistant", params={"person": console.other},
                                      json={"choice": "archer"})).status_code == 200
                assert (await api.get(f"{ME}/assistant", params={"person": console.other})).json()["choice"] == "archer"
                assert (await api.get(f"{ME}/assistant", params={"person": console.own})).json()["choice"] == "bob"
    asyncio.run(exercise())


@requires_database
def test_chat_answers_as_the_chosen_character_with_their_preferences_on_top():
    async def exercise():
        async with Console() as console:
            console.app.state.client = None
            async with console.signed_in() as api:
                assert (await api.put(f"{ME}/assistant", json={"choice": "bob"})).status_code == 200
                rule = await api.post(f"{ME}/rules", json={"kind": "style", "text": "Keep it to one short line."})
                assert rule.status_code == 201, rule.text

                prompts = []

                async def stream(client, settings, messages, record, *, deadline=None):
                    prompts.append((messages[0]["content"], messages[-1]["content"]))
                    yield "Evening."

                async def answer(client, settings, messages, record, *, deadline=None):
                    prompts.append((messages[0]["content"], messages[-1]["content"]))
                    return "Evening."

                with patch("biflok.conversation.stream_answer", stream), \
                        patch("biflok.conversation.answer", answer), \
                        patch("biflok.conversation.home_control.reply", return_value=None):
                    response = await api.post(f"{ME}/chat", json={"text": "Good evening"},
                                              headers={"Accept": "text/event-stream"})
                    assert response.status_code == 200, response.text
                    assert "Evening." in response.text and "event: done" in response.text

                system, user = prompts[0]
                # The character speaks, and the person's own style arrives after it with the
                # instruction that it outranks the part being played.
                assert system.startswith("You are Bob:")
                assert "Keep it to one short line." in user
                assert "more important than the part being played" in user

                # The same choice follows the person to Home Assistant, whose turns name no profile.
                prompts.clear()
                async with console.engine.begin() as connection:
                    await connection.execute(text("""
                        INSERT INTO person_identities (person_key, kind, value, trust)
                        VALUES (:key, 'speaker_id', :tag, 'recognized')
                    """), {"key": console.own, "tag": f"voice-{uuid4().hex[:8]}"})
                    tag = await connection.scalar(text(
                        "SELECT value FROM person_identities WHERE person_key = :key AND kind = 'speaker_id'"),
                        {"key": console.own})
                with patch("biflok.conversation.answer", answer), \
                        patch("biflok.conversation.home_control.reply", return_value=None):
                    ha = await api.post("/v1/converse", json={
                        "text": "Good evening", "speaker": {"status": "recognized", "id": tag},
                    }, headers={"Authorization": f"Bearer {API_KEY}"})
                    assert ha.status_code == 200, ha.text
                assert prompts[0][0].startswith("You are Bob:")

                # The default assistant is a choice too: the deployment's own prompt returns.
                assert (await api.put(f"{ME}/assistant", json={"choice": "biflok"})).status_code == 200
                prompts.clear()
                with patch("biflok.conversation.answer", answer), \
                        patch("biflok.conversation.home_control.reply", return_value=None):
                    await api.post("/v1/converse", json={
                        "text": "Good evening", "speaker": {"status": "recognized", "id": tag},
                    }, headers={"Authorization": f"Bearer {API_KEY}"})
                assert not prompts[0][0].startswith("You are Bob:")
    asyncio.run(exercise())


@requires_database
def test_an_unlinked_account_cannot_chat_as_somebody():
    async def exercise():
        async with Console() as console:
            async with console.signed_in(console.stray) as api:
                response = await api.post(f"{ME}/chat", json={"text": "Hello"},
                                          headers={"Accept": "text/event-stream"})
                assert response.status_code == 404, response.text
                assert "not linked" in response.json()["detail"]
    asyncio.run(exercise())


@requires_database
def test_a_person_adds_push_channels_and_the_test_needs_their_account():
    async def exercise():
        async with Console() as console:
            console.app.state.secret_box = SecretBox(Fernet.generate_key().decode())
            async with console.signed_in() as api:
                channels = (await api.get(f"{ME}/channels")).json()
                # A push channel is the person's own, like a Matrix room: no administrator needed.
                saved = await api.put(f"{ME}/channels", json={
                    "updated_at": channels["updated_at"],
                    "channels": [
                        {"kind": "ntfy", "target": "household-hugo", "priority": 1, "enabled": True},
                        {"kind": "gotify", "target": "phone", "priority": 2, "enabled": True},
                    ],
                })
                assert saved.status_code == 200, saved.text
                assert [(row["kind"], row["target"]) for row in saved.json()["channels"]] == [
                    ("ntfy", "household-hugo"), ("gotify", "phone")]
                # Only a topic Ntfy could serve is accepted, so a stray one cannot become a path.
                bad = await api.put(f"{ME}/channels", json={
                    "updated_at": saved.json()["updated_at"],
                    "channels": [{"kind": "ntfy", "target": "household/../elsewhere", "priority": 1,
                                  "enabled": True}],
                })
                assert bad.status_code == 422, bad.text

                await save_notifications(console.engine, "me-api-fixture",
                                         NotificationSettings(enabled=True))
                try:
                    missing = await api.post(f"{ME}/channels/test",
                                             json={"kind": "ntfy", "target": "household-hugo"})
                    assert missing.status_code == 409, missing.text
                    assert "account" in missing.json()["detail"]
                    account = await api.post(f"{ME}/accounts", json={
                        "kind": "ntfy", "label": "Push", "config": {"url": "https://ntfy.test"},
                    })
                    assert account.status_code == 201, account.text
                    with patch("biflok.people_api.send_ntfy", return_value=("sent", None)) as sent:
                        tested = await api.post(f"{ME}/channels/test",
                                                json={"kind": "ntfy", "target": "household-hugo"})
                    assert tested.status_code == 200, tested.text
                    assert sent.call_args.args[:3] == ("https://ntfy.test", None, "household-hugo")
                finally:
                    async with console.engine.begin() as connection:
                        await connection.execute(text("DELETE FROM settings WHERE key = 'notifications'"))
    asyncio.run(exercise())


def test_matrix_channel_test_only_uses_saved_enabled_destinations():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import HTTPException

    from biflok.notify import Delivery

    async def exercise():
        connection = SimpleNamespace(scalar=AsyncMock(side_effect=lambda _, params:
                                                      params["target"] if params["target"] in saved else None))

        @asynccontextmanager
        async def connect():
            yield connection

        dm, room = "@hugo:matrix.test", "!household:matrix.test"
        saved = {dm, room}
        state = SimpleNamespace(db=SimpleNamespace(connect=connect), secret_box=SecretBox(None))
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        user = {"username": "hugo", "role": "viewer"}
        with (
            patch("biflok.people_api.require_person_access", new_callable=AsyncMock) as access,
            patch("biflok.people_api.read_notifications", new_callable=AsyncMock,
                  return_value=NotificationSettings(enabled=True)),
            patch("biflok.people_api.matrix_account", new_callable=AsyncMock,
                  return_value=("https://matrix.test", "fixture-key")) as account,
            patch("biflok.people_api.send_matrix", new_callable=AsyncMock,
                  return_value=Delivery("sent")) as send_room,
            patch("biflok.people_api.send_matrix_dm", new_callable=AsyncMock,
                  return_value=("sent", None)) as send_dm,
        ):
            async def test(target):
                return await people_api.test_person_channel(
                    "hugo", people_api.ChannelTest(kind="matrix", target=target), request, user,
                )

            with pytest.raises(HTTPException) as missing:
                await test("@unsaved:matrix.test")
            assert missing.value.status_code == 404
            send_dm.assert_not_awaited()
            send_room.assert_not_awaited()

            assert await test(dm) == {"status": "sent"}
            assert await test(room) == {"status": "sent"}
            access.assert_awaited_with(connection, "hugo", user)
            account.assert_awaited_once_with(state.db, state.secret_box, "hugo")
            assert send_dm.await_args.args[2] == dm
            assert send_room.await_args.args[:3] == ("https://matrix.test", "fixture-key", room)
            first, second = send_dm.await_args.args[3], send_room.await_args.args[3]
            assert first.startswith("test-") and second.startswith("test-") and first != second

            send_dm.return_value = ("skipped", "Sign in to the Matrix bot first.")
            with pytest.raises(HTTPException) as disabled:
                await test(dm)
            assert disabled.value.status_code == 409

    asyncio.run(exercise())


@requires_database
def test_chat_history_shows_recognised_voice_turns_and_only_the_persons_own_thread():
    async def exercise():
        async with Console() as console:
            own_thread = f"p:{console.own}:mycroft"
            await console.spoke(console.own, own_thread, "Typed earlier", minutes_ago=10)
            await console.spoke(console.own, own_thread, "Turn on the office lamp", channel="voice",
                                minutes_ago=5)
            # A voice turn nobody recognised stays in the satellite's thread, never in the chat.
            await console.spoke(console.own, "s:office", "Unrecognised words", channel="voice")
            await console.spoke(console.other, f"p:{console.other}:mycroft", "Somebody else's turn")
            async with console.signed_in() as api:
                response = await api.get(f"{ME}/chat/history")
                assert response.status_code == 200, response.text
                body = response.json()
                assert [(m["role"], m["channel"], m["content"]) for m in body["messages"]] == [
                    ("user", "console", "Typed earlier"), ("assistant", "console", "Fixture reply"),
                    ("user", "voice", "Turn on the office lamp"), ("assistant", "voice", "Fixture reply"),
                ]
                assert body["next_before"] is None
                page = (await api.get(f"{ME}/chat/history", params={"limit": 1})).json()
                assert [m["content"] for m in page["messages"]] == ["Turn on the office lamp", "Fixture reply"]
                older = (await api.get(f"{ME}/chat/history",
                                       params={"limit": 1, "before": page["next_before"]})).json()
                assert [m["content"] for m in older["messages"]] == ["Typed earlier", "Fixture reply"]
            async with console.signed_in(console.stray) as api:
                assert (await api.get(f"{ME}/chat/history")).status_code == 404
    asyncio.run(exercise())
