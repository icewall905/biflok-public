"""Standing-task tools: what a watch is made of, and who may make one."""

from datetime import datetime, time, timedelta, timezone
import os
from types import SimpleNamespace
import unittest
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import identity, pipeline, recurrence
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal
from biflok.routing.catalog import Catalog, RoutingConfig, defaults
from biflok.routing.engine import Router, RoutingInput
from biflok.schedules import NewSchedule, Schedule, ScheduleStore, first_run
from biflok.tools.execution import Budget, Decision, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry
from biflok.tools.watches import DEFAULT_RULE, tool_allowlist, watch_tools
from biflok.watch_templates import (
    MAIL_RULE, MAIL_TOOLS, NEW_MAIL, PACKAGE_TRACKING, PARCEL_RULE, PRICE_DROP, SEARCH_FOR_NEW,
    WEB_PAGE_CHANGE, WatchTemplate, list_templates, pick,
)
from biflok.watches import NewWatch, Watch, WatchChange, WatchStore

COPENHAGEN = ZoneInfo("Europe/Copenhagen")
QWEN = "Do a daily search and tell me when Qwen4 27B is released on Hugging Face"
EMAIL = "Tell me when a new email arrives from the bank"
MISSING = object()


def template_of(key: str) -> WatchTemplate:
    """The one built-in template a key names."""
    return next(template for template in list_templates() if template.key == key)


def next_nine(now: datetime) -> datetime:
    """The next 09:00 in the person's timezone, the way a new daily watch starts."""
    local = now.astimezone(COPENHAGEN)
    at = datetime.combine(local.date(), time(9, 0), tzinfo=COPENHAGEN)
    return (at if at > local else at + timedelta(days=1)).astimezone(timezone.utc)


def profile(**preferences: object) -> SimpleNamespace:
    """Stand in for identity.PersonSettings."""
    return SimpleNamespace(timezone="Europe/Copenhagen", language="da", preferences=preferences,
                           channels=())


def loading(person: SimpleNamespace | None):
    """Return the async settings loader the tools take."""
    async def loader() -> SimpleNamespace | None:
        return person
    return loader


class FakeSchedules:
    """An in-memory ScheduleStore: the real models and rule maths, no database."""

    def __init__(self) -> None:
        self.rows: dict[int, Schedule] = {}
        self.created: list[NewSchedule] = []

    async def create(self, data: NewSchedule) -> Schedule:
        self.created.append(data)
        now = datetime.now(timezone.utc)
        row = Schedule(
            id=len(self.rows) + 1, person_key=data.person_key, kind=data.kind, title=data.title,
            message=data.message, rrule=data.rrule, dtstart=data.dtstart, timezone=data.timezone,
            next_run_at=first_run(data.rrule, data.dtstart, data.timezone), until=data.until,
            channel=data.channel, area_id=data.area_id, enabled=data.enabled,
            paused_until=data.paused_until, created_by=data.created_by,
            source_turn_id=data.source_turn_id, created_at=now, updated_at=now,
        )
        self.rows[row.id] = row
        return row

    async def get(self, schedule_id: int, *, person_key: str | None = None) -> Schedule | None:
        row = self.rows.get(schedule_id)
        return row if row is not None and row.person_key == (person_key or row.person_key) else None

    async def set_enabled(self, schedule_id: int, enabled: bool, *,
                          person_key: str | None = None) -> Schedule | None:
        row = await self.get(schedule_id, person_key=person_key)
        if row is None:
            return None
        updated = row.model_copy(update={"enabled": enabled,
                                         "updated_at": datetime.now(timezone.utc)})
        self.rows[row.id] = updated
        return updated

    async def bring_forward(self, schedule_id: int, *, person_key: str | None = None,
                            now: datetime | None = None) -> Schedule | None:
        row = await self.get(schedule_id, person_key=person_key)
        if row is None:
            return None
        updated = row.model_copy(update={
            "next_run_at": now or datetime.now(timezone.utc), "enabled": True,
            "updated_at": datetime.now(timezone.utc),
        })
        self.rows[row.id] = updated
        return updated

    async def delete(self, schedule_id: int, *, person_key: str | None = None) -> bool:
        if await self.get(schedule_id, person_key=person_key) is None:
            return False
        del self.rows[schedule_id]
        return True


