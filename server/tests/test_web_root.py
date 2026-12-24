"""The console's root files: icons, web app manifest and service worker."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from biflok.api import create_app


class WebRootTests(unittest.IsolatedAsyncioTestCase):
    async def test_serves_the_installable_app_files_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as folder:
            web = Path(folder)
            (web / "assets").mkdir()
            (web / "index.html").write_text("<!doctype html>")
            (web / "manifest.webmanifest").write_text('{"name": "Biflok"}')
            (web / "sw.js").write_text("self.addEventListener('fetch', () => {});")
            (web / "icon-192.png").write_bytes(b"\x89PNG")
            (web / "secret.txt").write_text("not served")
            with patch.dict(os.environ, {"BIFLOK_WEB_ROOT": folder}):
                app = create_app()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                manifest = await client.get("/manifest.webmanifest")
                worker = await client.get("/sw.js")
                icon = await client.get("/icon-192.png")
                missing = await client.get("/icon-512.png")
                other = await client.get("/secret.txt")

        self.assertEqual(manifest.status_code, 200)
        self.assertTrue(manifest.headers["content-type"].startswith("application/manifest+json"))
        self.assertEqual(manifest.headers["cache-control"], "no-cache")
        self.assertEqual(worker.status_code, 200)
        self.assertTrue(worker.headers["content-type"].startswith("text/javascript"))
        self.assertEqual(worker.headers["cache-control"], "no-cache")
        self.assertEqual((icon.status_code, icon.headers["content-type"]), (200, "image/png"))
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(other.status_code, 404)

    async def test_serves_agent_portraits(self):
        # Live W2-92: every /avatars/bees/<id>.webp returned 404 on the deployed host.
        with tempfile.TemporaryDirectory() as folder:
            web = Path(folder)
            (web / "assets").mkdir()
            (web / "avatars" / "bees").mkdir(parents=True)
            (web / "index.html").write_text("<!doctype html>")
            (web / "avatars" / "bees" / "s1-05.webp").write_bytes(b"RIFF0000WEBP")
            with patch.dict(os.environ, {"BIFLOK_WEB_ROOT": folder}):
                app = create_app()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                portrait = await client.get("/avatars/bees/s1-05.webp")
                missing = await client.get("/avatars/bees/nope.webp")

        self.assertEqual(portrait.status_code, 200)
        self.assertEqual(portrait.headers["content-type"], "image/webp")
        self.assertEqual(missing.status_code, 404)

    async def test_serves_the_mail_window_with_its_own_manifest(self):
        index = ('<!doctype html><head><title>Biflok</title>'
                 '<meta name="apple-mobile-web-app-title" content="Biflok" />'
                 '<link rel="manifest" href="/manifest.webmanifest" /></head>')
        with tempfile.TemporaryDirectory() as folder:
            web = Path(folder)
            (web / "assets").mkdir()
            (web / "index.html").write_text(index)
            (web / "mail-app.webmanifest").write_text('{"name": "Biflok Mail"}')
            with patch.dict(os.environ, {"BIFLOK_WEB_ROOT": folder}):
                app = create_app()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                page = await client.get("/mail-app/")
                bare = await client.get("/mail-app")
                manifest = await client.get("/mail-app.webmanifest")
                home = await client.get("/")
                other = await client.get("/mail-app/anything")

        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["cache-control"], "no-cache")
        self.assertIn('href="/mail-app.webmanifest"', page.text)
        self.assertNotIn('href="/manifest.webmanifest"', page.text)
        self.assertIn("<title>Biflok Mail</title>", page.text)
        self.assertIn('content="Biflok Mail"', page.text)
        self.assertEqual((bare.status_code, bare.headers["location"]), (308, "/mail-app/"))
        self.assertEqual(manifest.status_code, 200)
        self.assertTrue(manifest.headers["content-type"].startswith("application/manifest+json"))
        self.assertEqual(manifest.headers["cache-control"], "no-cache")
        self.assertIn('href="/manifest.webmanifest"', home.text)
        self.assertEqual(other.status_code, 404)
