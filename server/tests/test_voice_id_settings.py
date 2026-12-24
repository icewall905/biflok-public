"""Stored Voice ID settings: the backend URL, its token and the Speaker ID device."""

from datetime import datetime, timezone
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.fernet import Fernet
from pydantic import SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.settings_store import (
    SecretBox,
    SecretStorageUnavailable,
    VoiceIdSettings,
    VoiceIdUpdate,
    public_voice_id_value,
    read_voice_id,
    save_voice_id,
    voice_id_from_value,
    voice_id_value,
)

PUBLIC_FIELDS = {"backend_url", "has_token", "device_id", "updated_at", "updated_by"}


def key() -> str:
    return Fernet.generate_key().decode()


class VoiceIdSettingsTests(unittest.TestCase):
    def test_a_backend_url_keeps_its_port_and_loses_its_trailing_slash(self):
        for raw, expected in (
            ("http://198.51.100.16:10351/", "http://198.51.100.16:10351"),
            ("http://speaker-id:10351", "http://speaker-id:10351"),
            (" https://speaker-id.example/api/ ", "https://speaker-id.example/api"),
        ):
            self.assertEqual(VoiceIdSettings(backend_url=raw).backend_url, expected)

    def test_blank_fields_are_unset(self):
        for raw in (None, "", "   "):
            settings = VoiceIdSettings(backend_url=raw, token=raw, device_id=raw)
            self.assertIsNone(settings.backend_url)
            self.assertIsNone(settings.token)
            self.assertIsNone(settings.device_id)

    def test_a_url_that_cannot_be_a_base_is_refused(self):
        for raw in ("ftp://speaker-id", "speaker-id:10351", "http://", "http://user:secret@speaker-id"):
            with self.assertRaises(ValidationError, msg=raw):
                VoiceIdSettings(backend_url=raw)

    def test_only_a_device_identifier_is_accepted(self):
        self.assertEqual(VoiceIdSettings(device_id="0d568d0887414acfee821fb0d94674fe").device_id,
                         "0d568d0887414acfee821fb0d94674fe")
        for raw in ("Speaker ID", "speaker/id", "speaker.id", "x" * 65):
            with self.assertRaises(ValidationError, msg=raw):
                VoiceIdSettings(device_id=raw)

    def test_the_token_is_secret_bounded_and_unknown_fields_are_refused(self):
        settings = VoiceIdSettings(token="shared-secret")
        self.assertIsInstance(settings.token, SecretStr)
        self.assertEqual(settings.token.get_secret_value(), "shared-secret")
        self.assertNotIn("shared-secret", repr(settings))
        self.assertNotIn("shared-secret", settings.model_dump_json())
        with self.assertRaises(ValidationError):
            VoiceIdSettings(token="x" * 4097)
        with self.assertRaises(ValidationError):
            VoiceIdSettings(url="http://speaker-id:10351")

    def test_an_update_remembers_which_fields_were_supplied(self):
        self.assertEqual(VoiceIdUpdate.model_validate({"token": ""}).model_fields_set, {"token"})
        self.assertEqual(VoiceIdUpdate().model_fields_set, set())


class PublicVoiceIdValueTests(unittest.TestCase):
    def test_the_public_view_reports_only_that_a_token_is_stored(self):
        encrypted = SecretBox(key()).encrypt("shared-secret")
        stored = {"backend_url": "http://198.51.100.16:10351", "device_id": "dev1", "token": encrypted}
        public = public_voice_id_value(stored, None, "hugo")
        self.assertEqual(set(public), PUBLIC_FIELDS)
        self.assertEqual(public["backend_url"], "http://198.51.100.16:10351")
        self.assertEqual((public["has_token"], public["device_id"]), (True, "dev1"))
        self.assertEqual(public["updated_by"], "hugo")
        rendered = json.dumps(public)
        self.assertNotIn("shared-secret", rendered)
        self.assertNotIn(encrypted, rendered)

    def test_an_unset_section_reports_defaults(self):
        self.assertEqual(public_voice_id_value(None), {
            "backend_url": None,
            "has_token": False,
            "device_id": None,
            "updated_at": None,
            "updated_by": None,
        })


