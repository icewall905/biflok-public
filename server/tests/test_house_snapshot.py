"""The <house> block says what the house looks like in plain lines a small model can read."""

import time
from types import SimpleNamespace

from biflok import house_snapshot

ROWS = [
    {"entity_id": "weather.forecast_home", "state": "partlycloudy", "attributes": {"temperature": -2.2}},
    {"entity_id": "person.hugo", "state": "home", "attributes": {"friendly_name": "Hugo"}},
    {"entity_id": "person.mila", "state": "not_home", "attributes": {"friendly_name": "Mila"}},
    {"entity_id": "person.lena", "state": "unknown", "attributes": {"friendly_name": "Lena"}},
    {"entity_id": "light.living_room_ceiling", "state": "on",
     "attributes": {"friendly_name": "Living room ceiling", "brightness": 255}},
    {"entity_id": "light.mood_light", "state": "on", "attributes": {"friendly_name": "Mood light"}},
    {"entity_id": "light.livingroomfloor", "state": "on",
     "attributes": {"friendly_name": "Floor group", "entity_id": ["light.living_room_ceiling"]}},
    {"entity_id": "light.co2_sensor_status_led", "state": "on", "attributes": {"friendly_name": "CO2 LED"}},
    {"entity_id": "light.office", "state": "off", "attributes": {"friendly_name": "Office"}},
    {"entity_id": "sensor.office_temperature", "state": "21.9",
     "attributes": {"device_class": "temperature"}},
    {"entity_id": "binary_sensor.open_doors", "state": "on",
     "attributes": {"device_class": "opening", "friendly_name": "Open Doors"}},
    {"entity_id": "binary_sensor.kitchen_window", "state": "on",
     "attributes": {"device_class": "opening", "friendly_name": "Kitchen window"}},
    {"entity_id": "binary_sensor.main_door", "state": "off",
     "attributes": {"device_class": "opening", "friendly_name": "Front door"}},
    {"entity_id": "media_player.home_jellyfin_mila", "state": "paused",
     "attributes": {"media_series_title": "Bluey", "media_title": "Camping"}},
]
AREAS = {"light.living_room_ceiling": "Living Room", "light.mood_light": "Living Room",
         "sensor.office_temperature": "Office"}


def test_the_house_reads_as_short_sentences():
    text = house_snapshot.render(ROWS, AREAS, [])
    assert text.splitlines() == [
        "<house>",
        "The house right now (a reading; use a tool to change anything):",
        "Weather outside: partly cloudy, -2.2 °C.",
        "At home: Hugo. Away: Mila.",
        "Lights on: living room (ceiling 100%, mood). All other lights are off.",
        "Indoor temperature: office 21.9 °C.",
        "Open now: kitchen window.",
        'Playing: Jellyfin (mila): paused "Bluey: Camping".',
        "</house>",
    ]


def test_an_old_snapshot_is_left_out():
    state = SimpleNamespace(house_snapshot=house_snapshot.Snapshot("<house>x</house>", time.monotonic() - 120))
    assert house_snapshot.block(state) == ""
    state.house_snapshot.read_at = time.monotonic()
    assert house_snapshot.block(state) == "<house>x</house>"


def test_a_closed_house_says_so():
    rows = [row for row in ROWS if row["entity_id"] != "binary_sensor.kitchen_window"]
    assert "Open now: nothing. All doors and windows are closed." in house_snapshot.render(rows, AREAS, [])


def test_a_group_playing_through_the_house_is_named():
    # Turn 613 said nothing was playing while the whole house played Chopin.
    from datetime import datetime, timezone
    group = house_snapshot.now_playing.PlayerNow(
        player="media_player.whole_house", name="Whole house!", area=None, state="playing",
        title="Fantasie in F Minor", artist="Christopher Williams", album=None, volume=0.19,
        group_members=("media_player.kitchen_speaker_3", "media_player.office_homepod_2"),
        changed_at=datetime.now(timezone.utc))
    assert house_snapshot.media_line({}, [group]) == (
        'Playing: whole house!: playing "Fantasie in F Minor" by Christopher Williams (Music Assistant).')


