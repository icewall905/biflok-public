"""The house's music against a fake Home Assistant: what is played, where, and what is refused.

Every request goes through an ``httpx.MockTransport`` the group is handed as
``state.music_transport``, so no speaker anywhere starts playing: the fake records the
service and the body and answers as a Music Assistant player would.
"""

import asyncio
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from uuid import uuid4

import httpx
from pydantic import ValidationError

from biflok import identity, music
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools import music as music_tool
from biflok.tools.music import ControlArguments, PlayArguments, music_tools
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry

WHOLE = "media_player.whole_house"
KITCHEN = "media_player.kitchen_speaker_3"
OFFICE = "media_player.respeaker_xvf3800_assistant"

PLAYERS = [
    {"entity_id": WHOLE, "name": "Whole house!", "state": "idle",
     "group_members": [KITCHEN], "volume_level": 0.6},
    {"entity_id": KITCHEN, "name": "Kitchen speaker", "state": "idle",
     "group_members": [], "volume_level": 0.4},
]

SEARCH = [
    {"title": "Midnight Jazz", "media_class": "album", "media_content_id": "library://album/1", "can_play": True},
    {"title": "Jazz for dinner", "media_class": "playlist", "media_content_id": "library://playlist/7", "can_play": True},
    {"title": "Cafe Jazz", "media_class": "artist", "media_content_id": "library://artist/3", "can_play": True},
]


class Fake:
    """A Home Assistant that answers like Music Assistant and remembers what it was asked."""

    def __init__(self, *, search=None, browse=None, players=None, control_result="apply") -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[tuple[str, dict]] = []
        self.search = SEARCH if search is None else search
        self.browse = browse if browse is None else browse
        self.players = PLAYERS if players is None else players
        self.playing = set()
        self.control_result = control_result
        self.control_states = {}
        self.volumes = {}
        self.track_ids = {}
        # Other entities Home Assistant lists: televisions, Cast speakers, satellites.
        self.extra: list[dict] = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            path = request.url.path
            body = json.loads(request.content or b"{}")
            self.bodies.append((path.rsplit("/", 1)[-1], body))
            if path == "/api/states":
                return httpx.Response(200, json=[
                    {"entity_id": player["entity_id"], "state": player["state"],
                     "attributes": {"friendly_name": player["name"], "active_queue": "q-" + player["entity_id"],
                                    "group_members": player["group_members"],
                                    "volume_level": player["volume_level"],
                                    **{key: player[key] for key in ("area_id", "media_title", "media_artist")
                                       if key in player}}}
                    for player in self.players
                ] + self.extra)
            if "/api/states/" in path:
                entity = path.rsplit("/", 1)[-1]
                state = self.control_states.get(entity, "playing" if entity in self.playing else "idle")
                named = next((player["name"] for player in self.players
                              if player["entity_id"] == entity), entity)
                return httpx.Response(200, json={"entity_id": entity, "state": state, "attributes": {
                    "friendly_name": named,
                    "media_title": "Jazz for dinner" if state == "playing" else None,
                    "media_artist": "Various" if state == "playing" else None,
                    "volume_level": self.volumes.get(entity, 0.3),
                    "media_content_id": self.track_ids.get(entity, "fixture-first"),
                }})
            if path.endswith("/search_media"):
                player = body["entity_id"]
                return httpx.Response(200, json={"service_response": {player: {"result": self.search}}})
            if path.endswith("/browse_media"):
                player = body["entity_id"]
                return httpx.Response(200, json={"service_response": {player: {"children": self.browse}}})
            if path.endswith("/play_media"):
                self.playing.add(body["entity_id"])
                return httpx.Response(200, json=[])
            if "/api/services/media_player/" in path:
                if self.control_result == "timeout":
                    raise httpx.ReadTimeout("Fixture timeout", request=request)
                if self.control_result == "refuse":
                    return httpx.Response(403)
                if self.control_result == "apply":
                    player = body["entity_id"]
                    service = path.rsplit("/", 1)[-1]
                    if service == "volume_set":
                        self.volumes[player] = body["volume_level"]
                    if service in {"media_pause", "media_play", "media_stop"}:
                        self.control_states[player] = {
                            "media_pause": "paused", "media_play": "playing", "media_stop": "idle",
                        }[service]
                    if service in {"media_next_track", "media_previous_track"}:
                        self.track_ids[player] = "fixture-second"
            return httpx.Response(200, json=[])

        return httpx.MockTransport(handle)

    def service(self, name: str) -> dict:
        return next(body for service, body in self.bodies if service == name)


