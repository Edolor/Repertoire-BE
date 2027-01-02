#!/usr/bin/env bash
# Every night: both databases and the private settings, encrypted into one
# file and stored in Google Drive for 30 days. The site's database is also
# kept here for 14 days, for a quick restore. See the readme for restoring.
#
# $ROOT/backup.pub holds the public half of the backup key. It can only lock
# a backup. The half that opens one is never on this server.
set -Eeuo pipefail
umask 077

ROOT=${ROOT:-/opt/repertoire}
UMAMI=${UMAMI:-/opt/umami}
DIR=$ROOT/backups
name=$(date -u +%Y-%m-%d-%H%M)
mkdir -p "$DIR"
work=$(mktemp -d "$DIR/work.XXXXXX")
trap 'rm -rf "$work"' EXIT

manage() { docker exec -i repertoire-backend-1 python manage.py "$@"; }
trap 'manage alert "Backup failed" "Tonight'"'"'s backup stopped at line $LINENO of backup.sh. Earlier backups are still there." || true' ERR

docker exec repertoire-database-1 sh -c \
  'pg_dump -U "$DATABASE_USER" -d "$DATABASE_NAME" -Fc --no-owner' >"$work/site.dump"
docker exec umami-db-1 sh -c \
  'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner' >"$work/umami.dump"
# A dump that cannot be listed is not a backup.
for dump in site umami; do
  docker exec -i repertoire-database-1 pg_restore --list <"$work/$dump.dump" >/dev/null
done
cp "$ROOT/.env" "$work/site.env"
cp "$UMAMI/.env" "$work/umami.env"
cp -R "$UMAMI/certs" "$work/umami-certs"

tar -C "$work" -c site.dump umami.dump site.env umami.env umami-certs |
  age -R "$ROOT/backup.pub" -o "$work/sealed"
manage upload_backup --name "$name.tar.age" <"$work/sealed"

mv "$work/site.dump" "$DIR/$name.dump"
find "$DIR" -name '*.dump' -mtime +14 -delete

manage heartbeat backup || echo "Could not record the backup on the Health page."
