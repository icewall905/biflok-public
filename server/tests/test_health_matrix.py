"""HB-20 Matrix health room: fake Matrix transport and store/chat fakes, no DB or network."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import httpx

from biflok import conversation, matrix_bot
from biflok.conversation import Reply
from biflok.health import chat as health_chat, store as health_store
from biflok.health.models import HealthProfile
from biflok.identity import Principal
from biflok.matrix_bot import MatrixLoop, Message

BOT = "@biflok:matrix.test"
ALICE = "@alice:matrix.test"
BOB = "@bob:matrix.test"
ROOM = "!health:matrix.test"
OTHER_ROOM = "!other:matrix.test"
ALICE_PRINCIPAL = Principal("alice", "verified", "matrix", (), "adult")
BOB_PRINCIPAL = Principal("bob", "verified", "matrix", (), "adult")
PHOTO = b"\xff\xd8\xff\xe0fixture\xff\xd9"


class MatrixHealthRoomTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sent, self.requests, self.turns = [], [], []
        self.principals = {ALICE: ALICE_PRINCIPAL, BOB: BOB_PRINCIPAL}
        self.profiles = {}
        self.client = httpx.AsyncClient(
            base_url="https://matrix.test", transport=httpx.MockTransport(self.respond))
        self.addAsyncCleanup(self.client.aclose)
        self.loop = MatrixLoop(SimpleNamespace(state=SimpleNamespace(db=object(), secret_box=None)))
        self.loop.user_id = BOT

        async def principal_for(state, mxid, *, shared=False):
            return self.principals.get(mxid)

        async def get_profile(engine, person_key):
            return self.profiles.get(person_key)

        async def list_profiles(engine):
            return [profile for profile in self.profiles.values() if profile is not None
                    and profile.enabled and profile.healthhub_account_id is not None]

        async def list_rooms(engine):
            return [profile for profile in self.profiles.values() if profile is not None
                    and profile.matrix_room is not None]

        async def old_answer(turn, app, source, *, allow_home_control=False, on_hold=None):
            self.turns.append((turn.text, source, turn._principal))
            return Reply(turn_id=turn.turn_id, conversation_id=turn.conversation_id,
                         text="Old reply"), 1

        async def has_history(principal, message):
            return True

        for patcher in (
            patch.object(matrix_bot.identity, "matrix_principal", principal_for),
            patch.object(health_store, "get_profile", get_profile),
            patch.object(health_store, "list_connected_profiles", list_profiles),
            patch.object(health_store, "list_profiles_with_rooms", list_rooms, create=True),
            patch.object(conversation, "run_turn", old_answer),
            patch.object(self.loop, "has_stored_history", has_history),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def set_profile(self, person_key: str, room: str | None, *, enabled: bool = True,
                    healthhub_account_id: int | None = None) -> None:
        self.profiles[person_key] = HealthProfile(
            person_key=person_key, matrix_room=room, enabled=enabled,
            healthhub_account_id=healthhub_account_id)

    def respond(self, request):
        self.requests.append(request)
        if "/media/" in request.url.path:
            return httpx.Response(200, content=PHOTO, headers={"content-type": "image/jpeg"})
        if "/send/m.room.message/" in request.url.path:
            self.sent.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"event_id": "$reply"})
        if "/receipt/" in request.url.path or "/typing/" in request.url.path:
            return httpx.Response(200, json={})
        return httpx.Response(404, json={})

    def msg(self, body="hello", *, sender=ALICE, room=ROOM, event_id="$m1", image=None):
        return Message(room_id=room, event_id=event_id, sender=sender, body=body,
                       mentions=(), shared=False, image=image)

    async def answer(self, message, allowed=frozenset()):
        return await self.loop.answer(message, self.client, set(allowed))

    async def test_linked_person_in_their_health_room_uses_health_chat_and_replies_there(self):
        self.set_profile("alice", ROOM)
        calls = []

        async def turn(person, text, images=(), *, state, note_later):
            calls.append((person, text, tuple(images)))
            return health_chat.ChatResult(text="Hale says hello")

        with patch.object(health_chat, "turn", turn):
            answered = await self.answer(self.msg("log my lunch"))
        self.assertTrue(answered)
        self.assertEqual(calls, [(ALICE_PRINCIPAL, "log my lunch", ())])
        self.assertEqual(self.turns, [])
        self.assertEqual([payload["body"] for _, payload in self.sent], ["Hale says hello"])
        self.assertIn(f"/rooms/{ROOM}/send/m.room.message/", self.sent[0][0])
        paths = [request.url.path for request in self.requests]
        self.assertTrue(any("/receipt/m.read/" in path for path in paths))
        self.assertTrue(any(f"/typing/{BOT}" in path for path in paths))

    async def test_the_same_message_in_another_room_keeps_the_old_path(self):
        self.set_profile("alice", ROOM)
        calls = []

        async def turn(*args, **kwargs):
            calls.append(args)
            return health_chat.ChatResult(text="not used")

        with patch.object(health_chat, "turn", turn):
            answered = await self.answer(self.msg("log my lunch", room=OTHER_ROOM))
        self.assertTrue(answered)
        self.assertEqual(calls, [])
        self.assertEqual([(text, source) for text, source, _ in self.turns],
                         [("log my lunch", "matrix")])
        self.assertEqual([payload["body"] for _, payload in self.sent], ["Old reply"])

    async def test_someone_else_in_the_health_room_is_ignored_at_debug(self):
        self.set_profile("alice", ROOM)
        calls = []

        async def turn(*args, **kwargs):
            calls.append(args)
            return health_chat.ChatResult(text="not used")

        for sender in (BOB, "@stranger:matrix.test"):
            with self.subTest(sender=sender), patch.object(health_chat, "turn", turn), \
                    self.assertLogs(matrix_bot.logger, level="DEBUG") as logs:
                answered = await self.answer(self.msg("let me in", sender=sender))
            self.assertFalse(answered)
            self.assertEqual((calls, self.turns, self.sent), ([], [], []))
            self.assertTrue(any(record.levelname == "DEBUG" and "health room" in record.getMessage()
                                and sender in record.getMessage() for record in logs.records))

    async def test_linked_person_without_a_health_room_keeps_the_old_path(self):
        async def turn(*args, **kwargs):
            raise AssertionError("health chat must not run without a health room")

        for stored in (None, "", "   "):
            with self.subTest(matrix_room=stored), patch.object(health_chat, "turn", turn):
                self.set_profile("alice", stored)
                self.turns.clear()
                self.sent.clear()
                answered = await self.answer(self.msg("hello", room=ROOM))
            self.assertTrue(answered)
            self.assertEqual(len(self.turns), 1)
            self.assertEqual([payload["body"] for _, payload in self.sent], ["Old reply"])

    async def test_an_allowlisted_non_linked_sender_keeps_the_old_path(self):
        self.set_profile("alice", ROOM)
        sender = "@family:matrix.test"
        self.principals[sender] = None
        answered = await self.answer(self.msg("hello", sender=sender, room=OTHER_ROOM),
                                     allowed={sender})
        self.assertTrue(answered)
        self.assertEqual(len(self.turns), 1)
        self.assertEqual(self.turns[0][2].person_key, None)
        self.assertEqual(self.turns[0][2].source, "matrix_allowlist")
        self.assertEqual([payload["body"] for _, payload in self.sent], ["Old reply"])

    async def test_health_errors_are_safe_and_do_not_crash_or_leak(self):
        self.set_profile("alice", ROOM)
        secret = "super-secret-token body content"

        async def boom(*args, **kwargs):
            raise RuntimeError(secret)

        async def refused(*args, **kwargs):
            raise health_chat.HealthChatError("Connect HealthHub under Accounts first.",
                                              "not_connected")

        with patch.object(health_chat, "turn", boom), \
                self.assertLogs(matrix_bot.logger, level="WARNING") as logs:
            answered = await self.answer(self.msg("private message here"))
        self.assertTrue(answered)
        self.assertEqual([payload["body"] for _, payload in self.sent], [matrix_bot.APOLOGY])
        output = "\n".join(logs.output)
        self.assertNotIn(secret, output)
        self.assertNotIn("private message here", output)
        self.assertNotIn(secret, self.sent[0][1]["body"])

        self.sent.clear()
        with patch.object(health_chat, "turn", refused), \
                self.assertLogs(matrix_bot.logger, level="WARNING") as logs:
            answered = await self.answer(self.msg("another message", event_id="$m2"))
        self.assertTrue(answered)
        self.assertEqual([payload["body"] for _, payload in self.sent],
                         ["Connect HealthHub under Accounts first."])
        self.assertNotIn("another message", "\n".join(logs.output))

    async def test_health_room_id_is_trimmed_and_case_sensitive(self):
        calls = []

        async def turn(person, text, images=(), *, state, note_later):
            calls.append((person, text))
            return health_chat.ChatResult(text="Hale")

        with patch.object(health_chat, "turn", turn):
            self.set_profile("alice", f"  {ROOM}  ")
            self.assertTrue(await self.answer(self.msg("hello")))
            self.assertEqual(len(calls), 1)

            self.set_profile("alice", ROOM.upper())
            calls.clear()
            self.assertTrue(await self.answer(self.msg("hello", event_id="$m2")))
        self.assertEqual(calls, [])
        self.assertEqual(len(self.turns), 1)

    async def test_foreign_sender_in_a_disabled_or_unconnected_owners_room_is_ignored(self):
        for label, profile_args in (
            ("disabled", {"enabled": False, "healthhub_account_id": 1}),
            ("unconnected", {"enabled": True, "healthhub_account_id": None}),
        ):
            with self.subTest(label=label):
                self.profiles.clear()
                self.turns.clear()
                self.sent.clear()
                self.set_profile("alice", ROOM, **profile_args)
                calls = []

                async def turn(*args, **kwargs):
                    calls.append(args)
                    return health_chat.ChatResult(text="not used")

                with patch.object(health_chat, "turn", turn), \
                        self.assertLogs(matrix_bot.logger, level="DEBUG") as logs:
                    answered = await self.answer(self.msg("let me in", sender=BOB))
                self.assertFalse(answered)
                self.assertEqual((calls, self.turns, self.sent), ([], [], []))
                self.assertTrue(any(record.levelname == "DEBUG"
                                    and "health room" in record.getMessage()
                                    and BOB in record.getMessage() for record in logs.records))

    async def test_owner_of_a_disabled_or_unconnected_room_still_reaches_health_chat(self):
        for label, profile_args in (
            ("disabled", {"enabled": False, "healthhub_account_id": 1}),
            ("unconnected", {"enabled": True, "healthhub_account_id": None}),
        ):
            with self.subTest(label=label):
                self.profiles.clear()
                self.turns.clear()
                self.sent.clear()
                self.set_profile("alice", ROOM, **profile_args)
                calls = []

                async def turn(person, text, images=(), *, state, note_later):
                    calls.append((person, text))
                    if profile_args["healthhub_account_id"] is None:
                        raise health_chat.HealthChatError(
                            "Connect HealthHub under Accounts first.", "not_connected")
                    return health_chat.ChatResult(text="Hale says hello")

                with patch.object(health_chat, "turn", turn):
                    if profile_args["healthhub_account_id"] is None:
                        with self.assertLogs(matrix_bot.logger, level="WARNING"):
                            answered = await self.answer(self.msg("log my lunch"))
                    else:
                        answered = await self.answer(self.msg("log my lunch"))
                self.assertTrue(answered)
                self.assertEqual(calls, [(ALICE_PRINCIPAL, "log my lunch")])
                self.assertEqual(self.turns, [])
                expected = ("Connect HealthHub under Accounts first."
                            if profile_args["healthhub_account_id"] is None else "Hale says hello")
                self.assertEqual([payload["body"] for _, payload in self.sent], [expected])

    async def test_pictures_in_the_health_room_reach_health_chat(self):
        self.set_profile("alice", ROOM)
        seen = []

        async def turn(person, text, images=(), *, state, note_later):
            seen.append((person, text, tuple(images)))
            return health_chat.ChatResult(text="Looks good")

        with patch.object(health_chat, "turn", turn):
            answered = await self.answer(
                self.msg("what is this?", image="mxc://matrix.test/abc"))
        self.assertTrue(answered)
        person, text, images = seen[0]
        self.assertEqual((person, text), (ALICE_PRINCIPAL, "what is this?"))
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0].startswith("data:image/jpeg;base64,"))
        self.assertEqual([payload["body"] for _, payload in self.sent], ["Looks good"])
