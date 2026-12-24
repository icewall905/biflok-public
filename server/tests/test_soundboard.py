"""Animal sound assets and the Assist request contract."""

import asyncio
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from biflok import soundboard
from biflok.api import create_app
from biflok.config import Backend, Settings

ROOT = Path(__file__).resolve().parents[2]


def test_catalog_has_one_credited_clip_per_animal():
    assets = ROOT / "web/public/assets/animal-sounds"
    credits = json.loads((assets / "credits.json").read_text())
    assert len(credits) >= 279
    assert {file.stem for file in assets.glob("*.mp3")} == set(credits)
    for entry in credits.values():
        assert entry["author"] and entry["license"] and entry["source"]
    for request, name in {
        "What sounds does a dog make?": "dog",
        "What does a giraffe sound like?": "giraffe",
        "What sound do puppies make?": "dog",
        "Please play the sound of a bald eagle.": "eagle",
        "What does a unicorn say?": "unicorn",
        "Play a dragon sound": "dragon",
        "What sound does a human make?": "human",
        "Can I hear what?": None,
        "Could we hear a bottlenose dolphin?": "bottlenose-dolphin",
        "What noises do foxes make?": "fox",
        "How does a moose sound?": "moose",
        "Play a fire truck sound": "fire-engine",
        "What does a yeti say?": "yeti",
        "What sound does a sasquatch make?": "bigfoot",
        "What sound does a guinea pig make?": "guinea-pig",
        "What does an african grey parrot say?": "african-grey-parrot",
        "What does a woodpecker sound like?": "woodpecker",
        "What sound does a warthog make?": "warthog",
        "What does a turtle sound like?": "tortoise",
        "What sound does a panda make?": "bear",
        "What does a wolverine say?": "otter",
        "What sound does a wildebeest make?": "wildebeest",
        "What does a grey seal say?": "gray-seal",
        "What sound does a harbour porpoise make?": "harbor-porpoise",
        "What does a barn owl sound like?": "barn-owl",
        "What sound does a bumble bee make?": "bumblebee",
        "What does a gnu say?": "wildebeest",
        "Play a modem sound": "dial-up-modem",
        "Play a power up sound": "powerup",
        "What does a chime sound like?": "clock-chime",
        "Play a coin sound": "coin",
        "What sound does a grizzley bear make?": "bear",
        "What does a grizzlybear say?": "bear",
        "Bear sound": "bear",
        "A grizzley bear sound, please": "bear",
        "The sound of a grizzly bear": "bear",
        "Play some bear sounds": "bear",
        "Play a coine sound": "coin",
        "Play a jet pack sound": "jetpack",
        "What does a howler sound like?": "howler-monkey",
        "Hvordan lyder en enhjørning?": "unicorn",
        "Hvad siger en and?": "duck",
        "Hvad siger en mus?": "mouse",
        "Hvad siger et næsehorn?": "rhino",
    }.items():
        assert soundboard.find_clip(request) == name
    assert soundboard.find_clip("What sound does a manatee make?") is None
    assert soundboard.find_clip("Polar bear sound") is None
    assert soundboard.find_clip("Play a hologram sound") is None
    assert soundboard.find_clip("Why does a dog bark?") is None
    assert soundboard.find_clip("The bear sounds angry") is None
    assert soundboard.find_clip("Ambient background noise") is None
    assert soundboard.find_clip("What sound does a dog make and turn off the lights?") is None
    assert soundboard.find_clip("What sound does a crockpot make?") is None


def test_intro_text_names_the_animal_with_the_right_article():
    assert soundboard.intro_text("bear") == "This is a bear."
    assert soundboard.intro_text("owl") == "This is an owl."
    assert soundboard.intro_text("bighorn-sheep") == "This is a bighorn sheep."
    assert soundboard.intro_text("african-grey-parrot") == "This is an african grey parrot."
    assert soundboard.intro_text("dial-up-modem") == "This is a dial up modem."
    assert soundboard.intro_text("elephant") == "This is an elephant."
    assert soundboard.intro_text("unicorn") == "This is a unicorn."
    assert soundboard.intro_text("european-goldfinch") == "This is a european goldfinch."
    assert soundboard.intro_text("eurasian-eagle-owl") == "This is a eurasian eagle owl."
    assert soundboard.intro_text("emu") == "This is an emu."
    assert soundboard.intro_text("orca") == "This is an orca."


def test_assist_stream_returns_a_clip_without_synthesizing_an_answer():
    async def scenario():
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="unused"))
        model = AsyncMock(side_effect=AssertionError("animal sound request reached the model"))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
            headers={"Authorization": "Bearer fixture", "Accept": "text/event-stream"},
        ) as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Test"}),
                patch("biflok.db.save_trace", return_value=2),
                patch("biflok.conversation.stream_answer", model),
            ):
                result = await api.post("/v1/converse", json={
                    "text": "What sound does a duck make?",
                    "satellite_id": "assist_satellite.kitchen",
                    "accepts_sound_effects": True,
                })
        assert result.status_code == 200
        header, data = result.text.strip().splitlines()
        assert header == "event: done"
        payload = json.loads(data.removeprefix("data: "))
        assert payload["sound_effect"] == "duck"
        assert payload["sound_effect_intro"] == "This is a duck."
        assert payload["silent"] is True and payload["continue_conversation"] is False
        model.assert_not_called()

    asyncio.run(scenario())


