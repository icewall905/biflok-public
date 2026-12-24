#!/usr/bin/env bash
# The whole server suite with PostgreSQL: one throwaway server per shard, each on its own loopback address.
#   tools/test_databases.sh [shards] [test files under server/]
# It needs uv; uses Docker, or the pgserver package without it
set -euo pipefail
shards=${1:-4}; files=("${@:2}"); cd "$(dirname "$0")/../server"; out=$(mktemp -d)
docker info >/dev/null 2>&1 && docker=1 || docker=0
[ "$docker" = 1 ] || bin=$(cd "$out" && uv run -q --no-project --python 3.12 --with pgserver python -c \
  'import pathlib, pgserver; print(pathlib.Path(pgserver.__file__).parent / "pginstall/bin")')
name() { printf 'bf-t13-%08x' $(($$ * 64 + $1)); }  # the form the restore test accepts
clean() {
  for i in $(seq "$shards"); do
    if [ "$docker" = 1 ]; then docker rm -fv "$(name "$i")" >/dev/null 2>&1 || true
    else "$bin/pg_ctl" -D "$out/pg$i" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$out/pg$i"; fi
  done
}
trap clean EXIT
export POSTGRES_DB=biflok_tool_test POSTGRES_USER=biflok POSTGRES_PASSWORD=throwaway \
  BIFLOK_ADMIN_PASSWORD=a-password-for-tests
uv sync -q --python 3.12
[ "${#files[@]}" -gt 0 ] || mapfile -t files < <(find tests -name 'test_*.py' | sort)
shard() {
  export BIFLOK_DB_HOST=127.0.0.$((40 + $1))
  # Tests that make, migrate and drop databases of their own do it on the same throwaway server.
  export BIFLOK_FRESH_INSTALL_URL="postgresql+asyncpg://$POSTGRES_USER:$POSTGRES_PASSWORD@$BIFLOK_DB_HOST:5432/postgres"
  if [ "$docker" = 1 ]; then
    BIFLOK_FRESH_INSTALL_CONTAINER=$(name "$1")
    BIFLOK_FRESH_INSTALL_DOCKER_HOST=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
    export BIFLOK_FRESH_INSTALL_CONTAINER BIFLOK_FRESH_INSTALL_DOCKER_HOST
    docker run -d --name "$(name "$1")" -p "$BIFLOK_DB_HOST:5432:5432" \
      -e POSTGRES_DB -e POSTGRES_USER -e POSTGRES_PASSWORD pgvector/pgvector:pg17 -c fsync=off >/dev/null
    for _ in $(seq 60); do
      docker exec "$(name "$1")" pg_isready -q -h 127.0.0.1 -U biflok -d biflok_tool_test && break; sleep 1
    done
  else
    export BIFLOK_FRESH_INSTALL_BIN="$bin"
    "$bin/initdb" -D "$out/pg$1" -U biflok --auth=trust -E UTF8 >/dev/null
    "$bin/pg_ctl" -D "$out/pg$1" -w -l "$out/pg$1.log" \
      -o "-h $BIFLOK_DB_HOST -p 5432 -k $out/pg$1 -c fsync=off -c max_connections=200" start >/dev/null
    "$bin/psql" -h "$BIFLOK_DB_HOST" -U biflok -d postgres -qc "CREATE DATABASE biflok_tool_test"
  fi
  uv run --no-sync alembic upgrade head
  # shellcheck disable=SC2046  # a list of files, none with a space
  uv run --no-sync --with pytest python -m pytest -q $(printf '%s\n' "${files[@]}" | awk -v n="$shards" -v i="$1" 'NR%n==i-1')
}
pids=()
for i in $(seq "$shards"); do shard "$i" >"$out/$i.log" 2>&1 & pids+=($!); done
failed=0
for i in $(seq "$shards"); do
  if ! wait "${pids[$((i - 1))]}"; then failed=1; grep -E "^(FAILED|ERROR|E  )" "$out/$i.log" | head -60 || true; fi
  tail -n 1 "$out/$i.log"
done
exit "$failed"
