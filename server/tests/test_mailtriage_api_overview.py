"""The mail-triage overview route (MT-20, 05 §5.1) against the disposable database.

Every check goes through the real FastAPI app with the console's ``session_user`` dependency
overridden, the way ``test_mailtriage_api_profiles.py`` signs a person in. Items are seeded with
:func:`biflok.mailtriage.store.insert_new` and then moved to their final state, so the counts
the route answers are exactly what the store reads back. The timeline is bucketed in the
household's saved locale time zone (``settings.locale``); the zone test saves its own so the
rest of the suite is unaffected.

The checks that touch the database skip unless ``POSTGRES_DB=biflok_tool_test``.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, locale_settings
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.mailtriage import store
from biflok.mailtriage.models import ProfileCreate
from biflok.settings_store import SecretBox, write_settings_row

BASE = "/admin/api/mail-triage"
SECRET = "app-password-should-never-leak"
SECRET_WORDS = ("secret", "password", "encrypted", "credential", "private_key", "token")
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


def keys_in(payload):
    if isinstance(payload, dict):
        for key, value in payload.items():
            yield key
            yield from keys_in(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from keys_in(item)


def assert_no_secret(payload):
    assert SECRET not in str(payload)
    for key in keys_in(payload):
        assert not any(word in str(key).lower() for word in SECRET_WORDS), key


async def set_locale(engine, zone: str) -> None:
    """Save the household time zone the way the settings screen does."""
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('locale'))"))
        await write_settings_row(connection, "test", "locale", "locale", {
            "region": "en-DK", "timezone": zone, "clock": "24h", "units": "metric",
            "temperature": "celsius", "week_start": "monday"})


async def clear_locale(engine) -> None:
    """Drop any saved locale so the household default (Europe/Copenhagen) applies again."""
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM settings WHERE key = 'locale'"))
    locale_settings._cache = None


class Overview:
    """The console over the disposable database: two people and one profile each."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="overview-fixture-key", primary=Backend(url="http://model.test/v1", model="fixture"))
        self.app.state.secret_box = SecretBox(Fernet.generate_key().decode())
        self.people = [f"mailtriage-overview-{uuid4().hex[:8]}" for _ in range(2)]
        self.usernames = [f"mailtriage-overview-user-{uuid4().hex[:8]}" for _ in range(3)]
        self.profiles = {}

    @property
    def own(self):
        return self.people[0]

    @property
    def other(self):
        return self.people[1]

    async def __aenter__(self):
        await clear_locale(self.engine)
        self.accounts = {}
        # A crashed earlier run can leave rows behind; the prefix is unique to this module
        # (the profiles suite names its people the same way, so the shared prefix is reused).
        await self._remove_leftovers()
        async with self.engine.begin() as connection:
            for key, username in zip(self.people, self.usernames):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:key, 'Overview fixture', 'adult', 'Europe/Copenhagen')"), {"key": key})
                await connection.execute(text(
                    "INSERT INTO person_identities (person_key, kind, value, trust) "
                    "VALUES (:key, 'console_user', :username, 'verified')"),
                    {"key": key, "username": username})
                # A profile needs the person's own IMAP account (02 §2.1).
                self.accounts[key] = await connection.scalar(text("""
                    INSERT INTO person_accounts (person_key, kind, label, enabled, config, secret)
                    VALUES (:person, 'imap', 'Fixture mail', true, CAST(:config AS jsonb), :secret)
                    RETURNING id
                """), {"person": key, "secret": self.app.state.secret_box.encrypt(SECRET),
                       "config": '{"host": "imap.example", "username": "me@example"}'})
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:key, 'console_user', :username, 'verified')"),
                {"key": self.own, "username": self.usernames[2]})
        for person, name in zip(self.people, ("Personal mail", "Theirs")):
            profile = await store.create_profile(
                self.engine, person, ProfileCreate(account_id=self.accounts[person], name=name),
                created_by="tester")
            self.profiles[person] = profile.id
        return self

    async def __aexit__(self, *_):
        await self._remove_leftovers()
        await self.engine.dispose()

    async def _remove_leftovers(self):
        """Delete the fixture people (and their cascaded profiles), named by this module."""
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE :prefix"), {"prefix": "mailtriage-overview-%"})

    async def item(self, profile_id: int, uid: int, *, at: datetime | None = None, **values) -> int:
        """One seeded item, moved to its final columns; ``at`` sets ``created_at``."""
        item_id = await store.insert_new(self.engine, profile_id, 1000, uid, {
            "subject": f"Seeded subject {uid}", "from_addr": values.pop("from_addr", f"sender{uid}@example.com")})
        assert item_id is not None
        if at is not None:
            values["created_at"] = at
        if values:
            assignments = ", ".join(f"{key} = :{key}" for key in values)
            async with self.engine.begin() as connection:
                await connection.execute(text(
                    f"UPDATE mail_triage_items SET {assignments} WHERE id = :id"),
                    {**values, "id": item_id})
        return item_id

    def signed_in(self, username=None, role="viewer"):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.usernames[0] if username is None else username, "role": role,
        }
        return self

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                 base_url="http://console.test")

    def create(self, username, role="viewer"):
        return self.signed_in(username, role)