def test_home_assistant_plays_only_the_allowlisted_clip_on_the_originating_satellite():
    source = ROOT / "ha-integration/custom_components/biflok/sound_effect.py"
    spec = spec_from_file_location("biflok_ha_sound_effect_fixture", source)
    sound_effect = module_from_spec(spec)
    spec.loader.exec_module(sound_effect)

    async def scenario():
        kitchen = "assist_satellite.kitchen"
        backend = SimpleNamespace(joinpath=lambda *parts: "/".join(("https://biflok.test", *parts)))
        url = sound_effect.clip_url(backend, "duck", kitchen)
        assert url == "https://biflok.test/assets/animal-sounds/duck.mp3"
        assert sound_effect.clip_url(backend, "../outside", kitchen) is None
        assert sound_effect.clip_url(backend, "duck", "media_player.everywhere") is None
        call = AsyncMock()
        entries = iter([SimpleNamespace(state="processing"), SimpleNamespace(state="idle")])
        hass = SimpleNamespace(states=SimpleNamespace(get=lambda _: next(entries)),
                               services=SimpleNamespace(async_call=call))
        with patch.object(sound_effect.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            await sound_effect.play_clip(hass, kitchen, url)
        sleep.assert_awaited_once()
        call.assert_awaited_once_with(
            "assist_satellite", "announce",
            {"entity_id": kitchen, "media_id": url, "preannounce": False}, blocking=True,
        )

    asyncio.run(scenario())


def test_home_assistant_speaks_the_intro_before_the_clip():
    source = ROOT / "ha-integration/custom_components/biflok/sound_effect.py"
    spec = spec_from_file_location("biflok_ha_sound_effect_intro_fixture", source)
    sound_effect = module_from_spec(spec)
    spec.loader.exec_module(sound_effect)

    async def scenario():
        kitchen = "assist_satellite.kitchen"
        url = "https://biflok.test/assets/animal-sounds/duck.mp3"
        call = AsyncMock()
        # processing → idle (ready for intro) → responding (speaking) → idle (ready for clip)
        entries = iter([
            SimpleNamespace(state="processing"),
            SimpleNamespace(state="idle"),
            SimpleNamespace(state="responding"),
            SimpleNamespace(state="idle"),
        ])
        hass = SimpleNamespace(states=SimpleNamespace(get=lambda _: next(entries)),
                               services=SimpleNamespace(async_call=call))
        with patch.object(sound_effect.asyncio, "sleep", new_callable=AsyncMock):
            await sound_effect.play_clip(hass, kitchen, url, "This is a duck.")
        assert call.await_count == 2
        # First call: speak the intro
        first = call.await_args_list[0]
        assert first.args[0] == "assist_satellite" and first.args[1] == "announce"
        assert first.args[2] == {"entity_id": kitchen, "message": "This is a duck."}
        assert first.kwargs == {"blocking": True}
        # Second call: play the clip
        second = call.await_args_list[1]
        assert second.args[0] == "assist_satellite" and second.args[1] == "announce"
        assert second.args[2] == {"entity_id": kitchen, "media_id": url, "preannounce": False}
        assert second.kwargs == {"blocking": True}

    asyncio.run(scenario())


def test_home_assistant_plays_the_clip_even_when_the_intro_fails():
    source = ROOT / "ha-integration/custom_components/biflok/sound_effect.py"
    spec = spec_from_file_location("biflok_ha_sound_effect_intro_fail_fixture", source)
    sound_effect = module_from_spec(spec)
    spec.loader.exec_module(sound_effect)

    async def scenario():
        kitchen = "assist_satellite.kitchen"
        url = "https://biflok.test/assets/animal-sounds/duck.mp3"
        call = AsyncMock(side_effect=[RuntimeError("TTS down"), None])
        entries = iter([
            SimpleNamespace(state="idle"),
            SimpleNamespace(state="idle"),
        ])
        hass = SimpleNamespace(states=SimpleNamespace(get=lambda _: next(entries)),
                               services=SimpleNamespace(async_call=call))
        with patch.object(sound_effect.asyncio, "sleep", new_callable=AsyncMock):
            await sound_effect.play_clip(hass, kitchen, url, "This is a duck.")
        # The intro call failed but the clip still played
        assert call.await_count == 2
        second = call.await_args_list[1]
        assert second.args[2] == {"entity_id": kitchen, "media_id": url, "preannounce": False}

    asyncio.run(scenario())
