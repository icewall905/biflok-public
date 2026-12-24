"""The house's now-playing snapshot: what is listed, which room it is, and when it goes stale.

Every read goes through an ``httpx.MockTransport`` the loop is handed as
``state.music_transport``, so no Home Assistant anywhere is contacted and nothing plays.
"""

import asyncio
import time
import unittest
from contextlib import suppress
from types import SimpleNamespace

import httpx

from biflok import music, now_playing
from biflok.settings_store import HomeAssistantSettings

WHOLE = "media_player.whole_house"
KITCHEN = "media_player.kitchen_speaker_3"
OFFICE = "media_player.respeaker_xvf3800_assistant"
BEDROOM = "media_player.bedroom_speaker"


def listing(
    entity_id: str, name: str, *, state: str = "idle", members: tuple[str, ...] = (),
    volume: float | None = 0.4, title: str | None = None, artist: str | None = None,
    album: str | None = None, area: str | None = None,
) -> dict:
    """One Music Assistant player as Home Assistant lists it in ``/api/states``."""
    return {
        "entity_id": entity_id,
        "state": state,
        "attributes": {
            "friendly_name": name,
            "active_queue": "q-" + entity_id,
            "group_members": list(members),
            "volume_level": volume,
            "media_title": title,
            "media_artist": artist,
            "media_album_name": album,
            "area_id": area,
        },
    }


class Fake:
    """A Home Assistant that lists players, remembers the reads and can fail."""

    def __init__(self, players: list[dict] | None = None) -> None:
        self.players = [] if players is None else players
        self.requests: list[httpx.Request] = []
        self.failure: Exception | None = None

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if self.failure is not None:
                raise self.failure
            if request.url.path == "/api/states":
                return httpx.Response(200, json=self.players)
            return httpx.Response(404, json={})

        return httpx.MockTransport(handle)


def settings(**overrides) -> music.MusicSettings:
    values = {"enabled": True, "player": WHOLE, "rooms": {"kitchen": KITCHEN, "office": OFFICE}}
    values.update(overrides)
    return music.MusicSettings(**values)


def connection(*, url: str | None = "https://ha.example", token: str | None = "fixture-token"):
    async def loader() -> HomeAssistantSettings:
        if url is None or token is None:
            raise LookupError("Save a Home Assistant URL and access token first.")
        return HomeAssistantSettings(url=url, token=token)

    return loader


class Harness:
    """One loop over one fake Home Assistant and one console section."""

    def __init__(self, fake: Fake | None = None, *, saved: music.MusicSettings | None = None) -> None:
        self.fake = Fake() if fake is None else fake
        self.saved = settings() if saved is None else saved
        self.state = SimpleNamespace(db=None, secret_box=None, music_transport=self.fake.transport())
        self.loop = now_playing.NowPlayingLoop(
            self.state, settings=self.load, connection=connection(),
        )

    async def load(self) -> music.MusicSettings:
        return self.saved

    async def read(self) -> list[now_playing.PlayerNow]:
        await self.loop.run_once()
        return now_playing.current(self.state)


class ListingTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_player_keeps_what_it_plays_how_loud_and_the_fields_the_prompt_needs(self):
        harness = Harness(Fake([listing(KITCHEN, "Kitchen speaker", state="playing", volume=0.35,
                                        title="Jazz for dinner", artist="Various", album="Dinner")]))
        found = await harness.read()
        self.assertEqual(len(found), 1)
        entry = found[0]
        self.assertEqual((entry.player, entry.name, entry.state), (KITCHEN, "Kitchen speaker", "playing"))
        self.assertEqual((entry.title, entry.artist, entry.album), ("Jazz for dinner", "Various", "Dinner"))
        self.assertEqual((entry.volume, entry.group_members), (0.35, ()))

    async def test_one_read_of_the_states_list_answers_for_the_whole_house(self):
        harness = Harness(Fake([
            listing(KITCHEN, "Kitchen speaker", state="playing", title="Jazz"),
            listing(OFFICE, "Office speaker", state="paused", title="Piano"),
        ]))
        await harness.read()
        self.assertEqual([request.url.path for request in harness.fake.requests], ["/api/states"])

    async def test_a_group_that_is_playing_is_listed_once_without_its_members(self):
        harness = Harness(Fake([
            listing(WHOLE, "Whole house!", state="playing", members=(KITCHEN, OFFICE),
                    title="Jazz for dinner", artist="Various"),
            listing(KITCHEN, "Kitchen speaker", state="playing", title="Jazz for dinner"),
            listing(OFFICE, "Office speaker", state="playing", title="Jazz for dinner"),
        ]))
        found = await harness.read()
        self.assertEqual([entry.player for entry in found], [WHOLE])
        self.assertEqual(found[0].group_members, (KITCHEN, OFFICE))

    async def test_members_that_list_the_whole_group_fold_into_it(self):
        # Turn 613: Music Assistant gives every member the whole group, itself included.
        both = (KITCHEN, OFFICE)
        harness = Harness(Fake([
            listing(WHOLE, "Whole house!", state="playing", members=both, title="Chopin"),
            listing(KITCHEN, "Kitchen speaker", state="playing", members=both, title="Chopin"),
            listing(OFFICE, "Office speaker", state="playing", members=both, title="Chopin"),
        ]))
        found = await harness.read()
        self.assertEqual([entry.player for entry in found], [WHOLE])

    async def test_speakers_synced_without_a_group_keep_their_leader(self):
        both = (KITCHEN, OFFICE)
        harness = Harness(Fake([
            listing(KITCHEN, "Kitchen speaker", state="playing", members=both, title="Chopin"),
            listing(OFFICE, "Office speaker", state="playing", members=both, title="Chopin"),
        ]))
        found = await harness.read()
        self.assertEqual([entry.player for entry in found], [KITCHEN])

    async def test_a_group_that_is_not_playing_leaves_its_members_in_the_list(self):
        harness = Harness(Fake([
            listing(WHOLE, "Whole house!", state="idle", members=(KITCHEN, OFFICE)),
            listing(KITCHEN, "Kitchen speaker", state="playing", title="Jazz"),
        ]))
        found = await harness.read()
        self.assertEqual(sorted(entry.player for entry in found), sorted([WHOLE, KITCHEN]))

    async def test_a_player_that_changed_is_told_apart_from_one_that_did_not(self):
        harness = Harness(Fake([
            listing(KITCHEN, "Kitchen speaker", state="playing", title="Jazz"),
            listing(OFFICE, "Office speaker", state="paused", title="Piano"),
        ]))
        first = await harness.read()
        harness.fake.players = [
            listing(KITCHEN, "Kitchen speaker", state="playing", title="Jazz"),
            listing(OFFICE, "Office speaker", state="playing", title="Something else"),
        ]
        second = await harness.read()
        unchanged, changed = first[0], second[1]
        self.assertEqual(second[0].changed_at, unchanged.changed_at)
        self.assertGreater(changed.changed_at, first[1].changed_at)


class AreaTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_configured_room_names_the_player_it_is(self):
        harness = Harness(Fake([listing(KITCHEN, "Kitchen speaker", state="playing")]))
        self.assertEqual((await harness.read())[0].area, "kitchen")

    async def test_a_player_no_room_names_keeps_the_area_its_entity_reports(self):
        harness = Harness(Fake([listing(BEDROOM, "Bedroom speaker", state="playing", area="bedroom")]))
        self.assertEqual((await harness.read())[0].area, "bedroom")

    async def test_the_households_own_name_for_a_room_wins_over_the_entity_area(self):
        harness = Harness(Fake([listing(KITCHEN, "Kitchen speaker", state="playing", area="kueche")]))
        self.assertEqual((await harness.read())[0].area, "kitchen")

    async def test_a_player_no_room_names_and_with_no_area_has_none(self):
        harness = Harness(Fake([listing(BEDROOM, "Bedroom speaker", state="playing")]))
        self.assertIsNone((await harness.read())[0].area)


class FreshnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_fresh_read_answers(self):
        harness = Harness(Fake([listing(KITCHEN, "Kitchen speaker", state="playing")]))
        self.assertEqual(len(await harness.read()), 1)

    async def test_a_snapshot_older_than_thirty_seconds_answers_nothing(self):
        harness = Harness(Fake([listing(KITCHEN, "Kitchen speaker", state="playing")]))
        await harness.read()
        harness.state.now_playing.read_at = time.monotonic() - 31
        self.assertEqual(now_playing.current(harness.state), [])

    async def test_a_snapshot_inside_the_half_minute_still_answers(self):
        harness = Harness(Fake([listing(KITCHEN, "Kitchen speaker", state="playing")]))
        await harness.read()
        harness.state.now_playing.read_at = time.monotonic() - 29
        self.assertEqual(len(now_playing.current(harness.state)), 1)

    async def test_nothing_read_yet_answers_nothing(self):
        self.assertEqual(now_playing.current(SimpleNamespace()), [])


class SkipTests(unittest.IsolatedAsyncioTestCase):
    async def test_switched_off_music_reads_nothing(self):
        harness = Harness(saved=settings(enabled=False))
        self.assertEqual(await harness.read(), [])
        self.assertEqual(harness.fake.requests, [])

    async def test_switching_music_off_clears_what_was_playing(self):
        harness = Harness(Fake([listing(KITCHEN, "Kitchen speaker", state="playing")]))
        self.assertEqual(len(await harness.read()), 1)
        harness.saved = settings(enabled=False)
        self.assertEqual(await harness.read(), [])

    async def test_no_home_assistant_connection_reads_nothing(self):
        harness = Harness(Fake([listing(KITCHEN, "Kitchen speaker", state="playing")]))
        harness.loop.open_connection = connection(url=None)
        self.assertEqual(await harness.read(), [])
        self.assertEqual(harness.fake.requests, [])

    async def test_music_assistant_that_answers_no_players_reports_nothing_playing(self):
        harness = Harness(Fake([]))
        self.assertEqual(await harness.read(), [])


class FailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_first_failure_is_logged_once_and_the_loop_backs_off(self):
        fake = Fake()
        fake.failure = httpx.ConnectError("Home Assistant is down")
        harness = Harness(fake)
        harness.loop = now_playing.NowPlayingLoop(
            harness.state, settings=harness.load, connection=connection(),
            refresh_seconds=0.01, retry_seconds=5.0,
        )
        with self.assertLogs("uvicorn.error", level="WARNING") as logs:
            task = asyncio.create_task(harness.loop.run())
            await asyncio.sleep(0.05)
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self.assertEqual(len(harness.fake.requests), 1)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("cannot read what the house is playing", logs.output[0])

    async def test_a_read_that_works_again_publishes_what_is_playing(self):
        fake = Fake([listing(KITCHEN, "Kitchen speaker", state="playing")])
        fake.failure = httpx.ConnectError("Home Assistant is down")
        harness = Harness(fake)
        harness.loop = now_playing.NowPlayingLoop(
            harness.state, settings=harness.load, connection=connection(),
            refresh_seconds=0.01, retry_seconds=0.05,
        )
        with self.assertLogs("uvicorn.error", level="WARNING"):
            task = asyncio.create_task(harness.loop.run())
            await asyncio.sleep(0.03)
            self.assertEqual(now_playing.current(harness.state), [])
            fake.failure = None
            await asyncio.sleep(0.15)
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self.assertEqual(len(now_playing.current(harness.state)), 1)


if __name__ == "__main__":
    unittest.main()
