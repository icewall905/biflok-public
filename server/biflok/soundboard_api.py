"""Browse and replace shared Biflok soundboard clips."""

from io import BytesIO
from pathlib import Path
import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from mutagen import MutagenError
from mutagen.mp3 import MP3
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from . import auth, soundboard

router = APIRouter()
LIBRARY = "/admin/api/media/animal-sounds"
LIMIT = 5 * 1024 * 1024
AUDIO_HEADERS = {"Cache-Control": "no-store", "Accept-Ranges": "bytes"}
BYTE_RANGE = re.compile(r"bytes=([0-9]{0,20})-([0-9]{0,20})")
def bundled_clip(slug: str) -> Path:
    root = soundboard.asset_root()
    if slug not in soundboard.available(root):
        raise HTTPException(404, "Animal sound not found.")
    return root / soundboard.ASSET_PATH / f"{slug}.mp3"


@router.get(LIBRARY, dependencies=[Depends(auth.session_user)])
async def library(request: Request):
    async with request.app.state.db.connect() as conn:
        rows = (await conn.execute(text("SELECT slug, updated_at FROM animal_sound_overrides"))).all()
    versions = dict(rows)
    return [
        {"slug": slug, "updated_at": versions.get(slug)}
        for slug in sorted(soundboard.available(soundboard.asset_root()))
    ]


@router.put(LIBRARY + "/{slug}", dependencies=[Depends(auth.require_admin)])
async def replace(request: Request, slug: str):
    bundled_clip(slug)
    if request.headers.get("content-type") != "audio/mpeg":
        raise HTTPException(415, "Choose an MP3 file.")
    audio = bytearray()
    async for chunk in request.stream():
        if len(audio) + len(chunk) > LIMIT:
            raise HTTPException(413, "MP3 files must be 5 MB or smaller.")
        audio.extend(chunk)
    try:
        info = (await run_in_threadpool(MP3, BytesIO(audio))).info
        if info.layer != 3 or info.length <= 0:
            raise ValueError("Invalid MP3")
    except (MutagenError, ValueError):
        raise HTTPException(422, "This file is not a playable MP3.") from None
    async with request.app.state.db.begin() as conn:
        updated_at = (await conn.execute(text("""
            INSERT INTO animal_sound_overrides (slug, audio)
            VALUES (:slug, :audio)
            ON CONFLICT (slug) DO UPDATE SET audio = excluded.audio, updated_at = clock_timestamp()
            RETURNING updated_at
        """), {"slug": slug, "audio": bytes(audio)})).scalar_one()
    return {"slug": slug, "updated_at": updated_at}


@router.delete(LIBRARY + "/{slug}", dependencies=[Depends(auth.require_admin)])
async def restore(request: Request, slug: str):
    bundled_clip(slug)
    async with request.app.state.db.begin() as conn:
        await conn.execute(text("DELETE FROM animal_sound_overrides WHERE slug = :slug"), {"slug": slug})
    return {"slug": slug, "updated_at": None}


@router.api_route("/assets/animal-sounds/{slug}.mp3", methods=["GET", "HEAD"])
async def clip(request: Request, slug: str):
    # This URL also serves the installed Home Assistant integration, which fetches
    # clips without a Biflok session. Restrict it to entries in the bundled catalog.
    original = bundled_clip(slug)
    async with request.app.state.db.connect() as conn:
        audio = (await conn.execute(text(
            "SELECT audio FROM animal_sound_overrides WHERE slug = :slug"), {"slug": slug})).scalar_one_or_none()
    if audio is None:
        return FileResponse(original, media_type="audio/mpeg", headers=AUDIO_HEADERS)
    total = len(audio)
    headers = {**AUDIO_HEADERS, "Content-Length": str(total)}
    if request.method == "HEAD":
        return Response(media_type="audio/mpeg", headers=headers)
    if (match := BYTE_RANGE.fullmatch(request.headers.get("range", ""))) and any(match.groups()):
        first, last = match.groups()
        start = int(first) if first else max(0, total - int(last))
        end = min(int(last), total - 1) if first and last else total - 1
        if start > end:
            return Response(status_code=416, headers={**AUDIO_HEADERS, "Content-Range": f"bytes */{total}"})
        headers.update({"Content-Range": f"bytes {start}-{end}/{total}", "Content-Length": str(end - start + 1)})
        return Response(audio[start:end + 1], status_code=206, media_type="audio/mpeg", headers=headers)
    return Response(audio, media_type="audio/mpeg", headers=headers)
