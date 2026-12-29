#!/usr/bin/env python3
"""
Craigslist apartment tracker — SF, near (37.7642, -122.4532)

Search: studio or 1BR, max $4,500, min 450 sqft, dogs OK, 4.2 mi radius.

Embedded in the dashboard (docs/plan-networking.md §1.9): CraigslistService
reads the current listings from MySQL, runs the search, fetches detail pages
only for listings whose `detail_parsed` marker is not yet set, merges with
fill_blanks semantics (blanks filled, never overwritten, Notes untouched),
recomputes the computed columns across the full row set, and upserts the
merged rows back into MySQL. Existing Craigslist listings that no longer
appear in the search results are marked Status=unavailable (the one scraper
touch on the otherwise dashboard-owned workflow Status); "uninterested"
rows keep the user's decision. The scraper is driven by an in-app poller
(CRAIGSLIST_POLL_SECONDS) and by POST /api/craigslist/sync; there is no CSV
pipeline and no host cron.

Anything the posting doesn't state is written as "Not listed". Never guessed.
"""

import json
import math
import re
import sys
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

BASE = "https://sfbay.craigslist.org"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
    ),
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://sfbay.craigslist.org/search/apa",
}

LAT, LON, RADIUS_MILES = 37.7642, -122.4532, 4.2
MAX_PRICE = 4500
MIN_SQFT = 450

COLUMNS = [
    "Date added", "Date posted", "Date updated", "New this run (Y/N)", "Posting ID", "Title", "Address",
    "Unit number", "Neighborhood", "Tier", "Neighborhood confidence",
    "Bedrooms", "Bathrooms", "Sq ft", "Base rent", "Total monthly rent", "Extra fees",
    "Deposit", "Availability date", "Lease terms", "Laundry (in-unit / on-site / none)",
    "Pet policy", "Building amenities", "Direct URL", "Possible repost",
    "Scam warning signs", "Missing info", "Notes",
]
PROTECTED = {"Notes"}  # never overwritten, ever
COMPUTED = {"New this run (Y/N)", "Possible repost", "Missing info", "Date added"}

KEYS = {
    "price": ["price", "Price", "Ask", "rent"],
    "bedrooms": ["bedrooms", "Bedrooms", "beds", "Beds"],
    "area": ["area", "Area", "sqft", "Sqft", "size", "Size"],
    "title": ["title", "Name", "PostingTitle", "heading", "Heading"],
    "url": ["url", "PostURL", "PostingURL", "href", "link"],
    "neighborhood": ["neighborhood", "Neighborhood", "location", "Location", "areaName"],
    "date": ["postedDate", "PostedDate", "datePosted", "DatePosted", "date"],
    "lat": ["latitude", "Latitude", "lat", "Lat"],
    "lon": ["longitude", "Longitude", "lon", "Lon"],
    "pid": ["pid", "PID", "PostID", "PostingID", "id"],
}

SEARCH_PARAMS = {
    "max_price": MAX_PRICE,
    "min_bedrooms": 0,
    "max_bedrooms": 1,
    "minSqft": MIN_SQFT,
    "pets_dog": 1,
    "latitude": LAT,          # new-site style params (kept in case the API
    "longitude": LON,         # honors them someday)
    "radius": RADIUS_MILES,
    "postal": "94117",        # legacy API geo params — these actually work
    "search_distance": RADIUS_MILES,
    "availabilityMode": 0,
}

# --------------------------------------------------------------------------
# Basic helpers
# --------------------------------------------------------------------------

def pick(item, *cands):
    for k in cands:
        v = item.get(k)
        if v is not None and v != "":
            return v
    return None


def absolutize(u):
    if not u:
        return ""
    u = str(u)
    if u.startswith("http"):
        return u
    return BASE + (u if u.startswith("/") else "/" + u)


def parse_number(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"[\d,]+", str(v))
    return int(m.group().replace(",", "")) if m else None


