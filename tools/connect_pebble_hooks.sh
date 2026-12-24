#!/usr/bin/env bash
# Connect Pebble Health to Biflok, with fresh hook tokens.
#
# The trainer hook goes into /root/compose/pebble/.env and the briefing hook into Pebble's own
# briefing settings (the briefing and the sleep reviews share them). No token is printed or kept
# here. Both hooks are tried before anything changes on Pebble. Run it again to replace the
# tokens: until it is done, Pebble's old ones are refused.
set -euo pipefail
BIFLOK_HOST=${BIFLOK_HOST:?Set BIFLOK_HOST, such as root@biflok.example}
PEBBLE_HOST=${PEBBLE_HOST:?Set PEBBLE_HOST, such as root@pebble.example}

rotate=$(cat <<'PY'
import asyncio, json, logging, os
from types import SimpleNamespace as NS
logging.disable(logging.CRITICAL)
from biflok.health import routines, webhooks
async def main():
    state, engine, client = await routines._standalone_state()
    request = NS(app=NS(state=NS(db=engine, secret_box=state.secret_box)),
                 base_url=os.environ["BIFLOK_CONSOLE_URL"].rstrip("/") + "/")
    out = {}
    for name in ("pebble-trainer", "pebble-briefing"):
        made = await webhooks.rotate_webhook(name, request, {"username": "admin"})
        out[name] = {"url": made["url"], "token": made["token"]}
    await client.aclose(); await engine.dispose()
    print(json.dumps(out))
asyncio.run(main())
PY
)

apply=$(cat <<'PY'
import json, os, shutil, subprocess, sys, time, urllib.error, urllib.request
os.chdir("/root/compose/pebble"); os.umask(0o077)
hooks = json.load(sys.stdin)
probes = {
    "pebble-trainer": {"operation": "consult", "message": "Confirm the connection in one short sentence. "
                       "Use an empty options array.", "setup": {"timezone": "Europe/Copenhagen"}},
    "pebble-briefing": {"messages": [{"role": "user", "content": 'Answer with the JSON {"ok": true}.'}],
                        "max_tokens": 2000, "response_format": {"type": "json_object"}},
}
for name, body in probes.items():
    request = urllib.request.Request(hooks[name]["url"], json.dumps(body).encode(), {
        "Content-Type": "application/json", "Authorization": "Bearer " + hooks[name]["token"]})
    try:
        with urllib.request.urlopen(request, timeout=180) as answer: answer.read()
    except (urllib.error.URLError, TimeoutError) as error:
        sys.exit(f"{name} did not answer ({getattr(error, 'code', 'no reply')}); nothing was changed on Pebble.")
    print(name, "answered")
backup = "backups/pre-biflok-" + time.strftime("%Y%m%dT%H%M%S")
os.mkdir(backup); shutil.copy2(".env", backup)
values = {"PH_TRAINER_WEBHOOK": hooks["pebble-trainer"]["url"], "PH_TRAINER_SECRET": hooks["pebble-trainer"]["token"]}
lines = [l for l in open(".env").read().splitlines() if l.split("=", 1)[0].strip() not in values]
with open(".env", "w") as f: f.write("\n".join([*lines, *(f"{k}={v}" for k, v in values.items())]) + "\n")
subprocess.run(["docker", "compose", "up", "-d", "--no-build"], check=True, capture_output=True)
# The old briefing settings, key included, come back on stdout and go into the backup only.
store = """
import json, sys
sys.path.insert(0, "/code")
import briefing
hook, old = json.load(sys.stdin), briefing.model_settings()
briefing.save_settings({"base_url": hook["url"].removesuffix("/chat/completions"), "api_key": hook["token"],
    "model": "currentmodel", "enabled": old["enabled"], "max_tokens": old["max_tokens"], "schedule": old["schedule"]})
print(json.dumps(old))
"""
done = subprocess.run(["docker", "exec", "-i", "pebble-web", "python3", "-c", store], text=True,
                      input=json.dumps(hooks["pebble-briefing"]), capture_output=True)
if done.returncode: sys.exit("The trainer is connected, but the briefing settings could not be saved.")
with open(f"{backup}/briefing-settings.json", "w") as f: f.write(done.stdout)
print(f"Done. Previous settings: /root/compose/pebble/{backup}")
PY
)

ssh -o BatchMode=yes "$BIFLOK_HOST" "docker exec -i retinue-worker-1 python -" <<<"$rotate" \
  | ssh -o BatchMode=yes "$PEBBLE_HOST" "python3 -c $(printf '%q' "$apply")"
