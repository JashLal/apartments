# Plan: Apply the scraper's criteria to Zillow listings + geocode neighborhoods from addresses

**Status: implemented (2026-12-30)** — Phase 1 (sq ft gate) and Phase 4
(geocode → neighborhood/tier) are done; Phase 2 (dashboard size filter)
was dropped by decision; Phase 3 (layout/pets filters) remains unimplemented
and optional. See `zillow.py` (`fails_criteria`, `classify_row`),
`geocode.py`, `app.py` (`geocode_cache`), and
`scripts/geocode_zillow_neighborhoods.py`.

## Research findings (what's actually broken)

1. **The Zillow parser already captures the data.** `zillow.py`'s
   `_parse_listing_block` stores `Sq ft`, `Bedrooms`, `Bathrooms`,
   `Pet policy`, and both rent columns for every listing, so the data is in
   MySQL. The problem is not ingestion.
2. **The filter bar has no filters for that data.** `filteredListings()`
   (`static/app.js` ~line 741) only applies: search text, status, source,
   tier, neighborhood, and base/total rent ranges. There is no sq ft,
   bedroom, bathroom, or pet filter — sq ft exists only as a *sort* option.
   So "the app doesn't apply filters on the zillow data" is half right:
   there is simply nothing to apply yet.
3. **The Neighborhood and Tier filters actively exclude every Zillow
   listing.** Per `docs/zillow.md`, Zillow ingestion leaves
   `Neighborhood` / `Tier` / `Neighborhood confidence` blank, and
   `filteredListings()` drops rows where `display(listing.raw.Tier) !==
   filters.tier` or the neighborhood isn't in the selected set. With any
   tier/neighborhood filter active, all Zillow rows vanish.
4. **The Craigslist scraper already gates criteria at ingestion.**
   `craigslist.py` enforces `MAX_PRICE`, ≤1 bedroom, and `MIN_SQFT = 450`
   both as search params and as a hard re-check (line ~875: a listing is
   skipped only when its sq ft is *known* to be under the minimum). The
   Zillow pipeline enforces nothing — it imports whatever the alert email
   contains, which is why under-450 listings show up from Zillow.
5. **Craigslist classifies neighborhoods from lat/lon** obtained from the
   listing page (`craigslist.classify_neighborhood(cl_label, lat, lon)`,
   `geo_label()`, `GEO_BOXES`, `TENDERLOIN_POLY`). Zillow alert emails carry
   only a street address line ("950 Franklin St APT 59, San Francisco, CA")
   — no coordinates — so the same classifier needs a geocode step first.

## Phase 1 — Ingestion-time sq ft gate in the Zillow pipeline (the ask)

The Craigslist scraper already enforces `MIN_SQFT = 450` twice
(`craigslist.py`: as the `minSqft` search param, and as a hard re-check at
line ~875 — `area is not None and area < MIN_SQFT` → skipped, so unknown
sq ft passes, only known-too-small listings drop). The Zillow pipeline
should enforce the identical rule.

- **Shared constant**: import `MIN_SQFT` from `craigslist` in `zillow.py`
  (don't duplicate the number). The Zillow saved search *could* also be
  configured with a 450 sq ft minimum on Zillow's site, but the code gate
  makes ingestion correct regardless of what the saved search does.
- **Where**: in `ZillowService`'s sync path, after `parse_zillow_message()`
  produces rows and before `bulk_upsert()` — filtering is a policy, so keep
  the pure parser functions unchanged. Drop rows whose parsed `Sq ft` is a
  known number `< MIN_SQFT`; keep rows with blank sq ft (`--` in the email)
  exactly like Craigslist's unknown-area listings. (Zillow alerts carry the
  spec line reliably, so blank is rare.)
- **Sync result**: add a `skipped_criteria` count to the
  `POST /api/zillow/sync` response (alongside `imported`/`unparsed`/...)
  and log each dropped address, mirroring the scraper's `skipped`
  counter/stderr line.
- **Existing rows**: a one-off pass in the Phase 4 backfill script can
  mark already-imported Zillow rows with `Sq ft < 450` (the store can
  re-check cheaply since sq ft is a column) — suggest setting their
  `Status` to `uninterested` rather than deleting, so the decision trail
  stays (open question below).
