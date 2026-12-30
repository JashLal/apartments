#!/usr/bin/env python3
"""Address geocoding for Zillow listing ingestion.

Zillow alert emails carry a street address but no coordinates, so
neighborhood/tier classification (craigslist.geo_label) needs a lat/lon
first. This module geocodes normalized street addresses against
Nominatim (OpenStreetMap) and caches every result — successes and
failures — in the MySQL geocode_cache table (created by app.py) so
re-alerts and digests never re-spend quota on the same address.

Nominatim usage policy: a identifying User-Agent, at most 1 request per
second, and minimal payload (addressdetails=0, limit=1). Results are
bounded to San Francisco via a viewbox so lookups can't drift outside
the city. See https://operations.osmfoundation.org/policies/nominatim/.
"""

import re
import threading
import time
from datetime import datetime, timedelta, timezone

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "apartments-dashboard/1.0 (apartment listing ingestion)"
# Bounded to San Francisco: left,top,right,bottom (lon,lat,lon,lat).
SF_VIEWBOX = "-122.51,37.82,-122.35,37.70"
# Keep >= 1 request/sec against Nominatim (policy maximum).
MIN_REQUEST_INTERVAL_SECONDS = 1.1
REQUEST_TIMEOUT_SECONDS = 10
# Back off before the single in-flight retry when a request errors
# (Nominatim throttles bursts with 4xx/5xx responses).
RETRY_BACKOFF_SECONDS = 2.0
# A failed lookup is retried only after this many days; fresh failures
# are cached so a bad address isn't re-geocoded on every sync pass.
FAILED_RETRY_DAYS = 7
STATUS_OK = "ok"
STATUS_FAILED = "failed"

# Trailing unit designator on a parsed street line: "950 Franklin St
# APT 59", "1222 Harrison St #2528", "240 Lombard St Floor 2-ID913",
# "1028 Market St Penthouse 9".
UNIT_RE = re.compile(
    r"[,\s]+(?:#|apt\.?|apartment|unit|ste\.?|suite|fl\.?|floor|penthouse"
    r"|bldg\.?|building|rm\.?|room)\s*[\w-]*\s*$",
    re.IGNORECASE,
)

# Street spellings Zillow mangles that Nominatim needs verbatim
# (token match, case-insensitive).
STREET_FIXES = {
    "ofarrell": "O'Farrell",  # Zillow drops the apostrophe
}


def normalize_address(street):
    """Street line with the unit designator stripped and whitespace collapsed.

    The unit is kept in the stored Address/Title; this form is only the
    geocode query and cache key. Returns '' for unusable input.
    """
    text = str(street or "").strip()
    if not text:
        return ""
    text = UNIT_RE.sub("", text).strip(" ,")
    text = re.sub(r"\s+", " ", text)
    return " ".join(
        STREET_FIXES.get(token.lower(), token) for token in text.split(" ")
    )


def _fetch_json(params):
    """One real Nominatim search (module default; injectable for tests)."""
    import requests

    response = requests.get(
        NOMINATIM_URL,
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()


class Geocoder:
    """Cached, rate-limited address geocoder over a listing store.

    The store supplies the persistent cache (get_geocode/put_geocode on
    ApartmentStore); a store without those methods simply disables
    caching. `fetch_json(params) -> list` is the network transport,
    injectable for tests.
    """

    def __init__(self, store=None, fetch_json=None):
        self.store = store
        self.fetch_json = fetch_json or _fetch_json
        self._cache_supported = (
            self.store is not None
            and callable(getattr(self.store, "get_geocode", None))
            and callable(getattr(self.store, "put_geocode", None))
        )
        self._rate_lock = threading.Lock()
        self._last_request = 0.0

    def geocode(self, street):
        """(lat, lon) for a street line, or None when unresolvable.

        Never raises: network errors and unparseable results are cached
        as failures so the caller (the Zillow sync) can continue with a
        blank neighborhood.
        """
        normalized = normalize_address(street)
        if not normalized:
            return None
        entry = self._cached(normalized)
        if entry is not None:
            if entry.get("status") == STATUS_OK:
                return (entry["lat"], entry["lon"])
            if not self._failure_expired(entry):
                return None  # fresh failure: don't re-fetch
        coords = self._lookup(normalized)
        self._remember(normalized, coords)
        return coords
    # -- cache ------------------------------------------------------------

    def _cached(self, normalized):
        if not self._cache_supported:
            return None
        try:
            return self.store.get_geocode(normalized)
        except Exception:
            return None  # cache trouble must never fail the sync

    def _remember(self, normalized, coords):
        if not self._cache_supported:
            return
        try:
            if coords is None:
                self.store.put_geocode(normalized, None, None, STATUS_FAILED)
            else:
                self.store.put_geocode(normalized, coords[0], coords[1], STATUS_OK)
        except Exception:
            pass

    @staticmethod
    def _failure_expired(entry):
        fetched_at = entry.get("fetched_at")
        if not isinstance(fetched_at, datetime):
            return True  # unknown age: retry rather than cache forever
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        return fetched_at < datetime.now(timezone.utc) - timedelta(
            days=FAILED_RETRY_DAYS
        )

    # -- network ----------------------------------------------------------

    def _lookup(self, normalized):
        """Try the full query, then a trimmed fallback.

        The fallback drops the last token (e.g. a leftover directional
        "1 Henry Adams St N" -> "1 Henry Adams St") and only runs when at
        least a house number + street name would remain.
        """
        result = self._search(normalized)
        if result is not None:
            return result
        parts = normalized.split(" ")
        # Only trim when the fallback keeps at least a house number, street
        # name, and street type ("1 Henry Adams St N" -> "1 Henry Adams St");
        # trimming "1 Nowhere St" to "1 Nowhere" would match junk.
        if len(parts) > 3:
            return self._search(" ".join(parts[:-1]))
        return None

    def _search(self, street):
        """One query against Nominatim, retried once on a transient error."""
        params = {
            "q": "{}, San Francisco, CA".format(street),
            "format": "jsonv2",
            "limit": 1,
            "countrycodes": "us",
            "viewbox": SF_VIEWBOX,
            "bounded": 1,
            "addressdetails": 0,
        }
        for attempt in (1, 2):
            try:
                self._pace()
                results = self.fetch_json(params)
            except Exception:
                if attempt == 1:
                    time.sleep(RETRY_BACKOFF_SECONDS)
                    continue
                return None
            if not isinstance(results, list) or not results:
                return None  # definitive no-match for this query
            try:
                first = results[0]
                return (float(first["lat"]), float(first["lon"]))
            except (KeyError, TypeError, ValueError):
                return None
        return None

    def _pace(self):
        """At most one request per MIN_REQUEST_INTERVAL_SECONDS."""
        with self._rate_lock:
            now = time.monotonic()
            wait = self._last_request + MIN_REQUEST_INTERVAL_SECONDS - now
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()
