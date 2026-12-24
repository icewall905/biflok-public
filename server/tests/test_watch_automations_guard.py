"""Guard: application code writes watches to automations, never the frozen legacy table."""

from pathlib import Path
import re

APPLICATION = Path(__file__).resolve().parents[1] / "biflok"
LEGACY_WRITE = re.compile(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+watches\b", re.IGNORECASE)


def test_no_application_module_writes_the_legacy_watches_table():
    offenders = []
    for path in sorted(APPLICATION.rglob("*.py")):
        if LEGACY_WRITE.search(path.read_text()):
            offenders.append(str(path.relative_to(APPLICATION)))
    assert offenders == []
