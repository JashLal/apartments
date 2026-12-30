#!/usr/bin/env python3
"""Zillow rental-alert ingestion for the apartment dashboard.

Parses rental-alert emails from any sender on Zillow's mail domain,
@mail.zillow.com (instant updates and multi-listing digests; see
docs/zillow.md for the template research) into dashboard listing rows,
and provides a sync service that polls Gmail for unprocessed alerts and
upserts them into MySQL with source='zillow'.

The service reuses the outreach poller's privacy-safe primitives: searches
return message ids only, and no content is fetched for ids already
processed. Processed alert ids are recorded in a dedicated zillow_seen
table — separate from the outreach poller's email_seen table, which also
marks Zillow alerts seen (as unmatchable) and would otherwise suppress
their ingestion.
"""

import hashlib
import re
import sys
from urllib.parse import parse_qs, urlsplit

import craigslist
import gmail
from gmail import extract_body, get_header, parse_internal_date

# Any address on Zillow's mail domain is an alert feed (instant updates,
# saved-search digests, price-change alerts, ...), so match the domain.
ZILLOW_FROM_DOMAIN = "@mail.zillow.com"
# Bounded search window: the seen-ids table already makes re-running over the
# window idempotent, so the window only needs to cover "the dashboard was
# offline for a while" cases.
ZILLOW_SEARCH_QUERY = "from:@mail.zillow.com newer_than:30d"
# Width of zillow_seen.posting_id; a digest's joined ids are capped to it.
ZILLOW_SEEN_POSTING_ID_MAX = 128
# Cap the number of messages fetched per pass so one pass stays well inside
# Gmail's per-minute quota; the remainder is picked up on the next pass.
MAX_CANDIDATES_PER_SYNC = 50
ZILLOW_SOURCE = "zillow"
# Neighborhood classification of a geocoded address reuses the Craigslist
# geo boxes, but carries its own confidence string so Zillow rows are
# distinguishable from scraper-classified rows.
GEOCODE_CONFIDENCE = "Medium (address geocode)"

# Price line: "$4,300/mo" or "$4,341/mo | Total monthly price".
PRICE_LINE_RE = re.compile(
    r"^\$\s*(?P<price>[\d,]+(?:\.\d+)?)\s*/mo"
    r"(?:\s*\|\s*(?P<marker>.*?))?\s*$",
    re.MULTILINE,
)
# "View this listing -" followed by the (redirect) URL on the same or next line.
VIEW_LINK_RE = re.compile(
    r"View this listing\s*-?\s*\n?(?P<url>https?://\S+)", re.IGNORECASE
)
BEDS_RE = re.compile(r"^(?P<beds>\d+)\s*bd$", re.IGNORECASE)
BATHS_RE = re.compile(r"^(?P<baths>\d+(?:\.\d+)?)\s*ba$", re.IGNORECASE)
SQFT_RE = re.compile(r"^(?P<sqft>[\d,]+|--)\s*(?:sq\.?\s*ft|sqft)$", re.IGNORECASE)
SPEC_LINE_RE = re.compile(r"\d+\s*bd\s*\|", re.IGNORECASE)
# Trailing ", <city>, <state>" on the address line (", San Francisco, CA").
CITY_STATE_RE = re.compile(r",\s*[^,]+\s*,\s*[A-Za-z]{2}\s*$")
PROPERTY_ID_RE = re.compile(r"[A-Za-z0-9]{2,32}")
# Sender domain of a From header, e.g. "Zillow <updates@mail.zillow.com>".
SENDER_DOMAIN_RE = re.compile(r"@([a-z0-9.-]+)>?\s*$")


def fails_criteria(row):
    """True when a parsed row fails the ingestion-time hard criteria.

    Mirrors the Craigslist scraper's re-check: a listing is dropped only
    when its sq ft is *known* to be under MIN_SQFT (blank/"--" passes,
    matching unknown-area Craigslist listings). Zillow alerts state the
    spec line reliably, so blank is rare.
    """
    sq_ft = str(row.get("Sq ft") or "").strip()
    return sq_ft.isdigit() and int(sq_ft) < craigslist.MIN_SQFT


