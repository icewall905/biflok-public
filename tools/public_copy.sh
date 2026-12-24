#!/usr/bin/env bash
# Write the files that may be public to an empty folder, as one commit without the history.
#
#   tools/public_copy.sh ../biflok-public
#
# Internal plans and working notes stay out, and links to them become plain text. The copy is
# checked with tools/check_private.py and your own .private-terms before it is committed.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
target="${1:?Name an empty folder for the copy}"
[ ! -e "$target" ] || [ -z "$(ls -A "$target")" ] || { echo "$target is not empty" >&2; exit 1; }
[ -f .private-terms ] || { echo "No .private-terms: list your names, hosts and domains there first" >&2; exit 1; }
internal=(voice-plan errands-plan desktop-bee-plan biflok-redesign AGENTS.md TODO.md)

mkdir -p "$target"
git archive HEAD | tar -x -C "$target"
cp .private-terms "$target/"
cd "$target"
# The brand kit is the source of the icons and is documented; the notes around it are not.
mkdir -p docs/brand/kit && cp -r docs/brand/kit/. docs/brand/kit/
rm -rf "${internal[@]}"
python3 - <<'PY'
import pathlib
import re

INTERNAL = r"(?:voice-plan|errands-plan|desktop-bee-plan|biflok-redesign|upgrade-plan|android-app-plan|AGENTS\.md|TODO\.md"
# A link to an old commit has no target without the history.
INTERNAL += r"|/biflok/blob/[0-9a-f]{40,64}/)"
LINK = re.compile(r"\[([^\]]+)\]\((?!#)[^)\s]*" + INTERNAL + r"[^)\s]*\)")
for path in pathlib.Path(".").rglob("*"):
    if not path.is_file() or path.suffix not in {".md", ".py", ".sh", ".toml"}:
        continue
    text = path.read_text()
    changed = text
    if path.suffix == ".md":
        up = "../" * (len(path.parts) - 1)
        changed = re.sub(r"\((?:\.\./)*docs/brand/kit/", f"({up}docs/brand/kit/", changed)
        changed = LINK.sub(r"\1", changed)
    changed = changed.replace("docs/brand/kit", "docs/brand/kit")
    if changed != text:
        path.write_text(changed)
PY
git init -q -b main
git add -A
python3 tools/check_private.py
git -c user.name="Biflok contributors" -c user.email="noreply@example.org" commit -qm "Biflok"
echo "$(git ls-files | wc -l) files in $target, one commit"