def _player(entity, state, title=None, artist=None, members=(), area=None, name=None):
    from datetime import datetime, timezone
    return house_snapshot.now_playing.PlayerNow(
        player=entity, name=name or entity, area=area, state=state, title=title, artist=artist, album=None,
        volume=0.3, group_members=tuple(members), changed_at=datetime.now(timezone.utc))


def test_a_tv_and_a_cast_speaker_are_listed_and_an_announcement_is_not():
    # Turn 613: only Music Assistant queues and Jellyfin were ever listed.
    rows = {
        "media_player.living_room_tv": {"entity_id": "media_player.living_room_tv", "state": "playing",
                                        "attributes": {"friendly_name": "Living room TV", "app_name": "Netflix",
                                                       "media_title": "Bluey"}},
        "media_player.kitchen_cast": {"entity_id": "media_player.kitchen_cast", "state": "paused",
                                      "attributes": {"friendly_name": "Kitchen Cast", "app_name": "Spotify"}},
        "media_player.bedroom_voice": {"entity_id": "media_player.bedroom_voice", "state": "playing",
                                       "attributes": {"friendly_name": "Bedroom voice", "media_title": "answer",
                                                      "media_content_id": "media-source://tts/cloud?message=hi"}},
        "media_player.office_voice": {"entity_id": "media_player.office_voice", "state": "playing",
                                      "attributes": {"friendly_name": "Office voice", "media_title": "Timer",
                                                     "media_content_id": "http://ha:8123/api/tts_proxy/x.flac"}},
    }
    assert house_snapshot.media_line(rows, []) == (
        'Playing: kitchen cast: paused Spotify; living room tv: playing "Bluey" (Netflix).')


def test_a_player_music_assistant_answered_for_is_not_listed_twice():
    member = "media_player.kitchen_speaker_3"
    rows = {member: {"entity_id": member, "state": "playing",
                     "attributes": {"friendly_name": "Kitchen", "media_title": "Song", "active_queue": "q"}},
            "media_player.kitchen_cast": {"entity_id": "media_player.kitchen_cast", "state": "playing",
                                          "attributes": {"friendly_name": "Kitchen Cast", "media_title": "Song",
                                                         "media_artist": "Band"}}}
    group = _player("media_player.whole_house", "playing", "Song", "Band", members=(member,), name="Whole house!")
    assert house_snapshot.media_line(rows, [group]) == (
        'Playing: whole house!: playing "Song" by Band (Music Assistant).')


def test_a_stale_music_assistant_read_still_shows_its_queues_from_home_assistant():
    rows = {"media_player.office": {"entity_id": "media_player.office", "state": "playing",
                                    "attributes": {"friendly_name": "Office", "media_title": "Song",
                                                   "active_queue": "q"}}}
    assert house_snapshot.media_line(rows, []) == 'Playing: office: playing "Song" (Music Assistant).'


def test_the_media_line_is_said_again_from_the_fresher_now_playing_snapshot():
    # Voice turn 2101 needed two reads: the <house> media line could be ninety seconds old.
    from biflok.now_playing import NowPlaying
    rows = house_snapshot.by_entity_id(ROWS)
    text = house_snapshot.render(ROWS, AREAS, [])
    state = SimpleNamespace(house_snapshot=house_snapshot.Snapshot(text, time.monotonic(), rows))
    assert 'Playing: Jellyfin (mila): paused "Bluey: Camping".' in house_snapshot.block(state)
    state.now_playing = NowPlaying([_player("media_player.kitchen", "playing", "Song", area="kitchen")],
                                   time.monotonic(), True)
    block = house_snapshot.block(state)
    assert 'Playing: kitchen: playing "Song" (Music Assistant); Jellyfin (mila): paused "Bluey: Camping".' in block
    assert block.count("Playing:") == 1
    assert "Lights on: living room" in block


def test_the_locks_are_read_out_whatever_they_are_named():
    one = {"entity_id": "lock.lock_pro_e477", "state": "locked", "attributes": {"friendly_name": "Lock Pro E477"}}
    two = {"entity_id": "lock.shed", "state": "unavailable", "attributes": {"friendly_name": "Shed"}}
    assert "Door lock: locked (Lock Pro E477, the only lock in the house)." in house_snapshot.render(
        [*ROWS, one], AREAS, [])
    assert "Door locks: Lock Pro E477 locked, Shed no reading." in house_snapshot.render([*ROWS, one, two], AREAS, [])
