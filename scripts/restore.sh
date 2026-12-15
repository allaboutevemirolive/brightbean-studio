#!/usr/bin/env bash
# Restore a backup made by scripts/backup.sh, replacing what is there now.
#
#   scripts/restore.sh backups/20261215-020000Z
#
# Put the backup's env file back as .env first if this is a new machine: the
# saved account logins only decrypt with the keys they were written with.
set -euo pipefail

COMPOSE=${COMPOSE:-docker compose -f docker-compose.yml -f docker-compose.prod.yml}
src=${1:?usage: scripts/restore.sh <backup directory>}
[ -f "$src/database.dump" ] || { echo "No database.dump in $src" >&2; exit 1; }
[ -f .env ] || { echo "No .env here. Copy $src/env to .env first." >&2; exit 1; }

if ! diff -q <(grep -E '^(SECRET_KEY|ENCRYPTION_KEY_SALT)=' .env | sort) \
             <(grep -E '^(SECRET_KEY|ENCRYPTION_KEY_SALT)=' "$src/env" | sort) > /dev/null; then
    echo "The encryption keys in .env differ from the backup's. Saved logins would not decrypt." >&2
    echo "Copy SECRET_KEY and ENCRYPTION_KEY_SALT from $src/env, then run this again." >&2
    exit 1
fi

read -r -p "This replaces the current database and media with $src. Type 'restore' to go on: " answer
[ "$answer" = "restore" ] || { echo "Nothing changed."; exit 1; }

$COMPOSE stop app worker
$COMPOSE up -d --wait postgres
$COMPOSE exec -T postgres pg_restore -U postgres --dbname=brightbean --clean --if-exists --single-transaction < "$src/database.dump"
$COMPOSE run --rm --no-deps -T app tar -C /app/media -xzf - < "$src/media.tar.gz"
$COMPOSE up -d
echo "Restored from $src."
