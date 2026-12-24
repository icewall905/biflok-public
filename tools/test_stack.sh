#!/usr/bin/env bash
# A second, empty Biflok beside the live one, to try a release or break things on purpose.
#
#   BIFLOK_HOST=root@biflok.example tools/test_stack.sh up [image]   # default: the live image
#   BIFLOK_HOST=root@biflok.example tools/test_stack.sh drill        # stop its worker, database and model in turn
#   BIFLOK_HOST=root@biflok.example tools/test_stack.sh down         # remove it and its data
#
# It has its own project, database, passwords and port (5993, only on the host itself), and no
# Home Assistant, mail, Matrix or people, so nothing in it can reach the household.
set -euo pipefail

host="${BIFLOK_HOST:?Set BIFLOK_HOST, for example root@biflok.example}"
action="${1:-up}"
image="${2:-}"
live="${BIFLOK_DIR:-/opt/retinue}"

ssh -o BatchMode=yes "$host" bash -s -- "$action" "$live" "$image" <<'REMOTE'
set -euo pipefail
action="$1" live="$2" image="${3:-}"
dir=/opt/biflok-test project=biflok-test port=5993
compose() { docker compose -p "$project" --env-file "$dir/.env" -f "$live/current/deploy/docker-compose.yml" "$@"; }
setting() { sed -n "s/^$1=//p" "$live/.env" | tail -1; }
ready() { curl -s -m 20 "http://127.0.0.1:$port/readyz" || echo '{"status":"no answer"}'; }
word() { ready | grep -oE "\"$1\":\"[a-z ]+\"" | head -1; }
expect() {  # name, wanted text, seconds
  local end=$((SECONDS + $3))
  until word "$1" | grep -q "\"$2\""; do
    [ "$SECONDS" -lt "$end" ] || { echo "FAILED: $1 is $(word "$1"), not $2, after $3 s"; return 1; }
    sleep 2
  done
  echo "ok: $1 is $2"
}

case "$action" in
up)
  mkdir -p "$dir"; chmod 700 "$dir"
  image="${image:-$(setting BIFLOK_IMAGE)}"
  secret() { head -c 32 /dev/urandom | base64 | tr '+/' '-_'; }
  if [ ! -f "$dir/.env" ]; then
    (umask 077; cat > "$dir/.env" <<ENV
POSTGRES_PASSWORD=$(secret | tr -d '=')
BIFLOK_API_KEY=$(secret | tr -d '=')
BIFLOK_ADMIN_USER=tester
BIFLOK_ADMIN_PASSWORD=$(secret | tr -d '=')
BIFLOK_SECRET_KEY=$(secret)
BIFLOK_BIND=127.0.0.1
BIFLOK_PORT=$port
BIFLOK_SECURE_COOKIE=false
BIFLOK_HEALTH_DISABLED=true
BIFLOK_MEMORY=1g
BIFLOK_WORKER_MEMORY=768m
POSTGRES_MEMORY=512m
ENV
    )
  fi
  sed -i '/^BIFLOK_IMAGE=/d;/^BIFLOK_PRIMARY_/d' "$dir/.env"
  { echo "BIFLOK_IMAGE=$image"
    for name in BIFLOK_PRIMARY_URL BIFLOK_PRIMARY_MODEL BIFLOK_PRIMARY_DISABLE_THINKING; do echo "$name=$(setting $name)"; done
  } >> "$dir/.env"
  compose up -d --no-build --wait biflok worker 2>&1 | tail -3
  ready; echo
  ;;
drill)
  trap 'compose start postgres worker biflok >/dev/null 2>&1 || true' EXIT
  expect core.worker up 90; expect model.primary up 60
  echo "- stopping the worker"; compose stop worker >/dev/null 2>&1
  expect core.worker down 400
  compose start worker >/dev/null 2>&1; expect core.worker up 120
  echo "- stopping the database"; compose stop postgres >/dev/null 2>&1
  expect core.database down 60
  code=$(curl -s -m 20 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/readyz" || true)
  [ "$code" = 503 ] && echo "ok: readyz answers 503" || { echo "FAILED: readyz answers $code"; exit 1; }
  compose start postgres >/dev/null 2>&1; expect core.database up 60; expect core.worker up 120
  echo "- pointing the model at a closed port"
  cp "$dir/.env" "$dir/.env.drill"
  sed -i 's#^BIFLOK_PRIMARY_URL=.*#BIFLOK_PRIMARY_URL=http://127.0.0.1:9/v1#' "$dir/.env"
  compose up -d --no-build --wait biflok worker >/dev/null 2>&1 || true
  expect model.primary down 60
  key=$(sed -n 's/^BIFLOK_API_KEY=//p' "$dir/.env")
  echo "a voice turn without a model:"
  printf 'header = "Authorization: Bearer %s"\n' "$key" | curl -s -m 40 -K - -w ' (%{http_code}, %{time_total} s)\n' \
    -H 'content-type: application/json' -d '{"text":"tell me about the moon","satellite_id":"assist_satellite.test"}' \
    "http://127.0.0.1:$port/v1/converse" | cut -c1-600
  mv "$dir/.env.drill" "$dir/.env"
  compose up -d --no-build --wait biflok worker >/dev/null 2>&1; expect model.primary up 60
  echo "all drills passed"
  ;;
down)
  compose down -v 2>&1 | tail -3
  rm -rf "$dir"
  ;;
*) echo "unknown action: $action" >&2; exit 2 ;;
esac
REMOTE