def parse_float(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        m = re.search(r"-?\d+\.?\d*", str(v))
        return float(m.group()) if m else None


def to_utc_iso(value):
    """ISO 8601 string -> full UTC ISO timestamp.

    Craigslist offsets lack a colon (e.g. 2026-12-09T16:08:42-0800) and
    Python < 3.11's fromisoformat rejects those, so normalize the offset
    before parsing. Unparseable input is returned as-is (stripped)."""
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    s = s.replace("Z", "+00:00")
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        parsed = datetime.fromisoformat(s)
    except ValueError:
        return str(value).strip()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def parse_datestr(v):
    """Search-API date values -> full UTC ISO timestamps.

    Epoch seconds are converted directly; ISO strings keep their instant
    (normalized to UTC). Legacy date-only strings pass through unchanged so
    existing CSV values are never silently reinterpreted."""
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        try:
            return datetime.fromtimestamp(int(v), tz=timezone.utc).isoformat()
        except (ValueError, OSError, OverflowError):
            return str(v)
    s = str(v)
    if s.isdigit() and len(s) >= 10:
        try:
            return datetime.fromtimestamp(int(s), tz=timezone.utc).isoformat()
        except (ValueError, OSError, OverflowError):
            return s
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    return to_utc_iso(s)


def haversine_miles(lat1, lon1, lat2, lon2):
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# --------------------------------------------------------------------------
# Search (JSON API, pagination + cluster expansion)
# --------------------------------------------------------------------------

# Cluster sub-fetch failures during the most recent fetch_jsonsearch()
# call. _run() consults this to decide whether absence from the search
# results is meaningful: with any cluster unfetched, live postings could
# be missing from the results, so removal marking is skipped for that run.
# (Syncs hold the service lock, so only one fetch runs at a time.)
_cluster_failures = []


def is_cluster(item):
    if "geocluster" in item:
        return True
    u = item.get("url") or item.get("Url") or ""
    return "geocluster=" in str(u)


def extract_postings(data, depth=0):
    postings = []
    if depth > 2:
        return postings
    for item in data if isinstance(data, list) else []:
        if isinstance(item, list):
            postings.extend(extract_postings(item, depth))
            continue
        if not isinstance(item, dict):
            continue
        if "total_pages" in item or "total_count" in item:
            continue
        if is_cluster(item):
            cu = absolutize(pick(item, "url", "Url"))
            if not cu:
                continue
            # cluster sub-queries don't inherit our filters — pass them
            # along so cluster results also obey price/bedrooms/sqft/pets.
            cluster_filters = urlencode({
                "max_price": MAX_PRICE, "min_bedrooms": 0, "max_bedrooms": 1,
                "minSqft": MIN_SQFT, "pets_dog": 1,
            })
            sep = "&" if "?" in cu else "?"
            try:
                resp = requests.get(cu + sep + cluster_filters, headers=HEADERS, timeout=20)
                resp.raise_for_status()
                postings.extend(extract_postings(resp.json(), depth + 1))
            except Exception as e:
                _cluster_failures.append(cu)
                print(f"  (cluster fetch failed: {e})", file=sys.stderr)
            continue
        postings.append(item)
    return postings


def fetch_jsonsearch(limit=None):
    url = BASE + "/jsonsearch/apa"
    _cluster_failures.clear()
    raw, page, max_pages = [], 1, 1
    while page <= max_pages and page <= 12:
        params = dict(SEARCH_PARAMS)
        if page > 1:
            params["page"] = page
        resp = requests.get(url, params=params, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            raise RuntimeError("Unexpected dict response: " + json.dumps(data)[:300])
        for item in data:
            if isinstance(item, dict) and "total_pages" in item:
                try:
                    max_pages = max(max_pages, int(item["total_pages"]))
                except (TypeError, ValueError):
                    pass
        new = extract_postings(data)
        raw.extend(new)
        print(f"  search page {page}: {len(new)} postings", file=sys.stderr)
        if limit and len(raw) >= limit:
            return raw[:limit]
        page += 1
    return raw


def normalize_search_item(item):
    lat = parse_float(pick(item, *KEYS["lat"]))
    lon = parse_float(pick(item, *KEYS["lon"]))
    lat = lat / 1e6 if lat and lat > 1000 else lat
    lon = lon / 1e6 if lon and lon < -1000 else lon

    title = str(pick(item, *KEYS["title"]) or "").replace("&#36;", "$")
    price = parse_number(pick(item, *KEYS["price"]))
    beds = pick(item, *KEYS["bedrooms"])
    area = parse_number(pick(item, *KEYS["area"]))

    # Fallbacks: many landlords state size/beds/price only in the title,
    # e.g. "1BD/1BA | 721 sqft | Sunset District | $4,543". Only parsed when
    # explicitly stated — never guessed.
    if price is None:
        m = re.match(r"\$([\d,]+)", title)
        if m:
            price = int(m.group(1).replace(",", ""))
    if area is None:
        m = re.search(r"(\d{3,5})\s*(?:sq\.?\s?ft|ft\s*[2\u00b2]|ft2|sf)\b", title, re.I)
        if m:
            area = int(m.group(1).replace(",", ""))
    if beds is None or beds == "":
        if re.search(r"\bstudio\b", title, re.I):
            beds = 0
        else:
            m = re.search(r"(\d)\s*(?:br|bd|bed)\b", title, re.I)
            if m:
                beds = int(m.group(1))
    baths = None
    m = re.search(r"(\d(?:\.\d)?)\s*(?:ba|bath)\b", title, re.I)
    if m:
        baths = m.group(1)

    return {
        "title": title,
        "price": price,
        "bedrooms": beds,
        "bathrooms": baths,
        "area": area,
        "cl_neighborhood": (pick(item, *KEYS["neighborhood"]) or "").strip().lower(),
        "url": absolutize(pick(item, *KEYS["url"])),
        "date": parse_datestr(pick(item, *KEYS["date"])),
        "lat": lat,
        "lon": lon,
        "pid": (str(p) if (p := pick(item, *KEYS["pid"])) is not None else None),
    }


def extract_pid(row):
    """Numeric posting ID from the URL (e.g. .../apa/d/1234567890.html)."""
    url = row.get("Direct URL") or row.get("url") or ""
    m = re.search(r"(\d{9,})\.html", url)
    if m:
        return m.group(1)
    m = re.search(r"/([0-9a-zA-Z]{8,})\.html", url)
    return m.group(1) if m else None


# --------------------------------------------------------------------------
# Neighborhood tiers
# --------------------------------------------------------------------------

# Poster-labeled neighborhoods (craigslist labels, lowercased)
LABEL_MAP = {
    # Tier 1
    "duboce triangle": ("Tier 1", "Duboce Triangle"),
    "lower haight": ("Tier 1", "Lower Haight"),
    "castro / upper market": ("Tier 1", "Castro/Eureka Valley"),
    "castro": ("Tier 1", "Castro/Eureka Valley"),
    "eureka valley": ("Tier 1", "Castro/Eureka Valley"),
    "mission dolores": ("Tier 1", "Mission Dolores"),
    "dolores heights": ("Tier 1", "Mission Dolores"),
    "hayes valley": ("Tier 1", "Hayes Valley"),
    "corona heights": ("Tier 1", "Corona Heights/Buena Vista"),
    "buena vista": ("Tier 1", "Corona Heights/Buena Vista"),
    "buena vista park": ("Tier 1", "Corona Heights/Buena Vista"),
    # Tier 2
    "nopa": ("Tier 2", "NOPA/Alamo Square"),
    "north of panhandle": ("Tier 2", "NOPA/Alamo Square"),
    "alamo square": ("Tier 2", "NOPA/Alamo Square"),
    "cole valley": ("Tier 2", "Cole Valley/Parnassus"),
    "parnassus": ("Tier 2", "Cole Valley/Parnassus"),
    "haight ashbury": ("Tier 2", "Haight-Ashbury"),
    "haight-ashbury": ("Tier 2", "Haight-Ashbury"),
    "japantown": ("Tier 2", "Japantown/Western Addition"),
    "western addition": ("Tier 2", "Japantown/Western Addition"),
    "fillmore": ("Tier 2", "Japantown/Western Addition"),
    "cathedral hill": ("Tier 2", "Japantown/Western Addition"),
    "anza vista": ("Tier 2", "Japantown/Western Addition"),
    # Tier 3
    "inner sunset": ("Tier 3", "Inner Sunset"),
    "inner richmond": ("Tier 3", "Inner Richmond/Lone Mountain"),
    "lone mountain": ("Tier 3", "Inner Richmond/Lone Mountain"),
    "nob hill": ("Tier 3", "Nob Hill"),
    "lower pacific heights": ("Tier 3", "Lower Pacific Heights"),
    "lower pac hts": ("Tier 3", "Lower Pacific Heights"),
    # Tier 4
    "mission": ("Tier 4", "Mission"),
    "noe valley": ("Tier 4", "Noe Valley"),
    "civic center": ("Tier 4", "Civic Center"),
    # Excluded (poster-labeled, unambiguous)
    "tenderloin": ("Excluded", "Tenderloin"),
    "presidio": ("Excluded", "Presidio"),
    "mission bay": ("Excluded", "Mission Bay"),
    "financial district": ("Excluded", "FiDi"),
    "dogpatch": ("Excluded", "Dogpatch"),
}

# Labels needing a geo cross-check before assigning a tier
AMBIGUOUS_LABELS = {"lower nob hill", "soma", "south of market", "soma / south beach"}

# Coarse lat/lon boxes, checked in order. (name, tier, lat_min, lat_max, lon_min, lon_max)
GEO_BOXES = [
    # Excluded
    ("East SoMa (east of 7th)", "Excluded", 37.7690, 37.7790, -122.4118, -122.3980),
    ("Presidio", "Excluded", 37.7920, 37.8150, -122.4900, -122.4400),
    ("Mission Bay", "Excluded", 37.7660, 37.7760, -122.4000, -122.3860),
    ("FiDi", "Excluded", 37.7880, 37.7960, -122.4060, -122.3900),
    ("Dogpatch", "Excluded", 37.7570, 37.7665, -122.4000, -122.3860),
    # Tier 1
    ("Duboce Triangle", "Tier 1", 37.7695, 37.7745, -122.4330, -122.4240),
    ("Lower Haight", "Tier 1", 37.7700, 37.7780, -122.4340, -122.4200),
    ("Hayes Valley", "Tier 1", 37.7740, 37.7790, -122.4300, -122.4195),
    ("Corona Heights/Buena Vista", "Tier 1", 37.7600, 37.7720, -122.4430, -122.4300),
    ("Castro/Eureka Valley", "Tier 1", 37.7580, 37.7690, -122.4410, -122.4270),
    ("Mission Dolores", "Tier 1", 37.7580, 37.7690, -122.4270, -122.4160),
    # Tier 2
    ("NOPA/Alamo Square", "Tier 2", 37.7775, 37.7860, -122.4430, -122.4290),
    ("Cole Valley/Parnassus", "Tier 2", 37.7620, 37.7750, -122.4580, -122.4410),
    ("Haight-Ashbury", "Tier 2", 37.7690, 37.7775, -122.4580, -122.4340),
    ("Japantown/Western Addition", "Tier 2", 37.7750, 37.7880, -122.4470, -122.4290),
    # Tier 3
    ("Inner Sunset", "Tier 3", 37.7560, 37.7770, -122.4780, -122.4560),
    ("Inner Richmond/Lone Mountain", "Tier 3", 37.7760, 37.7870, -122.4780, -122.4540),
    ("Lower Nob Hill (Geary to California)", "Tier 3", 37.7840, 37.7910, -122.4230, -122.4110),
    ("Nob Hill", "Tier 3", 37.7910, 37.7950, -122.4230, -122.4110),
    ("Lower Pacific Heights", "Tier 3", 37.7860, 37.7950, -122.4430, -122.4230),
    # Tier 4
    ("Mission", "Tier 4", 37.7480, 37.7660, -122.4280, -122.4040),
    ("Civic Center (near City Hall/Van Ness)", "Tier 4", 37.7765, 37.7840, -122.4230, -122.4120),
    ("Noe Valley", "Tier 4", 37.7430, 37.7560, -122.4380, -122.4200),
    ("West SoMa (west of 7th)", "Tier 4", 37.7690, 37.7790, -122.4230, -122.4118),
]


def region_code(url):
    """Craigslist sub-region from the URL, e.g. 'sfc' = San Francisco city."""
    m = re.search(r"craigslist\.org/([a-z]{3})/", url or "")
    return m.group(1) if m else None


def passes_geo(l):
    """Hard client-side gate: within RADIUS of the center AND in SF city.
    Returns (ok, reason)."""
    lat, lon, label, url = l["lat"], l["lon"], l["cl_neighborhood"], l["url"]
    if lat is not None and lon is not None:
        if haversine_miles(LAT, LON, lat, lon) > RADIUS_MILES:
            return False, "outside 4.2 mi radius"
        if label in CITY_EXCLUDED:
            return False, f"{CITY_EXCLUDED[label]} (not SF)"
        if not (37.70 <= lat <= 37.82 and -122.51 <= lon <= -122.35):
            return False, "outside SF"
        return True, ""
    # No coordinates: only trust it if posted in the SF sub-region AND
    # labeled with a known SF neighborhood.
    if region_code(url) == "sfc" and label in LABEL_MAP:
        return True, ""
    return False, "location unverifiable (no coords, unknown area)"


def market_lat(lon):
    """Approximate latitude of Market Street at a given longitude (it runs diagonally)."""
    return 37.774 + (lon + 122.4226) * 0.585


# Tenderloin: the downtown grid is rotated, so a flat lat/lon box over-
# and under-covers it. Street-aligned quadrilateral, edges inclusive:
# south = Geary, north = Turk, west = Larkin, east = Mason.
#   SW 37°46'56.6"N 122°25'02.5"W   SE 37°47'00.5"N 122°24'33.0"W
#   NE 37°47'13.9"N 122°24'35.7"W   NW 37°47'09.9"N 122°25'05.2"W
TENDERLOIN_POLY = [
    (37.7823889, -122.4173611),  # SW: Geary & Larkin
    (37.7834722, -122.4091667),  # SE: Geary & Mason
    (37.7871944, -122.4099167),  # NE: Turk & Mason
    (37.7860833, -122.4181111),  # NW: Turk & Larkin
]


def point_in_polygon(lat, lon, poly):
    """True if (lat, lon) is inside poly or exactly on its edge
    (ray casting with an inclusive boundary test)."""
    inside = False
    n = len(poly)
    for i in range(n):
        la1, lo1 = poly[i]
        la2, lo2 = poly[(i + 1) % n]
        cross = (lo2 - lo1) * (lat - la1) - (la2 - la1) * (lon - lo1)
        if (abs(cross) < 1e-9
                and min(lo1, lo2) <= lon <= max(lo1, lo2)
                and min(la1, la2) <= lat <= max(la1, la2)):
            return True  # on a boundary edge
        if (lo1 > lon) != (lo2 > lon):
            lat_at = la1 + (lon - lo1) * (la2 - la1) / (lo2 - lo1)
            if lat < lat_at:
                inside = not inside
    return inside


def geo_label(lat, lon):
    """Coarse rectangle lookup. Returns (name, tier, confidence) or None."""
    if lat is None or lon is None:
        return None
    # outside SF entirely
    if lat < 37.70 or lat > 37.82 or lon < -122.51 or lon > -122.35:
        return ("Outside SF", "Excluded", "Medium (geo)")
    # SoMa zone: between Market (diagonal) and Bryant, Van Ness to ~3rd.
    # Checked BEFORE the tier boxes so points just south of Market don't
    # fall into Duboce Triangle / Hayes Valley rectangles.
    if -122.4230 <= lon <= -122.3980 and 37.7685 <= lat <= market_lat(lon):
        if lon <= -122.4114:  # west of 7th St
            return ("West SoMa (west of 7th)", "Tier 4", "Low (coarse geo)")
        return ("East SoMa (east of 7th)", "Excluded", "Low (coarse geo)")
    # Tenderloin polygon (street-aligned) — replaces its old flat-box slot
    if point_in_polygon(lat, lon, TENDERLOIN_POLY):
        return ("Tenderloin (Geary to Turk, Larkin to Mason)", "Excluded", "Low (coarse geo)")
    for name, tier, la, lb, oa, ob in GEO_BOXES:
        if la <= lat <= lb and oa <= lon <= ob:
            return (name, tier, "Low (coarse geo)")
    return None


# Non-SF cities that can show up inside the search radius
CITY_EXCLUDED = {
    "daly city": "Daly City", "brisbane": "Brisbane", "colma": "Colma",
    "south san francisco": "South San Francisco", "san bruno": "San Bruno",
    "oakland": "Oakland", "emeryville": "Emeryville", "berkeley": "Berkeley",
    "alameda": "Alameda", "sausalito": "Sausalito",
    "marin": "Marin County", "treasure island": "Treasure Island (outside core SF)",
}


def classify_neighborhood(cl_label, lat, lon):
    """Returns (neighborhood, tier, confidence). Never guesses."""
    g = geo_label(lat, lon)

    if cl_label in CITY_EXCLUDED:
        return (CITY_EXCLUDED[cl_label], "Excluded", "High (poster-labeled)")

    if cl_label in AMBIGUOUS_LABELS and g:
        # cross-check ambiguous labels against geo box
        if cl_label == "lower nob hill":
            if g[1] == "Excluded":  # south of Geary, inside TL box = Tenderloin per your rules
                return ("Tenderloin", "Excluded", "Medium (label + geo)")
            return ("Lower Nob Hill (Geary to California)", g[1], "Medium (label + geo)")
        # soma variants
        if g[0].startswith("West SoMa"):
            return ("West SoMa", "Tier 4", "Medium (label + geo)")
        if g[1] == "Excluded":
            return (g[0], "Excluded", "Medium (label + geo)")
        return ("Unranked", "Unranked", "Low (label + geo)")
    if cl_label in LABEL_MAP:
        tier, name = LABEL_MAP[cl_label]
        return (name, tier, "High (poster-labeled)")
    if g:
        return g
    if cl_label:
        return (cl_label.title(), "Unranked", "Low (unmapped poster label)")
    return ("Not listed", "Unranked", "Low (no location)")


# --------------------------------------------------------------------------
# Detail page fetching / parsing
# --------------------------------------------------------------------------

def fetch_detail_html(url):
    """Fetch one posting page. No HTML cache anymore: the store's
    detail_parsed marker decides whether a page is fetched at all, and
    fill_blanks never overwrites, so each detail page is effectively parsed
    once per listing ever (same outcome as the old pid-keyed cache)."""
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    time.sleep(1.2)  # be polite
    return resp.text


def attr_spans(soup):
    out = []
    # old pages use <p class="attrgroup">, new pages <div class="attrgroup">
    for group in soup.select("p.attrgroup, div.attrgroup"):
        for span in group.find_all("span"):
            txt = " ".join(span.get_text(" ", strip=True).split())
            if txt:
                out.append(txt)
    return out


def parse_detail(html, base_rent):
    """Extract structured fields from a posting page. Only reports what's stated."""
    soup = BeautifulSoup(html, "html.parser")
    d = {}

    # numeric post id
    m = re.search(r"post id[^0-9]*(\d{6,})", html, re.I)
    d["post_id"] = m.group(1) if m else None

    # address (only shown when the poster used a real address)
    addr = soup.select_one("div.mapaddress")
    d["address"] = " ".join(addr.get_text(" ", strip=True).split()) if addr else "Not listed"

    # neighborhood label from the title line, e.g. "(hayes valley)"
    small = soup.select_one("#titletextonly ~ small, .postingtitletext small")
    if small:
        d["cl_neighborhood"] = small.get_text(strip=True).strip("()").lower()

    # title
    t = soup.select_one("#titletextonly")
    d["title"] = t.get_text(strip=True) if t else None

    # price (may refine the search-page price)
    p = soup.select_one(".postingtitletext .price, .price")
    if p:
        d["price"] = parse_number(p.get_text(strip=True))

    # attributes
    attrs = attr_spans(soup)
    d["_attrs"] = attrs

    # posted/updated timestamps: the page shows "N days ago" but the posting
    # info block carries real ISO timestamps, e.g.
    #   <p class="postinginfo reveal">updated: <time ... datetime="2026-12-22T10:00:54-0800">
    # Both are normalized to UTC; "updated:" is only present when the poster
    # has edited/renewed the listing.
    for p_el in soup.select("p.postinginfo"):
        label = p_el.get_text(" ", strip=True).lower()
        t_el = p_el.find("time", attrs={"datetime": True})
        if t_el is None:
            continue
        if label.startswith("posted:"):
            d["date_posted"] = to_utc_iso(t_el.get("datetime"))
        elif label.startswith("updated:"):
            d["date_updated"] = to_utc_iso(t_el.get("datetime"))
    if not d.get("date_posted"):
        t_el = soup.select_one("time[datetime]")
        if t_el:
            d["date_posted"] = to_utc_iso(t_el.get("datetime"))

    # bedrooms / sqft from the housing line, e.g. "1BR / 1Ba apartment" "600 ft2".
    # New-site pages render the unit as "479ft 2" (space before the 2).
    housing = " ".join(attrs)
    m = re.search(r"(\d+)\s*br", housing, re.I)
    if m:
        d["bedrooms"] = int(m.group(1))
    elif re.search(r"\bstudio\b", housing, re.I):
        d["bedrooms"] = 0
    m = re.search(r"(\d+(?:\.\d+)?)\s*ba\b", housing, re.I)
    if m:
        d["bathrooms"] = m.group(1)
    m = re.search(r"(\d[\d,]*)\s*(?:ft\s*[2\u00b2]|ft2|sq\.?\s?ft|square feet)", housing, re.I)
    if m:
        d["area"] = int(m.group(1).replace(",", ""))

    # laundry
    laun = " ".join(a for a in attrs if "laundry" in a.lower() or re.search(r"\bw/d\b", a, re.I))
    low = laun.lower()
    if "in unit" in low or re.search(r"w/d in unit", low):
        d["laundry"] = "in-unit"
    elif "hookup" in low:
        d["laundry"] = "hookups (stated)"
    elif "in bldg" in low or "on site" in low:
        d["laundry"] = "on-site"
    elif "no laundry" in low:
        d["laundry"] = "none"
    else:
        d["laundry"] = "Not listed"

    # pets
    pets = []
    if any("dogs are ok" in a.lower() for a in attrs):
        pets.append("Dogs OK")
    if any("cats are ok" in a.lower() for a in attrs):
        pets.append("Cats OK")
    d["pet_policy"] = "; ".join(pets) if pets else "Dogs OK (search filter)"

    # deposit
    m = re.search(r"deposit[^0-9$]*(\$?[\d,]+)", " ".join(attrs), re.I)
    if m:
        d["deposit"] = "$" + m.group(1).lstrip("$").replace(",", "")

    # availability
    av = next((a for a in attrs if re.search(r"\bavailable\b", a, re.I)), None)
    if av:
        d["availability"] = re.sub(r"^available( on)?\s*", "", av, flags=re.I).strip() or av

    # amenities: remaining attribute values that aren't core fields
    skip_pat = re.compile(
        r"(br\b|ba\b|ft2|ft²|laundry|deposit|available|dogs are|cats are|apartment$|"
        r"condo$|townhouse$|house$|room$)", re.I)
    amen = []
    for a in attrs:
        if skip_pat.search(a):
            continue
        amen.append(a)
    d["amenities"] = "; ".join(dict.fromkeys(amen)) if amen else "Not listed"

    # body text
    body_el = soup.select_one("#postingbody")
    body = " ".join(body_el.get_text(" ", strip=True).split()) if body_el else ""
    body = re.sub(r"QR Code Link to This Post", "", body).strip()
    d["_body"] = body

    # laundry fallback: stated in the posting text (e.g. "Community Laundry Room")
    if d["laundry"] == "Not listed" and body:
        lowb = body.lower()
        if re.search(r"\bin[- ]unit\s+(?:washer|laundry)", lowb) or \
                re.search(r"(?:washer|laundry)[^.]{0,30}\bin[- ]unit\b", lowb):
            d["laundry"] = "in-unit (per posting text)"
        elif re.search(r"\blaundry\s+(room|facility|facilities|on[- ]site)", lowb) or \
                re.search(r"\blaundry\s+in\s+(the\s+)?(building|bldg)", lowb):
            d["laundry"] = "on-site (per posting text)"

    # availability (fallback: stated in body)
    if "availability" not in d:
        m = re.search(r"available[:\s]+((?:now|immediately|[a-z]+ \d{1,2}(?:st|nd|rd|th)?,? ?\d{0,4}|[\d/]+))",
                      body, re.I)
        if m:
            d["availability"] = m.group(1)

    # lease terms (only when explicitly stated)
    m = re.search(r"(\d{1,2})\s*[- ]?month(?:ly)?\s*(?:lease|minimum|term)", body, re.I)
    if m:
        d["lease_terms"] = f"{m.group(1)}-month lease"
    elif re.search(r"month[- ]to[- ]month", body, re.I):
        d["lease_terms"] = "month-to-month"
    else:
        d["lease_terms"] = "Not listed"

    # unit number: "#4", "unit B", "apt 3" -- must be explicitly stated.
    # Word-boundary + uppercase-letter rules prevent "Community" -> "y" bugs.
    unit_pat = (r"\b(?:[Aa][Pp][Tt]|[Aa]partment|[Uu]nit)\b\.?\s*#?\s*(?:no\.?\s*)?"
                r"(\d[\w-]*|[A-Z](?=\b))")
    m = re.search(unit_pat, d["address"])
    if m:
        d["unit"] = m.group(1)
    else:
        m = re.search(unit_pat, body)
        d["unit"] = m.group(1) if m else "Not listed"

    # deposit fallback from body
    if "deposit" not in d:
        m = re.search(r"deposit(?:\s+(?:is|of))?\s*:?\s*\$?([\d,]+)", body, re.I)
        if m:
            d["deposit"] = "$" + m.group(1)

    # extra fees (only explicit monthly fees)
    fees = []
    m = re.search(r"pet\s*rent[^0-9$]*\$?([\d,]+)", body, re.I)
    if m:
        fees.append(f"pet rent ${m.group(1)}/mo")
    m = re.search(r"parking[^0-9$]*\$?([\d,]+)\s*(?:/|per\s*)?mo", body, re.I)
    if m:
        fees.append(f"parking ${m.group(1)}/mo")
    m = re.search(r"utilit(?:y|ies) (?:fee|charge)[^0-9$]*\$?([\d,]+)", body, re.I)
    if m:
        fees.append(f"utilities ${m.group(1)}/mo")
    d["extra_fees"] = "; ".join(fees) if fees else "Not listed"

    # scam warning signs (heuristics, reported as such)
    flags = []
    rent = d.get("price") or base_rent
    area = d.get("area")
    if rent and area and rent / area < 1.8:
        flags.append("rent unusually low for sqft")
    lowbody = body.lower()
    if re.search(r"\bzelle\b|cash\s?app|venmo|wire transfer|western union", lowbody):
        flags.append("requests off-platform payment")
    if "no credit check" in lowbody:
        flags.append("no credit check")
    if re.search(r"deposit.{0,40}(before|without).{0,20}(viewing|seeing)", lowbody):
        flags.append("deposit before viewing")
    d["scam_flags"] = "; ".join(flags) if flags else "None apparent"

    return d


# --------------------------------------------------------------------------
# Service (store-backed, mirrors the Gmail/Zillow pollers)
# --------------------------------------------------------------------------

class CraigslistError(RuntimeError):
    """A scrape could not be completed (network or parse failure)."""


class SyncInProgressError(RuntimeError):
    """A sync is already running; full runs with new detail pages take minutes."""


def _utc_now_isoformat():
    return datetime.now(timezone.utc).isoformat()


class CraigslistService:
    """Dashboard-level Craigslist scraping for the HTTP handler and poller."""

    def __init__(self, store, poll_seconds=None, fetch_search=None, fetch_detail=None):
        self.store = store
        self.poll_seconds = poll_seconds
        # Injectable for tests; the defaults hit the real Craigslist API.
        self._fetch_search = fetch_search or fetch_jsonsearch
        self._fetch_detail = fetch_detail or fetch_detail_html
        self._lock = threading.Lock()
        self._sync_status = {
            "lastRunAt": None,
            "lastInserted": 0,
            "lastUpdated": 0,
            "lastNewThisRun": 0,
            "lastMarkedUnavailable": 0,
            "lastError": None,
        }

    def status_payload(self):
        return {
            "ok": True,
            "pollSeconds": self.poll_seconds,
            **self._sync_status,
        }

    def sync(self):
        """One full scrape; returns a summary dict. Idempotent."""
        if not self._lock.acquire(blocking=False):
            raise SyncInProgressError(
                "A Craigslist sync is already in progress; check "
                "GET /api/craigslist/status."
            )
        try:
            result = self._run()
            self._sync_status.update({
                "lastRunAt": _utc_now_isoformat(),
                "lastInserted": result["inserted"],
                "lastUpdated": result["updated"],
                "lastNewThisRun": result["newThisRun"],
                "lastMarkedUnavailable": result["markedUnavailable"],
                "lastError": None,
            })
            return result
        except Exception as error:
            self._sync_status["lastError"] = str(error)
            raise
        finally:
            self._lock.release()

    def _run(self):
        rows = self.store.listing_rows()
        by_pid = {r.get("Posting ID"): r for r in rows if r.get("Posting ID")}

        print("Craigslist sync: fetching search results...", file=sys.stderr)
        raw = self._fetch_search()
        listings = [normalize_search_item(i) for i in raw]
        print(f"Craigslist sync: {len(listings)} listings from search", file=sys.stderr)

        new_rows, updated, skipped = [], 0, 0
        # Every posting ID present in this run's search results, recorded
        # BEFORE any filtering: a stored listing that fails this run's
        # geo/criteria re-checks is still live on Craigslist and must not
        # be flagged as removed below.
        seen_pids = set()
        for i, l in enumerate(listings):
            for key in (l["pid"], extract_pid(l),
                        "url:" + l["url"] if l["url"] else None):
                if key:
                    seen_pids.add(key)
            # Enforce geo constraints exactly: within 4.2 mi of the center AND
            # in SF city. Anything else is skipped entirely.
            ok, why = passes_geo(l)
            if not ok:
                skipped += 1
                print(f"  [{i}] skipped ({why}): {l['title'][:50]}", file=sys.stderr)
                continue

            pid = l["pid"] or extract_pid(l) or f"url:{l['url']}"

            # Detail pages: fetch only when this listing has never been
            # parsed (the store's detail_parsed marker replaces cl_cache).
            detail = {}
            if l["url"] and not by_pid.get(pid, {}).get("_detail_parsed"):
                try:
                    html = self._fetch_detail(l["url"])
                    detail = parse_detail(html, l["price"])
                    if detail.get("post_id"):
                        pid = detail["post_id"]
                        seen_pids.add(pid)
                except Exception as e:
                    print(f"  [{i}] detail fetch failed: {e}", file=sys.stderr)

            # neighborhood
            label = detail.get("cl_neighborhood") or l["cl_neighborhood"]
            hood, tier, conf = classify_neighborhood(label, l["lat"], l["lon"])

            # core numbers (detail page wins when it states them)
            price = detail.get("price") or l["price"] or 0
            area = detail.get("area") or l["area"]
            beds = detail.get("bedrooms", l["bedrooms"])
            if beds is None:
                beds = 0 if re.search(r"studio", l["title"], re.I) else None

            # hard re-check of criteria (cluster/API data can be inconsistent)
            beds_i = beds if isinstance(beds, int) else None
            if beds_i is None and isinstance(l["bedrooms"], int):
                beds_i = l["bedrooms"]
            if (price and price > MAX_PRICE) or (beds_i is not None and beds_i > 1) \
                    or (area is not None and area < MIN_SQFT):
                skipped += 1
                print(f"  [{i}] skipped (fails criteria: "
                      f"price={price}, beds={beds_i}, sqft={area}): {l['title'][:40]}",
                      file=sys.stderr)
                continue

            date_posted = detail.get("date_posted") or l["date"] or "Not listed"
            newdata = {
                "Title": detail.get("title") or l["title"],
                "Address": detail.get("address", "Not listed"),
                "Unit number": detail.get("unit", "Not listed"),
                "Neighborhood": hood,
                "Tier": tier,
                "Neighborhood confidence": conf,
                "Bedrooms": beds if beds is not None else "Not listed",
                "Bathrooms": detail.get("bathrooms") or l["bathrooms"] or "Not listed",
                "Sq ft": area if area else "Not listed",
                "Base rent": f"${price}" if price else "Not listed",
                "Total monthly rent": f"${price}" if price else "Not listed",
                "Extra fees": detail.get("extra_fees", "Not listed"),
                "Deposit": detail.get("deposit", "Not listed"),
                "Date posted": date_posted,
                # Craigslist only shows an "updated:" timestamp when the poster
                # has edited the listing; otherwise default to the posted date
                # (the date the post was added).
                "Date updated": detail.get("date_updated") or date_posted,
                "Availability date": detail.get("availability", "Not listed"),
                "Lease terms": detail.get("lease_terms", "Not listed"),
                "Laundry (in-unit / on-site / none)": detail.get("laundry", "Not listed"),
                "Pet policy": detail.get("pet_policy", "Dogs OK (search filter)"),
                "Building amenities": detail.get("amenities", "Not listed"),
                "Direct URL": l["url"],
                "Scam warning signs": detail.get("scam_flags", "Not checked (no details)"),
            }

            if pid in by_pid:
                ch = fill_blanks(by_pid[pid], newdata)
                if ch:
                    updated += 1
                    print(f"  [{i}] filled blanks in PID {pid}: {', '.join(ch)}",
                          file=sys.stderr)
                if detail:
                    by_pid[pid]["_detail_parsed"] = _utc_now_isoformat()
            else:
                row = {c: "" for c in COLUMNS}
                row["Date added"] = _utc_now_isoformat()
                row["New this run (Y/N)"] = "Y"
                row["Posting ID"] = pid
                for col, val in newdata.items():
                    row[col] = str(val)
                # No posted date from Craigslist either: default Date updated
                # to the date the post was added to the dashboard.
                if blankish(row.get("Date updated")):
                    row["Date updated"] = row["Date added"]
                if detail:
                    row["_detail_parsed"] = _utc_now_isoformat()
                rows.append(row)
                by_pid[pid] = row
                new_rows.append(row)
                print(f"  [{i}] new: PID {pid} — {row['Title'][:60]}", file=sys.stderr)

        # New this run: Y only for rows added this run
        new_ids = {r["Posting ID"] for r in new_rows}
        for r in rows:
            r["New this run (Y/N)"] = "Y" if r.get("Posting ID") in new_ids else "N"

        # Repost detection: same address + unit + rent
        groups = {}
        for r in rows:
            key = (
                (r.get("Address") or "").strip().lower(),
                (r.get("Unit number") or "").strip().lower(),
                (r.get("Base rent") or "").strip(),
            )
            if key[0] and key[0] != "not listed" and key[0] != "not checked (no details)":
                groups.setdefault(key, []).append(r.get("Posting ID"))
        for r in rows:
            key = (
                (r.get("Address") or "").strip().lower(),
                (r.get("Unit number") or "").strip().lower(),
                (r.get("Base rent") or "").strip(),
            )
            pids = groups.get(key, [])
            others = [p for p in pids if p != r.get("Posting ID")]
            r["Possible repost"] = (
                f"Y — same address/unit/rent as PID {', '.join(others)}" if others else "N"
            )

        # Missing info
        for r in rows:
            missing = [
                c for c in ["Address", "Unit number", "Sq ft", "Deposit", "Availability date",
                            "Lease terms", "Laundry (in-unit / on-site / none)", "Extra fees"]
                if blankish(r.get(c))
            ]
            r["Missing info"] = ", ".join(missing) if missing else "None"

        # Upsert the merged full row set back into MySQL (workflow Status is
        # owned by the dashboard and preserved by bulk_upsert).
        result = {"inserted": 0, "updated": 0}
        if rows:
            result = self.store.bulk_upsert(rows)

        # Removed listings: craigslist-sourced rows absent from this run's
        # search results are gone from Craigslist — mark them unavailable
        # via the store (the upsert itself can't touch workflow Status).
        # Skipped entirely when any cluster fetch failed, since the results
        # may then be missing live postings.
        removed = []
        if not _cluster_failures:
            removed = [
                r["Posting ID"] for r in rows
                if r.get("Posting ID") and r["Posting ID"] not in seen_pids
                and str(r.get("Source") or "").strip().lower() != "zillow"
            ]
        if removed:
            marked_unavailable = self.store.mark_unavailable(removed)
            for pid in removed:
                print(f"  removed from Craigslist, marked unavailable: {pid}",
                      file=sys.stderr)
        else:
            marked_unavailable = 0

        summary = {
            "ok": True,
            "inserted": result["inserted"],
            "updated": result["updated"],
            "newThisRun": len(new_rows),
            "skipped": skipped,
            "markedUnavailable": marked_unavailable,
            "total": len(rows),
        }
        print(
            f"Craigslist sync done: {summary['inserted']} inserted, "
            f"{summary['updated']} existing, {summary['newThisRun']} new this run, "
            f"{skipped} skipped, {marked_unavailable} marked unavailable",
            file=sys.stderr,
        )
        return summary

def blankish(v):
    return v is None or str(v).strip() in ("", "Not listed")


DATE_COLUMNS = {"Date added", "Date posted", "Date updated"}
DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}$")


def is_full_timestamp(v):
    return bool(re.match(r"\d{4}-\d{2}-\d{2}T", str(v or "")))


def fill_blanks(old, new):
    """Fill blank/'Not listed' cells of old row from new data. Never overwrites,
    with one deliberate exception: a legacy date-only Date added/Date
    posted/Date updated value is upgraded to the full UTC timestamp for the
    same listing. Full timestamps are never re-upgraded, so this converges
    after one pass."""
    changed = []
    for col, val in new.items():
        if col in PROTECTED or col in COMPUTED or col.startswith("_"):
            continue
        if (
            col in DATE_COLUMNS
            and not blankish(old.get(col))
            and is_full_timestamp(val)
            and DATE_ONLY_RE.fullmatch(str(old.get(col) or ""))
        ):
            old[col] = str(val)
            changed.append(col)
            continue
        if blankish(old.get(col)) and not blankish(val):
            old[col] = str(val)
            changed.append(col)
    return changed

