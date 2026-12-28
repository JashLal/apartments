#!/usr/bin/env bash
# Dump the apartments MySQL database out of the running stack (rivalry-style
# backup story, docs/plan-networking.md §1.8). Compressed output lands in
# ./backups/ by default; keep copies off this machine too (example scp line
# below — schedule both with cron/systemd timers on the PC).

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

OUT_DIR="${1:-backups}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT_DIR"
FILE="$OUT_DIR/apartments-$STAMP.sql.gz"

if ! docker compose ps --status running mysql >/dev/null 2>&1 \
   && ! docker-compose ps 2>/dev/null | grep -q "mysql.*Up"; then
  echo "ERROR: the mysql container is not running (docker compose up -d first)." >&2
  exit 1
fi

# mysqldump inside the container picks up MYSQL_ROOT_PASSWORD/MYSQL_DATABASE
# from the container environment; --single-transaction avoids table locks.
docker compose exec -T mysql \
  sh -c 'exec mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --single-transaction --routines "$MYSQL_DATABASE"' \
  | gzip > "$FILE"

echo "Wrote $FILE ($(du -h "$FILE" | cut -f1))."
echo "Copy it off this machine, e.g.:"
echo "  scp \"$FILE\" user@backuphost:apartments-backups/"
