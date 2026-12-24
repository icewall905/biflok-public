#!/usr/bin/env bash
# Point HealthHub's dinner reshuffle and cycle refresh at Biflok, with fresh hook tokens.
#
# Biflok makes a new token for each hook, and they go straight into /etc/healthdash.env on the
# HealthHub host. No token is printed or kept here. HealthHub restarts; when it or the cycle
# hook does not answer, the old file is put back. Run it again to replace the tokens.
set -euo pipefail
BIFLOK_HOST=${BIFLOK_HOST:?Set BIFLOK_HOST, such as root@biflok.example}
HEALTHHUB_HOST=${HEALTHHUB_HOST:?Set HEALTHHUB_HOST, such as root@healthhub.example}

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
    for name in ("reshuffle", "cycle-refresh"):
        made = await webhooks.rotate_webhook(name, request, {"username": "admin"})
        out[name] = {"url": made["url"], "token": made["token"]}
    await client.aclose(); await engine.dispose()
    print(json.dumps(out))
asyncio.run(main())
PY
)

apply=$(cat <<'PY'
import json, os, shutil, subprocess, sys, time, urllib.error, urllib.request
ENV = "/etc/healthdash.env"
hooks = json.load(sys.stdin)
values = {
    "COACH_CHAT_WEBHOOK": hooks["reshuffle"]["url"], "COACH_CHAT_WEBHOOK_FORMAT": "biflok",
    "COACH_CHAT_WEBHOOK_TOKEN": hooks["reshuffle"]["token"],
    "PERIOD_ANALYSIS_WEBHOOK": hooks["cycle-refresh"]["url"],
    "PERIOD_ANALYSIS_WEBHOOK_TOKEN": hooks["cycle-refresh"]["token"],
}
def call(name, body):
    request = urllib.request.Request(hooks[name]["url"], json.dumps(body).encode(), {
        "Content-Type": "application/json", "Authorization": "Bearer " + hooks[name]["token"]})
    try:
        with urllib.request.urlopen(request, timeout=150) as answer:
            return answer.status, answer.read(200).decode()
    except urllib.error.HTTPError as error:
        return error.code, ""
def restart():
    subprocess.run(["systemctl", "restart", "healthdash"], check=True)
    for _ in range(30):
        try:
            with urllib.request.urlopen("http://127.0.0.1:3254/api/health", timeout=3) as answer:
                if answer.status == 200: return True
        except OSError:
            pass
        time.sleep(1)
    return False
# 404 is the right answer: the token was accepted and nobody has this name.
probe, _ = call("reshuffle", {"person": "@nobody:invalid", "date": "2026-01-01", "meal": "dinner"})
if probe != 404: sys.exit(f"Reshuffle hook answered {probe}; nothing was changed on HealthHub.")
backup = f"{ENV}.pre-biflok-{time.strftime('%Y%m%dT%H%M%S')}"
shutil.copy2(ENV, backup)
lines = [l for l in open(ENV).read().splitlines() if l.split("=", 1)[0].strip() not in values]
temporary = ENV + ".new"
with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
    f.write("\n".join([*lines, *(f"{k}={v}" for k, v in values.items())]) + "\n")
os.replace(temporary, ENV)
if not restart():
    shutil.copy2(backup, ENV); restart()
    sys.exit("HealthHub did not come back, so the old settings were restored.")
status, body = call("cycle-refresh", {"trigger": "setup_check"})
print(f"HealthHub is up. Reshuffle hook accepted. Cycle refresh answered {status} {body}")
if status != 200 or '"ok":true' not in body.replace(" ", ""):
    shutil.copy2(backup, ENV); restart()
    sys.exit("Cycle refresh failed, so the old settings were restored.")
print(f"Done. Previous settings: {backup}")
PY
)

ssh -o BatchMode=yes "$BIFLOK_HOST" "docker exec -i retinue-worker-1 python -" <<<"$rotate" \
  | ssh -o BatchMode=yes "$HEALTHHUB_HOST" "python3 -c $(printf '%q' "$apply")"