class VoiceIdValueTests(unittest.TestCase):
    """What a save writes, without a database: the token is kept, replaced or cleared."""

    def setUp(self):
        self.box = SecretBox(key())

    def stored(self) -> dict:
        return {
            "backend_url": "http://198.51.100.16:10351", "device_id": "dev1",
            "token": self.box.encrypt("shared-secret"),
        }

    def test_a_field_left_out_keeps_its_stored_value(self):
        stored = self.stored()
        value = voice_id_value(stored, VoiceIdUpdate(device_id="dev2"), self.box)
        self.assertEqual((value["backend_url"], value["device_id"]), ("http://198.51.100.16:10351", "dev2"))
        self.assertEqual(value["token"], stored["token"])

    def test_a_new_token_is_encrypted_and_any_other_token_kept(self):
        value = voice_id_value({}, VoiceIdUpdate(backend_url="http://speaker-id:10351", token="another-secret"),
                               self.box)
        self.assertEqual(value["backend_url"], "http://speaker-id:10351")
        self.assertNotIn("another-secret", json.dumps(value))
        self.assertEqual(self.box.decrypt(value["token"]), "another-secret")

    def test_an_empty_token_clears_the_stored_one(self):
        value = voice_id_value(self.stored(), VoiceIdUpdate.model_validate({"token": ""}), self.box)
        self.assertIsNone(value["token"])
        self.assertEqual(value["backend_url"], "http://198.51.100.16:10351")

    def test_an_absent_token_keeps_the_stored_one(self):
        stored = self.stored()
        value = voice_id_value(stored, VoiceIdUpdate.model_validate({"device_id": None}), self.box)
        self.assertEqual(value["token"], stored["token"])
        self.assertIsNone(value["device_id"])

    def test_a_token_without_a_usable_key_is_refused_without_the_token(self):
        with self.assertRaises(SecretStorageUnavailable) as raised:
            voice_id_value({}, VoiceIdUpdate(token="shared-secret"), SecretBox(None))
        self.assertEqual(str(raised.exception), "Set BIFLOK_SECRET_KEY before storing a token.")
        self.assertNotIn("shared-secret", str(raised.exception))

    def test_clearing_a_token_needs_no_key(self):
        stored = {"backend_url": None, "device_id": None, "token": "written-with-another-key"}
        value = voice_id_value(stored, VoiceIdUpdate.model_validate({"token": ""}), SecretBox(None))
        self.assertIsNone(value["token"])

    def test_a_stored_value_is_read_back_with_the_token_decrypted(self):
        settings = voice_id_from_value(self.stored(), self.box)
        self.assertEqual(settings.backend_url, "http://198.51.100.16:10351")
        self.assertEqual(settings.device_id, "dev1")
        self.assertEqual(settings.token.get_secret_value(), "shared-secret")
        unset = voice_id_from_value(None, self.box)
        self.assertEqual((unset.backend_url, unset.token, unset.device_id), (None, None, None))

    def test_a_token_from_another_key_is_refused_without_leaking(self):
        token = SecretBox(key()).encrypt("shared-secret")
        with self.assertRaises(SecretStorageUnavailable) as raised:
            voice_id_from_value({"token": token}, self.box)
        self.assertNotIn("shared-secret", str(raised.exception))
        self.assertNotIn(token, str(raised.exception))


class EmptyRows:
    """What a statement returns when the row it asked about is not there."""

    def mappings(self):
        return self

    def one_or_none(self):
        return None


