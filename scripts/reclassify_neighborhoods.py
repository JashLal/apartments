#!/usr/bin/env python3
"""One-off migration: recompute Neighborhood/Tier/Confidence for stored
listings whose classification was geo-derived ("Low (coarse geo)" or
"Medium (label + geo)") after the Tenderloin / Lower Nob Hill / Civic
Center geo-box changes.

Coordinates are not persisted in the store, so they are recovered from:
  1. the live jsonsearch snapshot (lat/lon + poster label per posting), or
  2. the posting's detail page (data-latitude/data-longitude + label),
     for listings that no longer appear in search results.

Only rows whose recomputed value differs are updated, and a before/after
table is printed.
"""

import os
import re
import sys

import pymysql
import pymysql.cursors
from bs4 import BeautifulSoup

import craigslist

AFFECTED_CONFIDENCE = ("Low (coarse geo)", "Medium (label + geo)")


def db_connect():
    return pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        database=os.environ.get("MYSQL_DATABASE", "apartments"),
        user=os.environ.get("MYSQL_USER", "apartments"),
        password=os.environ.get("MYSQL_PASSWORD", "apartments"),
        charset="utf8mb4",
        autocommit=True,
    )


def live_coords():
    """pid -> (lat, lon, cl_label) from a fresh search snapshot."""
    print("Fetching live search snapshot for coordinates...", file=sys.stderr)
    out = {}
    for item in craigslist.fetch_jsonsearch():
        l = craigslist.normalize_search_item(item)
        pid = l["pid"] or craigslist.extract_pid(l)
        if pid and l["lat"] is not None and l["lon"] is not None:
            out[str(pid)] = (l["lat"], l["lon"], l["cl_neighborhood"])
    print(f"  {len(out)} postings with coordinates", file=sys.stderr)
    return out


def detail_coords(url):
    """(lat, lon, cl_label) from a posting's detail page, or None if the
    page is gone or exposes no coordinates."""
    try:
        html = craigslist.fetch_detail_html(url)
    except Exception as e:
        print(f"  detail fetch failed: {e}", file=sys.stderr)
        return None
    lat = lon = None
    m = re.search(r'data-latitude="(-?[\d.]+)"', html)
    if m:
        lat = float(m.group(1))
    m = re.search(r'data-longitude="(-?[\d.]+)"', html)
    if m:
        lon = float(m.group(1))
    if lat is None or lon is None:
        return None
    label = ""
    small = BeautifulSoup(html, "html.parser").select_one(
        "#titletextonly ~ small, .postingtitletext small")
    if small:
        label = small.get_text(strip=True).strip("()").lower()
    return lat, lon, label


def display(row):
    addr = (row["address"] or "").strip()
    if not addr or addr.lower() == "not listed":
        return f"(no address) {row['title'][:40]}"
    return addr


def main():
    conn = db_connect()
    cur = conn.cursor(pymysql.cursors.DictCursor)
    cur.execute(
        "SELECT posting_id, address, title, direct_url, neighborhood, tier, "
        "neighborhood_confidence FROM listings "
        "WHERE neighborhood_confidence IN %s",
        (AFFECTED_CONFIDENCE,),
    )
    rows = cur.fetchall()
    print(f"{len(rows)} geo-derived rows to recheck", file=sys.stderr)

    coords = live_coords()
    changes, unknown = [], []

    for row in rows:
        pid, url = row["posting_id"], row["direct_url"] or ""
        c = coords.get(pid)
        if c is None and url:
            print(f"  {pid} not in search; trying detail page...", file=sys.stderr)
            c = detail_coords(url)
        if c is None:
            unknown.append(row)
            continue
        hood, tier, conf = craigslist.classify_neighborhood(c[2], c[0], c[1])
        if (hood, tier, conf) != (
            row["neighborhood"], row["tier"], row["neighborhood_confidence"]
        ):
            changes.append((row, hood, tier, conf))

    for row, hood, tier, conf in changes:
        cur.execute(
            "UPDATE listings SET neighborhood=%s, tier=%s, "
            "neighborhood_confidence=%s WHERE posting_id=%s",
            (hood, tier, conf, row["posting_id"]),
        )

    # ---- before/after table ----
    print(f"\n{len(changes)} listings reclassified:\n")
    print("| Posting ID | Address | Old neighborhood | New neighborhood |")
    print("|---|---|---|---|")
    for row, hood, tier, conf in sorted(
        changes, key=lambda ch: ch[0]["neighborhood"]
    ):
        old = f"{row['neighborhood']} ({row['tier']})"
        print(f"| {row['posting_id']} | {display(row)} | {old} | {hood} ({tier}) |")

    if unknown:
        print(f"\n{len(unknown)} listings could not be rechecked "
              "(no longer on craigslist, no coordinates available) — left unchanged:")
        for row in unknown:
            print(f"  {row['posting_id']}  {row['neighborhood']} ({row['tier']}): "
                  f"{display(row)}")

    print(f"\nDone: {len(changes)} updated, {len(unknown)} unverifiable, "
          f"{len(rows) - len(changes) - len(unknown)} unchanged.")


if __name__ == "__main__":
    main()
