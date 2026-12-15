#!/usr/bin/env bash
# Back up a Docker install: the database, uploaded media and .env.
#
# .env matters as much as the database: saved account logins are encrypted with
# SECRET_KEY and ENCRYPTION_KEY_SALT, so a dump alone cannot bring them back.
#
#   scripts/backup.sh [directory]        (default: backups)
#
# Run from the project directory. COMPOSE picks the files, for example
# COMPOSE="docker compose" for a setup without docker-compose.prod.yml.
set -euo pipefail

COMPOSE=${COMPOSE:-docker compose -f docker-compose.yml -f docker-compose.prod.yml}
[ -f .env ] || { echo "No .env here. Run this from the project directory." >&2; exit 1; }

umask 077
dest="${1:-backups}/$(date -u +%Y%m%d-%H%M%SZ)"
mkdir -p "$dest.partial"

$COMPOSE exec -T postgres pg_dump -U postgres --format=custom brightbean > "$dest.partial/database.dump"
# Empty when STORAGE_BACKEND=s3; back the bucket up separately then.
$COMPOSE exec -T app tar -C /app/media -czf - . > "$dest.partial/media.tar.gz"
cp .env "$dest.partial/env"

# Only a complete backup gets the plain name.
mv "$dest.partial" "$dest"
echo "Backed up to $dest. It contains your secrets: copy it somewhere private and off this machine."
