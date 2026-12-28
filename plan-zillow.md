# Plan: Zillow listing ingestion + source tracking

## Research findings (from the 17 real emails in Gmail)

- **From:** `rental-instant-updates@mail.zillow.com` (one saved-search alert feed,
  subject tag `'For Rent in San Francisco'`).
- **One listing per email** — confirmed across all 17 messages.
- **Subject:** either
  - `New Rental Match at $4300/mo in 'For Rent in San Francisco'`, or
  - `980 Bush St APT 402 just listed in 'For Rent in San Francisco'`
- **Body layout** (plain-text part, extremely consistent):

  ```
  This home has been listed for rent at $4,300 per month
  ------------------------------------------------------------
  For rent. NEW.

  $4,300/mo                                  <- or "$4,341/mo | Total monthly price"
  1 bd | 1 ba | 833 sqft | Pets              <- sqft may be "--"; pets segment varies
  950 Franklin St APT 59, San Francisco, CA

  View this listing -
  https://click.mail.zillow.com/f/a/...?target=<percent-encoded real zillow.com URL>
  ```

- **Link handling:** the `View this listing` URL is a `click.mail.zillow.com`
  redirect; URL-decoding its `target=` parameter yields the real
  `https://www.zillow.com/apartments/.../<property-id>/...` URL. The Zillow
  property id in the path (e.g. `5Xj398`) is a stable natural key for a
  posting id.
- **Field variants seen:** `-- sqft` (missing sqft), `| Total monthly price`
  marker on the price line, `just listed` subject form. Pet segment was
  `Pets` in all 17, but Zillow also uses `No pets`, `Cats`, `Dogs`,
  `Small dogs` etc. — the parser should accept free text there.

## 1. Data model: `source` column (MySQL)

- Add `source VARCHAR(16) NOT NULL DEFAULT 'craigslist'` to the `listings` table
  (special-cased in `_build_schema_sql` like `status`; not a TEXT column).
- Migration in `ApartmentStore.initialize()`: `ALTER TABLE listings ADD COLUMN
  source VARCHAR(16) NOT NULL DEFAULT 'craigslist'` when missing — existing rows
  are all Craigslist, so the default backfills them correctly.
- Add `"Source" -> "source"` to `FIELD_TO_COLUMN` and to `OPTIONAL_CSV_FIELDS`
  (like `Contact email`), so the scraper's 28-column CSV keeps working. On
  upsert, an empty source never overwrites a stored value; bulk CSV import
  fills `source='craigslist'` when the column is absent/empty.
- `snapshot()` / `get_listing()` return `Source` with every row.

## 2. New module `zillow.py` (parser + service)

- Constants: `ZILLOW_FROM_ADDRESS`, search query
  `from:rental-instant-updates@mail.zillow.com newer_than:30d`.
- `parse_zillow_email(subject, body) -> dict | None`: regex/line-parse the
  template above into CSV-shaped listing fields:
  - `Posting ID` = `zillow-<property-id>` from the decoded listing URL
    (fallback: hash of address+price so ingestion stays idempotent)
  - `Title` = address (Zillow alerts have no title text)
  - `Address` = address line, city/state trimmed into `Neighborhood`-less form
    (keep as-is; strip trailing `, San Francisco, CA` and store city part only
    if present — otherwise leave blank)
  - `Bedrooms` / `Bathrooms` / `Sq ft` from the specs line
    (`0 bd` = studio, `-- sqft` = empty)
  - `Total monthly rent` when the price line says `Total monthly price`,
    else `Base rent` (dashboard renders total ?? base either way)
  - `Pet policy` = trailing pets segment text (`Pets`, `No pets`, …)
  - `Direct URL` = decoded `target=` param from the `View this listing` link
  - `Date added` / `Date posted` = Gmail internalDate
  - Unparseable emails return `None` and are logged + skipped (never crash a
    sync pass if Zillow changes the template).
- `ZillowService(store, transport)` with `sync()`:
  - `search_messages(query)` → ids only (cheap, no content)
  - skip ids already ingested (tracked in a dedicated `zillow_seen` table,
    separate from the outreach poller's `email_seen`, which also contains
    Zillow alerts marked seen as unmatchable and would suppress ingestion);
    cap per pass (e.g. 50) like the outreach poller
  - fetch full message, parse, upsert with `source='zillow'` via a new
    `store.upsert_zillow_listing(row)` (same upsert SQL as bulk import plus
    the source field; status/notes/decisions on existing rows are preserved)
  - returns `{ok, candidates, processed, inserted, updated, skipped}`; keeps
    last-sync status in `email_sync_state` for display
  - idempotent: re-running over the same emails updates the same posting ids.

## 3. HTTP API (app.py)

- `POST /api/zillow/sync` — run one ingestion pass now (503 if Gmail is not
  configured; returns the summary above).
- `GET /api/zillow/sync` (optional) — last-sync status. Everything else
  (listings, filters) flows through the existing `/api/listings`.
- Background thread in `main()` alongside the existing Gmail reply poller:
  interval `GMAIL_ZILLOW_POLL_SECONDS` (default 600s), only when Gmail is
  configured. This satisfies "each email should contain a listing that should
  be added" without touching the Craigslist cron.

## 4. Frontend (static/)

- **Favicons:** copy `resources/favicons/craigslist.ico` and
  `resources/favicons/zillow.png` to `static/favicons/` (only `static/` is
  served; CSP `img-src 'self'` already allows them).
- **Table link column:** replace the Craigslist hyperlink box
  (`.craigslist-link` + external-link SVG) with the source favicon `<img>`
  wrapped in the same `<a>` to `Direct URL`; `alt`/`aria-label` =
  "Open on Craigslist" / "Open on Zillow". Rename the column's sr-only label.
- **Source filter:** new multi-select checkbox dropdown next to Status
  (All sources / Craigslist / Zillow), mirroring the existing status-filter
  `details`/summary pattern and summary text logic; filter on
  `listing.raw.Source`; included in "Reset all".
- **Details dialog:** add `Source` to `DETAIL_ORDER`; make the
  "Open on Craigslist" action button label dynamic ("Open on Zillow" for
  zillow rows).
- Quick-send stays available; Zillow rows have no contact email so the field
  is simply blank (user can contact via Zillow's own page — the favicon link
  covers that).

## 5. Docs / skills / cron

- Update `docs/` with a short zillow-ingestion note (from address, template,
  endpoint, poll interval env var).
- Add `.agents/skills/update-zillow-listings/SKILL.md` (curl
  `POST /api/zillow/sync`, verify inserted/updated counts) so "update zillow
  listings" is a repeatable request, like the Craigslist skill.
- Craigslist cron: unchanged (bulk import now tags `source='craigslist'`
  automatically).

## 6. Tests

- `tests/test_zillow.py`: parse the real email body (fixture captured from the
  mailbox) + variants (`-- sqft`, `| Total monthly price`, `just listed`
  subject, redirect-URL decoding, property-id extraction, unparseable body →
  None).
- `tests/test_app.py` additions: bulk CSV import sets `source='craigslist'`;
  zillow upsert sets `source='zillow'`; `POST /api/zillow/sync` happy path
  with a fake transport; source column migration on an existing table.
- Existing tests keep passing (CSV without a Source column still imports).

## Rollout order

1. `source` column + migration + bulk-import tagging (backend, tests)
2. `zillow.py` parser + service + `POST /api/zillow/sync` + poller (tests)
3. Frontend: favicons, link column, source filter, dialog tweaks
4. Docs + skill; run one real sync; verify counts against the 17 emails
