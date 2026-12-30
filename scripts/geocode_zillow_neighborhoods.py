#!/usr/bin/env python3
"""One-off migration: classify neighborhoods for stored Zillow listings.

Zillow ingestion left Neighborhood/Tier blank until geocode-based
classification landed (geocode.py + zillow.classify_row). This script
backfills those columns for existing `source='zillow'` rows by geocoding
each stored address (through the persistent geocode_cache table) and
applying craigslist.geo_label, then reports which listings fail the
MIN_SQFT ingestion gate imported before it existed.

Only rows whose classification actually changes are updated. With
--mark-uninterested, under-MIN_SQFT rows additionally get
status='uninterested' (the decision trail is kept; nothing is deleted).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import craigslist
import geocode
from app import ApartmentStore
import zillow


def main():
    store = ApartmentStore.from_environment()
    store.initialize()  # idempotent; creates geocode_cache on first run
    geocoder = geocode.Geocoder(store)

    rows = [
        row for row in store.listing_rows()
        if str(row.get("Source") or "").strip().lower() == zillow.ZILLOW_SOURCE
    ]
    print("{} zillow listings stored".format(len(rows)), file=sys.stderr)

    # Rows missing a neighborhood (blank or the parser's "Not listed"
    # placeholder — Zillow rows never carry the latter, but be safe).
    to_classify = [
        row for row in rows
        if not str(row.get("Neighborhood") or "").strip()
        or str(row.get("Neighborhood") or "").strip().lower() == "not listed"
    ]
    print("{} without a neighborhood to geocode".format(len(to_classify)), file=sys.stderr)

    changes, unresolved = [], []
    for row in to_classify:
        before = (row.get("Neighborhood") or "", row.get("Tier") or "")
        zillow.classify_row(row, geocoder)
        after = (row.get("Neighborhood") or "", row.get("Tier") or "")
        if after != before and after[0]:
            changes.append(row)
        elif not after[0]:
            unresolved.append(row)

    if changes:
        # Upsert whole scraper rows (all fields present from listing_rows),
        # so nothing is lost; workflow Status is preserved by bulk_upsert.
        result = store.bulk_upsert(changes)
        print(
            "\n{} listings classified ({} updated):".format(
                result["imported"], result["updated"]
            )
        )
        print("| Posting ID | Address | Neighborhood | Tier |")
        print("|---|---|---|---|")
        for row in changes:
            print("| {} | {} | {} | {} |".format(
                row["Posting ID"], row.get("Address") or "",
                row["Neighborhood"], row["Tier"],
            ))

    if unresolved:
        print("\n{} addresses could not be geocoded (left blank):".format(len(unresolved)))
        for row in unresolved:
            print("  {}  {}".format(row["Posting ID"], row.get("Address") or ""))

    # Pre-gate rows that the sync would skip today.
    under_min = [row for row in rows if zillow.fails_criteria(row)]
    if under_min:
        print("\n{} listings are under the {} sq ft ingestion gate:".format(
            len(under_min), craigslist.MIN_SQFT
        ))
        for row in under_min:
            print("  {}  {} sq ft  {}".format(
                row["Posting ID"], row.get("Sq ft") or "", row.get("Address") or ""
            ))
        if "--mark-uninterested" in sys.argv:
            store.update_status([
                {"postingId": row["Posting ID"], "status": "uninterested"}
                for row in under_min
            ])
            print("  -> marked uninterested (--mark-uninterested)")
        else:
            print("  (re-run with --mark-uninterested to mark them uninterested)")

    print("\nDone: {} classified, {} unresolved, {} under the sq ft gate.".format(
        len(changes), len(unresolved), len(under_min)
    ))


if __name__ == "__main__":
    main()
