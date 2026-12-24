#!/bin/sh
# Tests the migrations in a throwaway database on the running Postgres.
set -eu
main="$PGDATABASE"
test_db="${main}_test_$$"
tmp=$(mktemp -d)
cleanup() {
  psql -X -q -d "$main" -c "DROP DATABASE IF EXISTS $test_db WITH (FORCE)"
  rm -rf "$tmp"
}
trap cleanup EXIT
psql -X -q -v ON_ERROR_STOP=1 -c "CREATE DATABASE $test_db"
export PGDATABASE="$test_db"

fail() { echo "FAIL $1"; exit 1; }

# Captured first: a pipe into grep -q would stop the script at the first match.
out=$(sh /db/migrate.sh)
echo "$out" | grep -q "applied 0001_init.sql" || fail "first run applies migrations"
echo "ok   first run applies migrations"

out=$(sh /db/migrate.sh)
echo "$out" | grep -q "^applied" && fail "second run changes nothing"
echo "ok   second run changes nothing"

echo "CREATE TABLE half_done (id int); SELECT broken;" > "$tmp/9999_bad.sql"
if MIGRATIONS_DIR="$tmp" sh /db/migrate.sh >/dev/null 2>&1; then fail "broken migration exits non-zero"; fi
[ "$(psql -X -Atc "SELECT to_regclass('half_done') IS NULL AND NOT EXISTS (SELECT 1 FROM schema_migrations WHERE name = '9999_bad.sql')")" = t ] \
  || fail "broken migration rolls back"
echo "ok   broken migration fails and rolls back"

psql -X -q -v ON_ERROR_STOP=1 -f /db/schema_test.sql 2>&1 | sed 's/^.*NOTICE:  /ok   /' > "$tmp/out"
cat "$tmp/out"
grep -q "^ok   all schema rules hold" "$tmp/out" || fail "schema rules"

# Two workers must never claim the same task.
psql -X -q -v ON_ERROR_STOP=1 <<'SQL'
INSERT INTO projects (github_id, repo_full_name, installation_id, default_branch) VALUES (1, 'acme/one', 1, 'main'), (2, 'acme/two', 1, 'main');
INSERT INTO tasks (project_id, source, prompt, budget_usd) SELECT id, 'api', 'x', 2 FROM projects;
SQL
claim="UPDATE tasks SET status = 'planning' WHERE id = (SELECT id FROM tasks WHERE status = 'queued' ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING id"
psql -X -q -At -c "BEGIN" -c "$claim" -c "SELECT pg_sleep(2)" -c "COMMIT" > "$tmp/a" &
sleep 1
psql -X -q -At -c "SET lock_timeout = '500ms'" -c "$claim" > "$tmp/b"
wait $!
a=$(grep -m1 . "$tmp/a"); b=$(grep -m1 . "$tmp/b")
[ -n "$a" ] && [ -n "$b" ] && [ "$a" != "$b" ] || fail "parallel workers claim different tasks"
echo "ok   parallel workers claim different tasks"
echo "all database tests passed"
