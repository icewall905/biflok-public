"""Runs the real Home Assistant 2026.8.2 disposable rehearsal when that Python is offered.

Set ``BIFLOK_HA_PYTHON`` to a Python environment with ``homeassistant==2026.8.2``. The tool
boots real Home Assistant against synthetic legacy storage, runs the exact operator migration
entry point, verifies the new integration and rolls back; it skips cleanly when no HA Python is
offered. All network traffic is a loopback fixture server.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
HA_PYTHON = os.getenv("BIFLOK_HA_PYTHON")


@pytest.mark.skipif(not HA_PYTHON, reason="set BIFLOK_HA_PYTHON to a Home Assistant 2026.8.2 Python")
def test_real_home_assistant_upgrade_rehearsal(tmp_path):
    report = tmp_path / "ha-report.json"
    artifacts = tmp_path / "artifacts"
    completed = subprocess.run(
        [HA_PYTHON, str(ROOT / "tools" / "rehearse_ha_upgrade.py"),
         "--artifact-dir", str(artifacts), "--report", str(report)],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["status"] == "passed"
    assert data["homeassistant_version"] == "2026.8.2"
    assert data["archives"]["bridge"]["component"] == "custom_components/retinue"
    assert data["archives"]["cutover"]["component"] == "custom_components/biflok"
    assert data["new"]["pipeline"]["conversation_engine"] == data["legacy"]["conversation_entity_id"]
    assert data["new"]["legacy_service_registered"] is False
    assert data["new"]["biflok_service_registered"] is True
    assert data["rolled_back"]["legacy_service_registered"] is True
    assert data["rolled_back"]["biflok_service_registered"] is False
    assert data["rolled_back"]["entry_id"] == data["legacy"]["entry_id"]
