"""Registered identities and audience-scoped recall."""

import os
from types import SimpleNamespace
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.conversation import Turn, conversation_key, identity_gap_line
from biflok.db import database_url
from biflok.identity import Principal, choose, person_settings, resolve
from biflok.memory import MemoryStore
from biflok.pipeline import (IDENTITY_REPLY, PROFILE_REPLY, SHARED_ROOM_REPLY, UNLINKED_REPLY,
                                room_timer_owner, scheduling_owner, withheld_personal_reply)

SHARED_ROOM_GAP = (
    "Personal tools — calendar, mail, reminders, timers, lists and packages — are not available in a "
    "shared conversation. If the request needs one, say it has to be asked in a direct conversation "
    "with Biflok. Never say you have no such tool or that the capability does not exist: it exists, "
    "and only this room is the wrong place for it."
)

IDENTITY_GAP = (
    "Personal tools — calendar, mail, reminders, timers, lists and packages — are not available "
    "this turn because Biflok is not acting for a person allowed to use them. If the request needs "
    "one, say you did not catch who is speaking and how to say it, naming what was asked for: "
    "\"I didn't catch who's speaking — say 'it's Hugo' and I'll check your calendar.\" Say that "
    "their profile does not allow it instead when it is the profile that is missing. Never say you "
    "have no such tool, that you cannot do it, or that the capability does not exist: it exists, and "
    "only who is asking is missing."
)