- **Test**: `tests/test_zillow.py` — known sq ft 449 → not imported and
counted; 450 → imported; `--` → imported.

## Phase 2 (optional) — Sq ft dashboard filter

With the ingestion gate in place this is less about exclusion and more
about interactive narrowing, so it's now optional:

- **index.html**: add a "Size" min/max sq ft range control. Reuse the rent
  popover pattern: a `<details class="status-filter">` next to
  `#rent-filter` with `sqft-min-filter` / `sqft-max-filter` number inputs,
  Clear/Done buttons; include the fields in the mobile filter sheet
  (inline like the rent fieldsets).
- **app.js**: `elements` (follow `baseMin`/`baseMax` naming:
    `sqftMin`, `sqftMax`, plus popover summary/clear/done).
  - `currentFilters()`: add `sqftMin`, `sqftMax` via `inputNumber()`.
  - `filteredListings()`: add
    `inRange(listing.sqft, filters.sqftMin, filters.sqftMax)` to the final
    return. `listing.sqft` is already normalized in `normalizeListing()`.
  - Summary/chip logic mirroring `updateRentFilterSummary()` (e.g.
    "Size", "800–1,200 ft²"); active chips in the desktop chip strip and
    mobile badge must clear it (`resetFilters`, `clearFilterCookie`,
    `activeFilterCategoryCount`).
  - `saveFilters()` / `restoreFilters()` / `applySavedDynamicFilters()`
    (cookie `apartment-filters`) must round-trip the two values so the
    filter persists like the others.
- **Behavior note**: listings with a blank `Sq ft` are hidden when a size
  range is active — same convention `inRange` already uses for rent.

## Phase 3 (optional) — Layout & pets filters
- **Bedrooms** filter: checkboxes (Studio / 1 / 2 / 3+), computed from
  `Bedrooms` (0 = studio) in `normalizeListing()`.
- **Pet policy** filter: derive a boolean `petsOk` from
  `listing.raw["Pet policy"]` — treat missing/"No pets" as false, anything
  mentioning cats/dogs/pets as true. Offer "Pets OK" toggle rather than
  exact-text matching (the field is free text and varies by source).
- Both need the full treatment from Phase 2 (filters, summary, chips,
  cookie, reset, mobile sheet). Bathrooms are rarely a decision criterion —
  skip unless wanted.

Defer this phase; the Phase 1 gate plus rent filters likely covers the
real need.

## Phase 4 — Geocode Zillow addresses → Neighborhood / Tier

Goal: Zillow listings flow through the existing neighborhood and tier
filters exactly like Craigslist ones, via the same
`craigslist.geo_label()` classifier.

### 4.1 Geocoder module (new `geocode.py`)

- `geocode_address(street, city="San Francisco", state="CA")` →
  `(lat, lon)` or `None`.
- **Address normalization first**: strip unit designators from the parsed
  street line ("950 Franklin St APT 59" → "950 Franklin St",
  also "Unit"/"#"/"Ste") — keep the full line in `Address`/`Title`,
  geocode the street-only form, and cache under that normalized key.
- **Provider: Nominatim (OpenStreetMap)** via the pinned `requests`
  dependency, honoring its usage policy: custom `User-Agent`
  (`apartments-dashboard/1.0`), max 1 request/sec (module-level lock +
  sleep), `addressdetails=0`, `limit=1`. Restrict to
  `city=San Francisco;state=CA;countrycodes=us` viewbox so results land in
  SF. (Alternative considered: a one-time download of SF's official
  address-points dataset into `resources/` for fully offline lookup —
  correct but heavier; revisit if rate limits or availability become a
  problem. Zillow alerts are low-volume, so Nominatim is fine.)
- **Cache in MySQL, not memory**: new small table
  `geocode_cache(normalized_address VARCHAR(255) PRIMARY KEY, lat DOUBLE,
  lon DOUBLE, status ENUM('ok','failed') , fetched_at DATETIME)`, created
  in `ApartmentStore.initialize()` alongside the other migrations, plus
  `get_geocode(address)` / `put_geocode(...)` helpers. Dedupes digest
  re-alerts and survives restarts; failures are cached too (with the
  `fetched_at` TTL, e.g. retry after 30 days) so a bad address isn't
  re-geocoded on every sync.
