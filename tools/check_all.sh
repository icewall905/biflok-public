#!/usr/bin/env bash
# Every check GitHub would run, on this computer.
#   tools/check_all.sh [database shards]     needs uv, npm, the Android SDK and the system's python3-gi
set -uo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
shards="${1:-6}" logs="$(mktemp -d)" failed=0
export ANDROID_HOME="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}}"

private() { python3 "$root/tools/check_private.py"; }
types() { cd "$root/server" && uv run --with mypy mypy; }
server() { "$root/tools/test_databases.sh" "$shards"; }
desktop() {  # the capture code uses the system's GStreamer through gi, which pip cannot supply
  cd "$root/desktop" || return 1
  [ -x .ci/bin/python ] || PATH=/usr/bin:/bin /usr/bin/python3 -m venv --system-site-packages .ci || return 1
  .ci/bin/pip install -q -e '.[dev]' || return 1
  # A system PySide6 can be only a part of it, and pip takes it for the whole.
  .ci/bin/python -c 'import PySide6.QtWidgets' 2>/dev/null || .ci/bin/pip install -q --ignore-installed PySide6 || return 1
  QT_QPA_PLATFORM=offscreen .ci/bin/python -m pytest -q
}
web() { cd "$root/web" && npm run build && npm test; }
android() { cd "$root/android" && ./gradlew --console=plain -q ktlintCheck lintDebug testDebugUnitTest assembleDebug; }

run() {  # names of checks to run side by side
  local name; local -A pids=()
  for name in "$@"; do ("$name") >"$logs/$name.log" 2>&1 & pids[$name]=$!; done
  for name in "$@"; do
    if wait "${pids[$name]}"; then echo "ok      $name"
    else echo "FAILED  $name"; tail -n 40 "$logs/$name.log"; failed=1; fi
  done
}
# The Android build takes all the memory and processors it can get, so it runs by itself.
run private types desktop web server
run android
echo "Logs: $logs"
exit "$failed"