class EmptySession:
    """One transaction of a database with nothing stored in it yet."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *rest):
        return False

    async def execute(self, statement, params=None):
        return EmptyRows()


class EmptyEngine:
    def begin(self):
        return EmptySession()


class SaveWritesTheVoiceIdRowTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_save_writes_the_voice_id_key_under_its_own_section(self):
        """The key and section a save writes, which the database tests only see with a database."""
        box = SecretBox(key())
        written: dict = {}

        async def write_settings_row(connection, author, key_name, section, value):
            written.update({"author": author, "key": key_name, "section": section, "value": value})
            return {"value": value, "updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
                    "updated_by": author}

        with patch("biflok.settings_store.write_settings_row", write_settings_row):
            saved = await save_voice_id(EmptyEngine(), "admin", {"token": "shared-secret"}, box)
        self.assertEqual((written["key"], written["section"]), ("voice_id", "voice_id"))
        self.assertEqual(written["author"], "admin")
        self.assertEqual(box.decrypt(written["value"]["token"]), "shared-secret")
        self.assertTrue(saved["has_token"])
        self.assertEqual(saved["updated_by"], "admin")
        self.assertNotIn("shared-secret", json.dumps(saved))


class SaveValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_invalid_url_is_refused_before_the_database(self):
        for url in ("ftp://speaker-id", "http://user:secret@speaker-id", "http://"):
            with self.assertRaises(ValueError, msg=url):
                await save_voice_id(None, "admin", {"backend_url": url}, SecretBox(key()))

    async def test_an_oversized_token_is_refused(self):
        with self.assertRaises(ValueError):
            await save_voice_id(None, "admin", {"token": "x" * 4097}, SecretBox(key()))

    async def test_a_token_without_a_usable_key_is_refused(self):
        with self.assertRaises(SecretStorageUnavailable) as raised:
            await save_voice_id(None, "admin", {"token": "shared-secret"}, SecretBox(None))
        self.assertNotIn("shared-secret", str(raised.exception))


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class VoiceIdStoreDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = f"voice-id-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.box = SecretBox(key())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_rows)
        await self.clear_section()

    async def clear_section(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'voice_id'"))

    async def remove_rows(self):
        await self.clear_section()
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = :author"), {"author": self.author},
            )

    async def test_a_saved_token_is_encrypted_at_rest_and_never_public(self):
        saved = await save_voice_id(self.engine, self.author, {
            "backend_url": "http://198.51.100.16:10351/", "token": "shared-secret",
            "device_id": "0d568d0887414acfee821fb0d94674fe",
        }, self.box)
        self.assertEqual(saved["backend_url"], "http://198.51.100.16:10351")
        self.assertEqual(saved["device_id"], "0d568d0887414acfee821fb0d94674fe")
        self.assertEqual((saved["has_token"], saved["updated_by"]), (True, self.author))
        self.assertNotIn("shared-secret", json.dumps(saved))
        async with self.engine.connect() as connection:
            stored = await connection.scalar(text("SELECT value::text FROM settings WHERE key = 'voice_id'"))
        self.assertNotIn("shared-secret", stored)
        self.assertTrue(json.loads(stored)["token"])
        settings = await read_voice_id(self.engine, self.box)
        self.assertEqual(settings.backend_url, "http://198.51.100.16:10351")
        self.assertEqual(settings.device_id, "0d568d0887414acfee821fb0d94674fe")
        self.assertEqual(settings.token.get_secret_value(), "shared-secret")

    async def test_a_token_is_kept_replaced_and_cleared(self):
        await save_voice_id(self.engine, self.author, {
            "backend_url": "http://198.51.100.16:10351", "token": "shared-secret", "device_id": "dev1",
        }, self.box)
        kept = await save_voice_id(self.engine, self.author, {"device_id": "dev2"}, self.box)
        self.assertTrue(kept["has_token"])
        self.assertEqual(kept["device_id"], "dev2")
        self.assertEqual(kept["backend_url"], "http://198.51.100.16:10351")
        replaced = await save_voice_id(self.engine, self.author, {"token": "another-secret"}, self.box)
        self.assertTrue(replaced["has_token"])
        settings = await read_voice_id(self.engine, self.box)
        self.assertEqual(settings.token.get_secret_value(), "another-secret")
        self.assertEqual(settings.device_id, "dev2")
        cleared = await save_voice_id(self.engine, self.author, {"token": ""}, self.box)
        self.assertFalse(cleared["has_token"])
        self.assertIsNone((await read_voice_id(self.engine, self.box)).token)

    async def test_saves_append_snapshots_under_the_voice_id_section(self):
        await save_voice_id(self.engine, self.author, {"token": "shared-secret"}, self.box)
        await save_voice_id(self.engine, self.author, {"token": ""}, self.box)
        async with self.engine.connect() as connection:
            sections = (await connection.execute(text("""
                SELECT section FROM settings_revisions WHERE author = :author ORDER BY id
            """), {"author": self.author})).scalars().all()
        self.assertEqual(list(sections), ["voice_id", "voice_id"])

    async def test_an_unset_section_reads_as_defaults(self):
        self.assertEqual(await read_voice_id(self.engine, self.box), VoiceIdSettings())
