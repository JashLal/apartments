# Zillow listing ingestion

The dashboard ingests Zillow rental-alert emails from any sender on
Zillow's mail domain, `@mail.zillow.com` (instant updates, saved-search
digests, price-change alerts), as listings, alongside the Craigslist
scraper. An email may contain one listing or many; every listing block is
parsed and imported.

## Email template (researched 2026-12-28)

One listing block (instant-update emails contain exactly one; digest
emails repeat the block, separated by divider lines):
```
Subject: New Rental Match at $4300/mo in 'For Rent in San Francisco'
         (or: "980 Bush St APT 402 just listed in '...'")

This home has been listed for rent at $4,300 per month
------------------------------------------------------------
For rent. NEW.

$4,300/mo                       <- or "$4,341/mo | Total monthly price"
1 bd | 1 ba | 833 sqft | Pets   <- sqft may be "--"; pets may be absent
950 Franklin St APT 59, San Francisco, CA

View this listing -
https://click.mail.zillow.com/...?target=<percent-encoded real zillow.com URL>
```

The `View this listing` link is a `click.mail.zillow.com` redirect; the
parser decodes its `target=` parameter to the canonical Zillow URL (tracking
parameters dropped). The Zillow property id in the URL path
(e.g. `5Xj398`) becomes the posting id (`zillow-5Xj398`), which keeps
ingestion idempotent.

The `recommendations@mail.zillow.com` feed uses the same listing block
but adds a preview line above it ("458 Day St 1 bd | 1 ba | -- sqft");
spec-shaped lines that do not parse as `N bd | N ba` are skipped in favor
of the real spec line.

## Parsing rules

| Email field      | Listing column(s)                                   |
| ---------------- | --------------------------------------------------- |
| Price line       | `Base rent` + `Total monthly rent` (the scraper CSV uses the same base=total convention so both rent filters match) |
| `N bd`           | `Bedrooms` (`0` renders as a studio)                |
| `N ba`           | `Bathrooms`                                         |
| `N sqft`         | `Sq ft` (`--` → blank)                              |
| Pets segment     | `Pet policy` (free text: `Pets`, `No pets`, …)      |
| Address line     | `Address` + `Title` (trailing ", City, ST" trimmed); also geocoded → `Neighborhood`/`Tier`/`Neighborhood confidence` (see below) |
| Alert date       | `Date added` + `Date posted`                        |
| Decoded link     | `Direct URL`                                        |

All other columns are left blank (a sq ft below the scraper's shared
`MIN_SQFT` (450) additionally skips the listing entirely — see below).
Emails from senders outside
`@mail.zillow.com` and unparseable bodies (Zillow changes the template)
are skipped, logged in the sync result as `unparsed`, and marked seen so
they are not refetched.

## Source tracking

The `listings.source` column (`craigslist` or `zillow`) is created/migrated
automatically on startup; pre-existing rows default to `craigslist`. The
scraper CSV import tags `craigslist` (a `Source` CSV column is optional);
Zillow ingestion tags `zillow`. The dashboard shows each listing's source as
its favicon (`static/favicons/`) and offers a multi-select source filter.

## Ingestion criteria + neighborhood classification

- **Sq ft gate**: listings whose spec line states a sq ft below the
  shared `MIN_SQFT` (450, `craigslist.py`) are skipped at ingestion —
  the same rule the Craigslist scraper enforces. Blank sq ft (`--` in
  the email) passes, matching the scraper's unknown-area listings.
  Dropped listings are counted in the sync result (`skipped_criteria`)
  and logged; their alert is still marked seen. The one-off script
  `scripts/geocode_zillow_neighborhoods.py` reports pre-gate rows (and
  can mark them uninterested with `--mark-uninterested`).
- **Neighborhood / tier**: the parsed address is geocoded via Nominatim
  (OpenStreetMap; bounded to San Francisco, ≤ 1 request/sec, custom
  User-Agent — `geocode.py`) and classified with the Craigslist geo
  boxes (`craigslist.geo_label`), filling `Neighborhood`, `Tier`, and
  `Neighborhood confidence = "Medium (address geocode)"`. A point inside
  SF but outside every geo box becomes (`Unranked`, `Unranked`) — the
  same fallback the Craigslist classifier uses. Unresolved addresses
  leave the fields blank; geocoding never fails a sync. Unit designators
  are stripped for the query (`APT`/`#`/`Unit`/`Floor`/`Penthouse`/…),
  known Zillow street misspellings are fixed (`Ofarrell` → `O'Farrell`),
  and a leftover trailing token (e.g. a directional `N`) falls back to a
  trimmed query. Results — successes and failures — are cached in the `geocode_cache` table
  (failures retried after 7 days) so re-alerts never re-geocode the
  same address. Set `ZILLOW_GEOCODE=0` to disable (listings import
  unclassified); the same script backfills classifications for
  pre-existing rows.
## Sync

- **Background poller** (when `GMAIL_*` is configured): every
  `GMAIL_ZILLOW_POLL_SECONDS` seconds (default 600; `0` disables).
- **Manual trigger**: `POST /api/zillow/sync` →
  `{ok, candidates, processed, imported, inserted, updated, unparsed, skipped_criteria, deferred}`.
- **Status**: `GET /api/zillow/sync`.

Quota-safe like the outreach poller: searches return message ids only, and
processed alert ids are recorded in a dedicated `zillow_seen` table (a
digest's message id is recorded once, with its posting ids joined). The
outreach poller's `email_seen` table is deliberately *not* consulted for
skip decisions: it also contains Zillow alerts (marked seen as unmatchable
personal mail), which would otherwise suppress their ingestion. Each pass
fetches at most 50 messages (a digest's many listings still count as one
message). Repeated alerts for the same property (price changes) — across
or within emails — are deduplicated to the newest alert per posting id
before the single upsert.

The search window is the last 30 days
(`from:@mail.zillow.com newer_than:30d`); the window is reset-safe because
processed ids are persisted.
