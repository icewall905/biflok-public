"""HG-11 Lifebot importer: export shapes, dry run, apply, idempotency, mapping and secrets."""
from __future__ import annotations
import asyncio, contextlib, io, json, os, shutil, tempfile, unittest
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from biflok.db import database_url
from biflok.health import journal
from biflok.tools import health_import_lifebot as importer

SECRET = "My password: hunter2222"
requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")

def write(path: Path, payload: Any) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path

def test_parse_args_modes_person_and_map() -> None:
    args = importer.parse_args(["--person", " mila ", "--journal", "j", "--accomplishments", "a",
                                "--soul", "s", "--map", "Legacy=mila"])
    assert (args.apply, args.person, args.person_map, args.journal) == (False, "mila", {"Legacy": "mila"}, "j")
    assert importer.parse_args(["--apply", "file.json"]).apply is True
    assert importer.parse_args(["--dry-run", "file.json"]).apply is False
    assert importer.parse_args(["--about", "s.json"]).soul == "s.json"
    for argv in (["--apply", "--dry-run"], ["--map", "noequals"]):
        with pytest.raises(SystemExit):
            importer.parse_args(argv)

def test_value_normalisers() -> None:
    assert importer.parse_date("2026-02-18T23:30:00Z") == date(2026, 2, 18)
    assert importer.parse_date("2026-02-18") == date(2026, 2, 18)
    assert importer.parse_date(datetime(2026, 2, 18, 12, tzinfo=UTC)) == date(2026, 2, 18)
    assert importer.parse_date("not-a-date") is None and importer.parse_date(None) is None
    assert importer.parse_items(["walk", " sun "]) == ["walk", "sun"]
    assert importer.parse_items('["a", "b"]') == ["a", "b"]
    assert importer.parse_items("walk, sun; rest\nsleep| - pain") == ["walk", "sun", "rest", "sleep", "pain"]
    assert importer.parse_items("none") == [] and importer.parse_items("[]") == [] and importer.parse_items(None) == []
    for bad in (["x" * 2001], [str(i) for i in range(101)], [None]):
        with pytest.raises(ValueError):
            importer.parse_items(bad)
    assert [importer.parse_rating(v) for v in (4, "4", "5/5", 4.0)] == [4, 4, 5, 4]
    assert [importer.parse_rating(v) for v in (0, 6, "high", True, None, 4.5)] == [None] * 6
    assert [importer.parse_visibility(v) for v in (None, "partner", "Partner", "public", "private")] == [
        "private", "partner", "partner", "private", "private"]

def test_extract_tables_shapes_and_errors() -> None:
    row = {"entry": "Walked", "createdAt": "2026-02-18T08:00:00Z"}
    assert importer.extract_tables({"name": "lifebot-journal", "data": [row]}) == {"journal": [row]}
    assert importer.extract_tables([row], "export.json") == {"journal": [row]}
    soul = [{"whoami": "Mila rests."}]
    assert importer.extract_tables({"rows": soul}, "export.json") == {"about": soul}
    combined = {"lifebot-journal": [row], "accomplishments": [{"accomplishment": "Win"}], "lifebot-soul": soul}
    assert importer.extract_tables(combined) == {"journal": [row], "accomplishments": [{"accomplishment": "Win"}], "about": soul}
    wrapped = {"json": {"accomplishment": "Win"}}
    assert importer.extract_tables(wrapped, "accomplishments.json") == {"accomplishments": [wrapped["json"]]}
    for payload in ({"weird": 1}, "not a table", 42):
        with pytest.raises(importer.LifebotImportError):
            importer.extract_tables(payload, "export.json")

