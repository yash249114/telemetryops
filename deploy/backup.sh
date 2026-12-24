#!/bin/sh
# Saves the database to backups/ and keeps the last 7 days.
set -eu
cd "$(dirname "$0")/.."
umask 077
mkdir -p backups
file=backups/$(date -u +%Y-%m-%dT%H%M%SZ).dump
docker compose exec -T postgres pg_dump -U telemetryops -Fc telemetryops > "$file.part"
mv "$file.part" "$file"
find backups -name '*.dump' -mtime +7 -delete
echo "$file"