class FakeWatches:
    """An in-memory WatchStore, owned the way the table owns its rows."""

    def __init__(self) -> None:
        self.rows: dict[int, Watch] = {}
        self.created: list[NewWatch] = []

    async def create(self, data: NewWatch) -> Watch:
        self.created.append(data)
        now = datetime.now(timezone.utc)
        row = Watch(
            id=len(self.rows) + 1, person_key=data.person_key, title=data.title,
            instruction=data.instruction, schedule_id=data.schedule_id, tools=data.tools,
            condition=data.condition, match_hint=data.match_hint, state=data.state,
            expires_at=data.expires_at, max_runs=data.max_runs, created_at=now, updated_at=now,
        )
        self.rows[row.id] = row
        return row

    async def get(self, watch_id: int, *, person_key: str | None = None) -> Watch | None:
        row = self.rows.get(watch_id)
        return row if row is not None and row.person_key == (person_key or row.person_key) else None

    async def list(self, person_key: str, *, statuses=None, limit: int = 50) -> list[Watch]:
        rows = [row for row in self.rows.values()
                if row.person_key == person_key
                and (statuses is None or row.status in statuses)]
        return sorted(rows, key=lambda row: row.id, reverse=True)[:limit]

    async def set_status(self, watch_id: int, status: str, *,
                         person_key: str | None = None) -> Watch | None:
        row = await self.get(watch_id, person_key=person_key)
        if row is None:
            return None
        updated = row.model_copy(update={"status": status,
                                         "updated_at": datetime.now(timezone.utc)})
        self.rows[row.id] = updated
        return updated

    async def delete(self, watch_id: int, *, person_key: str | None = None) -> bool:
        if await self.get(watch_id, person_key=person_key) is None:
            return False
        del self.rows[watch_id]
        return True

    async def update(self, watch_id: int, change, *,
                     person_key: str | None = None) -> Watch | None:
        row = await self.get(watch_id, person_key=person_key)
        if row is None:
            return None
        values = change.model_dump(exclude_unset=True)
        update = {key: values[key] for key in (
            "title", "instruction", "schedule_id", "tools", "condition", "match_hint",
            "state", "expires_at", "max_runs",
        ) if key in values}
        if any(key in values for key in ("rrule", "timezone", "until")):
            self.last_trigger = {key: values[key] for key in ("rrule", "timezone", "until")
                                 if key in values}
            current = dict(row.trigger or {})
            rrule = values["rrule"] if "rrule" in values else current.get("rrule")
            zone = values.get("timezone") or current.get("timezone") or "UTC"
            until = values["until"] if "until" in values else current.get("until")
            update["trigger"] = ({"type": "manual"} if rrule is None else {
                "type": "schedule", "rrule": rrule, "timezone": zone, "until": until,
            })
        update["updated_at"] = datetime.now(timezone.utc)
        updated = row.model_copy(update=update)
        self.rows[watch_id] = updated
        return updated


def adult(role: str = "adult", *, writes: bool = True) -> Context:
    return Context(uuid4(), Actor("resident", role), allow_writes=writes)


class Harness:
    """The five watch tools over a fake store, a fake watch table and a settings row."""

    def __init__(self, *, person=MISSING) -> None:
        self.schedules = FakeSchedules()
        self.watches = FakeWatches()
        self.person = profile() if person is MISSING else person
        self.owner = "resident"
        self.registry = Registry(watch_tools(
            self.schedules, self.watches, owner=self.owner, settings=loading(self.person),
        ))
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def invoke(self, tool: str, arguments: dict | None = None, *,
                     context: Context | None = None) -> Decision:
        return await self.executor.invoke(tool, arguments or {}, context or adult(), Budget())

    def schedule_of(self, decision: Decision) -> Schedule:
        return self.schedules.rows[decision.data["schedule_id"]]

    def watch_of(self, decision: Decision) -> Watch:
        return self.watches.rows[decision.data["watch_id"]]


class CreateTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_qwen_example_makes_a_daily_watch_with_the_default_tools(self):
        harness = Harness()
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("watches.create", {"instruction": QWEN})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.target, "resident")
        draft, = harness.schedules.created
        self.assertEqual((draft.kind, draft.created_by), ("automation", "voice"))
        self.assertEqual((draft.title, draft.message), (QWEN, QWEN))
        self.assertEqual(draft.rrule, DEFAULT_RULE)
        self.assertEqual(draft.timezone, "Europe/Copenhagen")
        self.assertEqual(draft.dtstart, next_nine(before))
        self.assertIsNone(draft.until)
        watch = harness.watch_of(decision)
        self.assertEqual(watch.tools, ["web_search", "web.fetch"])
        self.assertEqual((watch.condition, watch.status), ("change", "active"))
        self.assertEqual(watch.person_key, "resident")
        self.assertEqual(watch.schedule_id, decision.data["schedule_id"])
        self.assertEqual(decision.data["watch_id"], watch.id)
        self.assertEqual(decision.data["repeats"], "every day at 09:00")
        self.assertIn("I'll check every day at 09:00", decision.data["echo"])
        stored = harness.schedule_of(decision)
        self.assertEqual(stored.next_run_at, next_nine(before))
        self.assertTrue(stored.enabled)
        self.assertEqual(decision.data["next_run_at"],
                         next_nine(before).astimezone(COPENHAGEN).isoformat())

    async def test_a_watch_about_mail_reads_the_mailbox_every_fifteen_minutes(self):
        harness = Harness()
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("watches.create", {"instruction": EMAIL})
        self.assertEqual(decision.status, "applied")
        watch = harness.watch_of(decision)
        self.assertEqual(watch.tools, ["mail.search", "mail.read"])
        self.assertEqual((watch.condition, watch.status), ("change", "active"))
        self.assertEqual(watch.instruction, EMAIL)
        draft, = harness.schedules.created
        self.assertEqual(draft.rrule, MAIL_RULE)
        self.assertEqual(draft.message, EMAIL)
        # The first firing is a whole minute within the quarter hour that follows, never now.
        first = draft.dtstart.astimezone(COPENHAGEN)
        self.assertEqual((first.second, first.microsecond), (0, 0))
        self.assertGreater(draft.dtstart, before)
        self.assertLessEqual(draft.dtstart, before + timedelta(minutes=16))
        self.assertEqual(decision.data["repeats"], "every 15 minutes")
        self.assertIn("every 15 minutes", decision.data["echo"])

    async def test_an_every_phrase_of_the_persons_own_still_decides_for_mail(self):
        harness = Harness()
        decision = await harness.invoke(
            "watches.create", {"instruction": EMAIL, "every": "every 2 hours"})
        self.assertEqual(decision.status, "applied")
        draft, = harness.schedules.created
        self.assertEqual(draft.rrule, "FREQ=HOURLY;INTERVAL=2")
        self.assertEqual(harness.watch_of(decision).tools, ["mail.search", "mail.read"])

    async def test_a_long_instruction_is_cut_to_eighty_characters_for_the_title(self):
        harness = Harness()
        instruction = " ".join([QWEN] * 3)
        await harness.invoke("watches.create", {"instruction": instruction})
        draft, = harness.schedules.created
        self.assertEqual(draft.title, instruction[:80])
        self.assertEqual(draft.message, instruction)
        self.assertEqual(harness.watches.created[0].title, instruction[:80])

    async def test_the_persons_own_zone_decides_when_nine_is(self):
        harness = Harness(person=SimpleNamespace(
            timezone="America/New_York", language="en", preferences={}, channels=()))
        before = datetime.now(timezone.utc)
        await harness.invoke("watches.create", {"instruction": QWEN})
        draft, = harness.schedules.created
        self.assertEqual(draft.timezone, "America/New_York")
        self.assertGreater(draft.dtstart, before)
        local = draft.dtstart.astimezone(ZoneInfo("America/New_York"))
        self.assertEqual((local.hour, local.minute), (9, 0))

    async def test_a_missing_person_row_falls_back_to_utc(self):
        harness = Harness(person=None)
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("watches.create", {"instruction": QWEN})
        self.assertEqual(decision.status, "applied")
        draft, = harness.schedules.created
        self.assertEqual(draft.timezone, "UTC")
        local = draft.dtstart.astimezone(timezone.utc)
        self.assertEqual((local.hour, local.minute), (9, 0))
        self.assertGreater(draft.dtstart, before)

    async def test_an_every_phrase_becomes_a_rule_and_a_raw_rrule_is_taken_as_written(self):
        harness = Harness()
        before = datetime.now(timezone.utc)
        hourly = await harness.invoke("watches.create", {"instruction": QWEN, "every": "every 2 hours"})
        self.assertEqual(hourly.status, "applied")
        self.assertEqual(harness.schedules.created[0].rrule, "FREQ=HOURLY;INTERVAL=2")
        self.assertEqual(hourly.data["repeats"], "every 2 hours")
        self.assertGreater(harness.schedules.created[0].dtstart, before)
        self.assertLessEqual(harness.schedules.created[0].dtstart,
                             datetime.now(timezone.utc) + timedelta(hours=2))

        raw = "FREQ=WEEKLY;BYDAY=TU;BYHOUR=18;BYMINUTE=0"
        weekly = await harness.invoke(
            "watches.create", {"instruction": "check the bins page", "every": raw})
        self.assertEqual(weekly.status, "applied")
        self.assertEqual(harness.schedules.created[1].rrule, raw)
        self.assertEqual(weekly.data["repeats"], "every Tuesday at 18:00")
        self.assertEqual(weekly.data["tools"], ["web_search", "web.fetch"])

    async def test_until_is_read_from_an_instant_or_from_words(self):
        harness = Harness()
        instant = await harness.invoke(
            "watches.create", {"instruction": QWEN, "until": "2026-01-31T09:00"})
        self.assertEqual(instant.status, "applied")
        self.assertEqual(harness.schedules.created[0].until,
                         datetime(2026, 1, 31, 9, 0, tzinfo=COPENHAGEN))
        self.assertEqual(instant.data["until"], "2026-01-31T09:00:00+01:00")

        before = datetime.now(timezone.utc)
        spoken = await harness.invoke(
            "watches.create", {"instruction": QWEN, "until": "tomorrow morning"})
        self.assertEqual(spoken.status, "applied")
        until = harness.schedules.created[1].until.astimezone(COPENHAGEN)
        self.assertEqual((until.hour, until.minute), (8, 0))
        self.assertEqual(until.date(), before.astimezone(COPENHAGEN).date() + timedelta(days=1))
        self.assertEqual(spoken.data["until"], until.isoformat())

    async def test_a_watch_needs_an_instruction_and_readable_timing(self):
        harness = Harness()
        for arguments in (
            {},
            {"instruction": "   "},
            {"instruction": QWEN, "every": "whenever"},
            {"instruction": QWEN, "until": "some day"},
            {"instruction": QWEN, "owner": "someone-else"},
            {"instruction": QWEN, "person_key": "someone-else"},
        ):
            decision = await harness.invoke("watches.create", arguments)
            self.assertEqual(
                (decision.status, decision.reason), ("denied", "invalid_arguments"), arguments,
            )
        self.assertEqual(harness.schedules.created, [])
        self.assertEqual(harness.watches.created, [])


class AllowlistTests(unittest.TestCase):
    def test_the_qwen_example_keeps_exactly_the_default_pair(self):
        self.assertEqual(tool_allowlist(QWEN), ["web_search", "web.fetch"])
        self.assertEqual(tool_allowlist("Watch the Qwen4 release on Hugging Face for me"),
                         ["web_search", "web.fetch"])

    def test_a_page_or_a_link_keeps_the_page_reader(self):
        for instruction in ("Check the status page every day", "read this link daily",
                            "watch the site for a price drop"):
            self.assertIn("web.fetch", tool_allowlist(instruction), instruction)
            self.assertIn("web_search", tool_allowlist(instruction), instruction)

    def test_mail_now_reads_the_mailbox(self):
        self.assertEqual(tool_allowlist(EMAIL), ["mail.search", "mail.read"])
        self.assertEqual(tool_allowlist("Watch my inbox for invoices"),
                         ["mail.search", "mail.read"])

    def test_a_word_that_only_starts_like_a_family_changes_nothing(self):
        self.assertEqual(tool_allowlist("Check the mailbox manufacturer's news"),
                         ["web_search", "web.fetch"])


