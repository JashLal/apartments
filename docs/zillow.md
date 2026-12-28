# Zillow listing ingestion

The dashboard ingests Zillow "instant update" rental alerts
(`rental-instant-updates@mail.zillow.com`) as listings, alongside the
Craigslist scraper. Each alert contains exactly one listing.

## Email template (researched 2026-12-28)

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

## Parsing rules

| Email field      | Listing column(s)                                   |
| ---------------- | --------------------------------------------------- |
| Price line       | `Base rent` + `Total monthly rent` (the scraper CSV uses the same base=total convention so both rent filters match) |
| `N bd`           | `Bedrooms` (`0` renders as a studio)                |
| `N ba`           | `Bathrooms`                                         |
| `N sqft`         | `Sq ft` (`--` → blank)                              |
| Pets segment     | `Pet policy` (free text: `Pets`, `No pets`, …)      |
| Address line     | `Address` + `Title` (trailing ", City, ST" trimmed) |
| Alert date       | `Date added` + `Date posted`                        |
| Decoded link     | `Direct URL`                                        |

All other columns are left blank. Unparseable emails (Zillow changes the
template) are skipped, logged in the sync result as `unparsed`, and marked
seen so they are not refetched.

## Source tracking

The `listings.source` column (`craigslist` or `zillow`) is created/migrated
automatically on startup; pre-existing rows default to `craigslist`. The
scraper CSV import tags `craigslist` (a `Source` CSV column is optional);
Zillow ingestion tags `zillow`. The dashboard shows each listing's source as
its favicon (`static/favicons/`) and offers a multi-select source filter.

## Sync

- **Background poller** (when `GMAIL_*` is configured): every
  `GMAIL_ZILLOW_POLL_SECONDS` seconds (default 600; `0` disables).
- **Manual trigger**: `POST /api/zillow/sync` →
  `{ok, candidates, processed, imported, inserted, updated, unparsed, deferred}`.
- **Status**: `GET /api/zillow/sync`.

Quota-safe like the outreach poller: searches return message ids only, and
processed alert ids are recorded in a dedicated `zillow_seen` table. The
outreach poller's `email_seen` table is deliberately *not* consulted for
skip decisions: it also contains Zillow alerts (marked seen as unmatchable
personal mail), which would otherwise suppress their ingestion. Each pass
fetches at most 50 messages. Repeated alerts
for the same property (price changes) are deduplicated to the newest alert
per posting id before the single upsert.

The search window is the last 30 days
(`from:rental-instant-updates@mail.zillow.com newer_than:30d`); the window
is reset-safe because processed ids are persisted.