async def _get(console: Overview, *, username=None, role="viewer", **params):
    console.signed_in(username, role)
    try:
        async with console.client() as api:
            return await api.get(f"{BASE}/overview", params=params)
    finally:
        console.app.dependency_overrides.clear()


HOUSE_ZONE = ZoneInfo("Europe/Copenhagen")


def buckets_of(timeline) -> dict:
    """The timeline as ``{label: (important, not_important)}``, summing rows sharing a label.

    Grouping matters for the 24h view, whose hourly bucket can straddle the wall-clock hour
    (a ``created_at`` slightly in the future lands in the next hour), so two rows may share a
    label. For the daily view each label is unique and the sum is the same as the row.
    """
    totals: dict[str, list[int]] = {}
    for bucket in timeline:
        pair = totals.setdefault(bucket["bucket"], [0, 0])
        pair[0] += bucket["important"]
        pair[1] += bucket["not_important"]
    return {label: tuple(pair) for label, pair in totals.items()}


@requires_database
def test_overview_counts_buckets_senders_and_attention_match_the_fixtures():
    async def exercise():
        async with Overview() as console:
            mine = console.profiles[console.own]
            # The reference hour is seeded two hours back, not "now", so every bucket label is
            # derived from the stored timestamps (in the household zone) and the assertion holds
            # at any wall-clock time and in both DST states. The recent batch sits at reference
            # + 30 min (a quarter to half past the hour), and the older row is more than a day
            # before it, so it falls on a strictly earlier local day and outside the 24h window
            # but inside 7d.
            reference = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
            recent = reference + timedelta(minutes=30)
            older = recent - timedelta(hours=26)
            local = HOUSE_ZONE
            recent_day = recent.astimezone(local).date()
            older_day = older.astimezone(local).date()
            assert older_day < recent_day
            assert recent - older > timedelta(hours=24)
            rows = {
                1: {"at": recent, "state": "done", "important": True, "action": "notified",
                    "category": "security", "latency_ms": 1000, "from_addr": "bank@example.com"},
                2: {"at": recent, "state": "done", "important": False, "action": "marked_read",
                    "category": "marketing", "latency_ms": 3000, "from_addr": "shop@example.com"},
                3: {"at": recent, "state": "done", "important": True, "upgraded": True,
                    "action": "notified", "category": "security", "latency_ms": 2000,
                    "from_addr": "bank@example.com"},
                4: {"at": recent, "state": "deferred", "category": "newsletter",
                    "from_addr": "news@example.com"},
                5: {"at": recent, "state": "skipped", "from_addr": "news@example.com"},
                6: {"at": recent, "state": "done", "important": True, "action": "notified_failed",
                    "category": "security", "from_addr": "bank@example.com"},
                7: {"at": older, "state": "done", "important": False, "action": "marked_read",
                    "category": "marketing", "from_addr": "old@example.com"},
            }
            ids = {}
            for uid, values in rows.items():
                ids[uid] = await console.item(mine, uid, **values)
            await store.add_correction(console.engine, ids[2], "important", None)

            body = (await _get(console, range="24h")).json()
            assert body["range"] == "24h"
            assert [p["id"] for p in body["profiles"]] == [mine]
            profile = body["profiles"][0]
            assert profile["name"] == "Personal mail"
            assert profile["mailbox"] == "me@example / INBOX"
            assert profile["dry_run"] is True
            assert profile["status"] == "dry_run"
            assert {row["id"] for row in body["profiles"]} == {mine}
            totals = body["totals"]
            assert (totals["handled"], totals["important"], totals["not_important"],
                    totals["upgraded"]) == (4, 3, 1, 1)
            assert (totals["deferred"], totals["skipped"], totals["alert_failed"]) == (1, 1, 1)
            assert totals["corrections"] == 1
            assert totals["agreement_rate"] == pytest.approx(0.75)
            assert totals["median_latency_ms"] == 2000
            by_category = {(b["category"], b["important"], b["not_important"])
                           for b in body["by_category"]}
            # Deferred/skipped rows keep a category but add no count; done rows carry the counts.
            assert by_category == {("security", 3, 0), ("marketing", 0, 1), ("newsletter", 0, 0)}
            # Only the recent batch is inside the 24-hour window, and all six share one local
            # hour: the API labels an hourly bucket ``YYYY-MM-DD HH24:00`` in the household zone.
            recent_label = recent.astimezone(local).strftime("%Y-%m-%d %H:00")
            assert body["timeline"] == [
                {"bucket": recent_label, "important": 3, "not_important": 1}]
            senders = {s["from_addr"]: (s["count"], s["important"]) for s in body["top_senders"]}
            assert senders["bank@example.com"] == (3, 3)
            assert senders["shop@example.com"] == (1, 0)
            assert senders["news@example.com"] == (2, 0)
            # The sender only seen a day ago falls outside the 24-hour window.
            assert "old@example.com" not in senders
            attention = {row["id"]: row["decision"] for row in body["attention"]}
            assert attention == {ids[4]: "deferred", ids[6]: "important"}
            # The alert-failed row keeps its own action, so the page can say why it is there.
            failed = next(row for row in body["attention"] if row["id"] == ids[6])
            assert failed["action"] == "notified_failed"
            assert_no_secret(body)

            weekly = (await _get(console, range="7d")).json()
            assert weekly["range"] == "7d"
            # The same seeded rows, now with yesterday's not-important message counted: five done
            # (1, 2, 3, 6, 7), of which three important, two not; one upgraded; one alert failed.
            weekly_totals = weekly["totals"]
            assert (weekly_totals["handled"], weekly_totals["important"],
                    weekly_totals["not_important"], weekly_totals["upgraded"]) == (5, 3, 2, 1)
            assert (weekly_totals["deferred"], weekly_totals["skipped"],
                    weekly_totals["alert_failed"]) == (1, 1, 1)
            assert weekly_totals["corrections"] == 1
            assert weekly_totals["agreement_rate"] == pytest.approx(0.8)
            assert weekly_totals["median_latency_ms"] == 2000
            weekly_categories = {(b["category"], b["important"], b["not_important"])
                                 for b in weekly["by_category"]}
            assert weekly_categories == {("security", 3, 0), ("marketing", 0, 2),
                                         ("newsletter", 0, 0)}

            # Two seeded days, labelled in the household zone from the stored instants (not from
            # "now", so the check is stable at any clock time): the older one dismissed message
            # and the recent six. Each label is unique, so no rolling-hour ambiguity applies.
            buckets = buckets_of(weekly["timeline"])
            assert buckets == {older_day.isoformat(): (0, 1),
                               recent_day.isoformat(): (3, 1)}
            assert [b["bucket"] for b in weekly["timeline"]] == sorted(buckets)

            weekly_senders = {s["from_addr"]: (s["count"], s["important"])
                              for s in weekly["top_senders"]}
            assert weekly_senders == {
                "bank@example.com": (3, 3), "news@example.com": (2, 0),
                "shop@example.com": (1, 0), "old@example.com": (1, 0),
            }
            weekly_attention = {row["id"]: (row["decision"], row["action"])
                                for row in weekly["attention"]}
            assert weekly_attention == {ids[4]: ("deferred", None),
                                        ids[6]: ("important", "notified_failed")}
            assert_no_secret(weekly)
    asyncio.run(exercise())


