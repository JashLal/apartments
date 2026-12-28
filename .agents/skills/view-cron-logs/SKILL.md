---
name: view-cron-logs
description: Inspect the hourly Craigslist scraper cron job's logs, verify the last run succeeded, and diagnose failures. Use when the user asks about cron logs, cron status, the scheduled scraper job, or why the last hourly run failed.
---

# View cron logs

The hourly Craigslist scraper/import job is scheduled in the user's crontab
(`0 * * * *`) and runs
`/home/jash/Development/craiglist-cron/scripts/update_listings.sh`, appending
output to the log file below.

## Log location

```bash
tail -n 100 /home/jash/Development/craiglist-cron/logs/cron.log
```

- Watch it live: `tail -f /home/jash/Development/craiglist-cron/logs/cron.log`
- The scraper's own progress lines (per-listing messages) also go into this
  log via stderr — everything from one run is between one
  `[timestamp] Starting scraper:` line and the final
  `[timestamp] Done. inserted=... updated=...` line.

## Log format

Each step writes bracketed timestamp lines, e.g.:

```
[2026-12-27 22:56:33] Starting scraper: python3 resources/cl_apartments.py
[2026-12-27 22:56:36] Scraper finished; CSV contains 236 data rows.
[2026-12-27 22:56:36] Deduplicated upload file ready (236 unique rows).
[2026-12-27 22:56:36] Dashboard is up.
[2026-12-27 22:56:38] Import response: {"ok": true, "imported": 236, ...}
[2026-12-27 22:56:38] Done. inserted=0 updated=236 (CSV rows: 236).
```

Useful filters:

```bash
# All step summaries (skip per-listing noise)
grep '^\[' /home/jash/Development/craiglist-cron/logs/cron.log

# Only failures / warnings
grep -E 'ERROR|WARN|error:|failed|skipping' /home/jash/Development/craiglist-cron/logs/cron.log

# Everything from the most recent run
awk '/Starting scraper/{buf=""} {buf=buf $0 "\n"} END{printf "%s", buf}' \
    /home/jash/Development/craiglist-cron/logs/cron.log
```

## Check the last run

1. Find the last `Starting scraper` timestamp and confirm the run after it
   reached the final `Done. inserted=... updated=...` line — a run that never
   finished (crashed, timed out) has no `Done.` line.
2. On success, `inserted + updated` should equal the unique-row count from the
   `Deduplicated upload file ready (N unique rows).` line.
3. Confirm cron is firing hourly at all: consecutive `Starting scraper`
   timestamps should be ~1 hour apart. If there are no new lines since the
   last expected slot, check `crontab -l`, whether the machine was asleep,
   and that `cron`/`crond` is running.

## Common failure signatures in the log

- `ERROR: ... is missing or empty; skipping import.` — the scraper wrote no
  rows; look at its output above for network errors or Craigslist blocking.
  Cached pages are reused, so simply re-running later is safe.
- `ERROR: neither docker-compose nor 'docker compose' is available.` — Docker
  tooling missing on the host.
- `ERROR: dashboard failed to become healthy; skipping import.` — the stack
  didn't come up; inspect with
  `docker-compose ps` and `docker-compose logs dashboard` / `logs mysql`
  (run from `/home/jash/Development/craiglist-cron`).
- `curl: (22)` or a JSON `"error"` in the `Import response` line — the bulk
  API rejected the upload (empty/duplicate posting IDs, unknown columns,
  malformed rows, body over 25 MiB). The import is transactional, so the
  database is untouched; fix the CSV condition and let the next hourly run
  retry.

## Related checks

- Schedule: `crontab -l`
- Dashboard health: `curl --fail --silent http://127.0.0.1:8000/api/health`
- Current database row count appears in the import response as `"count"`.