class TemplateTests(unittest.TestCase):
    def test_the_five_templates_carry_the_parts_the_plan_asks_for(self):
        listed = list_templates()
        self.assertEqual([template.key for template in listed],
                         [WEB_PAGE_CHANGE, SEARCH_FOR_NEW, PACKAGE_TRACKING, PRICE_DROP, NEW_MAIL])
        for template in listed:
            with self.subTest(template=template.key):
                self.assertTrue(template.title)
                self.assertIn("{", template.instruction, "an instruction scaffold leaves room")
                self.assertTrue(template.tools)
                self.assertEqual(template.condition, "change")
                self.assertTrue(template.repeat.startswith("FREQ="))
                self.assertTrue(template.extraction.startswith("{"))

    def test_each_kind_of_instruction_picks_its_own_template(self):
        for instruction, key in (
            ("Check the status page every day", WEB_PAGE_CHANGE),
            ("Tell me when the ticket page changes", WEB_PAGE_CHANGE),
            ("Search the web for a new Qwen4 release", SEARCH_FOR_NEW),
            ("Tell me when Qwen4 27B is released", SEARCH_FOR_NEW),
            ("Keep an eye on the tracking for this parcel", PACKAGE_TRACKING),
            ("Tell me when the parcel from Bring is here", PACKAGE_TRACKING),
            ("Tell me when the price of that kettle drops", PRICE_DROP),
            ("Tell me when the kettle costs less", PRICE_DROP),
            (EMAIL, NEW_MAIL),
            ("Watch my inbox for invoices", NEW_MAIL),
            ("Tell me about newsletters from the school", NEW_MAIL),
        ):
            with self.subTest(instruction=instruction):
                picked = pick(instruction)
                self.assertIsNotNone(picked, instruction)
                self.assertEqual(picked.key, key)

    def test_only_whole_words_pick_a_family(self):
        self.assertEqual(pick("Check the mailbox manufacturer's news").key, SEARCH_FOR_NEW)

    def test_no_instruction_is_no_template(self):
        for instruction in ("", "   ", None):
            self.assertIsNone(pick(instruction), instruction)

    def test_the_mail_template_is_the_only_one_that_reads_the_mailbox(self):
        mail = pick(EMAIL)
        self.assertEqual(mail.key, NEW_MAIL)
        self.assertEqual(mail.tools, MAIL_TOOLS)
        self.assertEqual(mail.repeat, MAIL_RULE)
        self.assertEqual(mail.repeat, "FREQ=MINUTELY;INTERVAL=15")
        self.assertEqual(recurrence.describe(MAIL_RULE), "every 15 minutes")
        self.assertIn("last_uid", mail.extraction)
        for key in (WEB_PAGE_CHANGE, SEARCH_FOR_NEW, PRICE_DROP):
            self.assertEqual(template_of(key).tools, ("web_search", "web.fetch"), key)
            self.assertEqual(template_of(key).repeat, DEFAULT_RULE, key)
        parcel = template_of(PACKAGE_TRACKING)
        self.assertEqual(parcel.repeat, PARCEL_RULE)
        self.assertEqual(recurrence.describe(PARCEL_RULE), "every 2 hours")


class ListTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.harness = Harness()
        self.first = await self.harness.invoke("watches.create", {"instruction": QWEN})
        self.second = await self.harness.invoke(
            "watches.create", {"instruction": "Watch the site for a price drop", "every": "every day"})
        row = self.harness.watch_of(self.first)
        self.ran_at = datetime.now(timezone.utc) - timedelta(hours=2)
        self.harness.watches.rows[row.id] = row.model_copy(update={
            "runs": 2, "last_run_at": self.ran_at, "last_result": "Not released yet.",
        })

    async def test_list_shows_each_watch_with_the_schedule_in_charge_of_it(self):
        decision = await self.harness.invoke("watches.list")
        self.assertEqual(decision.status, "read")
        self.assertEqual([entry["id"] for entry in decision.data["watches"]],
                         [self.second.data["watch_id"], self.first.data["watch_id"]])
        self.assertEqual(decision.data["count"], 2)
        newest, older = decision.data["watches"]
        self.assertEqual(newest["instruction"], "Watch the site for a price drop")
        self.assertEqual((newest["status"], newest["enabled"]), ("active", True))
        self.assertIsNotNone(newest["next_run_at"])
        self.assertEqual(older["title"], QWEN)
        self.assertEqual((older["runs"], older["last_result"]), (2, "Not released yet."))
        self.assertEqual(older["last_run_at"], self.ran_at.astimezone(COPENHAGEN).isoformat())
        self.assertEqual(older["next_run_at"],
                         self.harness.schedule_of(self.first).next_run_at.astimezone(
                             COPENHAGEN).isoformat())

    async def test_list_narrows_by_status(self):
        await self.harness.invoke("watches.pause", {"id": self.first.data["watch_id"]})
        paused = await self.harness.invoke("watches.list", {"status": "paused"})
        self.assertEqual([entry["id"] for entry in paused.data["watches"]],
                         [self.first.data["watch_id"]])
        self.assertEqual(paused.data["status"], "paused")
        active = await self.harness.invoke("watches.list", {"status": "active"})
        self.assertEqual([entry["id"] for entry in active.data["watches"]],
                         [self.second.data["watch_id"]])
        failed = await self.harness.invoke("watches.list", {"status": "failed"})
        self.assertEqual(failed.data["count"], 0)

    async def test_an_unknown_status_is_refused(self):
        decision = await self.harness.invoke("watches.list", {"status": "sometimes"})
        self.assertEqual((decision.status, decision.reason), ("denied", "invalid_arguments"))


class StatusTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.harness = Harness()
        self.qwen = await self.harness.invoke("watches.create", {"instruction": QWEN})
        self.site = await self.harness.invoke(
            "watches.create", {"instruction": "Watch the site for a price drop"})

    def enabled(self, decision: Decision) -> bool:
        return self.harness.schedule_of(decision).enabled

    async def test_pause_holds_the_watch_and_switches_its_schedule_off(self):
        decision = await self.harness.invoke("watches.pause", {"match": "QWEN"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["outcome"], "paused")
        self.assertEqual(self.harness.watch_of(self.qwen).status, "paused")
        self.assertFalse(self.enabled(self.qwen))
        self.assertTrue(self.enabled(self.site))
        self.assertIn("Paused", decision.data["echo"])

    async def test_cancel_finishes_the_watch_and_keeps_its_runs(self):
        decision = await self.harness.invoke("watches.cancel", {"match": "price drop"})
        self.assertEqual(decision.data["outcome"], "cancelled")
        self.assertEqual(self.harness.watch_of(self.site).status, "done")
        self.assertFalse(self.enabled(self.site))
        self.assertIn(self.site.data["watch_id"], self.harness.watches.rows)
        self.assertIn("Cancelled", decision.data["echo"])

    async def test_an_id_names_exactly_one_watch(self):
        decision = await self.harness.invoke("watches.pause", {"id": self.qwen.data["watch_id"]})
        self.assertEqual(decision.data["outcome"], "paused")
        self.assertEqual(self.harness.watch_of(self.qwen).status, "paused")
        self.assertEqual(self.harness.watch_of(self.site).status, "active")

    async def test_two_matches_are_reported_rather_than_guessed(self):
        again = await self.harness.invoke(
            "watches.create", {"instruction": "Watch the site for a second price drop"})
        decision = await self.harness.invoke("watches.pause", {"match": "site"})
        self.assertEqual(decision.data["outcome"], "ambiguous")
        self.assertIs(decision.verified, False)
        self.assertEqual({candidate["watch_id"] for candidate in decision.data["candidates"]},
                         {self.site.data["watch_id"], again.data["watch_id"]})
        self.assertEqual(self.harness.watch_of(self.site).status, "active")

    async def test_no_match_says_so_and_pauses_nothing(self):
        decision = await self.harness.invoke("watches.pause", {"match": "hoover"})
        self.assertEqual(decision.data["outcome"], "not_found")
        self.assertIs(decision.verified, False)
        self.assertTrue(all(row.status == "active" for row in self.harness.watches.rows.values()))

    async def test_a_finished_watch_is_not_paused_or_cancelled_again(self):
        await self.harness.invoke("watches.cancel", {"id": self.site.data["watch_id"]})
        paused = await self.harness.invoke("watches.pause", {"match": "price drop"})
        self.assertEqual(paused.data["outcome"], "not_found")
        self.assertEqual(self.harness.watch_of(self.site).status, "done")
        again = await self.harness.invoke("watches.pause", {"id": self.site.data["watch_id"]})
        self.assertEqual(again.data["outcome"], "already_finished")
        twice = await self.harness.invoke("watches.cancel", {"id": self.site.data["watch_id"]})
        self.assertEqual(twice.data["outcome"], "already_finished")
        self.assertEqual(self.harness.watch_of(self.site).status, "done")

    async def test_another_persons_watch_is_never_matched_or_named(self):
        elsewhere = await self.harness.watches.create(NewWatch(
            person_key="neighbour", title="Qwen next door", instruction="Check next door"))
        by_words = await self.harness.invoke("watches.cancel", {"match": "next door"})
        self.assertEqual(by_words.data["outcome"], "not_found")
        by_id = await self.harness.invoke("watches.cancel", {"id": elsewhere.id})
        self.assertEqual(by_id.data["outcome"], "not_found")
        self.assertEqual(self.harness.watches.rows[elsewhere.id].status, "active")

    async def test_run_now_makes_the_schedule_due_and_switches_it_on(self):
        before = datetime.now(timezone.utc)
        decision = await self.harness.invoke("watches.run_now", {"match": "price drop"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["outcome"], "run_now")
        schedule = self.harness.schedule_of(self.site)
        self.assertGreaterEqual(schedule.next_run_at, before)
        self.assertLessEqual(schedule.next_run_at, datetime.now(timezone.utc))
        self.assertTrue(schedule.enabled)
        self.assertEqual(decision.data["next_run_at"],
                         schedule.next_run_at.astimezone(COPENHAGEN).isoformat())
        self.assertEqual(decision.data["schedule_id"], schedule.id)
        self.assertIn("I'll run", decision.data["echo"])

    async def test_run_now_refuses_a_watch_that_is_not_active(self):
        await self.harness.invoke("watches.pause", {"id": self.qwen.data["watch_id"]})
        decision = await self.harness.invoke("watches.run_now", {"match": "qwen"})
        self.assertEqual(decision.data["outcome"], "not_active")
        self.assertIs(decision.verified, False)
        self.assertFalse(self.enabled(self.qwen))

    async def test_a_selection_is_required(self):
        decision = await self.harness.invoke("watches.cancel", {})
        self.assertEqual((decision.status, decision.reason), ("denied", "invalid_arguments"))


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_changes_the_words_tools_condition_and_schedule(self):
        harness = Harness()
        created = await harness.invoke("watches.create", {"instruction": QWEN})
        watch_id = created.data["watch_id"]
        decision = await harness.invoke("watches.update", {
            "id": watch_id,
            "instruction": "Watch the Qwen4 release page and tell me when it changes",
            "every": "every 2 hours",
            "tools": ["web.fetch"],
            "condition": "match",
            "match_hint": "Qwen4 27B",
        })
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["outcome"], "updated")
        watch = harness.watch_of(decision)
        self.assertEqual(watch.instruction, "Watch the Qwen4 release page and tell me when it changes")
        self.assertEqual(watch.title, watch.instruction[:80])
        self.assertEqual((watch.condition, watch.match_hint), ("match", "Qwen4 27B"))
        self.assertEqual(watch.tools, ["web.fetch"])
        self.assertEqual(harness.watches.last_trigger.get("rrule"), "FREQ=HOURLY;INTERVAL=2")
        self.assertNotIn("timezone", harness.watches.last_trigger)
        self.assertEqual(decision.data["trigger"]["rrule"], "FREQ=HOURLY;INTERVAL=2")

    async def test_update_by_words_clears_a_match_hint_and_refuses_unknown_or_finished(self):
        harness = Harness()
        created = await harness.invoke("watches.create", {"instruction": QWEN})
        await harness.invoke("watches.update", {
            "id": created.data["watch_id"], "condition": "match", "match_hint": "27B",
        })
        cleared = await harness.invoke("watches.update", {"match": "qwen", "match_hint": None})
        self.assertEqual(cleared.status, "applied")
        self.assertIsNone(harness.watch_of(cleared).match_hint)
        missing = await harness.invoke("watches.update", {"match": "hoover", "instruction": "x"})
        self.assertEqual(missing.data["outcome"], "not_found")
        await harness.invoke("watches.cancel", {"id": created.data["watch_id"]})
        finished = await harness.invoke("watches.update", {
            "id": created.data["watch_id"], "instruction": "again",
        })
        self.assertEqual(finished.data["outcome"], "already_finished")
        empty = await harness.invoke("watches.update", {"id": created.data["watch_id"]})
        self.assertEqual((empty.status, empty.reason), ("denied", "invalid_arguments"))


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_caller_without_writes_is_denied_and_creates_nothing(self):
        harness = Harness()
        denied = await harness.invoke(
            "watches.create", {"instruction": QWEN}, context=adult(writes=False))
        self.assertEqual((denied.status, denied.reason), ("denied", "writes_disabled"))
        anonymous = await harness.invoke(
            "watches.create", {"instruction": QWEN},
            context=Context(uuid4(), Actor(None, "anonymous"), allow_writes=True),
        )
        self.assertEqual((anonymous.status, anonymous.reason), ("denied", "identity_required"))
        self.assertEqual(harness.schedules.created, [])
        self.assertEqual(harness.watches.created, [])

    async def test_a_child_may_keep_a_watch_when_writes_are_allowed(self):
        harness = Harness()
        decision = await harness.invoke(
            "watches.create", {"instruction": "watch the school page for news"}, context=adult("child"))
        self.assertEqual(decision.status, "applied")
        self.assertEqual(len(harness.watches.created), 1)

    async def test_listing_is_a_read_and_needs_no_write_permission(self):
        harness = Harness()
        await harness.invoke("watches.create", {"instruction": QWEN})
        listed = await harness.invoke("watches.list", context=adult(writes=False))
        self.assertEqual(listed.status, "read")
        self.assertEqual(listed.data["count"], 1)

    async def test_pausing_and_running_now_are_writes(self):
        harness = Harness()
        created = await harness.invoke("watches.create", {"instruction": QWEN})
        for tool, arguments in (("watches.update", {"id": created.data["watch_id"],
                                                    "instruction": "changed"}),
                                ("watches.pause", {"id": created.data["watch_id"]}),
                                ("watches.cancel", {"id": created.data["watch_id"]}),
                                ("watches.run_now", {"id": created.data["watch_id"]})):
            decision = await harness.invoke(tool, arguments, context=adult(writes=False))
            self.assertEqual((decision.status, decision.reason), ("denied", "writes_disabled"), tool)
        self.assertEqual(harness.watches.rows[created.data["watch_id"]].status, "active")
        self.assertTrue(harness.schedules.rows[created.data["schedule_id"]].enabled)

    async def test_the_tools_carry_the_access_and_roles_the_plan_asks_for(self):
        harness = Harness()
        carried = {tool.id: (tool.access, tool.target_source)
                   for tool in harness.registry.tools.values()}
        self.assertEqual(carried, {
            "watches.create": ("write", "context"),
            "watches.list": ("read", "context"),
            "watches.update": ("write", "context"),
            "watches.pause": ("write", "context"),
            "watches.cancel": ("write", "context"),
            "watches.run_now": ("write", "context"),
        })
        self.assertTrue(all(tool.roles == frozenset({"adult", "child"})
                            for tool in harness.registry.tools.values()))


class WiringTests(unittest.TestCase):
    def state(self, adults: set[str]) -> SimpleNamespace:
        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[],
            settings=Settings(
                api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                tool_adults=frozenset(adults),
            ),
        )

    def registered(self, user_id: str = "ha-user-1") -> Turn:
        turn = Turn(text="keep an eye on the release", user_id=user_id)
        turn._principal = Principal("resident", "verified", "ha_user", kind="adult")
        return turn

    def test_a_registered_speaker_is_offered_the_watch_tools(self):
        registry = pipeline.turn_registry(self.state(set()), self.registered())
        self.assertTrue({
            "watches.create", "watches.list", "watches.update", "watches.pause",
            "watches.cancel", "watches.run_now",
        } <= registry.tools.keys())

    def test_an_unlisted_speaker_gets_no_watch_tool(self):
        turn = Turn(text="keep an eye on the release", user_id="ha-user-2")
        turn._principal = Principal(None, "household", "satellite", shared=True)
        registry = pipeline.turn_registry(self.state(set()), turn)
        for tool_id in ("watches.create", "watches.list", "watches.update", "watches.pause",
                        "watches.cancel", "watches.run_now"):
            self.assertNotIn(tool_id, registry.tools)

    def test_the_watch_words_keep_the_group_for_a_spoken_request(self):
        registry = pipeline.turn_registry(self.state(set()), self.registered())
        for phrase in (QWEN, "keep an eye on the tracking for this package in my mail",
                       "watch for a price drop on that page", "tell me when the release lands"):
            kept = {tool.id for tool in pipeline.matching_tools(registry.tools.values(), phrase)}
            self.assertIn("watches.create", kept, phrase)
        kept = {tool.id for tool in pipeline.matching_tools(
            registry.tools.values(), "turn off the kitchen light")}
        self.assertNotIn("watches.create", kept)


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_watch_phrases_reach_standing_tasks(self):
        router = Router(Catalog())
        for phrase in ("Keep an eye on new Qwen releases", "Watch for the Qwen4 27B release",
                       "Tell me when Qwen4 27B is released", "Do a daily search for Qwen4 27B",
                       "Let me know when the release lands"):
            result = await router.route(RoutingInput(text=phrase))
            self.assertIn("watches", result.capabilities, phrase)
        organized = await router.route(RoutingInput(text="Keep an eye on new Qwen releases"))
        self.assertEqual(organized.expert, "organize")

    async def test_the_capabilities_that_were_already_there_keep_their_own_words(self):
        router = Router(Catalog())
        for phrase, capability in (("Set a timer for five minutes", "timers"),
                                   ("Remind me to call the dentist", "timers"),
                                   ("What's the weather like tomorrow", "weather"),
                                   ("Dim the lights in the hall", "lights")):
            result = await router.route(RoutingInput(text=phrase))
            self.assertIn(capability, result.capabilities, phrase)
            self.assertNotIn("watches", result.capabilities, phrase)

    async def test_a_revision_saved_before_a_built_in_capability_still_loads(self):
        definition = defaults(None).model_dump()
        definition["capabilities"].pop("watches")
        restored = RoutingConfig.model_validate(definition)
        self.assertIn("watches", restored.capabilities)
        self.assertEqual(restored.capabilities["watches"].expert, "organize")


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class WatchToolDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """The tools speak to the real schedules and watches tables and the person's settings row."""

    async def asyncSetUp(self):
        self.owner = f"watch-tool-{uuid4().hex[:8]}"
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            # A run killed halfway leaves its own fixtures behind, and everything else goes with them.
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'watch-tool-%'"))
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Watch tool fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": self.owner})
        self.state = SimpleNamespace(db=self.engine)
        self.registry = Registry(watch_tools(
            ScheduleStore(self.engine), WatchStore(self.engine), owner=self.owner,
            settings=lambda: identity.person_settings(self.state, self.owner),
        ))
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": self.owner})

    async def invoke(self, tool: str, arguments: dict) -> Decision:
        return await self.executor.invoke(
            tool, arguments, Context(uuid4(), Actor(self.owner, "adult"), allow_writes=True), Budget(),
        )

    async def scalar(self, statement: str, **parameters):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), parameters)

    async def row(self, statement: str, **parameters):
        async with self.engine.connect() as connection:
            return (await connection.execute(text(statement), parameters)).mappings().one()

    async def test_a_watch_is_stored_listed_brought_forward_paused_and_cancelled(self):
        before = datetime.now(timezone.utc)
        created = await self.invoke("watches.create", {"instruction": QWEN})
        self.assertEqual(created.status, "applied")
        schedule = await self.row("""
            SELECT kind, title, message, rrule, dtstart, timezone, next_run_at, until, enabled,
                created_by
            FROM schedules WHERE id = :id
        """, id=created.data["schedule_id"])
        self.assertEqual((schedule["kind"], schedule["created_by"]), ("automation", "voice"))
        self.assertEqual((schedule["title"], schedule["message"]), (QWEN, QWEN))
        self.assertEqual((schedule["rrule"], schedule["timezone"]), (DEFAULT_RULE, "Europe/Copenhagen"))
        self.assertEqual(schedule["next_run_at"], next_nine(before))
        self.assertEqual(schedule["dtstart"], next_nine(before))
        self.assertIsNone(schedule["until"])
        self.assertTrue(schedule["enabled"])
        watch = await self.row("""
            SELECT person_key, title, instruction, schedule_id, tools, condition, status, runs, kind
            FROM automations WHERE id = :id
        """, id=created.data["watch_id"])
        self.assertEqual(watch["person_key"], self.owner)
        self.assertEqual((watch["tools"], watch["condition"]), (["web_search", "web.fetch"], "change"))
        self.assertEqual((watch["status"], watch["runs"], watch["kind"]), ("active", 0, "watch"))
        self.assertEqual(watch["schedule_id"], created.data["schedule_id"])

        listed = await self.invoke("watches.list", {})
        self.assertEqual([entry["id"] for entry in listed.data["watches"]], [created.data["watch_id"]])
        self.assertTrue(listed.data["watches"][0]["enabled"])
        self.assertEqual(listed.data["watches"][0]["next_run_at"],
                         next_nine(before).astimezone(COPENHAGEN).isoformat())

        self.assertEqual(
            (await self.invoke("watches.pause", {"match": "qwen"})).data["outcome"], "paused")
        self.assertIs(await self.scalar(
            "SELECT enabled FROM schedules WHERE id = :id", id=created.data["schedule_id"]), False)

        await ScheduleStore(self.engine).set_enabled(
            created.data["schedule_id"], True, person_key=self.owner)
        self.assertEqual(
            (await self.invoke("watches.run_now", {"match": "qwen"})).data["outcome"], "not_active")
        started = datetime.now(timezone.utc)
        await WatchStore(self.engine).set_status(
            created.data["watch_id"], "active", person_key=self.owner)
        due = await self.invoke("watches.run_now", {"match": "qwen"})
        self.assertEqual(due.status, "applied")
        self.assertGreaterEqual(datetime.fromisoformat(due.data["next_run_at"]), started)
        self.assertLessEqual(await self.scalar(
            "SELECT next_run_at FROM schedules WHERE id = :id", id=created.data["schedule_id"]),
            datetime.now(timezone.utc))

        cancelled = await self.invoke("watches.cancel", {"match": "qwen"})
        self.assertEqual(cancelled.data["outcome"], "cancelled")
        self.assertEqual(await self.scalar(
            "SELECT status FROM automations WHERE id = :id", id=created.data["watch_id"]), "done")
        self.assertIs(await self.scalar(
            "SELECT enabled FROM schedules WHERE id = :id", id=created.data["schedule_id"]), False)
        self.assertEqual(await self.scalar(
            "SELECT count(*) FROM automations WHERE kind = 'watch' AND person_key = :key",
            key=self.owner), 1)
        self.assertEqual(await self.scalar(
            "SELECT count(*) FROM watches WHERE person_key = :key", key=self.owner), 0)


    async def test_update_keeps_the_stored_trigger_when_changing_every_or_until(self):
        created = await self.invoke("watches.create", {"instruction": QWEN})
        watch_id = created.data["watch_id"]
        schedule_id = created.data["schedule_id"]
        await WatchStore(self.engine).update(
            watch_id, WatchChange(timezone="America/New_York"))
        until = datetime.now(timezone.utc) + timedelta(days=7)

        every = await self.invoke("watches.update", {
            "id": watch_id, "every": "every 2 hours",
        })
        self.assertEqual(every.status, "applied", every)
        schedule = await self.row("""
            SELECT kind, rrule, timezone, until, enabled FROM schedules WHERE id = :id
        """, id=schedule_id)
        self.assertEqual((schedule["kind"], schedule["rrule"], schedule["timezone"]),
                         ("automation", "FREQ=HOURLY;INTERVAL=2", "America/New_York"))
        self.assertTrue(schedule["enabled"])
        self.assertEqual(every.data["trigger"]["rrule"], "FREQ=HOURLY;INTERVAL=2")
        self.assertEqual(every.data["trigger"]["timezone"], "America/New_York")

        dated = await self.invoke("watches.update", {
            "id": watch_id, "until": "in 7 days",
        })
        self.assertEqual(dated.status, "applied", dated)
        row = await self.row("""
            SELECT kind, rrule, timezone, until, enabled FROM schedules WHERE id = :id
        """, id=schedule_id)
        self.assertEqual((row["kind"], row["rrule"], row["timezone"]),
                         ("automation", "FREQ=HOURLY;INTERVAL=2", "America/New_York"))
        self.assertIsNotNone(row["until"])
        self.assertLess(abs((row["until"] - until).total_seconds()), 60)
        self.assertTrue(row["enabled"])
        self.assertEqual(dated.data["trigger"]["timezone"], "America/New_York")
        self.assertIsNotNone(dated.data["trigger"].get("until"))

        cleared = await self.invoke("watches.update", {"id": watch_id, "until": None})
        self.assertEqual(cleared.status, "applied", cleared)
        row = await self.row("""
            SELECT rrule, timezone, until, enabled FROM schedules WHERE id = :id
        """, id=schedule_id)
        self.assertEqual((row["rrule"], row["timezone"]), ("FREQ=HOURLY;INTERVAL=2", "America/New_York"))
        self.assertIsNone(row["until"])
        self.assertTrue(row["enabled"])

        manual = await self.invoke("watches.update", {"id": watch_id, "every": None})
        self.assertEqual(manual.status, "applied", manual)
        self.assertEqual(manual.data["trigger"]["type"], "manual")
        self.assertIs(await self.scalar(
            "SELECT enabled FROM schedules WHERE id = :id", id=schedule_id), False)
