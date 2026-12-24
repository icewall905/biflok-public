#!/usr/bin/env bash
# Nightly database dump, and a test that a dump can really be restored.
#
#   biflok-backup.sh dump     write a dump, check it, copy it away if a target is set, drop old ones
#   biflok-backup.sh verify   restore the newest dump into a throwaway container without network
#
# Settings, from the environment or /etc/biflok-backup.conf:
#   BACKUP_PROJECT   Compose project name                       (biflok)
#   BACKUP_DIR       where the dumps go                         (/opt/biflok/backups/nightly)
#   BACKUP_KEEP      how many to keep here                      (14)
#   BACKUP_COPY_TO   scp target on another machine, such as backup@nas.example:/backups/biflok (none)
#
# A dump holds private messages, mail and health data: keep the target as private as this host.
# Account passwords inside it are encrypted with BIFLOK_SECRET_KEY, which is NOT in the dump. Keep
# that key somewhere else, or a restored database cannot read them.
set -euo pipefail
umask 077

conf=${BACKUP_CONF:-/etc/biflok-backup.conf}
# shellcheck disable=SC1090
if [ -r "$conf" ]; then . "$conf"; fi
project=${BACKUP_PROJECT:-biflok}
dir=${BACKUP_DIR:-/opt/biflok/backups/nightly}
keep=${BACKUP_KEEP:-14}
copy_to=${BACKUP_COPY_TO:-}

say() { echo "biflok-backup: $*"; }
die() { say "$*" >&2; exit 1; }

[[ $keep =~ ^[1-9][0-9]*$ ]] || die "BACKUP_KEEP must be a whole number above 0"

database() {
  local found
  found=$(docker ps -q --filter "label=com.docker.compose.project=$project" \
                       --filter "label=com.docker.compose.service=postgres")
  [ -n "$found" ] || die "no running postgres container in Compose project '$project'"
  [ "$(wc -l <<<"$found")" -eq 1 ] || die "more than one postgres container in project '$project'"
  echo "$found"
}

dumps() { find "$dir" -maxdepth 1 -type f -name 'biflok-*.dump' | sort -r; }

partial=
dump() {
  local container name
  container=$(database)
  name="biflok-$(date -u +%Y%m%dT%H%M%SZ).dump"
  mkdir -p "$dir"
  partial="$dir/.$name.partial"
  trap 'rm -f "$partial"' EXIT
  # shellcheck disable=SC2016  # expanded inside the container, which knows its own names
  docker exec "$container" sh -c 'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' >"$partial"
  # Reads the whole file, so a dump that was cut short is found now and not on the day it is needed.
  docker exec -i "$container" pg_restore -f /dev/null <"$partial" || die "the new dump is not readable"
  sync "$partial"
  mv "$partial" "$dir/$name"
  say "wrote $dir/$name ($(stat -c %s "$dir/$name") bytes)"
  # Old dumps go only after a new one is safe, so a run of failures never empties the folder.
  dumps | tail -n +"$((keep + 1))" | while IFS= read -r old; do rm -f -- "$old"; say "dropped $old"; done
  if [ -n "$copy_to" ]; then
    scp -q -o BatchMode=yes -o ConnectTimeout=20 "$dir/$name" "$copy_to/" || die "the copy to $copy_to failed"
    say "copied to $copy_to"
  else
    say "BACKUP_COPY_TO is empty: this dump exists on this host only"
  fi
  # Biflok reads this and warns when it grows old. A schema from before that is no reason to fail.
  # shellcheck disable=SC2016
  docker exec "$container" sh -c 'exec psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "
    INSERT INTO settings (key, value, updated_by) VALUES ('"'backup_state', jsonb_build_object('at', now()), 'backup'"')
    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"' || say "the time of this dump could not be written down"
}

scratch=
verify() {
  local newest image expected restored revision people
  [ -d "$dir" ] || die "no dump folder $dir"
  newest=$(dumps | head -n 1)
  [ -n "$newest" ] || die "no dump in $dir"
  image=$(docker inspect -f '{{.Config.Image}}' "$(database)")
  scratch="biflok-restore-test-$$"
  trap 'docker rm -fv "$scratch" >/dev/null 2>&1 || true' EXIT
  docker run -d --name "$scratch" --network none --memory 768m \
    -e POSTGRES_PASSWORD=restore-test -e POSTGRES_USER=restore -e POSTGRES_DB=restore "$image" >/dev/null
  # The image starts a first server on the socket only; TCP answers once the real one is up.
  for _ in $(seq 60); do
    docker exec "$scratch" pg_isready -q -h 127.0.0.1 -U restore && break
    sleep 1
  done
  docker exec -i "$scratch" pg_restore --exit-on-error --no-owner --no-privileges -U restore -d restore <"$newest" \
    || die "$newest could not be restored"
  ask() { docker exec "$scratch" psql -U restore -d restore -Atc "$1"; }
  expected=$(docker exec -i "$scratch" pg_restore --list <"$newest" | grep -c ' TABLE public ')
  restored=$(ask "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
  revision=$(ask "SELECT version_num FROM alembic_version")
  people=$(ask "SELECT count(*) FROM people")
  [ "$restored" -eq "$expected" ] || die "$newest restored $restored of $expected tables"
  [ -n "$revision" ] || die "$newest has no schema version"
  [ "$people" -gt 0 ] || die "$newest holds no people"
  say "restored $newest: $restored tables, schema $revision, $people people"
}

[ "$#" -eq 1 ] || die "usage: $0 dump|verify"
case $1 in
  dump)
    mkdir -p "$dir"
    exec 9>"$dir/.lock"
    flock -n 9 || die "another dump is running"
    dump ;;
  verify) verify ;;
  *) die "usage: $0 dump|verify" ;;
esac
