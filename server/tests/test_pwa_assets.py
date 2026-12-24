"""The console's PWA assets are reachable through the app, not only present on disk.

The expectations are derived from the repository: the icon list comes from
``web/public/manifest.webmanifest`` and the files it names, the served bytes come from
those same files. A hard-coded icon count or name list would rot as the icon set changes.
"""

import json
import os
import re
import shutil
import struct
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from starlette.testclient import TestClient

from biflok.api import create_app

REPO = Path(__file__).resolve().parents[2]
PUBLIC = REPO / "web" / "public"
INDEX = REPO / "web" / "index.html"
DIST = REPO / "web" / "dist"
MANIFEST = PUBLIC / "manifest.webmanifest"

# api.py serves exactly these names at the console root, and web/index.html links them.
ROOT_FILES = ("favicon.ico", "favicon-16.png", "favicon-32.png", "favicon-48.png",
              "apple-touch-icon.png", "manifest.webmanifest")
# The media type api.py declares for each kind of root file.
MEDIA_TYPES = {".png": "image/png", ".ico": "image/x-icon", ".webmanifest": "application/manifest+json"}

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SIZE = re.compile(r"(\d+)x(\d+)\Z")

# Paths a browser must never be able to pull out of the repository through the console.
OFF_LIMIT = ("/package.json", "/../server/biflok/config.py", "/%2e%2e/server/biflok/config.py")
CONFIG = REPO / "server" / "biflok" / "config.py"


def png_pixels(path: Path) -> tuple[int, int]:
    """The width and height in a PNG's IHDR chunk, read without an imaging dependency."""
    data = path.read_bytes()
    if not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise AssertionError(f"{path} is not a PNG that starts with an IHDR chunk")
    return struct.unpack(">II", data[16:24])


def manifest_icons() -> list[dict]:
    return json.loads(MANIFEST.read_text())["icons"]


def public_file(src: str) -> Path:
    """The file behind a manifest icon src such as ``/icon-192.png``."""
    if not src.startswith("/"):
        raise AssertionError(f"icon src {src!r} is not an absolute console path")
    parts = PurePosixPath(src).relative_to("/").parts
    path = PUBLIC.joinpath(*parts).resolve()
    if not path.is_relative_to(PUBLIC.resolve()):
        raise AssertionError(f"icon src {src!r} points outside web/public")
    return path


def console_root(scratch: Path) -> tuple[Path, str]:
    """The console files to serve, and which mode supplied them.

    The built console is used when it is there, so the test watches what the image ships.
    Without a build, the sources are assembled into ``scratch``: the real ``web/public``
    root files plus the real ``web/index.html``, with an empty ``assets`` directory.
    """
    if (DIST / "index.html").is_file():
        return DIST, "built console (web/dist)"
    if not MANIFEST.is_file() or not INDEX.is_file():
        raise unittest.SkipTest(f"no console to serve: {PUBLIC} and {DIST} are both incomplete")
    scratch.mkdir(parents=True, exist_ok=True)
    for entry in sorted(PUBLIC.iterdir()):
        if entry.is_file():
            shutil.copy2(entry, scratch / entry.name)
    (scratch / "assets").mkdir(exist_ok=True)
    shutil.copy2(INDEX, scratch / "index.html")
    return scratch, "console sources (web/public + web/index.html)"


class ManifestTests(unittest.TestCase):
    """The manifest and the icons it names, checked against the files in web/public."""

    def test_manifest_declares_the_installability_fields(self):
        try:
            manifest = json.loads(MANIFEST.read_text())
        except json.JSONDecodeError as error:
            self.fail(f"{MANIFEST.relative_to(REPO)} is not valid JSON: {error}")
        self.assertIsInstance(manifest, dict)
        for field in ("name", "short_name", "start_url"):
            with self.subTest(field=field):
                value = manifest.get(field)
                self.assertIsInstance(value, str, f"the manifest has no {field}")
                self.assertTrue(value.strip(), f"the manifest's {field} is empty")
        self.assertTrue(manifest["start_url"].startswith("/"), "start_url must be a console path")

    def test_every_icon_exists_at_the_pixels_it_declares(self):
        icons = manifest_icons()
        self.assertTrue(icons, "the manifest declares no icons")
        for icon in icons:
            with self.subTest(icon=icon.get("src")):
                path = public_file(icon["src"])
                self.assertTrue(path.is_file(), f"{icon['src']} is missing from web/public")
                declared = icon.get("sizes")
                if declared in (None, "any"):
                    self.assertEqual(path.suffix, ".svg", f"{path.name} must declare its pixel size")
                    continue
                self.assertRegex(declared, SIZE, f"{icon['src']} declares an unreadable size")
                if path.suffix == ".png":
                    self.assertEqual(
                        (int(SIZE.match(declared).group(1)), int(SIZE.match(declared).group(2))),
                        png_pixels(path),
                        f"{icon['src']} is not the size the manifest declares",
                    )

    def test_any_and_maskable_are_separate_icons(self):
        purposes = [icon.get("purpose", "any") for icon in manifest_icons()]
        with self.subTest(check="known purposes"):
            self.assertLessEqual(set(purposes), {"any", "maskable"}, f"unexpected icon purposes: {set(purposes)}")
        with self.subTest(check="both present, as distinct entries"):
            self.assertEqual(sorted(set(purposes)), ["any", "maskable"])


class ServedConsoleTests(unittest.TestCase):
    """The same files, fetched through the app the way a browser fetches them."""

    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.scratch.cleanup)
        cls.root, cls.mode = console_root(Path(cls.scratch.name) / "console")
        with patch.dict(os.environ, {"BIFLOK_WEB_ROOT": str(cls.root)}):
            app = create_app()
        # Not a context manager: the startup lifespan opens the database, and serving
        # static files needs none of that.
        cls.client = TestClient(app)
        cls.addClassCleanup(cls.client.close)

    def test_home_and_the_root_files_are_served(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200, f"GET / failed in {self.mode}")
        self.assertTrue(home.headers["content-type"].startswith("text/html"))
        self.assertEqual(home.content, (self.root / "index.html").read_bytes())

        for name in ROOT_FILES:
            with self.subTest(file=name, mode=self.mode):
                on_disk = PUBLIC / name
                self.assertTrue(on_disk.is_file(), f"{name} is missing from web/public")
                response = self.client.get(f"/{name}")
                self.assertEqual(response.status_code, 200, f"GET /{name} failed in {self.mode}")
                self.assertEqual(response.headers["content-type"], MEDIA_TYPES[on_disk.suffix])
                self.assertEqual(response.content, on_disk.read_bytes())

    def test_every_manifest_icon_is_served(self):
        for icon in manifest_icons():
            path = public_file(icon["src"])
            with self.subTest(icon=icon["src"], mode=self.mode):
                self.assertIn(path.suffix, MEDIA_TYPES, f"the console has no media type for {path.name}")
                response = self.client.get(icon["src"])
                self.assertEqual(response.status_code, 200, f"GET {icon['src']} failed in {self.mode}")
                self.assertEqual(response.headers["content-type"], MEDIA_TYPES[path.suffix])
                self.assertEqual(response.content, path.read_bytes())

    def test_paths_outside_the_whitelist_are_not_served(self):
        secret = CONFIG.read_bytes()
        for path in OFF_LIMIT:
            with self.subTest(path=path, mode=self.mode):
                response = self.client.get(path)
                self.assertIn(response.status_code, (400, 403, 404), f"{path} answered {response.status_code}")
                self.assertNotEqual(response.content, secret, f"{path} served a server source file")
