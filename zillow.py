#!/usr/bin/env python3
"""Zillow rental-alert ingestion for the apartment dashboard.

Parses "instant update" emails from rental-instant-updates@mail.zillow.com
(one listing per email; see docs/zillow.md for the template research) into
dashboard listing rows, and provides a sync service that polls Gmail for
unprocessed alerts and upserts them into MySQL with source='zillow'.

The service reuses the outreach poller's privacy-safe primitives: searches
return message ids only, and no content is fetched for ids already
processed. Processed alert ids are recorded in a dedicated zillow_seen
table — separate from the outreach poller's email_seen table, which also
marks Zillow alerts seen (as unmatchable) and would otherwise suppress
their ingestion.
"""

import hashlib
import re
from urllib.parse import parse_qs, urlsplit

import gmail
from gmail import extract_body, get_header, parse_internal_date

ZILLOW_FROM_ADDRESS = "rental-instant-updates@mail.zillow.com"
# Bounded search window: the seen-ids table already makes re-running over the
# window idempotent, so the window only needs to cover "the dashboard was
# offline for a while" cases.
ZILLOW_SEARCH_QUERY = "from:rental-instant-updates@mail.zillow.com newer_than:30d"
# Cap the number of messages fetched per pass so one pass stays well inside
# Gmail's per-minute quota; the remainder is picked up on the next pass.
MAX_CANDIDATES_PER_SYNC = 50
ZILLOW_SOURCE = "zillow"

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
    """Zillow property id from the URL path (e.g. .../950-franklin-street/5Xj398/)."""
    try:
        path = urlsplit(url).path if url else ""
    except ValueError:
        return ""
    segments = [segment for segment in path.split("/") if segment]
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
    """Bedrooms/bathrooms/sqft/pets from the "1 bd | 1 ba | 833 sqft | Pets" line."""
    for line in body.splitlines():
        stripped = line.strip()
        if not SPEC_LINE_RE.search(stripped):
            continue
        parts = [part.strip() for part in stripped.split("|")]
        beds = BEDS_RE.match(parts[0])
        baths = BATHS_RE.match(parts[1]) if len(parts) > 1 else None
        if not beds or not baths:
            return None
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


def parse_zillow_email(subject, body):
    """Parse one alert email into listing fields, or None when unrecognized.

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
    body = str(body or "")
    price_match = PRICE_LINE_RE.search(body)
    view_match = VIEW_LINK_RE.search(body)
    if price_match is None or view_match is None:
        return None

    price = _normalize_number(price_match.group("price"))
    if not price.isdigit():
        return None

    facts = _spec_facts(body)
    address = _address_line(body, view_match.start())
    if facts is None or not address:
        return None

    url = extract_listing_url(view_match.group("url"))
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


def parse_zillow_message(message):
    """One full Gmail message dict -> listing row (with dates), or None."""
    row = parse_zillow_email(
        get_header(message, "Subject"), extract_body(message.get("payload"))
    )
    if row is None:
        return None
    internal_date = parse_internal_date(message)
    if internal_date is not None:
        # Full UTC timestamp (not date-only): the email's arrival instant is
        # the listing's "first seen" time, and it sorts/dedupes precisely.
        row["Date added"] = internal_date.isoformat()
        row["Date posted"] = row["Date added"]
        # Zillow alerts carry no "last updated" time; default to the date
        # the post was added (the alert's arrival instant).
        row["Date updated"] = row["Date added"]
    return row


class ZillowService:
    """Dashboard-level Zillow alert ingestion for the HTTP handler and poller."""

    def __init__(self, store, transport=None, poll_seconds=None):
        self.store = store
        self.transport = transport
        self.poll_seconds = poll_seconds
        self._sync_status = {
            "lastSyncAt": None,
            "lastCandidates": 0,
            "lastInserted": 0,
            "lastUpdated": 0,
            "lastError": None,
        }

    def is_configured(self):
        return self.transport is not None

    def status_payload(self):
        return {
            "ok": True,
            "gmailConfigured": self.transport is not None,
            "fromAddress": ZILLOW_FROM_ADDRESS,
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
        parsed = []  # (gmail_message_id, row)
        for gmail_message_id in candidates:
            if processed >= MAX_CANDIDATES_PER_SYNC:
                break
            processed += 1
            message = self.transport.get_message(gmail_message_id)
            row = parse_zillow_message(message)
            if row is None:
                # Template not recognized: mark seen so this message is not
                # refetched on every pass, but surface it in the counts.
                self.store.mark_zillow_message_seen(gmail_message_id)
                unparsed += 1
                continue
            parsed.append((gmail_message_id, row))

        # Several alerts can describe the same property (price changes,
        # re-alerts); keep the newest one per posting id so the single
        # upsert below never sees duplicate posting ids.
        newest = {}
        for gmail_message_id, row in parsed:
            posting_id = row["Posting ID"]
            kept = newest.get(posting_id)
            if kept is None or (row.get("Date added") or "") > (kept[1].get("Date added") or ""):
                newest[posting_id] = (gmail_message_id, row)

        inserted = updated = 0
        if newest:
            result = self.store.bulk_upsert([row for _id, row in newest.values()])
            inserted = result["inserted"]
            updated = result["updated"]
            for gmail_message_id, row in parsed:
                # Every processed alert is done, including superseded ones.
                self.store.mark_zillow_message_seen(
                    gmail_message_id, row["Posting ID"]
                )
        self.store.prune_zillow_seen()

        self._sync_status.update({
            "lastSyncAt": _utc_now_isoformat(),
            "lastCandidates": len(candidates),
            "lastInserted": inserted,
            "lastUpdated": updated,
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
            "deferred": len(candidates) - processed,
        }
