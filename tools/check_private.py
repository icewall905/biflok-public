#!/usr/bin/env python3
"""Fail when a tracked file holds something that belongs to one household.

Looks for private IPv4 addresses, home folders and secrets. Your own names and domains go in
``.private-terms`` (gitignored), one regular expression per line, so the list is not published.
Run it before every push: ``python3 tools/check_private.py``.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GENERIC = {
    # 10.0.0.x is what the tests use as an example, and 10.0.2.2 is the Android emulator's host.
    # 10.1.2.3 stands for any private address in a test.
    "private address": r"\b(?:10\.(?!0\.0\.|0\.2\.2\b|1\.2\.3\b)\d{1,3}\.\d{1,3}\.\d{1,3})\b(?!/)",
    "home folder": r"(?<!\w)/home/(?!user\b|runner\b|you\b|me\b|example\b|person\b)[a-z][a-z0-9_-]+/",
    "GitHub token": r"\bgh[pousr]_(?!A{10})[A-Za-z0-9]{36}\b",
    "Matrix token": r"\bsyt_[A-Za-z0-9_]{20,}",
}


def patterns() -> dict[str, re.Pattern[str]]:
    found = {name: re.compile(value) for name, value in GENERIC.items()}
    own = ROOT / ".private-terms"
    if own.exists():
        for number, line in enumerate(own.read_text().splitlines(), 1):
            if line.strip() and not line.startswith("#"):
                found[f"private term {number}"] = re.compile(line.strip(), re.IGNORECASE)
    return found


def main() -> int:
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    looked_for, hits = patterns(), 0
    for name in filter(None, listed.stdout.decode().split("\0")):
        path = ROOT / name
        lines = [name]
        if path.is_file():
            data = path.read_bytes()
            if b"\0" not in data[:8000]:
                lines += data.decode("utf-8", "replace").splitlines()
        for number, line in enumerate(lines):
            for label, pattern in looked_for.items():
                if pattern.search(line):
                    hits += 1
                    print(f"{name}:{number}: {label}")
    print(f"{hits} private value(s) found" if hits else "No private values found")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