@requires_database
def test_the_timeline_buckets_days_in_the_household_zone():
    async def exercise():
        async with Overview() as console:
            await set_locale(console.engine, "Pacific/Kiritimati")  # UTC+14
            try:
                place = ZoneInfo("Pacific/Kiritimati")
                today = datetime.now(place).date()
                late = datetime.combine(today - timedelta(days=1), time(23, 30), place).astimezone(UTC)
                early = datetime.combine(today, time(0, 30), place).astimezone(UTC)
                mine = console.profiles[console.own]
                await console.item(mine, 1, at=late, state="done", important=True,
                                   category="security")
                await console.item(mine, 2, at=early, state="done", important=False,
                                   category="marketing")
                body = (await _get(console, range="7d")).json()
                buckets = {b["bucket"]: (b["important"], b["not_important"])
                           for b in body["timeline"]}
                assert buckets == {(today - timedelta(days=1)).isoformat(): (1, 0),
                                   today.isoformat(): (0, 1)}
                # Both instants fall on the same UTC day, so the UTC view cannot be the answer.
                assert len({late.date(), early.date()}) == 1
            finally:
                await clear_locale(console.engine)
    asyncio.run(exercise())


@requires_database
def test_scope_is_always_the_callers_person_even_for_an_admin():
    async def exercise():
        async with Overview() as console:
            await console.item(console.profiles[console.own], 1, state="done", important=True,
                               category="security")
            await console.item(console.profiles[console.other], 1, state="done", important=False,
                               category="marketing")
            await console.item(console.profiles[console.other], 2, state="done", important=False,
                               category="marketing")

            mine = (await _get(console, range="24h")).json()
            assert [p["id"] for p in mine["profiles"]] == [console.profiles[console.own]]
            assert mine["totals"]["handled"] == 1

            admin = (await _get(console, username=console.usernames[2], role="admin")).json()
            assert [p["id"] for p in admin["profiles"]] == [console.profiles[console.own]]
            assert admin["totals"]["handled"] == 1

            # Naming another person is refused, for an admin as for a viewer.
            refused = await _get(console, person=console.other)
            assert refused.status_code == 403
            assert "detail" in refused.json()
            for person in (console.other, "nobody"):
                assert (await _get(console, username=console.usernames[2], role="admin",
                                   person=person)).status_code == 403
    asyncio.run(exercise())


