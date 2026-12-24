"""Import the three Lifebot data table exports into the health journal (HG-11).

Usage: ``python -m biflok.tools.health_import_lifebot --person mila file.json`` (dry run) or
``--apply`` to write ``lifebot-journal``, ``accomplishments`` and ``lifebot-soul`` exports into
``health_journal``, ``health_accomplishments`` and ``health_about``. Dry run is the default and
prints counts only (no row text, no database writes). Writes use the journal wrappers so
secret-looking rows are refused; natural keys make re-runs idempotent and identical about text
never bumps its revision. Nothing here logs.
"""
from __future__ import annotations
import argparse, asyncio, json, math, re, sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from ..health import journal
from ..hive.schema import reject_secrets

JOURNAL, ACCOMPLISHMENTS, ABOUT = "journal", "accomplishments", "about"
TABLES = (JOURNAL, ACCOMPLISHMENTS, ABOUT)
DEFAULT_FILES = {
    JOURNAL: ("lifebot-journal.json", "journal.json"),
    ACCOMPLISHMENTS: ("accomplishments.json", "lifebot-accomplishments.json", "achievements.json"),
    ABOUT: ("lifebot-soul.json", "soul.json", "lifebot-about.json", "about.json")}
PERSON_FIELDS = ("person_key", "personKey", "person", "owner_key", "owner", "user_id", "userId",
                 "user", "person_name", "personName", "matrix_user_id", "matrixUserId", "mxid",
                 "sender", "display_name", "displayName", "name")
CREATED = ("createdAt", "created_at", "created", "timestamp")
JOURNAL_DATES = ("entry_on", "entryOn", "date", "day", "entry_date", "entryDate", *CREATED)
ACHIEVED_DATES = ("achieved_on", "achievedOn", "date", "day", "achieved", *CREATED)
UPDATED = ("updatedAt", "updated_at", "updated", *CREATED)
NONE_VALUES = frozenset({"none", "null", "n/a", "na", "-", "[]"})

class LifebotImportError(Exception):
    """A fixed, safe failure message (no row text or secret)."""