def settings(**overrides) -> music.MusicSettings:
    values = {"enabled": True, "player": WHOLE,
              "rooms": {"kitchen": KITCHEN, "office": OFFICE},
              "favorites": [{"name": "Dinner jazz", "uri": "library://playlist/9"}]}
    values.update(overrides)
    return music.MusicSettings(**values)


def loading(saved: music.MusicSettings):
    async def loader():
        return saved

    return loader


def connection():
    async def loader() -> HomeAssistantSettings:
        return HomeAssistantSettings(url="https://ha.example", token="fixture-token")

    return loader


def blocking(entities: set[str]):
    async def loader() -> set[str]:
        return set(entities)

    return loader


def resident(role: str = "adult", key: str | None = "hugo") -> Context:
    return Context(uuid4(), Actor(key, role), allow_writes=True)


class Harness:
    """The three music tools over one fake Home Assistant and one console section."""

    def __init__(self, fake: Fake | None = None, *, saved: music.MusicSettings | None = None,
                 area: str | None = None, blocked: set[str] | None = None) -> None:
        self.fake = fake if fake is not None else Fake()
        self.state = SimpleNamespace(db=None, secret_box=None, music_transport=self.fake.transport())
        self.registry = Registry(music_tools(
            self.state, settings=loading(saved if saved is not None else settings()), connection=connection(),
            area=area, blocklist=blocking(blocked or set()),
        ))
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def invoke(self, tool: str, arguments: dict | None = None, *, context: Context | None = None):
        return await self.executor.invoke(tool, arguments or {}, context or resident(), Budget())


class PlayingTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_favourite_plays_on_the_whole_house_with_endless_mix(self):
        harness = Harness()
        decision = await harness.invoke("music.play", {"what": "dinner jazz"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.target, "hugo")
        played = harness.fake.service("play_media")
        self.assertEqual(played, {"entity_id": WHOLE, "media_id": "library://playlist/9",
                                  "enqueue": "replace", "radio_mode": True, "shuffle": False,
                                  "media_type": "playlist"})
        self.assertEqual(decision.data["echo"], "Playing Jazz for dinner by Various through the whole house.")

    async def test_a_phrase_is_searched_and_a_playlist_is_preferred_over_an_album(self):
        harness = Harness()
        decision = await harness.invoke("music.play", {"what": "jazz"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(harness.fake.service("play_media")["media_id"], "library://playlist/7")

    async def test_a_room_plays_on_that_rooms_player(self):
        harness = Harness()
        await harness.invoke("music.play", {"what": "jazz", "room": "kitchen"})
        self.assertEqual(harness.fake.service("play_media")["entity_id"], KITCHEN)

    async def test_a_room_request_says_which_player_it_reached(self):
        harness = Harness()
        decision = await harness.invoke("music.play", {"what": "jazz", "room": "kitchen"})
        self.assertEqual(decision.data["player_name"], "Kitchen speaker")
        self.assertEqual(decision.data["echo"], "Playing Jazz for dinner by Various on Kitchen speaker.")

    async def test_the_household_can_turn_endless_mix_off_for_one_request(self):
        harness = Harness()
        await harness.invoke("music.play", {"what": "jazz", "radio": False})
        self.assertFalse(harness.fake.service("play_media")["radio_mode"])

    async def test_the_whole_house_starts_at_the_saved_volume(self):
        harness = Harness(saved=settings(volume=0.25))
        await harness.invoke("music.play", {"what": "jazz"})
        self.assertEqual(harness.fake.bodies[0], ("volume_set", {"entity_id": WHOLE, "volume_level": 0.25}))
        self.assertEqual(harness.fake.service("play_media")["entity_id"], WHOLE)

    async def test_a_uri_is_played_as_it_is(self):
        harness = Harness()
        await harness.invoke("music.play", {"what": "library://artist/4242"})
        played = harness.fake.service("play_media")
        self.assertEqual((played["media_id"], played["media_type"]), ("library://artist/4242", "artist"))


class RefusalTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_room_the_household_never_configured_is_not_guessed(self):
        harness = Harness()
        decision = await harness.invoke("music.play", {"what": "jazz", "room": "sauna"})
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["outcome"], "unknown_room")
        self.assertEqual(decision.data["rooms"], ["kitchen", "office"])
        # Only the states list is read, to look for a player whose area is the sauna.
        self.assertEqual([request.method for request in harness.fake.requests], ["GET"])
        self.assertFalse(any(service == "play_media" for service, _ in harness.fake.bodies))

    async def test_switched_off_music_plays_nothing(self):
        harness = Harness(saved=settings(enabled=False))
        decision = await harness.invoke("music.play", {"what": "jazz"})
        self.assertEqual(decision.data["outcome"], "disabled")
        self.assertEqual(harness.fake.requests, [])

    async def test_something_music_assistant_does_not_have_is_reported_with_the_favourites(self):
        harness = Harness(fake=Fake(search=[]))
        decision = await harness.invoke("music.play", {"what": "polka"})
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["outcome"], "not_found")
        self.assertEqual(decision.data["favorites"], ["Dinner jazz"])
        self.assertEqual([body for service, body in harness.fake.bodies if service == "play_media"], [])

    async def test_turn_2559_a_search_that_hangs_is_said_and_starts_nothing(self):
        async def hangs(*_, **__):
            await asyncio.sleep(5)

        harness = Harness()
        with patch.object(music_tool, "SEARCH_SECONDS", .05), patch.object(music, "search", hangs):
            decision = await harness.invoke("music.play", {"what": "polka"})
        self.assertEqual(decision.data["outcome"], "unavailable")
        self.assertIn("nothing was started", decision.data["message"])
        self.assertEqual([body for service, body in harness.fake.bodies if service == "play_media"], [])

    async def test_an_unrecognised_voice_at_a_satellite_may_start_music(self):
        decision = await Harness().invoke("music.play", {"what": "jazz"}, context=Context(
            uuid4(), Actor("household:assist_satellite.kitchen"), allow_writes=True))
        self.assertNotEqual(decision.reason, "identity_required")

    async def test_a_turn_with_writes_off_still_cannot_start_music(self):
        decision = await Harness().invoke("music.play", {"what": "jazz"},
                                          context=Context(uuid4(), Actor("household:x")))
        self.assertEqual((decision.status, decision.reason), ("denied", "writes_disabled"))

    async def test_a_room_name_is_bounded(self):
        with self.assertRaises(ValidationError):
            PlayArguments(what="jazz", room="x" * 41)

    async def test_volume_without_a_level_is_refused(self):
        decision = await Harness().invoke("music.control", {"action": "volume"})
        self.assertEqual(decision.data["outcome"], "no_level")
        self.assertEqual(decision.status, "unverified")


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_pause_reaches_the_configured_player(self):
        harness = Harness()
        decision = await harness.invoke("music.control", {"action": "pause", "room": "kitchen"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(harness.fake.service("media_pause"), {"entity_id": KITCHEN})
        self.assertEqual(decision.data["echo"], "Paused.")

    async def test_volume_is_set_and_reported_back(self):
        harness = Harness()
        decision = await harness.invoke("music.control", {"action": "volume", "level": 0.3})
        self.assertEqual(harness.fake.service("volume_set"), {"entity_id": WHOLE, "volume_level": 0.3})
        self.assertEqual(decision.data["echo"], "Volume is now 30%.")

    async def test_by_ten_percent_moves_the_volume_from_where_it_is(self):
        for action, by, wanted in (("volume_down", .1, .5), ("volume_up", .15, .75), ("volume_down", None, .5),
                                   ("volume_down", .9, 0.0)):
            with self.subTest(action=action, by=by):
                harness = Harness()
                harness.fake.volumes[KITCHEN] = .6
                decision = await harness.invoke("music.control", {
                    "action": action, "room": "kitchen", **({"by": by} if by else {})})
                self.assertEqual(harness.fake.service("volume_set"), {"entity_id": KITCHEN, "volume_level": wanted})
                self.assertEqual(decision.status, "applied")

    async def test_successful_http_without_the_requested_state_is_unverified(self):
        for action, extra in (("pause", {}), ("resume", {}), ("next", {}), ("volume", {"level": 0.55})):
            with self.subTest(action=action):
                fake = Fake(control_result="ignore")
                if action in {"pause", "next"}:
                    fake.playing.add(KITCHEN)
                with patch("biflok.music.asyncio.sleep", return_value=None):
                    result = await Harness(fake=fake).invoke(
                        "music.control", {"room": "kitchen", "action": action, **extra},
                    )
                self.assertEqual((result.status, result.data["outcome"]), ("unverified", "state_unconfirmed"))
                self.assertNotIn("echo", result.data)
                self.assertEqual(sum(r.method == "POST" for r in fake.requests), 1)

    async def test_refusal_and_timeout_have_different_outcomes(self):
        command = {"room": "office", "action": "pause"}
        refused = Fake(control_result="refuse")
        result = await Harness(fake=refused).invoke("music.control", command)
        self.assertEqual((result.status, result.data["outcome"]), ("unverified", "refused"))
        self.assertEqual(refused.service("media_pause"), {"entity_id": OFFICE})
        timed_out = await Harness(fake=Fake(control_result="timeout")).invoke("music.control", command)
        self.assertEqual((timed_out.status, timed_out.reason), ("uncertain", "write_result_unknown"))

    async def test_now_playing_says_the_player_and_the_track(self):
        harness = Harness()
        await harness.invoke("music.play", {"what": "jazz", "room": "kitchen"})
        decision = await harness.invoke("music.now_playing", {"room": "kitchen"})
        self.assertEqual(decision.status, "read")
        self.assertEqual(decision.data["echo"], "Jazz for dinner by Various is playing on Kitchen speaker.")

    async def test_nothing_playing_is_said_plainly(self):
        decision = await Harness().invoke("music.now_playing", {"room": "kitchen"})
        self.assertEqual(decision.data["echo"], "Nothing is playing on Kitchen speaker.")


class HouseholdTransportTests(unittest.IsolatedAsyncioTestCase):
    """A voice nobody named at a satellite pauses the music it is standing next to."""

    def turn(self, text: str = "pause the music"):
        from biflok import identity
        from biflok.conversation import Turn

        turn = Turn(text=text, satellite_id="assist_satellite.kitchen", area_id="kitchen")
        turn._principal = identity.Principal(None, "household", "satellite", ("no mapped identity",), None, True)
        return turn

    async def test_pause_reaches_the_rooms_player_with_the_context_the_turn_really_has(self):
        from biflok import pipeline
        from biflok.bridge import BridgeCache

        harness = Harness()
        turn = self.turn()
        state = SimpleNamespace(bridge=BridgeCache())
        context = pipeline.turn_context(state, turn)
        self.assertEqual(context.actor.id, "household:assist_satellite.kitchen")
        decision = await harness.executor.invoke("music.control", {"action": "pause", "room": "kitchen"},
                                                 context, Budget())
        self.assertEqual((decision.status, decision.reason), ("applied", None))
        self.assertEqual(harness.fake.service("media_pause"), {"entity_id": KITCHEN})


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    def test_all_means_the_configured_group_and_a_room_is_exact(self):
        saved = settings()
        self.assertEqual(saved.player_for(None), WHOLE)
        self.assertEqual(saved.player_for("All speakers"), WHOLE)
        self.assertEqual(saved.player_for("Kitchen"), KITCHEN)
        self.assertIsNone(saved.player_for("sauna"))

    def test_two_players_cannot_be_the_same_room(self):
        with self.assertRaises(ValidationError):
            music.MusicSettings(rooms={"KITCHEN": KITCHEN, "kitchen": OFFICE})

    def test_a_favourite_is_matched_exactly_then_loosely(self):
        saved = settings(favorites=[{"name": "Dinner jazz", "uri": "library://playlist/9"},
                                    {"name": "Sunday morning", "uri": "library://playlist/10"}])
        self.assertEqual(saved.favorite("dinner jazz").uri, "library://playlist/9")
        self.assertEqual(saved.favorite("put the sunday morning playlist on").name, "Sunday morning")
        # A word from inside a name is a search, not one particular saved playlist.
        self.assertIsNone(saved.favorite("sunday"))
        self.assertIsNone(saved.favorite("polka"))

    def test_a_uri_names_its_own_kind(self):
        self.assertEqual(music.uri_kind("library://playlist/2087"), "playlist")
        self.assertEqual(music.uri_kind("opensubsonic://artist/abc"), "artist")
        self.assertIsNone(music.uri_kind("norah jones"))
        self.assertIsNone(music.media_type("ytmusic_free--x://unknown/1"))

    def test_an_exact_title_wins_over_a_better_kind(self):
        items = [{"title": "Jazzy", "media_class": "playlist", "media_content_id": "library://playlist/1"},
                 {"title": "Jazz", "media_class": "album", "media_content_id": "library://album/2"}]
        self.assertEqual(music.choose(items, "jazz")["title"], "Jazz")

    def test_an_item_that_cannot_play_is_never_chosen(self):
        items = [{"title": "Jazz", "media_class": "playlist", "media_content_id": "library://playlist/1",
                  "can_play": False}]
        self.assertIsNone(music.choose(items, "jazz"))


class OfferingTests(unittest.IsolatedAsyncioTestCase):
    def state(self) -> SimpleNamespace:
        from biflok import pipeline
        from biflok.bridge import BridgeCache
        from biflok.config import Backend, Settings
        from biflok.routing.catalog import Catalog
        from biflok.routing.engine import Router

        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[],
            client=None, approvals=Approvals(b"fixture-key"), secret_box=None,
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        )

    def turn(self, *, kind: str = "adult", key: str | None = "hugo", text: str = "play some jazz"):
        from biflok.conversation import Turn

        turn = Turn(text=text, user_id="ha-user-1")
        turn._principal = identity.Principal(key, "verified", "ha_user", (), kind)
        return turn

    def test_music_words_are_offered_the_music_tools(self):
        from biflok import pipeline

        runtime = pipeline.runtime_for(self.state(), self.turn(), request_text="play some jazz in the kitchen")
        self.assertTrue({"music.play", "music.control", "music.now_playing"} <= set(runtime.registry.tools))

    def test_a_light_request_is_not_offered_music(self):
        from biflok import pipeline

        runtime = pipeline.runtime_for(self.state(), self.turn(text="turn off the kitchen light"),
                                       request_text="turn off the kitchen light")
        kept = {tool.id for tool in pipeline.matching_tools(runtime.registry.tools.values(),
                                                            "turn off the kitchen light")}
        self.assertNotIn("music.play", kept)

    def test_an_unknown_voice_is_offered_nothing_to_play(self):
        from biflok import pipeline

        runtime = pipeline.runtime_for(self.state(), self.turn(kind="anonymous", key=None),
                                       request_text="play some jazz")
        self.assertNotIn("music.play", runtime.registry.tools)

    def household_turn(self, text: str = "skip this track"):
        """Turn 442: a voice this satellite could not name, standing in the kitchen."""
        from biflok.conversation import Turn

        turn = Turn(text=text, satellite_id="assist_satellite.kitchen", area_id="kitchen")
        turn._principal = identity.Principal(None, "household", "satellite", ("no mapped identity",), None, True)
        return turn

    def test_a_voice_nobody_named_is_offered_the_transport_and_may_use_it(self):
        from biflok import pipeline
        from biflok.tools import policy

        turn = self.household_turn()
        runtime = pipeline.runtime_for(self.state(), turn, request_text=turn.text)
        self.assertIn("music.control", runtime.registry.tools)
        self.assertIn("music.now_playing", runtime.registry.tools)
        context = pipeline.turn_context(self.state(), turn)
        self.assertEqual(context.actor.id, "household:assist_satellite.kitchen")
        self.assertIsNone(policy.denial(runtime.registry.tools["music.control"], context.actor.id, context))

    def test_the_household_switch_off_takes_the_speakers_away(self):
        from biflok import pipeline

        turn = self.household_turn()
        turn._household_control = False
        runtime = pipeline.runtime_for(self.state(), turn, request_text=turn.text)
        self.assertNotIn("music.control", runtime.registry.tools)




class PlayingTargetTests(unittest.IsolatedAsyncioTestCase):
    """A command with no room acts on whatever is playing."""

    async def test_a_skip_with_no_room_reaches_the_playing_player_and_names_the_song(self):
        harness = Harness()
        harness.fake.players = [
            {"entity_id": KITCHEN, "name": "Kitchen speaker", "state": "idle", "group_members": [], "volume_level": 0.4},
            {"entity_id": OFFICE, "name": "Office speaker", "state": "playing", "group_members": [], "volume_level": 0.4},
        ]
        harness.fake.playing.add(OFFICE)
        decision = await harness.invoke("music.control", {"action": "next"})
        self.assertEqual(harness.fake.service("media_next_track"), {"entity_id": OFFICE})
        self.assertEqual(decision.data["echo"], "Skipped \u2014 now playing Jazz for dinner by Various.")

    async def test_skip_reaches_the_only_player_playing_in_another_room(self):
        from biflok import now_playing
        players = [
            {"entity_id": KITCHEN, "name": "Kitchen speaker", "state": "idle", "group_members": [], "volume_level": 0.4},
            {"entity_id": OFFICE, "name": "Office speaker", "state": "playing", "group_members": [], "volume_level": 0.4},
        ]
        built = now_playing.build([{**p, "entity_id": p["entity_id"]} for p in players], settings())
        self.assertEqual(now_playing.pick(built, "kitchen", "next", WHOLE).player, OFFICE)

    async def test_two_playing_prefers_this_room(self):
        from biflok import now_playing
        players = [
            {"entity_id": KITCHEN, "name": "Kitchen speaker", "state": "playing", "group_members": [], "volume_level": 0.4},
            {"entity_id": OFFICE, "name": "Office speaker", "state": "playing", "group_members": [], "volume_level": 0.4},
        ]
        built = now_playing.build(players, settings())
        self.assertEqual(now_playing.pick(built, "kitchen", "next", WHOLE).player, KITCHEN)
        self.assertEqual(now_playing.pick(built, "office", "next", WHOLE).player, OFFICE)

    async def test_nothing_playing_or_paused_is_nobody(self):
        from biflok import now_playing
        built = now_playing.build([{"entity_id": KITCHEN, "name": "K", "state": "idle", "group_members": []}],
                                  settings())
        self.assertIsNone(now_playing.pick(built, "kitchen", "next", WHOLE))

    async def test_a_skip_with_no_room_says_nothing_is_playing(self):
        harness = Harness()
        decision = await harness.invoke("music.control", {"action": "next"})
        self.assertEqual(decision.data["outcome"], "nothing_playing")
        self.assertFalse(any(service == "media_next_track" for service, _ in harness.fake.bodies))


BEDROOM_SAT = "media_player.home_assistant_voice_09f841_media_player"
SATELLITE_PLAYER = {"entity_id": BEDROOM_SAT, "name": "Bedroom speaker", "state": "idle",
                    "group_members": [], "volume_level": 0.5, "area_id": "bedroom"}


class SpeakerRoomTests(unittest.IsolatedAsyncioTestCase):
    """"Play some cool rock music in here." from the bedroom played through the whole house (turn 2082)."""

    async def test_no_room_from_a_satellite_plays_in_that_room(self):
        harness = Harness(area="kitchen", saved=settings(volume=0.25))
        decision = await harness.invoke("music.play", {"what": "jazz"})
        self.assertEqual(harness.fake.service("play_media")["entity_id"], KITCHEN)
        self.assertEqual(decision.data["echo"], "Playing Jazz for dinner by Various on Kitchen speaker.")
        # The whole-house starting volume is for the house group only.
        self.assertFalse(any(service == "volume_set" for service, _ in harness.fake.bodies))

    async def test_turn_2082_bedroom_satellite_plays_on_its_own_speaker(self):
        fake = Fake(players=[*PLAYERS, SATELLITE_PLAYER])
        harness = Harness(fake, area="bedroom")
        decision = await harness.invoke("music.play", {"what": "Rock classics"})
        self.assertEqual(harness.fake.service("play_media")["entity_id"], BEDROOM_SAT)
        self.assertEqual(decision.data["echo"], "Playing Jazz for dinner by Various on Bedroom speaker.")

    async def test_area_ids_and_room_names_match_however_spelled(self):
        saved = settings(rooms={"Living Room": KITCHEN})
        harness = Harness(area="living_room", saved=saved)
        await harness.invoke("music.play", {"what": "jazz"})
        self.assertEqual(harness.fake.service("play_media")["entity_id"], KITCHEN)
        self.assertEqual(saved.player_for("living_room"), KITCHEN)

    async def test_everywhere_words_still_reach_the_house_group(self):
        harness = Harness(area="kitchen")
        decision = await harness.invoke("music.play", {"what": "jazz", "room": "everywhere"})
        self.assertEqual(harness.fake.service("play_media")["entity_id"], WHOLE)
        self.assertIn("through the whole house", decision.data["echo"])

    async def test_a_turn_with_no_room_uses_the_house_group(self):
        harness = Harness()  # Matrix: no area
        await harness.invoke("music.play", {"what": "jazz"})
        self.assertEqual(harness.fake.service("play_media")["entity_id"], WHOLE)

    async def test_a_room_without_a_player_is_not_sent_to_the_whole_house(self):
        harness = Harness(area="sauna")
        decision = await harness.invoke("music.play", {"what": "jazz"})
        self.assertEqual(decision.data["outcome"], "unknown_room")
        self.assertIn("everywhere", decision.data["hint"])
        self.assertFalse(any(service == "play_media" for service, _ in harness.fake.bodies))

    async def test_a_blocked_player_in_the_speakers_area_is_skipped(self):
        fake = Fake(players=[*PLAYERS, SATELLITE_PLAYER])
        harness = Harness(fake, area="bedroom", blocked={BEDROOM_SAT})
        decision = await harness.invoke("music.play", {"what": "Rock classics"})
        self.assertEqual(decision.data["outcome"], "unknown_room")
        self.assertIn("everywhere", decision.data["hint"])
        self.assertFalse(any(service == "play_media" for service, _ in harness.fake.bodies))

    async def test_an_unblocked_player_in_the_area_still_plays(self):
        fake = Fake(players=[*PLAYERS, SATELLITE_PLAYER])
        harness = Harness(fake, area="bedroom", blocked={"media_player.somewhere_else"})
        await harness.invoke("music.play", {"what": "Rock classics"})
        self.assertEqual(harness.fake.service("play_media")["entity_id"], BEDROOM_SAT)

    async def test_a_blocked_saved_room_or_house_group_is_never_reached(self):
        harness = Harness(blocked={KITCHEN, WHOLE})
        decision = await harness.invoke("music.play", {"what": "jazz", "room": "kitchen"})
        self.assertEqual(decision.data["outcome"], "unknown_room")
        decision = await harness.invoke("music.play", {"what": "jazz", "room": "everywhere"})
        self.assertEqual(decision.data["outcome"], "unknown_room")
        self.assertFalse(any(service == "play_media" for service, _ in harness.fake.bodies))

    async def test_control_with_no_room_skips_a_blocked_playing_player(self):
        fake = Fake()
        fake.playing.add(KITCHEN)
        fake.players = [PLAYERS[0], {**PLAYERS[1], "state": "playing"}]
        harness = Harness(fake, blocked={KITCHEN, WHOLE})
        decision = await harness.invoke("music.control", {"action": "pause"})
        self.assertEqual(decision.data["outcome"], "nothing_playing")
        self.assertFalse(any(service == "media_pause" for service, _ in harness.fake.bodies))

    def test_the_schema_says_no_room_is_this_room(self):
        description = PlayArguments.model_json_schema()["properties"]["room"]["description"]
        self.assertIn("room the person is speaking from", description)
        self.assertIn("room='everywhere'", description)


class EverythingPlayingTests(unittest.IsolatedAsyncioTestCase):
    """"whats playing?" on Matrix said nothing was playing (turn 613)."""

    def fake(self) -> Fake:
        fake = Fake(players=[
            {**PLAYERS[1], "state": "playing", "media_title": "So What", "media_artist": "Miles Davis"},
            {**SATELLITE_PLAYER},
        ])
        fake.extra = [
            {"entity_id": "media_player.living_room_tv", "state": "playing",
             "attributes": {"friendly_name": "Living room TV", "media_title": "Bluey", "app_name": "Netflix"}},
            # A satellite reading out an answer is not music.
            {"entity_id": "media_player.office_voice", "state": "playing",
             "attributes": {"friendly_name": "Office voice", "media_title": "tts",
                            "media_content_id": "http://ha/api/tts_proxy/abc.mp3"}},
            {"entity_id": "media_player.garage", "state": "idle", "attributes": {"friendly_name": "Garage"}},
        ]
        return fake

    async def test_matrix_without_a_room_hears_every_player(self):
        decision = await Harness(self.fake()).invoke("music.now_playing", {})
        names = [item["name"] for item in decision.data["players"]]
        self.assertEqual(names, ["Kitchen speaker", "Living room TV"])
        self.assertEqual(decision.data["echo"],
                         "So What by Miles Davis is playing on Kitchen speaker; Bluey is playing on Living room TV.")

    async def test_the_turns_room_comes_first(self):
        harness = Harness(self.fake(), area="living_room")
        harness.state.home_areas = (float("inf"), {"media_player.living_room_tv": "Living Room"})
        decision = await harness.invoke("music.now_playing", {})
        self.assertEqual(decision.data["players"][0]["name"], "Living room TV")

    async def test_a_blocked_player_is_not_listed(self):
        harness = Harness(self.fake(), blocked={KITCHEN, "media_player.living_room_tv"})
        decision = await harness.invoke("music.now_playing", {})
        self.assertEqual(decision.data["outcome"], "nothing_playing")

    async def test_nothing_anywhere_is_said_plainly(self):
        decision = await Harness().invoke("music.now_playing", {})
        self.assertEqual(decision.data["echo"], "Nothing is playing on any speaker.")


class CommandsInTurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_stop_waits_for_the_song_still_starting(self):
        order = []

        async def work(name, seconds):
            await asyncio.sleep(seconds)
            order.append(name)

        first = music_tool.in_turn(KITCHEN, work("play", .05))
        second = music_tool.in_turn(KITCHEN, work("stop", 0))
        other = music_tool.in_turn(OFFICE, work("office", 0))
        await asyncio.gather(first, second, other)
        await asyncio.sleep(0)
        self.assertEqual(order, ["office", "play", "stop"])
        self.assertNotIn(KITCHEN, music_tool._last)


if __name__ == "__main__":
    unittest.main()
