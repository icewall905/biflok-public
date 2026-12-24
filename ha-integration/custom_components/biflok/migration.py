#!/usr/bin/env python3
"""Executable SOL-7 migration from the bridge integration to the Biflok integration.

Run this with Home Assistant stopped, against the Home Assistant configuration directory:

    python3 custom_components/biflok/migration.py --config-dir /config --apply \
        --backup-dir /config/biflok-migration-backup

The operator entry point rewrites the real Home Assistant storage files
(``.storage/core.config_entries``, ``.storage/core.entity_registry`` and
``.storage/assist_pipeline.pipelines``) and exact service-call tokens in top-level YAML
files. It preserves config entry IDs, titles, unique IDs, data, options, entity IDs,
unique IDs, area/device/owner bindings, pipeline IDs and preserved conversation entity
references. It never edits custom prompts, wake phrases, or bindings. The backup directory
must be kept protected; ``--rollback`` restores the exact backed-up files.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import shutil
import sys

OLD_DOMAIN = "retinue"
NEW_DOMAIN = "biflok"
SERVICE_RENAMES = {
    "retinue.ask": "biflok.ask",
    "retinue.reload": "biflok.reload",
}
DEFAULT_ASSISTANT_OLD = "retinue"
DEFAULT_ASSISTANT_NEW = "biflok"
SERVICE_CALL = re.compile(r"(?<![\w.-])retinue\.(ask|reload)\b")
PROTECTED_STORAGE = (
    "core.config_entries",
    "core.entity_registry",
    "core.device_registry",
    "core.area_registry",
    "assist_pipeline.pipelines",
)
YAML_ROOT_SKIP = {".storage", "custom_components", "blueprints", "deps", "tts", "www", ".cloud"}


def migrate_entry(entry: dict) -> dict:
    """Return a copy of a config entry with domain biflok and every identity field unchanged."""
    migrated = deepcopy(entry)
    if migrated.get("domain") not in {OLD_DOMAIN, NEW_DOMAIN, None}:
        raise ValueError("not a Biflok/Retinue config entry")
    migrated["domain"] = NEW_DOMAIN
    # entry_id, title, data, options, unique_id, source and discovery keys stay verbatim.
    return migrated


def rollback_entry(entry: dict) -> dict:
    """Return a copy of a migrated config entry for rollback under the bridge domain."""
    rolled = deepcopy(entry)
    rolled["domain"] = OLD_DOMAIN
    return rolled


def migrate_entity_registry(entities: list[dict]) -> list[dict]:
    """Keep unique_id and entity_id unchanged while moving the platform domain to biflok."""
    migrated = []
    for entity in entities:
        item = deepcopy(entity)
        if item.get("platform") == OLD_DOMAIN:
            item["platform"] = NEW_DOMAIN
        migrated.append(item)
    return migrated


def migrate_assistant_option(options: dict) -> dict:
    """Keep stored options, including saved wake words, while mapping the legacy default id."""
    migrated = deepcopy(options)
    if migrated.get("assistant_id") == DEFAULT_ASSISTANT_OLD:
        migrated["assistant_id"] = DEFAULT_ASSISTANT_NEW
    return migrated


def migrate_pipeline(pipeline: dict, *, preserved_conversation_entities: set[str] | None = None) -> dict:
    """Preserve pipeline identity and assignments, keeping a preserved conversation entity ID.

    Home Assistant pipelines reference the real conversation entity ID (for example
    ``conversation.house_assistant`` or the preserved default ``conversation.retinue``). Entity
    IDs do not change in this migration, so a conversation entity reference is left untouched.
    Only a non-entity legacy engine name is mapped when it is not a preserved entity.
    """
    migrated = deepcopy(pipeline)
    engine = migrated.get("conversation_engine")
    preserved = preserved_conversation_entities or set()
    if isinstance(engine, str) and engine == OLD_DOMAIN and OLD_DOMAIN not in preserved:
        migrated["conversation_engine"] = NEW_DOMAIN
    return migrated


def migrate_service_call(service: str) -> str:
    """Map an old Assist action name to its Biflok equivalent; other actions stay unchanged."""
    return SERVICE_RENAMES.get(service, service)


@dataclass(frozen=True)
class MigrationReport:
    changed_files: list[str]
    migrated_entries: list[str]
    migrated_entities: int
    migrated_pipelines: int
    service_call_files: list[str]
    unchanged: bool


def _load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a Home Assistant storage object")
    return data


def _write_json(path: Path, data: dict) -> None:
    temporary = path.with_name(f".{path.name}.biflok-tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _is_within(path: Path, directory: Path | None) -> bool:
    if directory is None:
        return False
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False


def _skip_yaml(path: Path, config_dir: Path, backup_dir: Path | None) -> bool:
    if backup_dir is not None and _is_within(path, backup_dir):
        return True
    parts = path.relative_to(config_dir).parts
    return any(
        part in YAML_ROOT_SKIP
        or part.startswith(("biflok-migration-backup", ".biflok-migration-backup"))
        for part in parts
    )


def _backup_paths(config_dir: Path, backup_dir: Path | None = None) -> list[Path]:
    paths: list[Path] = []
    for name in PROTECTED_STORAGE:
        path = config_dir / ".storage" / name
        if path.is_file():
            paths.append(path)
    for path in config_dir.rglob("*.y*ml"):
        if _skip_yaml(path, config_dir, backup_dir):
            continue
        paths.append(path)
    return sorted(paths)


def _backup(config_dir: Path, backup_dir: Path, extra: list[Path]) -> list[str]:
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        backup_dir.chmod(0o700)
    except OSError:
        pass
    files = sorted(set(_backup_paths(config_dir, backup_dir) + extra))
    recorded: list[str] = []
    for path in files:
        relative = path.relative_to(config_dir)
        destination = backup_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        recorded.append(relative.as_posix())
    manifest = {
        "created_at": datetime.now(UTC).isoformat(),
        "files": recorded,
        "source": "SW-R03 Biflok migration",
    }
    (backup_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return recorded


def _migrate_storage(
    config_dir: Path, *, apply: bool, backup_dir: Path | None = None,
) -> tuple[list[Path], list[str], int, int, list[str], list[str], bool]:
    storage = config_dir / ".storage"
    config_path = storage / "core.config_entries"
    if not config_path.is_file():
        raise FileNotFoundError("Home Assistant config entries storage was not found")
    config_data = _load_json(config_path)
    entries = config_data.get("data", {}).get("entries")
    if not isinstance(entries, list):
        raise ValueError("core.config_entries has no entries list")

    migrated_entry_ids: list[str] = []
    config_changed = False
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        if entry.get("domain") == OLD_DOMAIN:
            migrated = migrate_entry(entry)
            migrated["options"] = migrate_assistant_option(dict(entry.get("options") or {}))
            entries[index] = migrated
            migrated_entry_ids.append(str(entry.get("entry_id", "")))
            config_changed = True
        elif entry.get("domain") == NEW_DOMAIN:
            options = dict(entry.get("options") or {})
            if options.get("assistant_id") == DEFAULT_ASSISTANT_OLD:
                entry["options"] = migrate_assistant_option(options)
                migrated_entry_ids.append(str(entry.get("entry_id", "")))
                config_changed = True

    entity_path = storage / "core.entity_registry"
    entity_data = _load_json(entity_path) if entity_path.is_file() else None
    entity_changed = False
    if entity_data is not None:
        entities = entity_data.get("data", {}).get("entities")
        if not isinstance(entities, list):
            raise ValueError("core.entity_registry has no entities list")
        migrated_entities = migrate_entity_registry(entities)
        entity_changed = migrated_entities != entities
        entity_data["data"]["entities"] = migrated_entities
    else:
        migrated_entities = []

    pipeline_path = storage / "assist_pipeline.pipelines"
    pipeline_data = _load_json(pipeline_path) if pipeline_path.is_file() else None
    pipeline_changed = False
    pipelines_migrated = 0
    preserved_entities = {
        str(entity.get("entity_id")) for entity in migrated_entities
        if isinstance(entity, dict) and str(entity.get("entity_id", "")).startswith("conversation.")
    }
    if pipeline_data is not None:
        items = pipeline_data.get("data", {}).get("items")
        if not isinstance(items, list):
            raise ValueError("assist_pipeline.pipelines has no items list")
        migrated_items = []
        for item in items:
            if not isinstance(item, dict):
                migrated_items.append(item)
                continue
            migrated = migrate_pipeline(item, preserved_conversation_entities=preserved_entities)
            if migrated != item:
                pipeline_changed = True
                pipelines_migrated += 1
            migrated_items.append(migrated)
        pipeline_data["data"]["items"] = migrated_items

    yaml_changed: list[Path] = []
    for path in sorted(config_dir.rglob("*.y*ml")):
        if _skip_yaml(path, config_dir, backup_dir):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        updated = SERVICE_CALL.sub(lambda match: f"{NEW_DOMAIN}.{match.group(1)}", text)
        if updated != text:
            yaml_changed.append(path)
            if apply:
                path.write_text(updated, encoding="utf-8")

    touched = sorted(
        [path for path, changed in (
            (config_path, config_changed), (entity_path, entity_changed), (pipeline_path, pipeline_changed)
        ) if changed and path.is_file()] + yaml_changed
    )
    changed_files = [str(path.relative_to(config_dir)) for path in touched]
    unchanged = not (config_changed or entity_changed or pipeline_changed or yaml_changed)

    if apply:
        if config_changed:
            _write_json(config_path, config_data)
        if entity_changed and entity_data is not None:
            _write_json(entity_path, entity_data)
        if pipeline_changed and pipeline_data is not None:
            _write_json(pipeline_path, pipeline_data)

    return touched, migrated_entry_ids, len(migrated_entities), pipelines_migrated, [str(p.relative_to(config_dir)) for p in yaml_changed], changed_files, unchanged


def migrate_config_dir(config_dir: Path, *, apply: bool = False, backup_dir: Path | None = None) -> MigrationReport:
    """Migrate one Home Assistant configuration directory, or report planned changes.

    An apply always takes a protected backup first. The caller may supply a backup directory
    outside the configuration tree; otherwise one is created inside it.
    """
    config_dir = Path(config_dir).resolve()
    if not config_dir.is_dir():
        raise FileNotFoundError(f"Home Assistant config directory not found: {config_dir}")
    if apply and backup_dir is None:
        backup_dir = config_dir / f".biflok-migration-backup-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    resolved_backup = Path(backup_dir).resolve() if backup_dir is not None else None
    preview = _migrate_storage(config_dir, apply=False, backup_dir=resolved_backup)
    if apply:
        assert resolved_backup is not None
        backup_dir = resolved_backup
        _backup(config_dir, backup_dir, [config_dir / name for name in preview[5]])
        applied = _migrate_storage(config_dir, apply=True, backup_dir=backup_dir)
        touched, entries, entities, pipelines, yaml_files, changed_files, _ = applied
    else:
        touched, entries, entities, pipelines, yaml_files, changed_files, _ = preview
    return MigrationReport(
        changed_files=changed_files,
        migrated_entries=entries,
        migrated_entities=entities,
        migrated_pipelines=pipelines,
        service_call_files=yaml_files,
        unchanged=not bool(changed_files),
    )


def rollback_config_dir(config_dir: Path, backup_dir: Path) -> list[str]:
    """Restore every file recorded in the migration backup manifest."""
    config_dir = Path(config_dir).resolve()
    backup_dir = Path(backup_dir).resolve()
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"migration backup manifest not found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    restored: list[str] = []
    for relative in manifest.get("files", []):
        source = backup_dir / relative
        target = config_dir / relative
        if not source.is_file():
            raise FileNotFoundError(f"backup file missing: {relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        restored.append(str(relative))
    return restored


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate the legacy Home Assistant integration to Biflok storage.")
    parser.add_argument("--config-dir", required=True, type=Path, help="Home Assistant configuration directory")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="apply the migration (default is a dry run)")
    action.add_argument("--rollback", action="store_true", help="restore a migration backup")
    parser.add_argument("--backup-dir", type=Path, help="protected backup directory (required for --rollback)")
    arguments = parser.parse_args(argv)

    if arguments.rollback:
        if arguments.backup_dir is None:
            parser.error("--rollback requires --backup-dir")
        restored = rollback_config_dir(arguments.config_dir, arguments.backup_dir)
        print(json.dumps({"restored": restored}, indent=2))
        return 0
    if arguments.apply:
        if arguments.backup_dir is None:
            parser.error("--apply requires --backup-dir so rollback is always possible")
        report = migrate_config_dir(arguments.config_dir, apply=True, backup_dir=arguments.backup_dir)
    else:
        report = migrate_config_dir(arguments.config_dir, apply=False)
    print(json.dumps({
        "applied": bool(arguments.apply),
        "unchanged": report.unchanged,
        "changed_files": report.changed_files,
        "migrated_entries": report.migrated_entries,
        "migrated_entities": report.migrated_entities,
        "migrated_pipelines": report.migrated_pipelines,
        "service_call_files": report.service_call_files,
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
