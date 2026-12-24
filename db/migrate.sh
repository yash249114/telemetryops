#!/bin/sh
# Applies db/migrations/*.sql in name order, each in one transaction.
set -eu
dir="${MIGRATIONS_DIR:-/db/migrations}"
q() { psql -X -q -v ON_ERROR_STOP=1 "$@"; }

q -c "SET client_min_messages = warning" \
  -c "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"

for file in "$dir"/*.sql; do
  name=$(basename "$file")
  if [ "$(q -Atc "SELECT count(*) FROM schema_migrations WHERE name = '$name'")" = 0 ]; then
    q -1 -f "$file" -c "INSERT INTO schema_migrations (name) VALUES ('$name')"
    echo "applied $name"
  fi
done
echo "migrations up to date"
