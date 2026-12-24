"""The console and installed speaker integration share the active clip URL."""

import os
import unittest

import httpx
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, soundboard
from biflok.api import create_app
from biflok.db import database_url

LIBRARY = "/admin/api/media/animal-sounds"
CLIP = "/assets/animal-sounds/bear.mp3"
MP3 = {"Content-Type": "audio/mpeg"}


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class SoundboardAPITest(unittest.IsolatedAsyncioTestCase):
    async def test_preview_replace_and_restore(self):
        app = create_app()
        app.state.db = create_async_engine(database_url())
        self.addAsyncCleanup(app.state.db.dispose)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as client:
            assert (await client.get(LIBRARY)).status_code == 401
            original = await client.get(CLIP)
            assert original.status_code == 200 and original.headers["cache-control"] == "no-store"
            alternate = (soundboard.asset_root() / soundboard.ASSET_PATH / "duck.mp3").read_bytes()
            assert alternate != original.content

            user = {"username": "sound-test", "role": "viewer"}
            app.dependency_overrides[auth.session_user] = lambda: user
            catalog = (await client.get(LIBRARY)).json()
            assert {"slug": "bear", "updated_at": None} in catalog
            assert (await client.put(f"{LIBRARY}/bear", content=alternate, headers=MP3)).status_code == 403
            assert (await client.delete(f"{LIBRARY}/bear")).status_code == 403
            user["role"] = "admin"

            assert (await client.put(f"{LIBRARY}/unknown", content=alternate, headers=MP3)).status_code == 404
            assert (await client.put(f"{LIBRARY}/bear", content=b"ID3", headers=MP3)).status_code == 422
            assert (await client.put(f"{LIBRARY}/bear", content=bytes(5 * 1024 * 1024 + 1), headers=MP3)).status_code == 413
            try:
                result = await client.put(f"{LIBRARY}/bear", content=alternate, headers=MP3)
                assert result.status_code == 200 and result.json()["updated_at"]
                assert result.json() in (await client.get(LIBRARY)).json()
                assert (await client.get(CLIP)).content == alternate
                partial = await client.get(CLIP, headers={"Range": "bytes=0-63"})
                assert partial.status_code == 206 and partial.content == alternate[:64]
                assert (await client.head(CLIP)).headers["content-length"] == str(len(alternate))
            finally:
                assert (await client.delete(f"{LIBRARY}/bear")).status_code == 200
            assert (await client.get(CLIP)).content == original.content