@requires_database
def test_profile_filter_keeps_one_visible_profile_and_hides_a_foreign_one():
    async def exercise():
        async with Overview() as console:
            await console.item(console.profiles[console.own], 1, state="done", important=True,
                               category="security")
            await console.item(console.profiles[console.other], 1, state="done", important=False,
                               category="marketing")

            only = (await _get(console, profile=console.profiles[console.own])).json()
            assert [p["id"] for p in only["profiles"]] == [console.profiles[console.own]]
            assert only["totals"]["handled"] == 1

            # A profile of another person is a 404, exactly as GET /profiles/{id} answers.
            foreign = await _get(console, profile=console.profiles[console.other])
            assert foreign.status_code == 404
            assert "detail" in foreign.json()

            # The same for an admin, and naming the other person does not open it either.
            assert (await _get(console, username=console.usernames[2], role="admin",
                               profile=console.profiles[console.other])).status_code == 404
            assert (await _get(console, username=console.usernames[2], role="admin",
                               person=console.other, profile=console.profiles[console.other])
                    ).status_code == 403

            assert (await _get(console, profile=0)).status_code == 422
            assert (await _get(console, profile="recent")).status_code == 422
            assert (await _get(console, range="1y")).status_code == 422
    asyncio.run(exercise())


@requires_database
def test_profile_all_means_every_profile_of_the_caller():
    async def exercise():
        async with Overview() as console:
            await console.item(console.profiles[console.own], 1, state="done", important=True,
                               category="security")
            await console.item(console.profiles[console.other], 1, state="done", important=False,
                               category="marketing")
            await console.item(console.profiles[console.other], 2, state="done", important=False,
                               category="marketing")
            admin = console.usernames[2]

            # A viewer asking for all still sees only their own profile.
            viewer = (await _get(console, profile="all")).json()
            assert [p["id"] for p in viewer["profiles"]] == [console.profiles[console.own]]
            assert viewer["totals"]["handled"] == 1
            # An empty value is "all" too, as the page may send it.
            blank = (await _get(console, profile="")).json()
            assert [p["id"] for p in blank["profiles"]] == [console.profiles[console.own]]

            # The admin's "all" is their own profiles too, matching no parameter at all.
            everything = (await _get(console, username=admin, role="admin", profile="all")).json()
            assert [p["id"] for p in everything["profiles"]] == [console.profiles[console.own]]
            assert everything["totals"]["handled"] == 1
            bare = (await _get(console, username=admin, role="admin")).json()
            assert everything["totals"] == bare["totals"]
    asyncio.run(exercise())


@requires_database
def test_an_empty_household_answers_the_shape_with_null_agreement():
    async def exercise():
        async with Overview() as console:
            body = (await _get(console, range="7d")).json()
            assert [p["id"] for p in body["profiles"]] == [console.profiles[console.own]]
            assert body["totals"] == {
                "handled": 0, "important": 0, "not_important": 0, "upgraded": 0,
                "deferred": 0, "skipped": 0, "alert_failed": 0, "corrections": 0,
                "agreement_rate": None, "median_latency_ms": None,
            }
            assert body["by_category"] == body["timeline"] == body["top_senders"] == []
            assert body["attention"] == []
    asyncio.run(exercise())
