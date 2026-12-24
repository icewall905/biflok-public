"""Play a bundled sound on the satellite once its Assist run has released the speaker."""

import asyncio
import logging
import re

_LOGGER = logging.getLogger(__name__)
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SATELLITE = re.compile(r"assist_satellite\.[a-z0-9_]+")


def clip_url(backend_url, clip: object, satellite: str | None) -> str | None:
    if (not isinstance(clip, str) or len(clip) > 64 or not _SLUG.fullmatch(clip)
            or not satellite or not _SATELLITE.fullmatch(satellite)):
        return None
    return str(backend_url.joinpath("assets", "animal-sounds", f"{clip}.mp3"))


async def play_clip(hass, satellite: str, url: str, intro: str | None = None) -> None:
    try:
        async with asyncio.timeout(8):
            while (state := hass.states.get(satellite)) is not None and state.state in {
                "listening", "processing", "responding",
            }:
                await asyncio.sleep(.1)
        if state is None or state.state != "idle":
            return
        if intro:
            # Speak the introduction first; a TTS failure must not suppress the clip.
            try:
                await hass.services.async_call(
                    "assist_satellite", "announce",
                    {"entity_id": satellite, "message": intro},
                    blocking=True,
                )
                async with asyncio.timeout(8):
                    while (state := hass.states.get(satellite)) is not None and state.state == "responding":
                        await asyncio.sleep(.1)
            except Exception:  # noqa: BLE001 - fall through to the clip without the intro
                _LOGGER.warning("Could not speak a Biflok sound intro on %s", satellite, exc_info=True)
        await hass.services.async_call(
            "assist_satellite", "announce",
            {"entity_id": satellite, "media_id": url, "preannounce": False},
            blocking=True,
        )
    except Exception:  # noqa: BLE001 - audio failure should never stop the conversation agent
        _LOGGER.warning("Could not play a Biflok sound on %s", satellite, exc_info=True)
