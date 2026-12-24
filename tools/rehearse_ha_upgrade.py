#!/usr/bin/env python3
"""Rehearse the real Home Assistant bridge -> Biflok migration on a disposable config.

Run with a Python environment that has Home Assistant 2026.8.2 installed:

    /path/to/ha-venv/bin/python tools/rehearse_ha_upgrade.py \
        --artifact-dir /tmp/sw-r03-ha-artifacts

The tool builds the bridge archive from the pinned bridge commit and the corrected cutover
archive from the current ``ha-integration/`` tree, boots a real Home Assistant core instance
against a synthetic legacy ``custom_components/retinue`` entry, runs the exact operator
migration entry point, boots the new ``custom_components/biflok`` integration through normal
Home Assistant loading, verifies preserved state and services, rolls back from the backup,
and reloads the legacy integration. All upstream traffic goes to a loopback fixture server;
no real Home Assistant, device or external service is contacted.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from types import MappingProxyType
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

REPOSITORY = Path(__file__).resolve().parents[1]
HA_ROOT = REPOSITORY / "ha-integration"
BRIDGE_REF = "35572f7ba2191c7035892ac58b2c7c8bc8eaae17bf0ef82c489437a86504c317"
EXPECTED_HA = "2026.8.2"
STAMP = (2026, 1, 1, 0, 0, 0)
ENTRY_ID = "01J00000000000000000000001"


def archive_bytes(root: Path, *, component_domain: str, readme: bool = True) -> tuple[bytes, str, list[str]]:
    component = root / "custom_components" / component_domain
    manifest = json.loads((component / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("domain") != component_domain:
        raise AssertionError(f"archive source domain mismatch for {component_domain}")
    selector = "retinue" if component_domain == "retinue" else "biflok"
    version = str(manifest["version"])
    if selector == "retinue":
        filename = f"retinue-home-assistant-{version}.zip"
    else:
        filename = f"biflok-home-assistant-{version}.zip"
    files: dict[str, bytes] = {}
    for path in sorted(component.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        relative = path.relative_to(component).as_posix()
        files[f"custom_components/{component_domain}/{relative}"] = path.read_bytes()
    if readme and (root / "README.md").is_file():
        files["README.md"] = (root / "README.md").read_bytes()
    from io import BytesIO

    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name in sorted(files):
            entry = ZipInfo(name, date_time=STAMP)
            entry.compress_type = ZIP_DEFLATED
            entry.create_system = 3
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, files[name])
    return buffer.getvalue(), filename, sorted(files)


def build_bridge_archive(destination: Path) -> tuple[Path, str, list[str]]:
    with tempfile.TemporaryDirectory(prefix="biflok-bridge-src-") as temp:
        archive_path = Path(temp) / "bridge.tar"
        subprocess.run(
            ["git", "archive", BRIDGE_REF, "ha-integration"],
            cwd=REPOSITORY, check=True, stdout=archive_path.open("wb"),
        )
        with tarfile.open(archive_path) as archive:
            archive.extractall(temp, filter="data")
        root = Path(temp) / "ha-integration"
        data, filename, names = archive_bytes(root, component_domain="retinue")
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / filename
    path.write_bytes(data)
    return path, hashlib.sha256(data).hexdigest(), names


def build_cutover_archive(destination: Path) -> tuple[Path, str, list[str]]:
    data, filename, names = archive_bytes(HA_ROOT, component_domain="biflok")
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / filename
    path.write_bytes(data)
    return path, hashlib.sha256(data).hexdigest(), names


def extract_archive(archive_path: Path, config_dir: Path) -> None:
    with ZipFile(archive_path) as archive:
        archive.extractall(config_dir)


def versions() -> dict[str, str]:
    result = {}
    for name in ("homeassistant", "hassil", "aiohttp", "voluptuous", "cryptography"):
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = "absent"
    return result


class FixtureUpstream:
    """Local loopback HTTP/SSE stand-in for the Biflok API."""

    def __init__(self) -> None:
        self.app_runner = None
        self.url = ""

    async def start(self) -> None:
        from aiohttp import web

        app = web.Application()
        self.requests: list[dict] = []

        async def healthz(request):
            return web.json_response({"status": "ok"})

        async def info(request):
            self.requests.append({"method": "GET", "path": "/v1/info"})
            return web.json_response({
                "version": 1, "streaming": True, "display_name": "Biflok",
                "assistants": [{"id": "biflok", "name": "House Assistant"},
                               {"id": "retinue", "name": "House Assistant"}],
            })

        async def converse(request):
            body = await request.json()
            self.requests.append({"method": "POST", "path": "/v1/converse", "body": body,
                                  "accept": request.headers.get("Accept", "")})
            if request.headers.get("Accept") == "text/event-stream":
                response = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
                await response.prepare(request)
                await response.write(b'event: delta\ndata: {"text":"Local fixture reply."}\n\n')
                done = {"turn_id": body.get("turn_id"), "conversation_id": None, "silent": False,
                        "continue_conversation": False}
                await response.write(("event: done\ndata: " + json.dumps(done) + "\n\n").encode())
                await response.write_eof()
                return response
            return web.json_response({"text": "Local fixture reply.", "turn_id": body.get("turn_id"),
                                      "conversation_id": None, "silent": False})

        app.router.add_get("/healthz", healthz)
        app.router.add_get("/v1/info", info)
        app.router.add_post("/v1/converse", converse)
        self.app_runner = web.AppRunner(app)
        await self.app_runner.setup()
        site = web.TCPSite(self.app_runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"

    async def close(self) -> None:
        if self.app_runner is not None:
            await self.app_runner.cleanup()


async def boot_hass(config_dir: Path) -> tuple[object, object]:
    from homeassistant import bootstrap, config_entries, const, core, loader
    from homeassistant.setup import async_setup_component

    logging.getLogger("homeassistant").setLevel(logging.ERROR)
    hass = core.HomeAssistant(str(config_dir))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    config = {"homeassistant": {"name": "Fixture Home", "time_zone": "UTC"}}
    if not await bootstrap.async_from_config_dict(config, hass):
        raise AssertionError("Home Assistant base bootstrap failed")
    hass.state = core.CoreState.running
    for domain in ("conversation", "assist_pipeline"):
        if not await async_setup_component(hass, domain, {}):
            raise AssertionError(f"Home Assistant could not set up {domain}")
    await hass.async_block_till_done()
    return hass, config_entries


def write_fixture_yaml(config_dir: Path) -> None:
    (config_dir / "configuration.yaml").write_text("homeassistant:\n  name: Fixture Home\n  time_zone: UTC\n", encoding="utf-8")
    (config_dir / "automations.yaml").write_text(
        "- id: fixture-ask\n"
        "  alias: Fixture Ask\n"
        "  trigger: []\n"
        "  action:\n"
        "    - action: retinue.ask\n"
        "      data:\n"
        "        text: Hello fixture\n"
        "  mode: single\n",
        encoding="utf-8",
    )
    (config_dir / "scripts.yaml").write_text(
        "fixture_reload:\n"
        "  sequence:\n"
        "    - service: retinue.reload\n",
        encoding="utf-8",
    )


async def create_legacy_fixture(config_dir: Path, upstream: FixtureUpstream) -> dict:
    from homeassistant import config_entries, const, core
    from homeassistant.components import conversation
    from homeassistant.components.assist_pipeline import pipeline as assist_pipeline
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

    hass, _ = await boot_hass(config_dir)
    try:
        entry = config_entries.ConfigEntry(
            version=1, minor_version=1, domain="retinue", title="House Assistant",
            data={"url": upstream.url, "api_key": "fixture-api-key"},
            options={
                "assistant_id": "retinue", "prefer_local": False,
                "bridge_entities": ["light.office"],
                "wake_words": ["hey biflok", "hey honey"],
                "satellites": {"assist_satellite.office": "Office"},
                "rooms": {"office": "Office"},
                "owners": {"fixture-user": "ana"},
                "setup": {"wake_phrase": "hey honey", "install_label": "Fixture home"},
            },
            source="user", unique_id="fixture-entry-unique", entry_id=ENTRY_ID,
            discovery_keys=MappingProxyType({}), subentries_data=[],
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        if entry.state.name != "LOADED":
            raise AssertionError(f"legacy entry did not load: {entry.state}")

        areas = ar.async_get(hass)
        area = areas.async_create("Office")
        devices = dr.async_get(hass)
        device = devices.async_get_or_create(
            config_entry_id=ENTRY_ID, identifiers={("fixture", "fixture-office-satellite")},
            name="Office satellite", suggested_area="Office",
        )
        registry = er.async_get(hass)
        conversation_id = registry.async_get_entity_id("conversation", "retinue", ENTRY_ID)
        if not conversation_id:
            raise AssertionError("legacy conversation entity was not registered")
        registry.async_update_entity(conversation_id, area_id=area.id)
        await hass.async_block_till_done()

        entities = sorted(registry.entities.keys())
        legacy_service = await hass.services.async_call(
            "retinue", "ask", {"text": "Legacy service smoke"},
            blocking=True, return_response=True, context=core.Context(user_id="fixture-user"),
        )
        pipeline_store = hass.data[assist_pipeline.KEY_ASSIST_PIPELINE].pipeline_store
        pipeline = await pipeline_store.async_create_item({
            "conversation_engine": conversation_id, "conversation_language": "en", "language": "en",
            "name": "House Test", "stt_engine": None, "stt_language": None,
            "tts_engine": None, "tts_language": None, "tts_voice": None,
            "wake_word_entity": "wake_word.openwakeword", "wake_word_id": "hey_honey",
            "prefer_local_intents": False,
        })
        pipeline_store.async_set_preferred_item(pipeline.id)
        selected = assist_pipeline.async_get_pipeline(hass, pipeline.id)
        agent = conversation.async_get_agent(hass, selected.conversation_engine)
        if agent is None or agent.entity_id != conversation_id:
            raise AssertionError("legacy pipeline did not resolve its conversation entity")

        await hass.config_entries._store.async_save(hass.config_entries._data_to_save())
        await registry._store.async_save(registry._data_to_save())
        await areas._store.async_save(areas._data_to_save())
        await devices._store.async_save(devices._data_to_save())
        await pipeline_store.store.async_save(pipeline_store._data_to_save())
        snapshot = {
            "entry_id": ENTRY_ID,
            "entry_title": entry.title,
            "entry_unique_id": entry.unique_id,
            "entry_data": dict(entry.data),
            "entry_options": dict(entry.options),
            "entities": entities,
            "entity_unique_ids": {item.entity_id: item.unique_id for item in registry.entities.values()},
            "entity_areas": {item.entity_id: item.area_id for item in registry.entities.values()},
            "entity_devices": {item.entity_id: item.device_id for item in registry.entities.values()},
            "conversation_entity_id": conversation_id,
            "pipeline_id": pipeline.id,
            "pipeline": selected.to_json(),
            "service_response": legacy_service,
            "legacy_service_registered": hass.services.has_service("retinue", "ask"),
            "biflok_service_registered": hass.services.has_service("biflok", "ask"),
            "area_id": area.id,
            "device_id": device.id,
        }
        await hass.async_stop()
        return snapshot
    except Exception:
        await hass.async_stop()
        raise


async def verify_new_ha(config_dir: Path, upstream: FixtureUpstream, legacy_snapshot: dict) -> dict:
    from homeassistant import const, core
    from homeassistant.components import conversation
    from homeassistant.components.assist_pipeline import pipeline as assist_pipeline
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

    hass, _ = await boot_hass(config_dir)
    try:
        await hass.async_block_till_done()
        entries = hass.config_entries.async_entries("biflok")
        if len(entries) != 1:
            raise AssertionError(f"expected one biflok entry after boot, got {len(entries)}")
        entry = entries[0]
        if entry.state.name != "LOADED":
            raise AssertionError(f"new biflok entry did not load: {entry.state}")
        registry = er.async_get(hass)
        entities = sorted(registry.entities.keys())
        pipeline_store = hass.data[assist_pipeline.KEY_ASSIST_PIPELINE].pipeline_store
        pipeline = assist_pipeline.async_get_pipeline(hass, None)
        agent = conversation.async_get_agent(hass, pipeline.conversation_engine)
        if agent is None or agent.entity_id != legacy_snapshot["conversation_entity_id"]:
            raise AssertionError("new pipeline did not resolve the preserved conversation entity")
        result = await conversation.async_converse(
            hass, "Hello through the pipeline", None, core.Context(user_id="fixture-user"),
            language="en", agent_id=pipeline.conversation_engine,
        )
        speech = result.response.speech.get("plain", {}).get("speech")
        if speech != "Local fixture reply.":
            raise AssertionError(f"pipeline conversation reply was {speech!r}")
        service_response = await hass.services.async_call(
            "biflok", "ask", {"text": "New service smoke", "entry_id": ENTRY_ID},
            blocking=True, return_response=True, context=core.Context(user_id="fixture-user"),
        )
        if service_response.get("text") != "Local fixture reply.":
            raise AssertionError("biflok.ask service did not return the fixture reply")
        if hass.services.has_service("retinue", "ask"):
            raise AssertionError("legacy retinue.ask service is still registered")
        areas = ar.async_get(hass)
        devices = dr.async_get(hass)
        verified = {
            "entry_id": entry.entry_id,
            "entry_title": entry.title,
            "entry_unique_id": entry.unique_id,
            "entry_data": dict(entry.data),
            "entry_options": dict(entry.options),
            "entities": entities,
            "entity_unique_ids": {item.entity_id: item.unique_id for item in registry.entities.values()},
            "entity_platforms": {item.entity_id: item.platform for item in registry.entities.values()},
            "entity_areas": {item.entity_id: item.area_id for item in registry.entities.values()},
            "entity_devices": {item.entity_id: item.device_id for item in registry.entities.values()},
            "conversation_entity_id": legacy_snapshot["conversation_entity_id"],
            "pipeline_id": pipeline.id,
            "pipeline": pipeline.to_json(),
            "pipeline_reply": speech,
            "service_response": service_response,
            "legacy_service_registered": hass.services.has_service("retinue", "ask"),
            "biflok_service_registered": hass.services.has_service("biflok", "ask"),
            "area_id": areas.async_get_area(legacy_snapshot["area_id"]).id,
            "device_id": devices.async_get(legacy_snapshot["device_id"]).id,
            "device_config_entries": list(devices.async_get(legacy_snapshot["device_id"]).config_entries),
            "yaml_automation": (config_dir / "automations.yaml").read_text(encoding="utf-8"),
            "yaml_script": (config_dir / "scripts.yaml").read_text(encoding="utf-8"),
            "upstream_requests": list(upstream.requests),
        }
        await hass.async_stop()
        return verified
    except Exception:
        await hass.async_stop()
        raise


async def verify_legacy_reload(config_dir: Path, upstream: FixtureUpstream, legacy_snapshot: dict) -> dict:
    from homeassistant import core
    from homeassistant.components import conversation
    from homeassistant.components.assist_pipeline import pipeline as assist_pipeline
    from homeassistant.helpers import entity_registry as er

    hass, _ = await boot_hass(config_dir)
    try:
        await hass.async_block_till_done()
        entries = hass.config_entries.async_entries("retinue")
        if len(entries) != 1 or entries[0].state.name != "LOADED":
            raise AssertionError("rolled-back legacy entry did not load")
        entry = entries[0]
        registry = er.async_get(hass)
        entities = sorted(registry.entities.keys())
        fake = entry.data.get("url")
        pipeline = assist_pipeline.async_get_pipeline(hass, legacy_snapshot["pipeline_id"])
        agent = conversation.async_get_agent(hass, pipeline.conversation_engine)
        if agent is None or agent.entity_id != legacy_snapshot["conversation_entity_id"]:
            raise AssertionError("rolled-back pipeline did not resolve the legacy entity")
        service_response = await hass.services.async_call(
            "retinue", "ask", {"text": "Rolled back legacy service", "entry_id": ENTRY_ID},
            blocking=True, return_response=True, context=core.Context(user_id="fixture-user"),
        )
        if not hass.services.has_service("retinue", "ask") or hass.services.has_service("biflok", "ask"):
            raise AssertionError("rolled-back service registration is not legacy-only")
        verified = {
            "entry_id": entry.entry_id,
            "entry_title": entry.title,
            "entry_unique_id": entry.unique_id,
            "entry_data": dict(entry.data),
            "entry_options": dict(entry.options),
            "entities": entities,
            "entity_platforms": {item.entity_id: item.platform for item in registry.entities.values()},
            "pipeline_id": pipeline.id,
            "pipeline": pipeline.to_json(),
            "service_response": service_response,
            "legacy_service_registered": hass.services.has_service("retinue", "ask"),
            "biflok_service_registered": hass.services.has_service("biflok", "ask"),
            "yaml_automation": (config_dir / "automations.yaml").read_text(encoding="utf-8"),
            "yaml_script": (config_dir / "scripts.yaml").read_text(encoding="utf-8"),
        }
        await hass.async_stop()
        return verified
    except Exception:
        await hass.async_stop()
        raise


def run_operator_migration(config_dir: Path, backup_dir: Path, *, rollback: bool = False) -> dict:
    script = config_dir / "custom_components" / "biflok" / "migration.py"
    if not script.is_file():
        raise AssertionError("cutover archive did not install the migration entry point")
    command = [sys.executable, str(script), "--config-dir", str(config_dir), "--backup-dir", str(backup_dir)]
    command.append("--rollback" if rollback else "--apply")
    completed = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if completed.returncode != 0:
        raise AssertionError(f"operator migration failed ({completed.returncode}): {completed.stdout}\n{completed.stderr}")
    return json.loads(completed.stdout)


def state_snapshot_checks(legacy: dict, new: dict) -> list[str]:
    checks = []
    for key in ("entry_id", "entry_title", "entry_unique_id", "entry_data",
                "conversation_entity_id", "pipeline_id", "area_id", "device_id"):
        if legacy[key] != new[key]:
            raise AssertionError(f"{key} changed: {legacy[key]!r} -> {new[key]!r}")
        checks.append(f"preserved:{key}")
    expected_options = dict(legacy["entry_options"])
    expected_options["assistant_id"] = "biflok"
    if new["entry_options"] != expected_options:
        raise AssertionError(("options changed unexpectedly", legacy["entry_options"], new["entry_options"]))
    checks.append("preserved:options-with-assistant-id-migration")
    if set(legacy["entity_unique_ids"].items()) != set(new["entity_unique_ids"].items()):
        raise AssertionError("entity unique IDs changed")
    if legacy["entity_unique_ids"] != new["entity_unique_ids"]:
        raise AssertionError("entity unique IDs changed")
    if legacy["entity_areas"] != new["entity_areas"] or legacy["entity_devices"] != new["entity_devices"]:
        raise AssertionError(("entity area/device bindings changed", legacy["entity_areas"], new["entity_areas"], legacy["entity_devices"], new["entity_devices"]))
    if set(legacy["entities"]) != set(new["entities"]):
        raise AssertionError("entity IDs changed")
    if any(platform != "biflok" for platform in new["entity_platforms"].values()):
        raise AssertionError(f"entity platforms not migrated: {new['entity_platforms']}")
    if legacy["pipeline"] != new["pipeline"]:
        raise AssertionError("pipeline was rewritten instead of preserving its engine/bindings")
    if new["pipeline"]["conversation_engine"] != legacy["conversation_entity_id"]:
        raise AssertionError("pipeline engine does not anchor the preserved conversation entity")
    if not new["biflok_service_registered"] or new["legacy_service_registered"]:
        raise AssertionError("service registration did not switch to Biflok")
    if "biflok.ask" not in new["yaml_automation"] or "biflok.reload" not in new["yaml_script"]:
        raise AssertionError("service caller YAML was not updated")
    checks.extend([
        "preserved:entity-ids-unique-ids-device-area-bindings",
        "preserved:pipeline-id-fields-and-conversation-engine",
        "migrated:config-entry-domain-and-platform",
        "migrated:assistant-id-option-only",
        "migrated:service-callers-yaml",
        "verified:new-service-and-pipeline-reply",
    ])
    return checks


async def run_rehearsal(artifact_dir: Path, *, keep: bool = False) -> dict:
    try:
        import homeassistant.const as ha_const
    except ImportError as error:
        raise SystemExit("Home Assistant is not installed in this Python environment") from error
    if ha_const.__version__ != EXPECTED_HA:
        raise AssertionError(f"expected Home Assistant {EXPECTED_HA}, got {ha_const.__version__}")

    artifact_dir = artifact_dir.resolve()
    work_root = Path(tempfile.mkdtemp(prefix="biflok-ha-rehearsal-"))
    config_dir = work_root / "config"
    config_dir.mkdir(parents=True)
    backup_dir = work_root / "backup"
    report: dict = {
        "homeassistant_version": ha_const.__version__,
        "dependencies": versions(),
        "work_root": str(work_root),
        "artifact_dir": str(artifact_dir),
    }
    bridge_archive, bridge_digest, bridge_names = build_bridge_archive(artifact_dir)
    cutover_archive, cutover_digest, cutover_names = build_cutover_archive(artifact_dir)
    report["archives"] = {
        "bridge": {"path": str(bridge_archive), "sha256": bridge_digest, "files": len(bridge_names),
                   "component": "custom_components/retinue"},
        "cutover": {"path": str(cutover_archive), "sha256": cutover_digest, "files": len(cutover_names),
                    "component": "custom_components/biflok"},
    }
    extract_archive(bridge_archive, config_dir)
    write_fixture_yaml(config_dir)
    upstream = FixtureUpstream()
    await upstream.start()
    try:
        legacy = await create_legacy_fixture(config_dir, upstream)
        report["legacy"] = legacy
        extract_archive(cutover_archive, config_dir)
        migration_report = run_operator_migration(config_dir, backup_dir, rollback=False)
        report["operator_migration"] = migration_report
        if not (backup_dir / "manifest.json").is_file():
            raise AssertionError("operator migration did not write a backup manifest")
        if "retinue.ask" in (backup_dir / "automations.yaml").read_text(encoding="utf-8") and "biflok.ask" in (config_dir / "automations.yaml").read_text(encoding="utf-8"):
            pass
        else:
            raise AssertionError("service-caller backup/cross-check failed")
        new = await verify_new_ha(config_dir, upstream, legacy)
        report["new"] = new
        report["checks"] = state_snapshot_checks(legacy, new)
        # Rollback: restore the operator backup with the reviewed entry point, then remove
        # the new component and reload the legacy integration.
        rollback_report = run_operator_migration(config_dir, backup_dir, rollback=True)
        report["operator_rollback"] = rollback_report
        shutil.rmtree(config_dir / "custom_components" / "biflok")
        reloaded = await verify_legacy_reload(config_dir, upstream, legacy)
        report["rolled_back"] = reloaded
        if reloaded["entities"] != legacy["entities"]:
            raise AssertionError("rollback entity IDs changed")
        if reloaded["entry_options"] != legacy["entry_options"]:
            raise AssertionError("rollback options changed")
        if reloaded["pipeline"] != legacy["pipeline"]:
            raise AssertionError("rollback pipeline changed")
        report["status"] = "passed"
        return report
    finally:
        await upstream.close()
        if not keep:
            shutil.rmtree(work_root, ignore_errors=True)
        else:
            print(f"kept rehearsal workspace: {work_root}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--artifact-dir", type=Path, default=Path("/tmp/sw-r03-ha-artifacts"))
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--report", type=Path)
    arguments = parser.parse_args(argv)
    report = asyncio.run(run_rehearsal(arguments.artifact_dir, keep=arguments.keep))
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    if arguments.report is not None:
        arguments.report.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
