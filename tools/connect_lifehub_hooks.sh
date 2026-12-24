#!/usr/bin/env bash
# Connect Life Hub to Biflok, with fresh hook tokens.
#
# Biflok makes a new token for each Life Hub hook, and they go straight into server/.env on the
# Life Hub host. No token is printed or kept here. Life Hub acts for the person who has the
# lifehub_insights routine on. When Life Hub does not come back, the old file is put back.
# Run it again to replace the tokens.
set -euo pipefail
BIFLOK_HOST=${BIFLOK_HOST:?Set BIFLOK_HOST, such as root@biflok.example}
LIFEHUB_HOST=${LIFEHUB_HOST:?Set LIFEHUB_HOST, such as root@lifehub.example}

rotate=$(cat <<'PY'
import asyncio, json, logging, os
from types import SimpleNamespace as NS
logging.disable(logging.CRITICAL)
from sqlalchemy import text
from biflok.health import routines, webhooks
NAMES = ("lifehub-chat", "lifehub-doctor", "lifehub-analysis", "lifehub-daily-insights",
         "lifehub-alert", "meal-autogen")
async def main():
    state, engine, client = await routines._standalone_state()
    request = NS(app=NS(state=NS(db=engine, secret_box=state.secret_box)),
                 base_url=os.environ["BIFLOK_CONSOLE_URL"].rstrip("/") + "/")
    async with engine.connect() as connection:
        people = (await connection.execute(text("""
            SELECT p.healthhub_subject FROM health_profiles p JOIN health_routines r
              ON r.person_key = p.person_key AND r.routine = 'lifehub_insights' AND r.enabled
            WHERE p.enabled AND p.healthhub_subject IS NOT NULL"""))).scalars().all()
    if len(people) != 1:
        raise SystemExit("Exactly one person must have lifehub_insights turned on.")
    out = {"person": people[0], "hooks": {}}
    for name in NAMES:
        made = await webhooks.rotate_webhook(name, request, {"username": "admin"})
        out["hooks"][name] = {"url": made["url"], "token": made["token"]}
    await client.aclose(); await engine.dispose()
    print(json.dumps(out))
asyncio.run(main())
PY
)

apply=$(cat <<'PY'
import json, os, shutil, subprocess, sys, time, urllib.error, urllib.request
ENV = "/var/www/healthhub/server/.env"
given = json.load(sys.stdin)
hooks = given["hooks"]
values = {"BIFLOK_PERSON": given["person"]}
for name, hook in hooks.items():
    values["BIFLOK_TOKEN_" + name.removeprefix("lifehub-").replace("-", "_").upper()] = hook["token"]
def post(url, body, headers=None):
    request = urllib.request.Request(url, json.dumps(body).encode(),
                                     {"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=150) as answer:
            return answer.status
    except urllib.error.HTTPError as error:
        return error.code
def restart():
    # The settings file is loaded by hand because PM2 keeps the environment of the last start.
    subprocess.run(["bash", "-c", f"set -a; . {ENV}; set +a; pm2 restart lifehub-api --update-env"],
                   check=True, stdout=subprocess.DEVNULL)
    for _ in range(30):
        try:
            with urllib.request.urlopen("http://127.0.0.1:3000/api/health/daily-insight", timeout=5) as answer:
                if answer.status == 200: return True
        except OSError:
            pass
        time.sleep(1)
    return False
# The right answer is 404: the token was accepted and nobody has this name. An alert is for the
# household and names nobody; without a message it is refused with 422.
for name, hook in hooks.items():
    status = post(hook["url"], {"person": "@nobody:invalid", "chatInput": "check"},
                  {"Authorization": "Bearer " + hook["token"]})
    if status != (422 if name == "lifehub-alert" else 404): sys.exit(f"{name} answered {status}; nothing was changed on Life Hub.")
# Not beside .env: the updater there cleans files that git does not know.
backup = f"/root/lifehub-env.pre-biflok-{time.strftime('%Y%m%dT%H%M%S')}"
shutil.copy2(ENV, backup); os.chmod(backup, 0o600)
lines = [l for l in open(ENV).read().splitlines() if l.split("=", 1)[0].strip() not in values]
temporary = ENV + ".new"
with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
    f.write("\n".join([*lines, *(f"{k}='{v}'" for k, v in values.items())]) + "\n")
os.replace(temporary, ENV)
if not restart():
    shutil.copy2(backup, ENV); restart()
    sys.exit("Life Hub did not come back, so the old settings were restored.")
print("Life Hub is up and all six hooks accept their token.")
status = post("http://127.0.0.1:3000/api/biflok/analysis", {"period": 7})
print(f"Health report through Life Hub answered {status}.")
print(f"Previous settings: {backup}")
sys.exit(0 if status == 200 else 1)
PY
)

ssh -o BatchMode=yes "$BIFLOK_HOST" "docker exec -i retinue-worker-1 python -" <<<"$rotate" \
  | ssh -o BatchMode=yes "$LIFEHUB_HOST" "python3 -c $(printf '%q' "$apply")"