@dataclass
class Counts:
    rows: int = 0
    created: int = 0
    would_create: int = 0
    updated: int = 0
    would_update: int = 0
    unchanged: int = 0
    duplicates: int = 0
    skipped: int = 0
    failed: int = 0
    reasons: dict[str, int] = field(default_factory=dict)
    def skip(self, reason: str) -> None:
        self.skipped += 1; self.reasons[reason] = self.reasons.get(reason, 0) + 1
    def fail(self, reason: str) -> None:
        self.failed += 1; self.reasons[reason] = self.reasons.get(reason, 0) + 1
    def output(self, dry_run: bool, about: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {"rows": self.rows, "duplicates": self.duplicates,
                               "skipped": self.skipped, "failed": self.failed}
        if about:
            out["would_set" if dry_run else "set"] = self.would_create if dry_run else self.created
            out["would_update" if dry_run else "updated"] = self.would_update if dry_run else self.updated
            out["unchanged"] = self.unchanged
        else:
            out["would_create" if dry_run else "created"] = self.would_create if dry_run else self.created
        if self.reasons:
            out["reasons"] = dict(sorted(self.reasons.items()))
        return out

@dataclass
class ImportResult:
    dry_run: bool
    journal: Counts = field(default_factory=Counts)
    accomplishments: Counts = field(default_factory=Counts)
    about: Counts = field(default_factory=Counts)
    def as_dict(self) -> dict[str, Any]:
        return {"dry_run": self.dry_run, "journal": self.journal.output(self.dry_run),
                "accomplishments": self.accomplishments.output(self.dry_run),
                "about": self.about.output(self.dry_run, about=True)}

def _trim(value: Any) -> str:
    if value is None or isinstance(value, bool): return ""
    return (value if isinstance(value, str) else str(value)).replace("\x00", "").strip()
def _lookup(row: Mapping[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        if name in row and row[name] not in (None, ""): return row[name]
    lowered = {str(key).lower(): value for key, value in row.items()}
    for name in names:
        if lowered.get(name.lower()) not in (None, ""): return lowered[name.lower()]
    return None
def _unwrap(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict): return None
    if isinstance(row.get("json"), dict) and not any(
            key in row for key in ("entry", "positives", "negatives", "symptoms", "accomplishment", "whoami")):
        row = row["json"]
    return row if isinstance(row, dict) else None
def _moment(value: Any) -> datetime | None:
    if isinstance(value, datetime): return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date): return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if value is None or isinstance(value, bool): return None
    if isinstance(value, (int, float)):
        stamp = float(value)
        if not math.isfinite(stamp): return None
        try: return datetime.fromtimestamp(stamp / 1000 if abs(stamp) >= 1e11 else stamp, UTC)
        except (OverflowError, OSError, ValueError): return None
    raw = _trim(value)
    if not raw: return None
    if re.fullmatch(r"[+-]?\d{10,13}", raw): return _moment(int(raw))
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", raw)
    if match:
        try: return datetime.fromisoformat(match.group(1)).replace(tzinfo=UTC)
        except ValueError: return None
    try: moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError: return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
def parse_date(value: Any) -> date | None:
    moment = _moment(value)
    return moment.date() if moment is not None else None
def _instant(value: Any) -> float:
    moment = _moment(value)
    return moment.timestamp() if moment is not None else 0.0
def parse_items(value: Any) -> list[str]:
    """Turn a Lifebot list cell (array, JSON string, or comma/semicolon/newline text) into items."""
    if value is None: return []
    if isinstance(value, (list, tuple)): raw_items: list[Any] = list(value)
    else:
        raw = _trim(value)
        if not raw or raw.casefold() in NONE_VALUES: return []
        raw_items = []
        if raw.startswith("["):
            try: parsed = json.loads(raw)
            except ValueError: parsed = None
            if isinstance(parsed, list): raw_items = list(parsed)
        if not raw_items: raw_items = re.split(r"[\n,;|]+", raw)
    items: list[str] = []
    for item in raw_items:
        if item is None or isinstance(item, (bool, dict, list)): raise ValueError("invalid item")
        text_item = re.sub(r"^[-*\u2022]\s*", "", _trim(item)).strip()
        if not text_item or text_item.casefold() in {"none", "null", "n/a", "na"}: continue
        if len(text_item) > 2000: raise ValueError("item too long")
        items.append(text_item)
    if len(items) > 100: raise ValueError("too many items")
    return items
def parse_rating(value: Any) -> int | None:
    """Coerce a 1-5 mood/energy cell; invalid or out-of-range values become None."""
    if value is None or isinstance(value, bool): return None
    if isinstance(value, (int, float)): number = float(value)
    elif isinstance(value, str):
        match = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*(?:/\s*5)?\s*", value)
        if not match: return None
        number = float(match.group(1))
    else: return None
    if not math.isfinite(number) or not number.is_integer(): return None
    rating = int(number)
    return rating if 1 <= rating <= 5 else None
def parse_visibility(value: Any) -> str:
    raw = _trim(value).casefold()
    return raw if raw in ("private", "partner") else "private"
def _journal_from_row(row: Mapping[str, Any]) -> journal.JournalCreate | None:
    entry_on = parse_date(_lookup(row, JOURNAL_DATES))
    entry = _trim(_lookup(row, ("entry", "text", "journal", "content")))
    if entry_on is None or not entry: return None
    try:
        return journal.JournalCreate(
            entry_on=entry_on, entry=entry,
            positives=parse_items(_lookup(row, ("positives", "positive"))),
            negatives=parse_items(_lookup(row, ("negatives", "negative"))),
            symptoms=parse_items(_lookup(row, ("symptoms", "symptom"))),
            mood=parse_rating(_lookup(row, ("mood", "mood_score", "moodScore"))),
            energy=parse_rating(_lookup(row, ("energy", "energy_score", "energyScore"))),
            visibility=parse_visibility(_lookup(row, ("visibility", "share", "shared"))))
    except (ValueError, ValidationError): return None
def _accomplishment_from_row(row: Mapping[str, Any]) -> journal.AccomplishmentCreate | None:
    text_value = _trim(_lookup(row, ("accomplishment", "text", "achievement", "title")))
    achieved_on = parse_date(_lookup(row, ACHIEVED_DATES))
    if not text_value or achieved_on is None: return None
    try: return journal.AccomplishmentCreate(text=text_value, achieved_on=achieved_on)
    except ValidationError: return None
def _about_text(row: Mapping[str, Any]) -> str | None:
    text_value = _trim(_lookup(row, ("whoami", "soul", "about", "text", "content")))
    return text_value if text_value and len(text_value) <= 3000 else None
def _person_token(row: Mapping[str, Any]) -> str | None:
    return _trim(_lookup(row, PERSON_FIELDS)) or None
def _hint_table(hint: str) -> str | None:
    lowered = hint.casefold()
    if any(word in lowered for word in ("accomplish", "achievement")): return ACCOMPLISHMENTS
    if any(word in lowered for word in ("soul", "about", "whoami")): return ABOUT
    return JOURNAL if "journal" in lowered else None
def _rows_from(payload: Any) -> list[Any] | None:
    if isinstance(payload, list): return payload
    if isinstance(payload, dict):
        for key in ("data", "rows", "records"):
            if isinstance(payload.get(key), list): return payload[key]
        return [payload["json"]] if isinstance(payload.get("json"), dict) else [payload]
    return None
def _table_from_rows(rows: Sequence[Any]) -> str | None:
    for raw in rows[:20]:
        row = _unwrap(raw)
        if row is None: continue
        keys = {str(key).lower() for key in row}
        if keys & {"whoami", "soul"}: return ABOUT
        if "accomplishment" in keys: return ACCOMPLISHMENTS
        if keys & {"entry", "positives", "negatives", "symptoms"}: return JOURNAL
    return None
def extract_tables(payload: Any, filename: str = "") -> dict[str, list[Any]]:
    """Recognise n8n data table export shapes (API data, rows, list or combined tables)."""
    stem_hint = Path(filename).stem if filename else ""
    if isinstance(payload, dict):
        combined: dict[str, list[Any]] = {}
        for key, value in payload.items():
            table = _hint_table(str(key))
            if table and table not in combined and isinstance(value, (list, dict)):
                rows = _rows_from(value)
                if rows is not None: combined[table] = rows
        if combined: return combined
        name = payload.get("name") or payload.get("table") or payload.get("dataTable")
        rows = _rows_from(payload)
        table = ((_hint_table(str(name)) if isinstance(name, str) else None) or _hint_table(stem_hint)
                 or (_table_from_rows(rows) if rows is not None else None))
        if table is None or rows is None:
            raise LifebotImportError("The export file has an unrecognised table shape")
        return {table: rows}
    if isinstance(payload, list):
        table = _hint_table(stem_hint) or _table_from_rows(payload)
        if table is None: raise LifebotImportError("Could not determine which table this export contains")
        return {table: payload}
    raise LifebotImportError("The export file has an unrecognised JSON shape")
def load_export_file(path: Path) -> dict[str, list[Any]]:
    try: raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError): raise LifebotImportError(f"Could not read export file {path}") from None
    try: payload = json.loads(raw)
    except (ValueError, RecursionError): raise LifebotImportError(f"Export file {path} is not valid JSON") from None
    return extract_tables(payload, path.name)
async def _person_exists(connection: AsyncConnection, key: str) -> bool:
    return await connection.scalar(text("SELECT 1 FROM people WHERE key = :key"), {"key": key}) is not None
async def _lookup_person(connection: AsyncConnection, token: str) -> str | None:
    keys = list(await connection.scalars(text("""
        SELECT DISTINCT p.key FROM people p WHERE p.enabled AND (
            p.key = :token OR lower(p.display_name) = lower(:token)
            OR EXISTS (SELECT 1 FROM person_identities i WHERE i.person_key = p.key AND i.value = :token)
            OR EXISTS (SELECT 1 FROM health_profiles hp
                       WHERE hp.person_key = p.key AND hp.healthhub_subject = :token))
        ORDER BY p.key LIMIT 2"""), {"token": token}))
    return keys[0] if len(keys) == 1 else None
class _People:
    def __init__(self, connection: AsyncConnection, explicit: str | None, mappings: Mapping[str, str] | None) -> None:
        self._connection, self._explicit = connection, explicit
        self._mappings, self._tokens, self._exists = dict(mappings or {}), {}, {}
    async def _present(self, key: str) -> bool:
        if key not in self._exists: self._exists[key] = await _person_exists(self._connection, key)
        return self._exists[key]
    async def resolve(self, token: str | None) -> tuple[str | None, str | None]:
        if self._explicit is not None:
            return (self._explicit, None) if await self._present(self._explicit) else (None, "unknown_person")
        if not token: return None, "missing_person"
        if token not in self._tokens:
            key = self._mappings.get(token) or await _lookup_person(self._connection, token)
            self._tokens[token] = key if key is not None and await self._present(key) else None
        key = self._tokens[token]
        return (key, None) if key is not None else (None, "unknown_person")
def _secret_ok(payload: Mapping[str, Any], label: str) -> bool:
    try: reject_secrets(dict(payload), label=label)
    except ValueError: return False
    return True
async def _existing_dated(connection: AsyncConnection, people: set[str], table: str, date_col: str,
                          text_col: str) -> set[tuple[str, date, str]]:
    if not people: return set()
    rows = await connection.execute(text(
        f"SELECT person_key, {date_col}, {text_col} FROM {table} "
        "WHERE person_key = ANY(CAST(:people AS text[]))"), {"people": sorted(people)})
    return {(row["person_key"], row[date_col], (row[text_col] or "").strip()) for row in rows.mappings()}
async def _existing_about(connection: AsyncConnection, people: set[str]) -> dict[str, tuple[str, int]]:
    if not people: return {}
    rows = await connection.execute(text(
        "SELECT person_key, text, rev FROM health_about "
        "WHERE person_key = ANY(CAST(:people AS text[]))"), {"people": sorted(people)})
    return {row["person_key"]: (row["text"] or "", int(row["rev"])) for row in rows.mappings()}
async def _import_simple(
    engine: AsyncEngine, connection: AsyncConnection, rows: Sequence[Any], counts: Counts,
    resolver: _People, dry_run: bool, *, table: str, convert: Callable[[Mapping[str, Any]], Any],
    date_col: str, text_col: str, key_of: Callable[[str, Any], tuple[str, date, str]],
    secret_of: Callable[[Any], dict[str, Any]], label: str,
    create: Callable[[AsyncEngine, str, Any], Awaitable[Any]],
) -> None:
    counts.rows = len(rows)
    pending: list[tuple[str, Any]] = []
    for raw in rows:
        row = _unwrap(raw)
        if row is None: counts.skip("invalid"); continue
        person_key, reason = await resolver.resolve(_person_token(row))
        if person_key is None: counts.skip(reason or "missing_person"); continue
        data = convert(row)
        if data is None: counts.skip("invalid"); continue
        pending.append((person_key, data))
    existing = await _existing_dated(connection, {pk for pk, _ in pending}, table, date_col, text_col)
    seen: set[tuple[str, date, str]] = set()
    for person_key, data in pending:
        key = key_of(person_key, data)
        if key in existing or key in seen: counts.duplicates += 1; continue
        seen.add(key)
        if dry_run:
            if not _secret_ok(secret_of(data), label): counts.skip("secret")
            else: counts.would_create += 1
            continue
        try: await create(engine, person_key, data)
        except ValueError as error:
            if "secret-looking" in str(error): counts.skip("secret")
            else: counts.fail("write_failed")
        except Exception: counts.fail("write_failed")
        else: counts.created += 1
async def _import_about(engine: AsyncEngine, connection: AsyncConnection, rows: Sequence[Any],
                        counts: Counts, resolver: _People, dry_run: bool) -> None:
    counts.rows = len(rows)
    groups: dict[str, list[tuple[float, int, Mapping[str, Any]]]] = {}
    for index, raw in enumerate(rows):
        row = _unwrap(raw)
        if row is None: counts.skip("invalid"); continue
        person_key, reason = await resolver.resolve(_person_token(row))
        if person_key is None: counts.skip(reason or "missing_person"); continue
        groups.setdefault(person_key, []).append((_instant(_lookup(row, UPDATED)), index, row))
    existing = await _existing_about(connection, set(groups))
    chosen: dict[str, str] = {}
    for person_key, entries in groups.items():
        entries.sort(key=lambda item: (item[0], item[1]))
        counts.duplicates += len(entries) - 1
        text_value = _about_text(entries[-1][2])
        if text_value is None: counts.skip("invalid")
        else: chosen[person_key] = text_value
    for person_key in sorted(chosen):
        text_value, current = chosen[person_key], existing.get(person_key)
        current_text, current_rev = current if current is not None else ("", 0)
        if current is not None and current_text.strip() == text_value:
            counts.unchanged += 1; continue
        if dry_run:
            if not _secret_ok({"text": text_value}, "about"): counts.skip("secret")
            elif current_rev == 0: counts.would_create += 1
            else: counts.would_update += 1
            continue
        try:
            await journal.set_about(engine, person_key, journal.AboutUpdate(
                text=text_value, updated_by="hale", expected_rev=current_rev, reason="Lifebot import"))
        except ValueError as error:
            if "secret-looking" in str(error): counts.skip("secret")
            else: counts.fail("write_failed")
        except Exception: counts.fail("write_failed")
        else:
            if current_rev == 0: counts.created += 1
            else: counts.updated += 1
async def import_tables(
    engine: AsyncEngine, tables: Mapping[str, Sequence[Any]], *, person: str | None = None,
    person_map: Mapping[str, str] | None = None, dry_run: bool = True,
) -> ImportResult:
    normalized: dict[str, list[Any]] = {}
    for key, rows in tables.items():
        table = _hint_table(str(key)) or str(key).casefold()
        if table not in TABLES: raise LifebotImportError("Unknown export table")
        if table in normalized: raise LifebotImportError("Duplicate export table")
        if not isinstance(rows, (list, tuple)): raise LifebotImportError("Export rows must be a list")
        normalized[table] = list(rows)
    result = ImportResult(dry_run=dry_run)
    async with engine.connect() as connection:
        resolver = _People(connection, person, person_map)
        await _import_simple(
            engine, connection, normalized.get(JOURNAL, []), result.journal, resolver, dry_run,
            table="health_journal", convert=_journal_from_row, date_col="entry_on", text_col="entry",
            key_of=lambda pk, d: (pk, d.entry_on, d.entry),
            secret_of=lambda d: {"entry": d.entry, "positives": d.positives,
                                 "negatives": d.negatives, "symptoms": d.symptoms},
            label="journal", create=journal.create_entry)
        await _import_simple(
            engine, connection, normalized.get(ACCOMPLISHMENTS, []), result.accomplishments,
            resolver, dry_run, table="health_accomplishments", convert=_accomplishment_from_row,
            date_col="achieved_on", text_col="text", key_of=lambda pk, d: (pk, d.achieved_on, d.text),
            secret_of=lambda d: {"text": d.text}, label="accomplishment",
            create=journal.add_accomplishment)
        await _import_about(engine, connection, normalized.get(ABOUT, []), result.about, resolver, dry_run)
    return result
def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Import Lifebot data table JSON exports into the health journal (dry-run default).")
    parser.add_argument("paths", nargs="*", help="export JSON files, or a directory of them")
    parser.add_argument("--person", help="local person key for every row (overrides row fields)")
    parser.add_argument("--map", dest="person_maps", action="append", default=[], metavar="TOKEN=KEY",
                        help="map an export person/name/matrix token to a local person key")
    parser.add_argument("--journal", help="lifebot-journal export JSON")
    parser.add_argument("--accomplishments", help="accomplishments export JSON")
    parser.add_argument("--soul", "--about", dest="soul", help="lifebot-soul (about) export JSON")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", dest="apply", action="store_false")
    mode.add_argument("--apply", dest="apply", action="store_true")
    parser.set_defaults(apply=False)
    args = parser.parse_args(argv)
    if args.person is not None: args.person = args.person.strip() or None
    args.person_map = {}
    for mapping in args.person_maps:
        token, separator, key = mapping.partition("=")
        if not separator or not token.strip() or not key.strip(): parser.error("--map expects TOKEN=KEY")
        args.person_map[token.strip()] = key.strip()
    return args
def _add_export(tables: dict[str, list[Any]], path: Path) -> None:
    for table, rows in load_export_file(path).items():
        if table in tables: raise LifebotImportError(f"More than one {table} export was given")
        tables[table] = rows
def _load_sources(args: argparse.Namespace) -> dict[str, list[Any]]:
    tables: dict[str, list[Any]] = {}
    explicit = ((JOURNAL, args.journal), (ACCOMPLISHMENTS, args.accomplishments), (ABOUT, args.soul))
    for table, value in explicit:
        if not value: continue
        path = Path(value)
        if not path.is_file(): raise LifebotImportError(f"Export file not found: {path}")
        loaded = load_export_file(path)
        if set(loaded) != {table}: raise LifebotImportError(f"Export file {path} is not a {table} export")
        for name, rows in loaded.items():
            if name in tables: raise LifebotImportError(f"More than one {name} export was given")
            tables[name] = rows
    if args.paths:
        for raw in args.paths:
            path = Path(raw)
            if not path.exists(): raise LifebotImportError(f"Export file not found: {path}")
            if path.is_dir():
                found = False
                for table, names in DEFAULT_FILES.items():
                    if table in tables: continue
                    for name in names:
                        candidate = path / name
                        if candidate.is_file(): _add_export(tables, candidate); found = True; break
                if not found: raise LifebotImportError(f"No Lifebot export files found in {path}")
            elif path.is_file(): _add_export(tables, path)
            else: raise LifebotImportError(f"Export file not found: {path}")
    elif not tables:
        found = False
        for names in DEFAULT_FILES.values():
            for name in names:
                candidate = Path(name)
                if candidate.is_file(): _add_export(tables, candidate); found = True; break
        if not found:
            raise LifebotImportError(
                "No Lifebot export files found; pass export files or --journal/--accomplishments/--soul")
    if not tables: raise LifebotImportError("No Lifebot export files were found")
    return tables
async def run_import(args: argparse.Namespace) -> ImportResult:
    tables = _load_sources(args)
    from sqlalchemy.ext.asyncio import create_async_engine
    from ..db import database_url
    engine = create_async_engine(database_url(), hide_parameters=True)
    try:
        return await import_tables(engine, tables, person=args.person, person_map=args.person_map,
                                   dry_run=not args.apply)
    finally: await engine.dispose()
def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try: result = asyncio.run(run_import(args))
    except LifebotImportError as error:
        print(f"Lifebot import failed: {error}", file=sys.stderr); return 1
    except Exception as error:
        print(f"Lifebot import failed ({type(error).__name__})", file=sys.stderr); return 1
    print(json.dumps(result.as_dict(), sort_keys=True))
    return 1 if (result.journal.failed or result.accomplishments.failed or result.about.failed) else 0
if __name__ == "__main__":
    raise SystemExit(main())
