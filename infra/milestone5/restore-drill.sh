#!/usr/bin/env bash
# PostgreSQL restore drill (Milestone 5). Never touches the live database or the live container.
#
# It starts a THROWAWAY PostgreSQL container on 127.0.0.1, migrates it, seeds known scheduler/queue
# state (one succeeded job, one queued job, a scheduler cursor, the schedules), takes a pg_dump the same
# way infra/backup.ps1 does (custom format), wipes the database, restores the dump, and checks that:
#   - schedules are unchanged,
#   - the queued job is still queued,
#   - the succeeded job is still succeeded and re-enqueueing its occurrence returns it (no redo),
#   - the scheduler cursor is back.
# The container is removed at the end, pass or fail.
#
# Usage (from the repository root, Docker running):
#   bash infra/milestone5/restore-drill.sh
#   bash infra/milestone5/restore-drill.sh --from-backup backups/aico_<stamp>.dump   # also test a real backup
#
# Exit code: 0 passed, 1 failed, 2 could not run (e.g. Docker not running, queue not installed yet).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
API="$ROOT/services/api"
NAME="aico-restore-drill"
PORT="${DRILL_PORT:-5544}"
IMAGE="pgvector/pgvector:pg16"     # same image as the live database
DB="aico_drill"
USER_="drill"
PASS="$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')"   # throwaway, never written to disk
FROM_BACKUP=""
[[ "${1:-}" == "--from-backup" ]] && FROM_BACKUP="${2:?path to a .dump file}"

WORK="$(mktemp -d)"
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

docker info >/dev/null 2>&1 || { echo "Docker is not running: drill not run"; exit 2; }
docker rm -f "$NAME" >/dev/null 2>&1 || true

echo "1/7 start throwaway PostgreSQL ($IMAGE) on 127.0.0.1:$PORT"
docker run -d --name "$NAME" -e POSTGRES_USER="$USER_" -e POSTGRES_PASSWORD="$PASS" -e POSTGRES_DB="$DB" \
  -p "127.0.0.1:$PORT:5432" "$IMAGE" >/dev/null
for _ in $(seq 1 60); do
  docker exec "$NAME" pg_isready -U "$USER_" -d "$DB" >/dev/null 2>&1 && break; sleep 1
done
sleep 2  # the image restarts once after initdb
until docker exec "$NAME" pg_isready -U "$USER_" -d "$DB" >/dev/null 2>&1; do sleep 1; done

URL="postgresql+psycopg://$USER_:$PASS@127.0.0.1:$PORT/$DB"
cd "$API"

echo "2/7 migrate (alembic upgrade head)"
DATABASE_URL="$URL" uv run alembic upgrade head >/dev/null

echo "3/7 seed known state"
set +e
DATABASE_URL="$URL" uv run python -m app.job_scheduler.drill seed --database-url "$URL" --manifest "$WORK/manifest.json"
code=$?
set -e
[[ $code -eq 0 ]] || exit "$code"

echo "4/7 backup (pg_dump -Fc, as infra/backup.ps1)"
docker exec "$NAME" pg_dump -U "$USER_" -d "$DB" -Fc -f /tmp/drill.dump

echo "5/7 disaster: drop and recreate the database"
docker exec "$NAME" dropdb -U "$USER_" --force "$DB"
docker exec "$NAME" createdb -U "$USER_" "$DB"

echo "6/7 restore (pg_restore, as infra/restore.ps1)"
docker exec "$NAME" pg_restore -U "$USER_" -d "$DB" --clean --if-exists /tmp/drill.dump || true
docker exec "$NAME" psql -U "$USER_" -d "$DB" -tAc "select count(*) from alembic_version" | grep -q 1 \
  || { echo "restore did not bring the schema back"; exit 1; }

echo "7/7 verify"
DATABASE_URL="$URL" uv run python -m app.job_scheduler.drill verify --database-url "$URL" --manifest "$WORK/manifest.json"

if [[ -n "$FROM_BACKUP" ]]; then
  echo "extra: restore the real backup $FROM_BACKUP into a second throwaway database and count rows"
  docker exec "$NAME" createdb -U "$USER_" aico_drill_backup
  docker cp "$FROM_BACKUP" "$NAME:/tmp/real.dump"
  docker exec "$NAME" pg_restore -U "$USER_" -d aico_drill_backup --no-owner /tmp/real.dump || true
  docker exec "$NAME" psql -U "$USER_" -d aico_drill_backup -c \
    "select relname as table, n_live_tup as rows from pg_stat_user_tables order by relname"
fi
echo "restore drill finished"
