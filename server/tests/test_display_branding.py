"""Product-owned display surfaces name Biflok and keep the frozen machine identifiers."""

import importlib.util
import json
import re
import sqlite3
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OLD_DISPLAY_NAMES = re.compile(r"\b(?:Bifolk|Retinue)\b")


def png_size(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[:24]
    assert header[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", header[16:24])


class BrowserAndPwaMetadataTests(unittest.TestCase):
    def test_title_apple_title_and_manifest_name_fields_read_biflok(self):
        index = (ROOT / "web/index.html").read_text()
        self.assertIn("<title>Biflok</title>", index)
        self.assertIn('<meta name="apple-mobile-web-app-title" content="Biflok" />', index)
        manifest = json.loads((ROOT / "web/public/manifest.webmanifest").read_text())
        self.assertEqual(manifest["name"], "Biflok")
        self.assertEqual(manifest["short_name"], "Biflok")
        self.assertEqual(manifest["description"], "Your self-hosted colony of intelligent assistants.")
        self.assertNotRegex(index, OLD_DISPLAY_NAMES)
        self.assertNotRegex(json.dumps({key: manifest[key] for key in ("name", "short_name", "description")}),
                            OLD_DISPLAY_NAMES)

    def test_web_visible_sources_do_not_use_a_previous_product_name(self):
        for path in (ROOT / "web/src").rglob("*"):
            if path.suffix not in {".ts", ".tsx"}:
                continue
            text = path.read_text()
            self.assertNotIn("Bifolk", text, path)
            self.assertNotRegex(text.replace("RetinueCapture", ""), r"\bRetinue\b", path)


class HomeAssistantDisplayTests(unittest.TestCase):
    def test_display_metadata_names_biflok_and_uses_the_biflok_domain(self):
        component = ROOT / "ha-integration/custom_components/biflok"
        manifest = json.loads((component / "manifest.json").read_text())
        self.assertEqual(manifest["name"], "Biflok")
        self.assertEqual(manifest["domain"], "biflok")
        self.assertEqual(json.loads((ROOT / "ha-integration/hacs.json").read_text())["name"], "Biflok")
        for name in ("strings.json", "translations/en.json"):
            text = (component / name).read_text()
            self.assertNotRegex(text, OLD_DISPLAY_NAMES, name)
        self.assertNotRegex((component / "services.yaml").read_text(), OLD_DISPLAY_NAMES)


class ArtworkTests(unittest.TestCase):
    def test_wordmarks_and_social_card_spell_biflok(self):
        for relative in ("web/brand/stacked-dark.svg", "web/brand/stacked-light.svg",
                         "web/brand/wordmark-dark.svg", "web/brand/wordmark-light.svg"):
            text = (ROOT / relative).read_text()
            self.assertIn(">Biflok</text>", text, relative)
            self.assertNotRegex(text, r">(?:Bifolk|Retinue)<", relative)
        social = (ROOT / "docs/brand/github-social.svg").read_text()
        self.assertIn(">Biflok</text>", social)
        self.assertNotRegex(social, r">(?:Bifolk|Retinue)<")
        self.assertEqual(png_size(ROOT / "docs/brand/github-social.png"), (1500, 500))
        self.assertEqual(png_size(ROOT / "docs/brand/render-check.png"), (2960, 2731))


class StockCopyMigrationTests(unittest.TestCase):
    """Revision 0043 updates untouched stock copy and leaves customised rows alone."""

    OLD = ("Retinue",
           "You are Retinue, a household voice assistant. Answer clearly and briefly. "
           "Only describe actions you actually performed.")
    NEW = ("Biflok",
           "You are Biflok, a household voice assistant. Answer clearly and briefly. "
           "Only describe actions you actually performed.")

    def _migrate(self, *rows: tuple[str, str, str]) -> list[tuple[str, str, str]]:
        path = ROOT / "server/migrations/versions/0043_biflok_stock_copy.py"
        spec = importlib.util.spec_from_file_location("biflok_stock_copy_migration", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        statements: list[str] = []
        module.op = type("Op", (), {"execute": staticmethod(statements.append)})()
        module.upgrade()
        module.downgrade()
        module.upgrade()

        with sqlite3.connect(":memory:") as database:
            database.execute(
                "CREATE TABLE config_revisions (id INTEGER PRIMARY KEY, author TEXT, assistant_name TEXT, system_prompt TEXT)"
            )
            database.executemany(
                "INSERT INTO config_revisions (author, assistant_name, system_prompt) VALUES (?, ?, ?)", rows
            )
            for statement in statements:
                if not statement.startswith("LOCK TABLE"):
                    database.execute(statement)
            return database.execute(
                "SELECT author, assistant_name, system_prompt FROM config_revisions ORDER BY id"
            ).fetchall()

    def test_only_active_stock_gets_one_new_revision_even_after_rollback_and_reapply(self):
        stock = ("system", *self.OLD)
        renamed = ("system", *self.NEW)
        self.assertEqual(self._migrate(stock), [stock, renamed])
        custom = ("operator", "Retinue", "Keep the house calm and answer in Danish.")
        self.assertEqual(self._migrate(stock, custom), [stock, custom])
        saved_old_copy = ("operator", *self.OLD)
        self.assertEqual(self._migrate(stock, saved_old_copy), [stock, saved_old_copy])
        self.assertEqual(self._migrate(stock, stock), [stock, stock])


if __name__ == "__main__":
    unittest.main()
