#!/usr/bin/env python3
"""Extract Biflok routing configuration from redacted Mycroft snapshots."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PRIVATE_ROOT = ROOT / "eval/local"
EXPERTS = ("home", "media", "research", "organize", "nutrition", "chat", "generalist")
SECRETS = re.compile(
    r"__HA_TOKEN_[0-9a-f]{8}__|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,})"
    r"|(?i:Bearer)\s+[A-Za-z0-9_.-]{24,}"
)


def workflow(directory: Path, slug: str, fingerprints: dict) -> dict:
    data = (directory / f"{slug}.json").read_bytes()
    parsed = json.loads(data)
    redacted = re.sub(r"__HA_TOKEN_[0-9a-f]{8}__", "<redacted>", json.dumps(parsed, ensure_ascii=False))
    if SECRETS.search(redacted):
        raise ValueError(f"{slug} contains a credential. Use a redacted export.")
    fingerprints[slug] = hashlib.sha256(data).hexdigest()
    return parsed


def code(workflow_data: dict, name: str) -> str:
    return next(node["parameters"]["jsCode"] for node in workflow_data["nodes"] if node["name"] == name)


def build_seed(directory: Path) -> dict:
    fingerprints = {}
    router = workflow(directory, "router", fingerprints)
    fast = workflow(directory, "fast-lane", fingerprints)
    messaging = workflow(directory, "message-person-tool", fingerprints)
    specialists = {name: workflow(directory, f"specialist-{name}", fingerprints) for name in EXPERTS}
    selections = {}

    def select(key: str, node: str, workflow_data: dict, names: list[str], bindings: dict | None = None) -> None:
        selections[key] = {"code": code(workflow_data, node), "names": names, "bindings": bindings or {}}

    select("intake", "Intake + STT + Gate", router, ["aliasCorrections", "WAKE_RE", "PERSON_BY_ID", "STANDALONE"],
           {"persona_id": "mycroft"})
    select("intake_bob", "Intake + STT + Gate", router, ["WAKE_RE"], {"persona_id": "bob"})
    select("followup", "Classify Follow-up", router, ["acknowledgements", "quantityTokens", "challenge"])
    select("route", "Parse Route", router, ["KW", "TAG_TO_AGENT", "CONTROL_LEADING", "CONTROL_TRAILING"])
    select("fast", "Fast Router v2", fast, [
        "scriptOverrides", "speakerRoomAliases", "speakerMap", "WHOLE_HOUSE_ENTITY", "CINEMA_ENTITY",
        "mediaMap", "actionMap", "entityAliases", "areaLightMap", "DOOR_PEOPLE", "DOOR_SCRIPTS", "NOTE_PERSON",
    ])
    select("messaging", "Resolve Target", messaging, ["ALIAS", "RETRACT_TAIL"])
    for name, expert in specialists.items():
        select(name, "Prepare Input", expert, [
            "PERSONA_TMPL", "BIRTHDAYS", "ARCHER_IDENTITY", "ARCHER_EXAMPLES", "ARCHER_VOICE",
            "BOB_IDENTITY", "BOB_EXAMPLES", "BOB_VOICE",
        ])
    parsed = subprocess.run(
        ["node", str(ROOT / "tools/read_mycroft_js.cjs")],
        input=json.dumps(selections), text=True, capture_output=True, timeout=30,
    )
    if parsed.returncode:
        # Node diagnostics can contain source or command output. Only expose our
        # own static-parser messages, whose identifiers come from the allowlist.
        explanation = parsed.stderr.strip()
        if not re.fullmatch(r"[a-z_: A-Z]+", explanation):
            explanation = "check the redacted snapshot and install web dependencies with npm ci --prefix web"
        raise ValueError(f"Static workflow import failed: {explanation}")
    values = json.loads(parsed.stdout)
    followup = selections["followup"]["code"]
    fresh = re.search(r"const fresh\s*=([^;]+);", followup)
    windows = re.findall(r"ageSeconds\s*<=\s*(\d+)", fresh[1]) if fresh else []
    if len(windows) != 2:
        raise ValueError("Could not identify Mycroft's follow-up windows")

    experts = {}
    for name, workflow_data in specialists.items():
        extracted = values.pop(name)
        template = extracted["PERSONA_TMPL"]
        core, marker, tail = template.partition("\n\nYOU ")
        if not marker:
            raise ValueError(f"Missing expert prompt boundary: {name}")
        agent = next(node for node in workflow_data["nodes"] if node["type"].endswith(".agent"))
        tools = [
            node_name for node_name, links in workflow_data["connections"].items()
            if any(link["node"] == agent["name"] for links_group in links.get("ai_tool", [])
                   for link in links_group or [])
        ]
        experts[name] = {
            "persona_core": core, "persona_tail": "YOU " + tail, "birthdays": extracted["BIRTHDAYS"],
            "variants": {variant.lower(): {
                field.lower(): extracted[f"{variant}_{field}"]
                for field in ("IDENTITY", "EXAMPLES", "VOICE")
            } for variant in ("ARCHER", "BOB")},
            "tools": tools, "max_iterations": agent["parameters"]["options"]["maxIterations"],
            "model_timeout_ms": {
                node["name"]: node["parameters"]["options"]["timeout"]
                for node in workflow_data["nodes"]
                if "lmChat" in node["type"] and "timeout" in node["parameters"].get("options", {})
            },
        }
    return {
        "version": 1, "source_sha256": fingerprints, "experts": experts, **values,
        "followup_windows": {"short_reply_seconds": int(windows[0]), "challenge_seconds": int(windows[1])},
    }


def write_private(output: Path, seed: dict) -> None:
    root = PRIVATE_ROOT.resolve()
    output = output.resolve()
    if not output.is_relative_to(root) or output == root:
        raise ValueError("Seed output must stay under the Git-ignored eval/local directory")
    # Check the final encoding, including expanded JavaScript escapes.
    encoded = json.dumps(seed, indent=2, ensure_ascii=False) + "\n"
    if SECRETS.search(encoded):
        raise ValueError("A credential was detected in extracted fields. No file was written.")
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as handle:
        try:
            handle.write(encoded)
            handle.close()
            os.replace(handle.name, output)
        finally:
            Path(handle.name).unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workflows", type=Path, default=ROOT.parent / "workflows")
    parser.add_argument("--output", type=Path, default=PRIVATE_ROOT / "mycroft-routing-seed.json")
    args = parser.parse_args()
    try:
        seed = build_seed(args.workflows)
        write_private(args.output, seed)
    except (OSError, KeyError, ValueError, StopIteration, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Import failed: {error}\n")
    print(f"Imported {len(seed['experts'])} experts and {len(seed['route']['KW'])} keyword rules into {args.output}")


if __name__ == "__main__":
    main()