def classify_row(row, geocoder):
    """Fill Neighborhood/Tier/confidence on a row from its geocoded address.

    No geocoder or an unusable/unresolved address leaves the fields blank;
    a resolved address always classifies — geo_label already maps outside-SF
    points to ("Outside SF", "Excluded"), and a point inside SF but outside
    every geo box becomes ("Unranked", "Unranked"), matching the Craigslist
    classifier's fallback. A missing classification must never fail the
    sync. Never raises.
    """
    if geocoder is None:
        return
    street = str(row.get("Address") or "").strip()
    if not street:
        return
    try:
        coords = geocoder.geocode(street)
    except Exception as error:
        print(
            "  [zillow] geocode failed for {}: {}".format(street, error),
            file=sys.stderr,
        )
        return
    if not coords:
        return
    label = craigslist.geo_label(coords[0], coords[1])
    if label is None:
        label = ("Unranked", "Unranked", GEOCODE_CONFIDENCE)
    row["Neighborhood"] = label[0]
    row["Tier"] = label[1]
    row["Neighborhood confidence"] = GEOCODE_CONFIDENCE


def sender_is_zillow(message):
    """True when the message's From address is on Zillow's mail domain.

    The sync search already restricts results to the domain; this keeps
    ingestion safe even if the query is ever loosened.
    """
    from_header = str(get_header(message, "From") or "").strip().lower()
    match = SENDER_DOMAIN_RE.search(from_header)
    return bool(match) and "@" + match.group(1) == ZILLOW_FROM_DOMAIN


def _utc_now_isoformat():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _normalize_number(raw):
    return str(raw or "").replace(",", "").strip()


def extract_listing_url(link):
    """Resolve a click.mail.zillow.com redirect to its real zillow.com URL.

    Returns '' when the link does not lead to zillow.com. Tracking query
    parameters (rtoken/utm_*) are dropped; the canonical path is kept.
    """
    link = str(link or "").strip()
    if not link:
        return ""
    candidate = link
    try:
        query = parse_qs(urlsplit(link).query)
        target = (query.get("target") or [""])[0].strip()
        if target:
            candidate = target
    except ValueError:
        pass
    if "zillow.com" not in candidate:
        return ""
    try:
        split = urlsplit(candidate)
    except ValueError:
        return ""
    if split.scheme not in {"http", "https"} or not split.netloc:
        return ""
    return "{}://{}/{}".format(split.scheme, split.netloc, split.path.lstrip("/"))


def _property_id(url):
    """Zillow property id from the URL path (e.g. .../950-franklin-street/5Xj398/).

    Email-notification routing URLs carry the property as a
    ".../zpid_target/2076932942_zpid/<token>" segment, so any segment
    ending in _zpid is preferred over the trailing segment.
    """
    try:
        path = urlsplit(url).path if url else ""
    except ValueError:
        return ""
    segments = [segment for segment in path.split("/") if segment]
    for segment in segments:
        if segment.lower().endswith("_zpid"):
            candidate = segment[: -len("_zpid")]
            if PROPERTY_ID_RE.fullmatch(candidate):
                return candidate
    if not segments:
        return ""
    segment = segments[-1]
    for suffix in (".htm", ".html"):
        if segment.lower().endswith(suffix):
            segment = segment[: -len(suffix)]
    if segment.lower().endswith("_zpid"):
        segment = segment[: -len("_zpid")]
    return segment if PROPERTY_ID_RE.fullmatch(segment) else ""


def _fallback_key(street, price, bedrooms, bathrooms):
    """Stable posting id when the URL yields no property id."""
    digest = hashlib.sha1(
        "|".join((street, price, bedrooms, bathrooms)).encode("utf-8")
    ).hexdigest()[:12]
    return "zillow-" + digest


def _address_line(body, view_position):
    """The non-blank line immediately before "View this listing"."""
    prefix = body[:view_position].rstrip()
    if not prefix:
        return ""
    line = prefix.splitlines()[-1].strip()
    if (
        not line
        or line.startswith("$")
        or SPEC_LINE_RE.search(line)
        or not re.search(r"\d", line)
    ):
        # Not an address line (Zillow changed the template?); treat the
        # email as unparseable rather than storing a wrong address.
        return ""
    return line


