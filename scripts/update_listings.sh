#!/usr/bin/env bash
# Runs the Craigslist scraper and imports the resulting CSV into MySQL
# via the dashboard's bulk upload API. Designed to be invoked by cron.
#
# Usage: scripts/update_listings.sh [-- <extra scraper args, e.g. --no-details>]

set -euo pipefail

WORKTREE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CSV="$WORKTREE_DIR/resources/apartments.csv"
HEALTH_URL="${DASHBOARD_URL:-http://127.0.0.1:8000}/api/health"
BULK_URL="${DASHBOARD_URL:-http://127.0.0.1:8000}/api/listings/bulk"
LOG_DIR="$WORKTREE_DIR/logs"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

mkdir -p "$LOG_DIR"

# Allow an optional "--" separator before scraper arguments (cron-friendly).
SCRAPER_ARGS=("$@")
if [[ ${#SCRAPER_ARGS[@]} -gt 0 && "${SCRAPER_ARGS[0]}" == "--" ]]; then
    SCRAPER_ARGS=("${SCRAPER_ARGS[@]:1}")
fi

cd "$WORKTREE_DIR"

# ---------------------------------------------------------------- scraper ---
log "Starting scraper: python3 resources/cl_apartments.py ${SCRAPER_ARGS[*]}"
python3 resources/cl_apartments.py "${SCRAPER_ARGS[@]}"

if [[ ! -s "$CSV" ]]; then
    log "ERROR: $CSV is missing or empty; skipping import."
    exit 1
fi
ROWS=$(( $(wc -l < "$CSV") - 1 ))
log "Scraper finished; CSV contains $ROWS data rows."

# The bulk API rejects duplicate Posting IDs. Merge duplicate rows (blank
# cells filled from later duplicates) into a temp file for upload; the
# scraper's CSV itself is left untouched.
UPLOAD_CSV=$(mktemp /tmp/apartments_upload.XXXXXX.csv)
trap 'rm -f "$UPLOAD_CSV"' EXIT
python3 - "$CSV" "$UPLOAD_CSV" <<'PYEOF'
import csv, sys

src, dst = sys.argv[1], sys.argv[2]
with open(src, newline='', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    fieldnames = reader.fieldnames
    by_pid = {}
    order = []
    for row in reader:
        pid = (row.get('Posting ID') or '').strip()
        if not pid:
            continue
        if pid in by_pid:
            merged = by_pid[pid]
            for k, v in row.items():
                if k and v and not (merged.get(k) or '').strip():
                    merged[k] = v
        else:
            by_pid[pid] = dict(row)
            order.append(pid)

with open(dst, 'w', newline='', encoding='utf-8') as f:
    writer = csv.DictWriter(f, fieldnames=fieldnames)
    writer.writeheader()
    for pid in order:
        writer.writerow(by_pid[pid])
sys.stderr.write(f"dedup: {len(order)} unique rows\n")
PYEOF
if [[ -s "$UPLOAD_CSV" ]]; then
    log "Deduplicated upload file ready ($(( $(wc -l < "$UPLOAD_CSV") - 1 )) unique rows)."
else
    log "ERROR: dedup produced an empty file; skipping import."
    exit 1
fi

# ------------------------------------------------------------ dashboard ----
wait_for_health() {
    local attempts=$1
    for ((i=1; i<=attempts; i++)); do
        if curl --fail --silent --max-time 10 "$HEALTH_URL" >/dev/null 2>&1; then
            return 0
        fi
        sleep 5
    done
    return 1
}

if wait_for_health 2; then
    log "Dashboard is up."
else
    log "Dashboard not responding; starting docker-compose stack..."
    if command -v docker-compose >/dev/null 2>&1; then
        docker-compose up -d --build
    elif docker compose version >/dev/null 2>&1; then
        docker compose up -d --build
    else
        log "ERROR: neither docker-compose nor 'docker compose' is available."
        exit 1
    fi
    # MySQL health check + dashboard startup can take a while; poll ~4 min.
    if ! wait_for_health 48; then
        log "ERROR: dashboard failed to become healthy; skipping import."
        exit 1
    fi
    log "Dashboard is up."
fi

# -------------------------------------------------------------- import -----
log "Importing deduplicated CSV via bulk upload API..."
RESPONSE=$(curl --fail --silent --max-time 120 \
    -H 'Content-Type: text/csv; charset=utf-8' \
    --data-binary @"$UPLOAD_CSV" \
    "$BULK_URL")

log "Import response: $RESPONSE"

INSERTED=$(echo "$RESPONSE" | python3 -c 'import sys,json; print(json.load(sys.stdin)["inserted"])' 2>/dev/null || echo "?")
UPDATED=$(echo "$RESPONSE" | python3 -c 'import sys,json; print(json.load(sys.stdin)["updated"])' 2>/dev/null || echo "?")
log "Done. inserted=$INSERTED updated=$UPDATED (CSV rows: $ROWS)."
