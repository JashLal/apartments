---
name: update-craigslist-listings
description: Scrape fresh Craigslist apartment listings into resources/apartments.csv and import them into MySQL via the dashboard's bulk upload API. Use when the user asks to refresh, update, sync, or re-run Craigslist listings.
---

# Update Craigslist listings

Update the apartment database by (1) running the scraper, (2) making sure the
dashboard app is running, and (3) importing the scraper's CSV through the bulk
upload endpoint. Paths below are relative to the repository root
(`/home/jash/Development/apartments`).

## 1. Run the scraper

The scraper is `resources/cl_apartments.py`. It writes
`resources/apartments.csv` (28 columns, one row per listing, matched on
Posting ID) and caches fetched pages in `resources/cl_cache/`.

```bash
python3 resources/cl_apartments.py
```

- Default run fetches every posting's detail page and can take several minutes.
  Use `--no-details` for a fast search-results-only pass, or `--limit 20` to
  test with a subset.
- `--refetch` ignores cached posting pages.
- `--max-price N` / `--min-sqft N` override the default filters ($4500 / 450 sqft).
- Dependencies: `requests` and `beautifulsoup4`. If missing, install them with
  `python3 -m pip install requests beautifulsoup4`.
- The scraper never overwrites existing non-blank cells and never touches the
  Notes column, so it is safe to re-run at any time.

Confirm the CSV was written: the script prints `Done. Wrote N rows to ...`.
Note the row count so you can compare it against the import result.

## 2. Stand up the app if necessary

Check whether the dashboard is already up and healthy:

```bash
curl --fail --silent http://127.0.0.1:8000/api/health
```

- If that succeeds, skip to step 3.
- If the health check fails or connection is refused, start the stack:

```bash
docker-compose up -d --build    # use `docker compose` if the plugin form is required
```

- MySQL has a health check; the dashboard starts only after MySQL is healthy.
  Wait for the dashboard health endpoint to pass before importing (poll the
  `/api/health` URL with retries, e.g. up to ~2 minutes).
- If the dashboard was started with a custom `PORT`, use that port in all URLs
  below. Default is 8000.
- If `docker-compose` is unavailable or the user prefers no Docker, MySQL can
  run alone (`docker-compose up -d mysql`) with the app running directly via
  `python3 app.py` (requires `python3 -m pip install -r requirements.txt`).
  Prefer Docker unless there is a reason not to.

## 3. Import the CSV via the bulk upload API

Send the raw CSV as the request body:

```bash
curl --fail \
  -H 'Content-Type: text/csv; charset=utf-8' \
  --data-binary @resources/apartments.csv \
  http://127.0.0.1:8000/api/listings/bulk
```

On success you get JSON like:

```json
{"ok": true, "imported": 194, "inserted": 3, "updated": 191, "count": 194,
 "lastModified": "2026-12-27T22:00:00+00:00"}
```

Report `inserted` and `updated` to the user, and confirm `inserted + updated`
matches the scraper's row count.

## Troubleshooting

- **4xx from the bulk endpoint**: the import is transactional and rejects
  (without touching the database) empty CSVs, duplicate posting IDs, unknown
  columns, malformed rows, and bodies over 25 MiB. Inspect the error body,
  fix `resources/apartments.csv` (never edit the scraper's column set), and
  retry. Column order does not matter, but all 28 scraper columns must be
  present.
- **Health check fails after startup**: check `docker-compose ps` and
  `docker-compose logs dashboard` / `docker-compose logs mysql`. The dashboard
  creates the `listings` table automatically once MySQL is reachable.
- **Scraper network errors**: Craigslist may rate-limit or block. Re-running
  later or with `--limit` is a reasonable fallback; cached pages are reused so
  progress is not lost.
- Do not delete rows not present in the CSV — the import intentionally leaves
  database-only rows untouched, and workflow statuses (pending/interested/
  in-progress/unavailable) are owned by the dashboard, never the scraper.