def _spec_facts(body):
    """Bedrooms/bathrooms/sqft/pets from the "1 bd | 1 ba | 833 sqft | Pets" line.

    The recommendations template also carries a preview line shaped like
    "458 Day St 1 bd | 1 ba | -- sqft"; spec-shaped lines that do not parse
    as beds/baths are skipped in favor of the real spec line.
    """
    for line in body.splitlines():
        stripped = line.strip()
        if not SPEC_LINE_RE.search(stripped):
            continue
        parts = [part.strip() for part in stripped.split("|")]
        beds = BEDS_RE.match(parts[0])
        baths = BATHS_RE.match(parts[1]) if len(parts) > 1 else None
        if not beds or not baths:
            continue
        facts = {
            "bedrooms": beds.group("beds"),
            "bathrooms": baths.group("baths"),
            "sq_ft": "",
            "pet_policy": "",
        }
        for part in parts[2:]:
            sqft = SQFT_RE.match(part)
            if sqft and not facts["sq_ft"]:
                raw = sqft.group("sqft")
                facts["sq_ft"] = "" if raw == "--" else _normalize_number(raw)
            elif part:
                facts["pet_policy"] = (
                    facts["pet_policy"] + " | " + part if facts["pet_policy"] else part
                )
        return facts
    return None


def _parse_listing_block(block, link):
    """One listing block -> row, or None when the block is unrecognized.

    A block is the text between the previous "View this listing" link and
    this one; it carries this listing's price line, spec line, and address
    line (immediately before the link).
    """
    price_match = PRICE_LINE_RE.search(block)
    if price_match is None:
        return None

    price = _normalize_number(price_match.group("price"))
    if not price.isdigit():
        return None

    facts = _spec_facts(block)
    address = _address_line(block, len(block))
    if facts is None or not address:
        return None

    url = extract_listing_url(link)
    street = CITY_STATE_RE.sub("", address).strip() or address
    property_id = _property_id(url)
    posting_id = property_id and "zillow-" + property_id
    if not posting_id:
        posting_id = _fallback_key(street, price, facts["bedrooms"], facts["bathrooms"])

    return {
        "Posting ID": posting_id,
        "Title": street,
        "Address": street,
        "Bedrooms": facts["bedrooms"],
        "Bathrooms": facts["bathrooms"],
        "Sq ft": facts["sq_ft"],
        # Zillow's advertised rent: keep base and total in sync (the scraper
        # CSV uses the same convention) so both rent filters match.
        "Base rent": price,
        "Total monthly rent": price,
        "Pet policy": facts["pet_policy"],
        "Direct URL": url,
        "Source": ZILLOW_SOURCE,
    }


def parse_zillow_email_listings(subject, body):
    """Parse every listing in an alert email into rows.

    Instant-update emails carry one listing; digest emails carry many.
    Each "View this listing" link ends one listing block, so the body is
    split on those links and each block is parsed independently. Returns a
    list (empty when no block matches the known template).
    """
    body = str(body or "")
    rows = []
    block_start = 0
    for view_match in VIEW_LINK_RE.finditer(body):
        block = body[block_start:view_match.start()]
        row = _parse_listing_block(block, view_match.group("url"))
        if row is not None:
            rows.append(row)
        block_start = view_match.end()
    return rows


def parse_zillow_email(subject, body):
    """The first listing in an alert email, or None when unrecognized.

    Expected body shape (docs/zillow.md):

        This home has been listed for rent at $4,300 per month
        ------------------------------------------------------------
        For rent. NEW.

        $4,300/mo                       (optionally "| Total monthly price")
        1 bd | 1 ba | 833 sqft | Pets   (sqft may be "--"; pets may be absent)
        950 Franklin St APT 59, San Francisco, CA

        View this listing -
        https://click.mail.zillow.com/...?target=<encoded zillow.com URL>
    """
    rows = parse_zillow_email_listings(subject, body)
    return rows[0] if rows else None


def parse_zillow_message(message):
    """One full Gmail message dict -> listing rows (with dates); may be [].

    Messages from senders outside Zillow's mail domain yield no rows.
    """
    if not sender_is_zillow(message):
        return []
    rows = parse_zillow_email_listings(
        get_header(message, "Subject"), extract_body(message.get("payload"))
    )
    internal_date = parse_internal_date(message)
    if internal_date is not None:
        for row in rows:
            # Full UTC timestamp (not date-only): the email's arrival instant is
            # the listing's "first seen" time, and it sorts/dedupes precisely.
            row["Date added"] = internal_date.isoformat()
            row["Date posted"] = row["Date added"]
            # Zillow alerts carry no "last updated" time; default to the date
            # the post was added (the alert's arrival instant).
            row["Date updated"] = row["Date added"]
    return rows


