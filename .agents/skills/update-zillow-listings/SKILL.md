---
name: update-zillow-listings
description: Import Zillow rental-alert emails (any sender at @mail.zillow.com) into the MySQL dashboard as source=zillow listings. Use when the user asks to refresh, update, sync, or re-run Zillow listings.
---

# Update Zillow listings

Import Zillow rental alerts by triggering the dashboard's Zillow sync
endpoint, which searches Gmail for unprocessed messages from any sender
at `@mail.zillow.com`, parses each one (price,
beds, baths, pet policy, address, listing URL — every listing in a
multi-listing digest email), and upserts the listings
into MySQL with `source=zillow`. Paths below are relative to the repository
root (`/home/jash/Development/apartments`). See `docs/zillow.md` for the
email template and parsing rules.

## 1. Make sure the dashboard is running

```bash
curl --fail --silent http://127.0.0.1:8000/api/health
```

If that fails, start the stack:

```bash
docker-compose up -d --build    # use `docker compose` if the plugin form is required
```

Poll the health URL until it passes (the dashboard waits for MySQL's health
check). If the dashboard runs on a custom `PORT`, use that port below.

## 2. Log in and trigger a Zillow sync

All API routes except `/api/health` and `/api/login` require a session
(the dashboard has app-level login since the networking rework). Log in
once and reuse the cookie jar:

```bash
curl --fail --silent -c /tmp/apartments-cookies.txt -X POST \
  -H 'Content-Type: application/json' \
  -d '{"username":"jash","password":"<JASH_PASSWORD>"}' \
  http://127.0.0.1:8000/api/login
```

Then trigger the sync:

```bash
curl --fail --silent -b /tmp/apartments-cookies.txt -X POST \
  http://127.0.0.1:8000/api/zillow/sync
```

If the instance sets `PUBLIC_URL` (the PC's production deployment), add the
matching Origin header to both requests: `-H 'Origin: https://apartments.uxj.io'`.

On success you get JSON like:

```json
{"ok": true, "candidates": 4, "processed": 4, "imported": 4,
 "inserted": 4, "updated": 0, "unparsed": 0, "skipped_criteria": 0,
 "deferred": 0}
```

- `candidates` — unprocessed Zillow alert emails found (last 30 days, any
  `@mail.zillow.com` sender). Digests count as one candidate but can
  import many listings.
- `inserted`/`updated` — new vs. existing Zillow listings upserted
  (posting ids are `zillow-<property id>`, e.g. `zillow-5Xj398`).
- `unparsed` — alerts that did not match the known email template; these are
  skipped and marked seen. If this number grows, Zillow changed the template
  and `zillow.py`'s parser needs updating (compare with `docs/zillow.md`).
- `skipped_criteria` — listings dropped by the ingestion gate (stated sq ft
  below the shared 450 sq ft minimum; blank sq ft passes). Their alerts are
  still marked seen.
- `deferred` — alerts left for the next pass (each pass fetches at most 50
  messages to respect Gmail quota). If `deferred > 0`, run the sync again
  (or check the background poller will pick them up; it runs every
  `GMAIL_ZILLOW_POLL_SECONDS`, default 600).

The sync is idempotent: re-running it processes only alerts not yet seen.

## 3. Verify

- `GET /api/zillow/sync` (with the cookie jar) returns the last sync status.
- `GET /api/listings` (or the dashboard page) should contain the new rows
  with `"Source": "zillow"`, and the table's link column shows the Zillow
  favicon. The source filter can narrow the view to Zillow listings.

## Notes

- Requires the `GMAIL_*` environment variables (same OAuth credentials as
  Gmail outreach). Without them `POST /api/zillow/sync` returns 503.
- Zillow listings keep whatever workflow `Status` a re-ingestion finds
  (pending by default); re-alerts for the same property only update
  listing facts, never decisions or notes.
- The background Zillow poller (`GMAIL_ZILLOW_POLL_SECONDS`) may already
  have imported the alerts; the manual sync is idempotent either way.
- The Craigslist scraper is embedded in the app now (hourly poll on the PC,
  `POST /api/craigslist/sync` for a manual run); there is no cron job.