class SpeakerContextTests(unittest.TestCase):
    def test_registered_account_wins_conflict(self):
        turn = Turn(text="Who is speaking?", user_id="account", speaker={"status": "recognized", "id": "voice"})
        principal = choose(turn, {"ha_user": {"key": "alex", "kind": "adult"},
                                  "speaker_id": {"key": "sam", "kind": "child"}})
        self.assertEqual((principal.person_key, principal.trust, principal.reasons), ("alex", "verified", ("conflict",)))

    def test_shared_devices_never_resolve_from_device_mapping(self):
        turn = Turn(text="Hello", satellite_id="assist_satellite.example", device_id="device")
        self.assertEqual(choose(turn, {"device": {"key": "alex", "kind": "adult"}}).trust, "household")

    def test_probable_cannot_schedule_and_followups_are_namespaced(self):
        turn = Turn(text="Hello", conversation_id="session", speaker={"status": "probable", "id": "voice"})
        turn._principal = choose(turn, {"speaker_id": {"key": "alex", "kind": "adult"}})
        self.assertEqual(turn._principal.trust, "probable")
        self.assertIsNone(scheduling_owner(None, turn))
        other = turn.model_copy()
        other._principal = Principal("sam", "recognized", "speaker_id", kind="adult")
        self.assertNotEqual(conversation_key(turn), conversation_key(other))
        self.assertEqual(scheduling_owner(None, other), "sam")

    def test_recognized_adult_with_personal_tools_needs_no_identity_gap_line(self):
        turn = Turn(text="Hello", satellite_id="assist_satellite.office")
        turn._principal = Principal("hugo", "recognized", "speaker_id", kind="adult")
        speaks_for_person = scheduling_owner(None, turn) is not None
        self.assertTrue(speaks_for_person)
        self.assertEqual(identity_gap_line(turn._principal, speaks_for_person), "")

    def test_device_mapped_person_needs_no_identity_gap_line(self):
        self.assertEqual(identity_gap_line(Principal("hugo", "recognized", "device", kind="adult"), True), "")

    def test_group_chat_is_told_the_room_is_the_wrong_place(self):
        for principal in (Principal("hugo", "verified", "matrix", kind="adult", shared=True),
                          Principal(None, "verified", "matrix", shared=True)):
            with self.subTest(principal=principal):
                self.assertEqual(identity_gap_line(principal, False), SHARED_ROOM_GAP)
                self.assertEqual(identity_gap_line(principal, True), "")

    def test_a_recognized_guest_without_personal_tools_is_told_the_profile_does_not_allow_it(self):
        # A guest voice is recognised, so trust alone would stay silent while the tool
        # registry offers nothing. The line follows the capability, not the trust.
        guest = Principal("stranger", "recognized", "speaker_id", kind="guest")
        self.assertEqual(identity_gap_line(guest, False), IDENTITY_GAP)
        self.assertEqual(identity_gap_line(guest, True), "")

    def test_a_personal_request_without_a_person_is_answered_without_the_model(self):
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
        calendar = Turn(text="Please delete the test event from my calendar",
                        satellite_id="assist_satellite.office")
        calendar._principal = Principal(None, "household", "satellite", reasons=("no mapped identity",))
        self.assertEqual(withheld_personal_reply(state, calendar), IDENTITY_REPLY)
        for text in ("Remind me to buy milk", "What is in my diary tomorrow?", "Any parcels today?"):
            with self.subTest(text=text):
                turn = Turn(text=text, satellite_id="assist_satellite.office")
                turn._principal = Principal(None, "household", "satellite")
                self.assertEqual(withheld_personal_reply(state, turn), IDENTITY_REPLY)
        # The shopping list is the household's: anyone at a satellite may use it (turn 624).
        shopping = Turn(text="Add milk to the shopping list", satellite_id="assist_satellite.office")
        shopping._principal = Principal(None, "household", "satellite")
        self.assertIsNone(withheld_personal_reply(state, shopping))

    def test_a_request_the_house_can_answer_is_left_alone(self):
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
        for text in ("What is the weather today?", "List the lights in the kitchen",
                     "Turn on the office lamp", "That reminds me, what is the weather tomorrow?",
                     "What is the agenda for the match tonight?", "Is anything tracking in the hall?",
                     "Read me the list of film times", "Play some jazz",
                     "Any packages arrived at the neighbours?"):
            with self.subTest(text=text):
                turn = Turn(text=text, satellite_id="assist_satellite.office")
                turn._principal = Principal(None, "household", "satellite")
                self.assertIsNone(withheld_personal_reply(state, turn))

    def test_a_personal_request_from_a_person_is_left_to_the_tools(self):
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
        turn = Turn(text="Please delete the test event from my calendar",
                    satellite_id="assist_satellite.office")
        turn._principal = Principal("hugo", "recognized", "speaker_id", kind="adult")
        self.assertIsNone(withheld_personal_reply(state, turn))

    def test_an_identified_speaker_without_the_permission_hears_about_the_profile(self):
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
        for principal in (Principal("stranger", "recognized", "speaker_id", kind="guest"),
                          Principal("lena", "recognized", "speaker_id", kind="child",
                                    permissions={"recognized": {"schedule": False}})):
            with self.subTest(principal=principal):
                turn = Turn(text="What is on my calendar tomorrow?",
                            satellite_id="assist_satellite.office")
                turn._principal = principal
                self.assertEqual(withheld_personal_reply(state, turn), PROFILE_REPLY)

    def test_an_unlinked_account_hears_about_the_link(self):
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
        turn = Turn(text="What is on my calendar tomorrow?", conversation_id="matrix:direct")
        turn._principal = Principal(None, "verified", "matrix_allowlist")
        self.assertEqual(withheld_personal_reply(state, turn), UNLINKED_REPLY)

    def test_a_personal_request_in_a_shared_room_names_the_room(self):
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
        turn = Turn(text="What is on my calendar tomorrow?", conversation_id="matrix:room")
        turn._principal = Principal("hugo", "verified", "matrix", kind="adult", shared=True)
        self.assertEqual(withheld_personal_reply(state, turn), SHARED_ROOM_REPLY)

    def test_a_deployment_with_tools_off_leaves_its_own_message(self):
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=False))
        turn = Turn(text="Please delete the test event from my calendar",
                    satellite_id="assist_satellite.office")
        turn._principal = Principal(None, "household", "satellite")
        self.assertIsNone(withheld_personal_reply(state, turn))

    def test_turns_1741_1742_anyone_at_a_speaker_owns_the_rooms_timers(self):
        satellite = "assist_satellite.kitchen_speaker_assist_satellite"
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
        for principal, text in (
            (Principal("lily", "probable", "speaker_id", kind="child", shared=True),
             "Is there a timer for ten minutes?"),
            (Principal(None, "household", "satellite", ("no mapped identity",), shared=True),
             "I'm a guest. Please set a timer for 10 minutes."),
            (Principal("visitor", "recognized", "speaker_id", kind="guest", shared=True),
             "Set me a timer for five minutes"),
            (Principal(None, "unknown", "none", shared=True), "How long is left on my timer?"),
        ):
            with self.subTest(text=text, principal=principal):
                turn = Turn(text=text, satellite_id=satellite, area_id="kitchen")
                turn._principal = principal
                self.assertIsNone(scheduling_owner(state, turn))
                self.assertEqual(room_timer_owner(turn), f"household:{satellite}")
                self.assertIsNone(withheld_personal_reply(state, turn))
                gap = identity_gap_line(principal, False, room_timers=room_timer_owner(turn) is not None)
                self.assertNotIn("reminders, timers", gap)
                self.assertIn("never ask who is speaking", gap)
        # A personal family next to the timer is still refused without a person.
        turn = Turn(text="Set me a timer and remind me to call mum", satellite_id=satellite)
        turn._principal = Principal(None, "household", "satellite", shared=True)
        self.assertEqual(withheld_personal_reply(state, turn), IDENTITY_REPLY)

    def test_room_timers_need_a_speaker_and_the_household_switch(self):
        state = SimpleNamespace(settings=SimpleNamespace(tools_enabled=True))
        nowhere = Turn(text="Set me a timer for five minutes")
        nowhere._principal = Principal(None, "unknown", "none")
        self.assertIsNone(room_timer_owner(nowhere))
        self.assertEqual(withheld_personal_reply(state, nowhere), IDENTITY_REPLY)
        switched_off = Turn(text="Set me a timer for five minutes", satellite_id="assist_satellite.office")
        switched_off._principal = Principal(None, "household", "satellite", shared=True)
        switched_off._household_control = False
        self.assertIsNone(room_timer_owner(switched_off))
        self.assertEqual(withheld_personal_reply(state, switched_off), IDENTITY_REPLY)
        group = Turn(text="Set me a timer for five minutes", conversation_id="matrix:room",
                     satellite_id="assist_satellite.office")
        group._principal = Principal("hugo", "verified", "matrix", kind="adult", shared=True)
        self.assertIsNone(room_timer_owner(group))

    def test_household_satellite_without_a_person_is_told_to_ask_who_is_asking(self):
        principal = Principal(None, "household", "satellite", reasons=("no mapped identity",))
        self.assertEqual(identity_gap_line(principal, False), IDENTITY_GAP)

    def test_probable_speaker_is_told_to_ask_who_is_asking(self):
        self.assertEqual(identity_gap_line(Principal("someone", "probable", "speaker_id"), False), IDENTITY_GAP)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class RegistryPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_recall_excludes_other_people_shared_and_untrusted_turns(self):
        engine = create_async_engine(database_url())
        self.addAsyncCleanup(engine.dispose)
        tag = uuid4().hex[:12]
        alex, sam = "alex-" + tag, "sam-" + tag
        marker = "fixture" + tag

        async def cleanup():
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM memories WHERE content LIKE :pattern"), {"pattern": marker + "%"})
                await conn.execute(text("DELETE FROM people WHERE key IN (:alex, :sam)"), {"alex": alex, "sam": sam})

        self.addAsyncCleanup(cleanup)
        async with engine.begin() as conn:
            await conn.execute(text("INSERT INTO people (key, display_name, kind) VALUES (:alex, 'Alex', 'adult'), (:sam, 'Sam', 'adult')"),
                               {"alex": alex, "sam": sam})
            await conn.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust) VALUES (:alex, 'speaker_id', :tag, 'recognized')
            """), {"alex": alex, "tag": tag})
            await conn.execute(text("""
                INSERT INTO memories (person, scope, sensitivity, category, content) VALUES
                (:alex, 'person', 'private', 'fact', :private),
                (:sam, 'person', 'normal', 'fact', :other),
                ('household', 'household', 'normal', 'fact', :shared),
                ('household', 'household', 'private', 'fact', :shared_private)
            """), {
                "alex": alex, "sam": sam, "private": marker + " private", "other": marker + " other",
                "shared": marker + " shared", "shared_private": marker + " household private",
            })

        embedding = [1.0] + [0.0] * 383
        async with engine.begin() as conn:
            await conn.execute(text("""
                UPDATE memories SET embedding = CAST(CAST(:vector AS text) AS vector)
                WHERE content = :content
            """), {"vector": str(embedding), "content": marker + " private"})

        state = SimpleNamespace(db=engine)
        turn = Turn(text=marker, speaker={"status": "recognized", "id": tag})
        principal = await resolve(turn, state, authenticated_ha=True)
        self.assertEqual(principal.person_key, alex)
        self.assertIsNone((await resolve(turn, state)).person_key)
        cases = [
            (principal, {"private", "shared"}),
            (Principal(sam, "recognized", "speaker_id"), {"other", "shared"}),
            (Principal(alex, "recognized", "speaker_id", shared=True), {"shared"}),
            (Principal(alex, "probable", "speaker_id"), {"shared"}),
            (Principal(None, "household", "satellite", shared=True), {"shared"}),
            (Principal(None, "unknown", "none"), {"shared"}),
        ]
        for actor, expected in cases:
            with self.subTest(actor=actor):
                rows = await MemoryStore(engine).relevant_for(actor, marker, 10)
                self.assertEqual({row.content.removeprefix(marker + " ") for row in rows}, expected)

        semantic_own = await MemoryStore(engine).relevant_for(principal, "unrelated query", 10, embedding)
        self.assertIn(marker + " private", {row.content for row in semantic_own})
        for actor, _ in cases[1:]:
            semantic_other = await MemoryStore(engine).relevant_for(actor, "unrelated query", 10, embedding)
            self.assertNotIn(marker + " private", {row.content for row in semantic_other})


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class PersonSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_timezone_preferences_and_enabled_channels_at_once(self):
        engine = create_async_engine(database_url())
        self.addAsyncCleanup(engine.dispose)
        key = "alex-" + uuid4().hex[:12]
        params = {"key": key}

        async def cleanup():
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM people WHERE key = :key"), params)

        self.addAsyncCleanup(cleanup)
        async with engine.begin() as conn:
            await conn.execute(text("""
                INSERT INTO people (key, display_name, kind, language, timezone)
                VALUES (:key, 'Alex', 'adult', 'da', 'Europe/Copenhagen')
            """), params)
            await conn.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence) VALUES
                (:key, 'morning_time', '"06:30"'::jsonb, 'explicit', 1),
                (:key, 'emoji', 'true'::jsonb, 'explicit', 1)
            """), params)
            await conn.execute(text("""
                INSERT INTO person_channels (person_key, kind, target, priority, quiet_hours, enabled) VALUES
                (:key, 'ha_notify', 'notify.alex_phone', 1, '{"start": "22:00", "end": "07:00"}'::jsonb, true),
                (:key, 'matrix', '!room:example', 2, NULL, false)
            """), params)

        settings = await person_settings(SimpleNamespace(db=engine), key)
        self.assertEqual((settings.timezone, settings.language), ("Europe/Copenhagen", "da"))
        self.assertEqual(settings.preferences, {"morning_time": "06:30", "emoji": True})
        self.assertEqual(settings.channels, ({
            "kind": "ha_notify", "target": "notify.alex_phone", "priority": 1,
            "quiet_hours": {"start": "22:00", "end": "07:00"},
        },))

        async with engine.begin() as conn:
            await conn.execute(text("UPDATE people SET enabled = false WHERE key = :key"), params)
        self.assertIsNone(await person_settings(SimpleNamespace(db=engine), key))
        self.assertIsNone(await person_settings(SimpleNamespace(db=engine), "nobody"))