class ZillowService:
    """Dashboard-level Zillow alert ingestion for the HTTP handler and poller."""

    def __init__(self, store, transport=None, poll_seconds=None, geocoder=None):
        self.store = store
        self.transport = transport
        self.poll_seconds = poll_seconds
        self.geocoder = geocoder
        self._sync_status = {
            "lastSyncAt": None,
            "lastCandidates": 0,
            "lastInserted": 0,
            "lastUpdated": 0,
            "lastSkippedCriteria": 0,
            "lastError": None,
        }

    def is_configured(self):
        return self.transport is not None

    def status_payload(self):
        return {
            "ok": True,
            "gmailConfigured": self.transport is not None,
            "fromDomain": ZILLOW_FROM_DOMAIN,
            "pollSeconds": self.poll_seconds,
            **self._sync_status,
        }

    def sync(self):
        """One ingestion pass; returns a summary dict. Idempotent."""
        if self.transport is None:
            raise gmail.GmailConfigError(
                "Gmail is not configured. Set the GMAIL_* environment variables."
            )
        skip_ids = self.store.known_gmail_message_ids() | self.store.zillow_seen_message_ids()
        candidates = [
            message_id
            for message_id in self.transport.search_messages(ZILLOW_SEARCH_QUERY)
            if message_id not in skip_ids
        ]

        processed = 0
        unparsed = 0
        parsed = []  # (gmail_message_id, row); digests contribute many rows
        for gmail_message_id in candidates:
            if processed >= MAX_CANDIDATES_PER_SYNC:
                break
            processed += 1
            message = self.transport.get_message(gmail_message_id)
            rows = parse_zillow_message(message)
            if not rows:
                # No listing block recognized (template change, or a sender
                # outside Zillow's mail domain): mark seen so this message is
                # not refetched on every pass, but surface it in the counts.
                self.store.mark_zillow_message_seen(gmail_message_id)
                unparsed += 1
                continue
            parsed.extend((gmail_message_id, row) for row in rows)

        # Several alerts can describe the same property (price changes,
        # re-alerts); keep the newest one per posting id so the single
        # upsert below never sees duplicate posting ids.
        newest = {}
        for gmail_message_id, row in parsed:
            posting_id = row["Posting ID"]
            kept = newest.get(posting_id)
            if kept is None or (row.get("Date added") or "") > (kept[1].get("Date added") or ""):
                newest[posting_id] = (gmail_message_id, row)

        # Hard criteria gate (same rule as the Craigslist scraper's re-check):
        # drop listings whose sq ft is known to be under craigslist.MIN_SQFT.
        # Superseded/sibling alerts are still marked seen below either way.
        skipped_criteria = 0
        for posting_id in list(newest):
            row = newest[posting_id][1]
            if fails_criteria(row):
                skipped_criteria += 1
                print(
                    "  [zillow] skipped ({} sq ft < {}): {}".format(
                        row.get("Sq ft"), craigslist.MIN_SQFT, row.get("Address")
                    ),
                    file=sys.stderr,
                )
                del newest[posting_id]
                continue
            classify_row(row, self.geocoder)

        inserted = updated = 0
        if newest:
            result = self.store.bulk_upsert([row for _id, row in newest.values()])
            inserted = result["inserted"]
            updated = result["updated"]
            posting_ids_by_message = {}
            for gmail_message_id, row in parsed:
                # Every processed alert is done, including superseded ones
                # and the sibling listings of a digest.
                posting_ids_by_message.setdefault(gmail_message_id, []).append(
                    row["Posting ID"]
                )
            for gmail_message_id, posting_ids in posting_ids_by_message.items():
                joined = ",".join(posting_ids)
                self.store.mark_zillow_message_seen(
                    gmail_message_id, joined[:ZILLOW_SEEN_POSTING_ID_MAX]
                )
        self.store.prune_zillow_seen()

        self._sync_status.update({
            "lastSyncAt": _utc_now_isoformat(),
            "lastCandidates": len(candidates),
            "lastInserted": inserted,
            "lastUpdated": updated,
            "lastSkippedCriteria": skipped_criteria,
            "lastError": None,
        })
        return {
            "ok": True,
            "candidates": len(candidates),
            "processed": processed,
            "imported": len(newest),
            "inserted": inserted,
            "updated": updated,
            "unparsed": unparsed,
            "skipped_criteria": skipped_criteria,
            "deferred": len(candidates) - processed,
        }
