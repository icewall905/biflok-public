#!/usr/bin/env bash
# Put a commit live on a Biflok host, or go back by itself when it does not come up well.
#
#   BIFLOK_HOST=root@biflok.example tools/release.sh [commit]     the commit defaults to HEAD
#   BIFLOK_HOST=root@biflok.example tools/release.sh --rollback   back to the release before
#
# On the host: $BIFLOK_DIR (default /opt/retinue) holds .env, releases/, backups/ and `current`.
# Steps: lock, check that the live commit is part of the new one, build, dump the database, wait
# for running automations, switch, check. Tested code only: this script runs no tests.
set -euo pipefail

host=${BIFLOK_HOST:?Set BIFLOK_HOST, for example root@biflok.example}
dir=${BIFLOK_DIR:-/opt/retinue}
project=${BIFLOK_PROJECT:-retinue}
remote() { ssh -o BatchMode=yes "$host" "DIR=$dir PROJECT=$project $1 bash -s"; }

# Everything the host does, shared by both ways in.
read -r -d '' lib <<'LIB' || true
set -euo pipefail
cd "$DIR"
exec 9>"$DIR/.deploy.lock"
flock -n 9 || { echo "another release is running"; exit 1; }
setting() { sed -n "s/^$1=//p" .env | tail -n 1; }
compose() { docker compose -p "$PROJECT" --env-file "$DIR/.env" -f "$DIR/current/deploy/docker-compose.yml" "$@"; }
address() { echo "http://$(setting BIFLOK_BIND):$(setting BIFLOK_PORT)"; }
keep_logs() {  # a replaced container takes its log with it
  mkdir -p logs
  for name in biflok worker; do
    docker logs "$PROJECT-$name-1" 2>&1 | gzip >"logs/$(date -u +%Y%m%dT%H%M%SZ)-$name.log.gz" || true
  done
  ls -t logs/*.log.gz | tail -n +61 | xargs -r rm -f
}
switch() {  # switch <release folder> <image>
  sed -i "s|^BIFLOK_IMAGE=.*|BIFLOK_IMAGE=$2|" .env
  ln -sfn "$1" current
  compose up -d --no-build --wait --wait-timeout 240 biflok worker
}
healthy() {
  for _ in $(seq 20); do
    curl -fsS -m 5 "$(address)/healthz" >/dev/null && return 0
    sleep 3
  done
  return 1
}
LIB

if [ "${1:-}" = "--rollback" ]; then
  { echo "$lib"; cat <<'BACK'
[ -s .previous ] || { echo "no earlier release is written down"; exit 1; }
read -r folder image <.previous
now="$(readlink current) $(setting BIFLOK_IMAGE)"
keep_logs
switch "$folder" "$image"
healthy || { echo "$image does not answer either"; exit 1; }
echo "$now" >.previous
echo "back on $image"
BACK
  } | remote ""
  exit
fi

commit=$(git rev-parse --verify "${1:-HEAD}^{commit}")
short=${commit:0:12}
live=$(ssh -o BatchMode=yes "$host" "cat $dir/current/REVISION")
if ! git merge-base --is-ancestor "${live:0:40}" "$commit" 2>/dev/null; then
  # Older hosts wrote a content hash; their folder name ends in the commit.
  named=$(ssh -o BatchMode=yes "$host" "basename \$(readlink $dir/current)"); named=${named##*-}
  git merge-base --is-ancestor "$named" "$commit" || { echo "the live release $named is not part of $short"; exit 1; }
fi

git archive --format=tar.gz "$commit" | ssh -o BatchMode=yes "$host" "
  set -e; to=$dir/releases/biflok-$short; mkdir -p \$to; tar xzf - -C \$to; echo $commit >\$to/REVISION"

{ echo "$lib"; cat <<'GO'
to="$DIR/releases/biflok-$SHORT"; image="biflok:$SHORT"
old_folder=$(readlink current); old_image=$(setting BIFLOK_IMAGE)
echo "building $image"
embeddings=$(setting BIFLOK_ROUTING_EMBEDDINGS)
docker build -q -f "$to/deploy/Dockerfile" --build-arg BIFLOK_ROUTING_EMBEDDINGS="${embeddings:-true}" -t "$image" "$to" >/dev/null
[ "$(setting BIFLOK_IMAGE)" = "$old_image" ] || { echo "somebody else released meanwhile"; exit 1; }

sql() { docker exec -i "$PROJECT-postgres-1" sh -c 'exec psql -At -U "$POSTGRES_USER" -d "$POSTGRES_DB"'; }
backup="backups/pre-$SHORT-$(date -u +%Y%m%dT%H%M%SZ)"; mkdir -p "$backup"; cp -p .env "$backup/env"
docker exec "$PROJECT-postgres-1" sh -c 'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' >"$backup/database.dump"
docker exec -i "$PROJECT-postgres-1" pg_restore -f /dev/null <"$backup/database.dump"
schema=$(echo 'SELECT version_num FROM alembic_version' | sql)
echo "database saved in $backup (schema $schema)"
for _ in $(seq 60); do
  [ "$(echo 'SELECT count(*) FROM automation_runs WHERE finished_at IS NULL' | sql)" = 0 ] && break
  sleep 5
done

keep_logs
if switch "$to" "$image" && healthy; then
  echo "$old_folder $old_image" >.previous
  echo "live: $image, schema $(echo 'SELECT version_num FROM alembic_version' | sql)"
  exit 0
fi
echo "$image did not come up well:"; compose ps -a; docker logs --tail 30 "$PROJECT-biflok-1" 2>&1 || true
if [ "$(echo 'SELECT version_num FROM alembic_version' | sql)" != "$schema" ]; then
  # The old release refuses a newer schema, so this release's own migrations are taken back first.
  docker stop "$PROJECT-biflok-1" "$PROJECT-worker-1" >/dev/null || true
  compose run --rm --no-deps migrate alembic downgrade "$schema" </dev/null
fi
switch "$old_folder" "$old_image" && healthy && { echo "went back to $old_image"; exit 1; }
echo "GOING BACK FAILED: $old_image does not answer"; exit 2
GO
} | remote "SHORT=$short"