- Timeouts/exceptions never fail the sync: no result → leave the row's
  neighborhood blank and continue.

### 4.2 Classification integration in `zillow.py`

- After `parse_zillow_message()` produces rows, the `ZillowService` sync
  path enriches each row before `store.bulk_upsert()`:
  1. normalized street → cache/Nominatim → `(lat, lon)`;
  2. if found, `(name, tier, confidence) = craigslist.geo_label(lat, lon)`;
  3. set `Neighborhood`, `Tier`, and
     `Neighborhood confidence = "Medium (address geocode)"` (substituting
     for `geo_label`'s "Low (coarse geo)" string so Zillow rows are visibly
     distinguishable and the reclassify script's confidence-matching
     doesn't accidentally pick them up).
- Importing `craigslist` from `zillow.py` is fine (both are plain modules
  in the same repo; `geo_label` and the geo tables are pure data/functions
  with no Craigslist-scraping side effects).
- Outside-SF results get `("Outside SF", "Excluded", ...)` from
  `geo_label` already — keep that; it matches the Craigslist behavior.
- Upsert semantics: `bulk_upsert` writes scraper fields wholesale, and
  re-alerts for the same property only update listing facts — so once
  neighborhood is filled it stays fresh, and rows that fail to geocode
  keep whatever they had (empty). Good as-is.

### 4.3 Backfill existing Zillow rows

- New script `scripts/geocode_zillow_neighborhoods.py`, modeled on
  `scripts/reclassify_neighborhoods.py`: connect via env vars, select
  `source='zillow' AND (neighborhood='' OR neighborhood IS NULL)`, geocode
  each (through the same cache), update only changed rows, print a
  before/after table. It also handles the Phase 1 cleanup: mark rows with
  known `Sq ft < 450` per the decision above. Run once after deploy; the
  sync path keeps new rows classified from then on.

### 4.4 UI consequences (no code needed, but verify)

- The neighborhood multi-select's option list is built from data
  (`populateFilterOptions()`), so Zillow neighborhoods appear once rows
  are classified — confirm the option list merges/dedupes across sources
  (it reads `listing.raw.Neighborhood` per row, so it will).
- Tier filter likewise starts matching Zillow rows.

## Phase 5 — Tests & docs

- **tests/test_zillow.py**:
  - ingestion-gate tests from Phase 1;
  - unit-test address normalization (unit stripping, cache key stability);
  - sync test with a fake geocoder/transport asserting
    `Neighborhood`/`Tier`/confidence land on rows and geocode failures
    leave them blank without failing the sync;
  - digest re-alert test asserting the cache is consulted once per unique
    address.
- **tests/test_app.py**: geocode-cache table creation/migration + store
  helpers.
- **docs/zillow.md**: extend the parsing-rules table with the address →
  neighborhood/tier mapping and the confidence string; document the
  geocode cache and its TTL.
- **README.md**: document the sq ft gate applying to both sources, the
  Size filter (if Phase 2 lands), plus the note that a size range hides
  rows without sq ft.

## Suggested order

1. Phase 1 (shared `MIN_SQFT` gate in the Zillow sync — small, backend-only).
2. Phase 4.1–4.2 (geocode + classify at ingestion).
3. Phase 4.3 backfill (neighborhoods + under-450 cleanup), then verify
   filters in the UI.
4. Phase 5 tests/docs; Phases 2–3 only if still wanted.

## Open questions

- Should the Zillow gate also enforce the scraper's other hard criteria
  (`MAX_PRICE`, ≤1 bedroom, dogs OK), or only sq ft? The saved search
  likely covers them, but the same "don't trust the feed" logic argues for
  enforcing all of them server-side.
- For already-imported Zillow rows under 450 sq ft: mark `uninterested`,
  delete, or leave alone?
- Provider preference for geocoding: Nominatim (assumed above) vs. the
  offline SF address dataset vs. a keyed API (Google/Mapbox)?
- If Phase 2 happens: should a size-range filter also hide missing-sq-ft
  rows (assumed yes, matching rent behavior), or should they always pass?
