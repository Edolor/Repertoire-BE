#!/usr/bin/env bash
# A full copy of the database every night, kept for 14 days on this server.
# The server's own weekly backup in DigitalOcean is the copy that lives
# somewhere else. To restore one:
#   docker exec -i repertoire-database-1 sh -c \
#     'pg_restore -U "$DATABASE_USER" -d "$DATABASE_NAME" --clean --if-exists --no-owner' <FILE
set -euo pipefail
umask 077

DIR=${DIR:-/opt/repertoire/backups}
mkdir -p "$DIR"
file=$DIR/$(date -u +%Y-%m-%d-%H%M).dump

docker exec repertoire-database-1 sh -c \
  'pg_dump -U "$DATABASE_USER" -d "$DATABASE_NAME" -Fc --no-owner' >"$file.part"
# A dump that cannot be listed is not a backup.
docker exec -i repertoire-database-1 pg_restore --list <"$file.part" >/dev/null
mv "$file.part" "$file"
find "$DIR" -name '*.dump' -mtime +14 -delete

docker exec repertoire-backend-1 python manage.py heartbeat backup ||
  echo "Could not record the backup on the Health page."