def test_cli_file_errors_are_safe_nonzero(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "missing.json"
    assert importer.main(["--journal", str(missing), "--person", "mila"]) == 1
    err = capsys.readouterr().err
    assert "Lifebot import failed" in err and "Traceback" not in err
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert importer.main(["--person", "mila", str(bad)]) == 1
    assert "not valid JSON" in capsys.readouterr().err
    monkeypatch.chdir(tmp_path)
    assert importer.main(["--person", "mila"]) == 1
    assert "No Lifebot export files found" in capsys.readouterr().err

@requires_database
class ImportDatabase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.tag = uuid4().hex[:8]
        self.mila, self.bob, self.carol = (f"hg11-{x}-{self.tag}" for x in ("m", "b", "c"))
        self.keys = [self.mila, self.bob, self.carol]
        self.names = {self.mila: f"Mila HG11 {self.tag}", self.bob: f"Bob HG11 {self.tag}",
                      self.carol: f"Carol HG11 {self.tag}"}
        self.mxid = f"@mila-{self.tag}:test"
        async with self.engine.begin() as connection:
            for key in self.keys:
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:k, :n, 'adult')"),
                    {"k": key, "n": self.names[key]})
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) VALUES (:k, 'matrix', :v, 'verified')"),
                {"k": self.mila, "v": self.mxid})
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self) -> None:
        async with self.engine.begin() as connection:
            for table in ("health_journal", "health_accomplishments", "health_about"):
                await connection.execute(text(
                    f"DELETE FROM {table} WHERE person_key = ANY(CAST(:keys AS text[]))"), {"keys": self.keys})
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"), {"keys": self.keys})

    async def cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = await asyncio.to_thread(importer.main, argv)
        return code, out.getvalue(), err.getvalue()

    async def counts(self) -> dict[str, int]:
        async with self.engine.connect() as connection:
            result = {}
            for table in ("health_journal", "health_accomplishments", "health_about"):
                result[table] = await connection.scalar(text(
                    f"SELECT count(*) FROM {table} WHERE person_key = ANY(CAST(:keys AS text[]))"),
                    {"keys": self.keys})
            return result

    async def test_dry_run_default_prints_counts_only_and_writes_nothing(self) -> None:
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        journal_rows = [
            {"id": 1, "createdAt": "2026-02-18T08:00:00Z", "entry": "Walked", "positives": "walk, sun"},
            {"id": 2, "createdAt": "2026-02-18T09:00:00Z", "entry": "Walked"},
            {"id": 3, "createdAt": "2026-02-19T09:00:00Z", "entry": "Rested", "symptoms": "none"},
            {"id": 4, "createdAt": "bad", "entry": "No date"},
            {"id": 5, "createdAt": "2026-02-20T09:00:00Z", "entry": SECRET},
        ]
        write(tmp / "lifebot-journal.json", {"name": "lifebot-journal", "data": journal_rows})
        write(tmp / "accomplishments.json", {"rows": [
            {"accomplishment": "Clean win", "createdAt": "2026-02-18T10:00:00Z"},
            {"accomplishment": "", "createdAt": "2026-02-18T10:00:00Z"}]})
        write(tmp / "lifebot-soul.json", {"data": [{"whoami": "Mila loves walks.", "updatedAt": "2026-02-18T10:00:00Z"}]})
        code, out, err = await self.cli(["--person", self.mila, str(tmp)])
        assert (code, err) == (0, "")
        assert SECRET not in out
        for content in ("Walked", "Rested", "Clean win", "Mila loves walks"):
            assert content not in out
        data = json.loads(out)
        assert data["dry_run"] is True and "created" not in data["journal"]
        assert data["journal"]["rows"] == 5
        assert (data["journal"]["would_create"], data["journal"]["duplicates"], data["journal"]["skipped"]) == (2, 1, 2)
        assert data["journal"]["reasons"] == {"invalid": 1, "secret": 1}
        assert (data["accomplishments"]["would_create"], data["accomplishments"]["skipped"]) == (1, 1)
        assert (data["about"]["rows"], data["about"]["would_set"]) == (1, 1)
        assert await self.counts() == {"health_journal": 0, "health_accomplishments": 0, "health_about": 0}
        assert (await journal.get_about(self.engine, self.mila)).rev == 0

    async def test_apply_imports_fields_arrays_ratings_and_people(self) -> None:
        tables = {
            "journal": [
                {"person": self.names[self.mila], "createdAt": "2026-02-18T08:30:00+01:00",
                 "entry": "Walked outside", "positives": '["walk", "sun"]', "negatives": ["late"],
                 "symptoms": "knee; stiffness", "mood": "4", "energy": 4.0, "visibility": "partner"},
                {"matrix_user_id": self.mxid, "entry_on": "2026-02-17", "entry": "Quiet day",
                 "symptoms": "none", "mood": "6", "energy": "high"},
                {"user": "mila-legacy", "createdAt": "2026-02-14T12:00:00Z", "entry": "Mapped day"}],
            "accomplishments": [
                {"person": self.names[self.bob], "accomplishment": "Slept 8 hours",
                 "createdAt": "2026-02-16T23:00:00Z"},
                {"person_key": self.mila, "achieved_on": "2026-02-15", "accomplishment": "Ate greens"}],
            "about": [
                {"matrix_user_id": self.mxid, "whoami": "Older soul", "updatedAt": "2026-02-01T10:00:00Z"},
                {"matrix_user_id": self.mxid, "whoami": "Mila is learning to rest.",
                 "updatedAt": "2026-02-20T10:00:00Z"}],
        }
        result = await importer.import_tables(
            self.engine, tables, person_map={"mila-legacy": self.mila}, dry_run=False)
        assert (result.journal.created, result.accomplishments.created) == (3, 2)
        assert result.about.output(False, about=True) == {"rows": 2, "unchanged": 0, "duplicates": 1,
            "skipped": 0, "failed": 0, "set": 1, "updated": 0}
        entries = {entry.entry: entry for entry in await journal.list_entries(self.engine, self.mila)}
        walked = entries["Walked outside"]
        assert (walked.entry_on, walked.positives, walked.negatives, walked.symptoms) == (
            date(2026, 2, 18), ["walk", "sun"], ["late"], ["knee", "stiffness"])
        assert (walked.mood, walked.energy, walked.visibility) == (4, 4, "partner")
        quiet = entries["Quiet day"]
        assert (quiet.entry_on, quiet.symptoms, quiet.mood, quiet.energy, quiet.visibility) == (
            date(2026, 2, 17), [], None, None, "private")
        assert entries["Mapped day"].entry_on == date(2026, 2, 14)
        mila_wins = await journal.list_accomplishments(self.engine, self.mila)
        bob_wins = await journal.list_accomplishments(self.engine, self.bob)
        assert [(w.text, w.achieved_on) for w in mila_wins] == [("Ate greens", date(2026, 2, 15))]
        assert [(w.text, w.achieved_on) for w in bob_wins] == [("Slept 8 hours", date(2026, 2, 16))]
        about = await journal.get_about(self.engine, self.mila)
        assert (about.text, about.rev, about.updated_by) == ("Mila is learning to rest.", 1, "hale")
        assert (await journal.get_about(self.engine, self.bob)).rev == 0

    async def test_repeat_apply_is_idempotent_and_about_has_no_rev_churn(self) -> None:
        base = {"journal": [{"entry": "Walked", "createdAt": "2026-02-18T08:00:00Z", "mood": 4}],
                "accomplishments": [{"accomplishment": "Win", "createdAt": "2026-02-18T08:00:00Z"}],
                "about": [{"whoami": "First soul", "updatedAt": "2026-02-18T08:00:00Z"}]}
        first = await importer.import_tables(self.engine, base, person=self.mila, dry_run=False)
        assert (first.journal.created, first.accomplishments.created, first.about.created) == (1, 1, 1)
        entries = await journal.list_entries(self.engine, self.mila)
        about = await journal.get_about(self.engine, self.mila)
        entry_id, about_updated = entries[0].id, about.updated_at
        assert (entries[0].mood, about.rev) == (4, 1)
        changed = {"journal": [{"entry": "Walked", "createdAt": "2026-02-18T09:00:00Z", "mood": 5}],
                   "accomplishments": base["accomplishments"], "about": base["about"]}
        second = await importer.import_tables(self.engine, changed, person=self.mila, dry_run=False)
        assert (second.journal.created, second.journal.duplicates) == (0, 1)
        assert (second.accomplishments.created, second.accomplishments.duplicates) == (0, 1)
        assert (second.about.unchanged, second.about.updated) == (1, 0)
        entries_after = await journal.list_entries(self.engine, self.mila)
        about_after = await journal.get_about(self.engine, self.mila)
        assert (entries_after[0].id, entries_after[0].mood) == (entry_id, 4)
        assert (about_after.rev, about_after.updated_at) == (1, about_updated)
        assert await self.counts() == {"health_journal": 1, "health_accomplishments": 1, "health_about": 1}
        new_about = {"about": [{"whoami": "Updated soul", "updatedAt": "2026-02-19T08:00:00Z"}]}
        third = await importer.import_tables(self.engine, new_about, person=self.mila, dry_run=False)
        assert (third.about.updated, third.about.created) == (1, 0)
        fourth = await importer.import_tables(self.engine, new_about, person=self.mila, dry_run=False)
        assert fourth.about.unchanged == 1 and (await journal.get_about(self.engine, self.mila)).rev == 2

    async def test_malformed_secret_and_unknown_people_are_skipped(self) -> None:
        ghost = f"ghost-{self.tag}"
        tables = {
            "journal": [
                {"person_key": self.mila, "entry": "Good walk", "createdAt": "2026-02-18T08:00:00Z"},
                "not a row",
                {"person_key": ghost, "entry": "Unknown person", "createdAt": "2026-02-18T08:00:00Z"},
                {"entry": "No person", "createdAt": "2026-02-18T08:00:00Z"},
                {"person_key": self.mila, "entry": SECRET, "createdAt": "2026-02-18T08:00:00Z"},
                {"person_key": self.mila, "entry": "Bad date", "createdAt": "2026-02-30"}],
            "accomplishments": [
                {"person_key": self.mila, "accomplishment": "Good win", "createdAt": "2026-02-18T08:00:00Z"},
                {"person_key": self.mila, "accomplishment": SECRET, "createdAt": "2026-02-18T08:00:00Z"},
                {"person_key": self.mila, "accomplishment": "x" * 301, "createdAt": "2026-02-18T08:00:00Z"},
                {"person_key": ghost, "accomplishment": "Ghost win", "createdAt": "2026-02-18T08:00:00Z"}],
            "about": [
                {"person_key": self.bob, "whoami": "Bob's soul", "updatedAt": "2026-02-18T08:00:00Z"},
                {"person_key": self.carol, "whoami": SECRET, "updatedAt": "2026-02-18T08:00:00Z"}],
        }
        result = await importer.import_tables(self.engine, tables, dry_run=False)
        assert (result.journal.created, result.journal.skipped) == (1, 5)
        assert result.journal.reasons == {"invalid": 2, "missing_person": 1, "unknown_person": 1, "secret": 1}
        assert (result.accomplishments.created, result.accomplishments.skipped) == (1, 3)
        assert result.accomplishments.reasons == {"invalid": 1, "secret": 1, "unknown_person": 1}
        assert (result.about.created, result.about.skipped) == (1, 1)
        assert result.about.reasons == {"secret": 1}
        assert [entry.entry for entry in await journal.list_entries(self.engine, self.mila)] == ["Good walk"]
        assert [w.text for w in await journal.list_accomplishments(self.engine, self.mila)] == ["Good win"]
        assert (await journal.get_about(self.engine, self.bob)).text == "Bob's soul"
        assert (await journal.get_about(self.engine, self.carol)).rev == 0
        unknown = await importer.import_tables(
            self.engine, {"journal": [{"entry": "x", "createdAt": "2026-02-18T08:00:00Z"}]},
            person=ghost, dry_run=True)
        assert (unknown.journal.would_create, unknown.journal.skipped) == (0, 1)
        assert unknown.journal.reasons == {"unknown_person": 1}

    async def test_cli_single_file_dry_run_and_explicit_apply_flags(self) -> None:
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        j = write(tmp / "j.json", {"data": [{"entry": "CLI walk", "createdAt": "2026-02-18T08:00:00Z"}]})
        a = write(tmp / "a.json", {"data": [{"accomplishment": "CLI win", "createdAt": "2026-02-18T08:00:00Z"}]})
        s = write(tmp / "s.json", {"data": [{"whoami": "CLI soul", "updatedAt": "2026-02-18T08:00:00Z"}]})
        code, out, _ = await self.cli(["--person", self.mila, str(j)])
        dry = json.loads(out)
        assert code == 0 and (dry["journal"]["would_create"], dry["accomplishments"]["rows"], dry["about"]["rows"]) == (1, 0, 0)
        code, out, _ = await self.cli(["--person", self.mila, "--apply", "--journal", str(j),
                                       "--accomplishments", str(a), "--soul", str(s)])
        applied = json.loads(out)
        assert code == 0 and applied["dry_run"] is False
        assert (applied["journal"]["created"], applied["accomplishments"]["created"], applied["about"]["set"]) == (1, 1, 1)
        assert [entry.entry for entry in await journal.list_entries(self.engine, self.mila)] == ["CLI walk"]
        assert (await journal.get_about(self.engine, self.mila)).text == "CLI soul"
