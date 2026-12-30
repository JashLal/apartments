"""Tests for Zillow alert parsing and ingestion (zillow.py)."""

import unittest
from datetime import datetime, timezone

import craigslist
import gmail
import zillow
from zillow import (
    ZillowService,
    parse_zillow_email,
    parse_zillow_email_listings,
    parse_zillow_message,
)


# Captured (lightly trimmed) from a real alert email in the mailbox.
REAL_BODY = """
New Rental Match at $4300/mo in 'For Rent in San Francisco'

Latest results for your For Rent in San Francisco search.

============================================================
Zillow (r) - 
https://click.mail.zillow.com/f/a/3UL939uiVDGNvSj6o_z-Ww~~/AAAAARA~/d4lbxR6N4GdUXJPCUEKqitMBqGaEahjCiafGg2HbyIkLcAWvv6wMxnadgpks8l72JOBf1Oo5FnKnXVdctY2ZSw~~?target=https%3A%2F%2Fwww.zillow.com%2F%3Frtoken%3Dafe1fb5a-079f-4cdd-baf7-dd911d4679b9%257EX1-ZUplrai7zk9y4p_7dhgy%26utm_campaign%3Demo-instantsavedsearch-rental
============================================================

This home has been listed for rent at $4,300 per month

------------------------------------------------------------
For rent. NEW.

$4,300/mo
1 bd | 1 ba | 833 sqft | Pets

950 Franklin St APT 59, San Francisco, CA

View this listing -
https://click.mail.zillow.com/f/a/4YN3E2SQxzXpXG8hEEeN3w~~/AAAAARA~/d4lbxR6N4GdUXJPCUEKqitMBqGaEahjCiafGg2HbyIkLcAWvv6wMxnadgpks8l72JOBf1Oo5FnKnXVdctY2ZSw~~?target=https%3A%2F%2Fwww.zillow.com%2Fapartments%2Fsan-francisco-ca%2F950-franklin-street%2F5Xj398%2F%3Fz%26rtoken%3Dafe1fb5a-079f-4cdd-baf7-dd911d4679b9%257EX1-ZUplrai7zk9y4p_7dhgy%26utm_campaign%3Demo-instantsavedsearch-rental

------------------------------------------------------------
============================================================

Zillow, Inc.
1301 Second Avenue, Floor 36
Seattle, WA 98101
"""


def fake_message(
    body,
    internal_date="1798464316000",
    subject="New Rental Match",
    from_header="Zillow <rental-instant-updates@mail.zillow.com>",
):
    return {
        "snippet": body[:80],
        "internalDate": internal_date,
        "payload": {
            "headers": [
                {"name": "Subject", "value": subject},
                {"name": "From", "value": from_header},
            ],
            "mimeType": "text/plain",
            "body": {
                "data": _encode(body),
                "size": len(body),
            },
        },
    }


def _encode(text):
    import base64
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


class FakeTransport:
    def __init__(self, messages):
        # messages: {gmail_message_id: message dict}
        self.messages = messages
        self.searches = []

    def search_messages(self, query=None):
        self.searches.append(query)
        return list(self.messages)

    def get_message(self, message_id, headers=None):
        return self.messages[message_id]


class FakeGeocoder:
    """Geocoder test double: address -> (lat, lon) or None; counts calls."""

    def __init__(self, mapping=None, error=None):
        self.mapping = mapping or {}
        self.error = error
        self.calls = []

    def geocode(self, street):
        self.calls.append(street)
        if self.error:
            raise self.error
        return self.mapping.get(str(street).strip())


def _listing_block(price, spec, address, property_id):
    """One digest listing block: price/spec/address lines + view link."""
    from urllib.parse import quote

    target = quote(
        "https://www.zillow.com/apartments/san-francisco-ca/{}/".format(property_id),
        safe="",
    )
    return (
        "${price}/mo\n{spec}\n{address}, San Francisco, CA\n\n"
        "View this listing -\nhttps://click.mail.zillow.com/x?target={target}\n"
    ).format(price=price, spec=spec, address=address, target=target)


DIGEST_BODY = (
    "New rentals in 'For Rent in San Francisco'\n"
    "============================================================\n"
    + _listing_block("4,300", "1 bd | 1 ba | 833 sqft | Pets", "950 Franklin St APT 59", "5Xj398")
    + "------------------------------------------------------------\n"
    + _listing_block("2,987", "0 bd | 1 ba | 456 sqft | No pets", "639 Geary St APT 305", "5XjRSd")
    + "------------------------------------------------------------\n"
    + _listing_block("4,401", "2 bd | 2 ba | 1100 sqft", "1222 Harrison St #2528", "CkHnq4")
)


# Captured (lightly trimmed) from a real recommendations@mail.zillow.com
# alert: same listing block, but with a preview line ("458 Day St 1 bd |
# 1 ba | -- sqft") above that must not be mistaken for the spec line.
RECS_BODY = """
Brand new rental listing alert! 458 Day St, San Francisco, CA 94131

458 Day St 1 bd | 1 ba | -- sqft

============================================================

This brand-new listing is similar to homes for rent you've recently looked at.

------------------------------------------------------------
For rent. NEW.

$3,995/mo
1 bd | 1 ba | -- sqft

458 Day St, San Francisco, CA

View this listing -
https://click.mail.zillow.com/x?target=https%3A%2F%2Fwww.zillow.com%2Fhomedetails%2F2131880585_zpid%2F

------------------------------

Zillow, Inc.
1301 Second Avenue, Floor 36
Seattle, WA 98101
"""


class FakeStore:
    def __init__(self, rows=None):
        self.rows = {row["Posting ID"]: dict(row) for row in (rows or [])}
        self.seen = set()
        self.zillow_seen = {}

    def known_gmail_message_ids(self):
        return set()

    def seen_gmail_message_ids(self):
        return set(self.seen)

    def mark_gmail_message_seen(self, gmail_message_id):
        self.seen.add(gmail_message_id)

    def zillow_seen_message_ids(self):
        return set(self.zillow_seen)

    def mark_zillow_message_seen(self, gmail_message_id, posting_id=""):
        self.zillow_seen[gmail_message_id] = posting_id

    def prune_zillow_seen(self, days=45):
        pass

    def bulk_upsert(self, rows):
        existing = sum(row["Posting ID"] in self.rows for row in rows)
        for row in rows:
            stored = dict(self.rows.get(row["Posting ID"], {}))
            stored.update(row)
            stored.setdefault("Status", "pending")
            self.rows[row["Posting ID"]] = stored
        return {"imported": len(rows), "inserted": len(rows) - existing, "updated": existing}


class ParseTests(unittest.TestCase):
    def test_parses_real_alert(self):
        row = parse_zillow_email("New Rental Match at $4300/mo", REAL_BODY)
        self.assertEqual(row, {
            "Posting ID": "zillow-5Xj398",
            "Title": "950 Franklin St APT 59",
            "Address": "950 Franklin St APT 59",
            "Bedrooms": "1",
            "Bathrooms": "1",
            "Sq ft": "833",
            "Base rent": "4300",
            "Total monthly rent": "4300",
            "Pet policy": "Pets",
            "Direct URL": "https://www.zillow.com/apartments/san-francisco-ca/950-franklin-street/5Xj398/",
            "Source": "zillow",
        })

    def test_total_monthly_price_marker_and_missing_sqft(self):
        body = REAL_BODY.replace("$4,300/mo\n", "$4,300/mo | Total monthly price\n")
        body = body.replace("1 bd | 1 ba | 833 sqft | Pets", "1 bd | 1 ba | -- sqft | Pets")
        row = parse_zillow_email("subject", body)
        self.assertEqual(row["Sq ft"], "")
        self.assertEqual(row["Bedrooms"], "1")

    def test_studio_and_no_pets_variants(self):
        body = REAL_BODY.replace("1 bd | 1 ba | 833 sqft | Pets", "0 bd | 1 ba | 456 sqft | No pets")
        row = parse_zillow_email("subject", body)
        self.assertEqual(row["Bedrooms"], "0")
        self.assertEqual(row["Pet policy"], "No pets")

    def test_multiple_pet_segments_are_joined(self):
        body = REAL_BODY.replace(
            "1 bd | 1 ba | 833 sqft | Pets", "1 bd | 1 ba | 833 sqft | Cats | Small dogs"
        )
        row = parse_zillow_email("subject", body)
        self.assertEqual(row["Pet policy"], "Cats | Small dogs")

    def test_plain_zillow_url_is_kept_and_tracking_dropped(self):
        body = REAL_BODY.replace(
            "https://click.mail.zillow.com/f/a/4YN3E2SQxzXpXG8hEEeN3w~~/AAAAARA~/d4lbxR6N4GdUXJPCUEKqitMBqGaEahjCiafGg2HbyIkLcAWvv6wMxnadgpks8l72JOBf1Oo5FnKnXVdctY2ZSw~~?target=https%3A%2F%2Fwww.zillow.com%2Fapartments%2Fsan-francisco-ca%2F950-franklin-street%2F5Xj398%2F%3Fz%26rtoken%3Dafe1fb5a-079f-4cdd-baf7-dd911d4679b9%257EX1-ZUplrai7zk9y4p_7dhgy%26utm_campaign%3Demo-instantsavedsearch-rental",
            "https://www.zillow.com/apartments/san-francisco-ca/255-king-st/8Xy123/?utm_source=email",
        )
        row = parse_zillow_email("subject", body)
        self.assertEqual(row["Direct URL"], "https://www.zillow.com/apartments/san-francisco-ca/255-king-st/8Xy123/")
        self.assertEqual(row["Posting ID"], "zillow-8Xy123")

    def test_zpid_urls_yield_numeric_posting_id(self):
        body = REAL_BODY.replace(
            "https://click.mail.zillow.com/f/a/4YN3E2SQxzXpXG8hEEeN3w~~/AAAAARA~/d4lbxR6N4GdUXJPCUEKqitMBqGaEahjCiafGg2HbyIkLcAWvv6wMxnadgpks8l72JOBf1Oo5FnKnXVdctY2ZSw~~?target=https%3A%2F%2Fwww.zillow.com%2Fapartments%2Fsan-francisco-ca%2F950-franklin-street%2F5Xj398%2F%3Fz%26rtoken%3Dafe1fb5a-079f-4cdd-baf7-dd911d4679b9%257EX1-ZUplrai7zk9y4p_7dhgy%26utm_campaign%3Demo-instantsavedsearch-rental",
            "https://click.mail.zillow.com/x?target=https%3A%2F%2Fwww.zillow.com%2Fhomedetails%2F369-28th-st-apt-5-san-francisco-ca-94131%2F15074277_zpid%2F",
        )
        row = parse_zillow_email("subject", body)
        self.assertEqual(row["Posting ID"], "zillow-15074277")
        self.assertEqual(
            row["Direct URL"],
            "https://www.zillow.com/homedetails/369-28th-st-apt-5-san-francisco-ca-94131/15074277_zpid/",
        )

    def test_fallback_posting_id_without_usable_url(self):
        # Replace the full redirect link line with a non-Zillow URL.
        lines = REAL_BODY.splitlines()
        for index, line in enumerate(lines):
            if line.startswith("https://click.mail.zillow.com/f/a/4YN3E2SQ"):
                lines[index] = "https://example.com/not-zillow"
        body = "\n".join(lines)
        row = parse_zillow_email("subject", body)
        self.assertEqual(row["Direct URL"], "")
        self.assertRegex(row["Posting ID"], r"^zillow-[0-9a-f]{12}$")
        self.assertEqual(row["Address"], "950 Franklin St APT 59")

    def test_parses_every_listing_in_a_digest(self):
        rows = parse_zillow_email_listings("digest", DIGEST_BODY)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["Posting ID"], "zillow-5Xj398")
        self.assertEqual(rows[0]["Base rent"], "4300")
        self.assertEqual(rows[0]["Pet policy"], "Pets")
        self.assertEqual(rows[1]["Posting ID"], "zillow-5XjRSd")
        self.assertEqual(rows[1]["Bedrooms"], "0")
        self.assertEqual(rows[1]["Pet policy"], "No pets")
        self.assertEqual(rows[2]["Posting ID"], "zillow-CkHnq4")
        self.assertEqual(rows[2]["Sq ft"], "1100")
        self.assertEqual(rows[2]["Pet policy"], "")
        self.assertEqual(
            rows[1]["Direct URL"],
            "https://www.zillow.com/apartments/san-francisco-ca/5XjRSd/",
        )

    def test_parse_zillow_email_returns_first_listing_of_a_digest(self):
        row = parse_zillow_email("digest", DIGEST_BODY)
        self.assertEqual(row["Posting ID"], "zillow-5Xj398")

    def test_parses_recommendations_template_with_preview_line(self):
        row = parse_zillow_email(
            "New listing for rent in San Francisco for $3,995/mo", RECS_BODY
        )
        self.assertEqual(row, {
            "Posting ID": "zillow-2131880585",
            "Title": "458 Day St",
            "Address": "458 Day St",
            "Bedrooms": "1",
            "Bathrooms": "1",
            "Sq ft": "",
            "Base rent": "3995",
            "Total monthly rent": "3995",
            "Pet policy": "",
            "Direct URL": "https://www.zillow.com/homedetails/2131880585_zpid/",
            "Source": "zillow",
        })

    def test_email_routing_urls_yield_zpid_posting_id(self):
        # Instant-update and digest links sometimes point at Zillow's email
        # routing URLs (.../zpid_target/<id>_zpid/<token>) instead of the
        # canonical homedetails page; both must yield the same posting id
        # as the homedetails URL.
        from urllib.parse import quote

        cases = (
            ("https://www.zillow.com/routing/email/property-notifications/zpid_target/467295068_zpid/X1-SSdq0hq5leokrg1000000000_5f90w_sse/", "zillow-467295068"),
            ("https://www.zillow.com/attr/email/property-notifications/zpid_target/2076932942_zpid/X1-SSdq0hq5leokrg1000000000_5f90w_sse/", "zillow-2076932942"),
            ("https://www.zillow.com/homedetails/467295068_zpid/", "zillow-467295068"),
        )
        for routing, expected_id in cases:
            body = REAL_BODY.replace(
                "https://click.mail.zillow.com/f/a/4YN3E2SQxzXpXG8hEEeN3w~~/AAAAARA~/d4lbxR6N4GdUXJPCUEKqitMBqGaEahjCiafGg2HbyIkLcAWvv6wMxnadgpks8l72JOBf1Oo5FnKnXVdctY2ZSw~~?target=https%3A%2F%2Fwww.zillow.com%2Fapartments%2Fsan-francisco-ca%2F950-franklin-street%2F5Xj398%2F%3Fz%26rtoken%3Dafe1fb5a-079f-4cdd-baf7-dd911d4679b9%257EX1-ZUplrai7zk9y4p_7dhgy%26utm_campaign%3Demo-instantsavedsearch-rental",
                "https://click.mail.zillow.com/x?target=" + quote(routing, safe=""),
            )
            row = parse_zillow_email("subject", body)
            self.assertEqual(row["Posting ID"], expected_id)
            self.assertEqual(row["Direct URL"], routing)
            self.assertEqual(row["Address"], "950 Franklin St APT 59")

    def test_unrecognized_bodies_return_none(self):
        self.assertIsNone(parse_zillow_email("hello", "just some text\nno listing here\n"))
        self.assertIsNone(parse_zillow_email("hello", ""))
        missing_price = REAL_BODY.replace("$4,300/mo", "Price unavailable")
        self.assertIsNone(parse_zillow_email("subject", missing_price))

    def test_address_line_required_before_view_link(self):
        # The address line is missing: the spec line precedes the link.
        body = REAL_BODY.replace(
            "950 Franklin St APT 59, San Francisco, CA\n\nView this listing",
            "View this listing",
        )
        self.assertIsNone(parse_zillow_email("subject", body))


class MessageTests(unittest.TestCase):
    def test_parse_message_adds_dates(self):
        message = fake_message(REAL_BODY)
        rows = parse_zillow_message(message)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Date added"], "2026-12-28T13:25:16+00:00")
        self.assertEqual(rows[0]["Date posted"], "2026-12-28T13:25:16+00:00")

    def test_parse_message_without_internal_date(self):
        message = fake_message(REAL_BODY, internal_date="")
        rows = parse_zillow_message(message)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("Date added", rows[0])

    def test_parse_message_rejects_senders_outside_zillow_domain(self):
        for from_header in (
            "Zillow <updates@zillow.com>",
            "Someone <rental-instant-updates@mail.zillow.com@example.org>",
            "",
        ):
            message = fake_message(REAL_BODY, from_header=from_header)
            self.assertEqual(parse_zillow_message(message), [], from_header)

    def test_parse_message_accepts_any_zillow_mail_domain_sender(self):
        message = fake_message(
            REAL_BODY, from_header="Zillow <saved-search-digest@mail.zillow.com>"
        )
        self.assertEqual(len(parse_zillow_message(message)), 1)


class ZillowServiceTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.transport = FakeTransport({})
        self.service = ZillowService(self.store, self.transport)

    def test_sync_inserts_listings_and_marks_seen(self):
        self.transport.messages = {
            "msg-1": fake_message(REAL_BODY),
            "msg-2": fake_message(
                REAL_BODY.replace("5Xj398", "8Xy123")
                .replace("950 Franklin St APT 59", "255 King St #T2-305")
                .replace("$4,300/mo", "$4,485/mo")
                .replace("$4,300 per month", "$4,485 per month")
            ),
        }
        result = self.service.sync()
        self.assertTrue(result["ok"])
        self.assertEqual(result["candidates"], 2)
        self.assertEqual(result["inserted"], 2)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(set(self.store.zillow_seen), {"msg-1", "msg-2"})
        self.assertEqual(len(self.store.rows), 2)
        self.assertEqual(self.store.rows["zillow-5Xj398"]["Source"], "zillow")
        self.assertEqual(self.store.rows["zillow-8Xy123"]["Base rent"], "4485")

    def test_sync_is_idempotent(self):
        self.transport.messages = {"msg-1": fake_message(REAL_BODY)}
        first = self.service.sync()
        self.assertEqual(first["inserted"], 1)
        second = self.service.sync()
        self.assertEqual(second["candidates"], 0)
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(len(self.store.rows), 1)

    def test_sync_deduplicates_repeated_alerts_keeping_newest(self):
        older = REAL_BODY.replace("$4,300/mo", "$4,100/mo").replace(
            "$4,300 per month", "$4,100 per month"
        )
        self.transport.messages = {
            "msg-new": fake_message(REAL_BODY, internal_date="1798464316000"),
            "msg-old": fake_message(older, internal_date="1798000000000"),
        }
        result = self.service.sync()
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(self.store.rows["zillow-5Xj398"]["Base rent"], "4300")
        # Both alerts are done, including the superseded one.
        self.assertEqual(set(self.store.zillow_seen), {"msg-new", "msg-old"})

    def test_sync_imports_every_listing_from_a_digest(self):
        self.transport.messages = {"msg-digest": fake_message(DIGEST_BODY, subject="digest")}
        result = self.service.sync()
        self.assertTrue(result["ok"])
        self.assertEqual(result["candidates"], 1)
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["imported"], 3)
        self.assertEqual(result["inserted"], 3)
        self.assertEqual(len(self.store.rows), 3)
        self.assertEqual(self.store.rows["zillow-5XjRSd"]["Base rent"], "2987")
        self.assertEqual(
            self.store.zillow_seen["msg-digest"],
            "zillow-5Xj398,zillow-5XjRSd,zillow-CkHnq4",
        )

    def test_sync_marks_unparseable_messages_seen(self):
        self.transport.messages = {
            "msg-1": fake_message(REAL_BODY),
            "msg-bad": fake_message("Zillow redesigned this email", "completely new template"),
        }
        result = self.service.sync()
        self.assertEqual(result["unparsed"], 1)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(set(self.store.zillow_seen), {"msg-1", "msg-bad"})

    def test_sync_ignores_messages_from_senders_outside_zillow_domain(self):
        self.transport.messages = {
            "msg-1": fake_message(REAL_BODY),
            "msg-other": fake_message(REAL_BODY, from_header="Spam <deals@example.org>"),
        }
        result = self.service.sync()
        self.assertEqual(result["unparsed"], 1)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(self.store.zillow_seen["msg-other"], "")

    def test_outreach_poller_seen_ids_do_not_suppress_ingestion(self):
        # The outreach poller marks unmatchable mail (including Zillow
        # alerts) seen in email_seen; that must never skip ingestion.
        self.transport.messages = {"msg-1": fake_message(REAL_BODY)}
        self.store.mark_gmail_message_seen("msg-1")
        result = self.service.sync()
        self.assertEqual(result["inserted"], 1)
        self.assertIn("zillow-5Xj398", self.store.rows)
        self.assertEqual(self.store.zillow_seen, {"msg-1": "zillow-5Xj398"})

    def test_sync_without_transport_raises_config_error(self):
        service = ZillowService(self.store, None)
        with self.assertRaises(gmail.GmailConfigError):
            service.sync()

    def test_status_payload_reports_configuration(self):
        payload = self.service.status_payload()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["gmailConfigured"])
        self.assertEqual(payload["fromDomain"], zillow.ZILLOW_FROM_DOMAIN)

    def test_sync_searches_the_zillow_mail_domain(self):
        self.transport.messages = {"msg-1": fake_message(REAL_BODY)}
        self.service.sync()
        self.assertEqual(self.transport.searches, [zillow.ZILLOW_SEARCH_QUERY])
        self.assertIn("from:@mail.zillow.com", zillow.ZILLOW_SEARCH_QUERY)

    # -- ingestion-time criteria gate (craigslist.MIN_SQFT) ----------------

    def test_sync_skips_listings_under_min_sqft(self):
        body = (
            "digest\n============================================================\n"
            + _listing_block("4,300", "1 bd | 1 ba | 833 sqft | Pets", "950 Franklin St APT 59", "5Xj398")
            + "------------------------------------------------------------\n"
            + _listing_block("2,987", "0 bd | 1 ba | 449 sqft | No pets", "639 Geary St APT 305", "5XjRSd")
        )
        self.transport.messages = {"msg-digest": fake_message(body, subject="digest")}
        result = self.service.sync()
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["skipped_criteria"], 1)
        self.assertIn("zillow-5Xj398", self.store.rows)
        self.assertNotIn("zillow-5XjRSd", self.store.rows)
        # The alert is still done: its skipped listing must not re-process forever.
        self.assertEqual(
            self.store.zillow_seen["msg-digest"], "zillow-5Xj398,zillow-5XjRSd"
        )

    def test_sync_keeps_listing_at_exactly_min_sqft(self):
        body = _listing_block("4,300", "1 bd | 1 ba | 450 sqft | Pets", "950 Franklin St APT 59", "5Xj398")
        self.transport.messages = {"msg-1": fake_message(body)}
        result = self.service.sync()
        self.assertEqual(result["skipped_criteria"], 0)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(self.store.rows["zillow-5Xj398"]["Sq ft"], "450")

    def test_sync_keeps_listing_with_blank_sqft(self):
        # "-- sqft" in the email: unknown, so it passes — same as the
        # Craigslist scraper's unknown-area listings.
        body = _listing_block("4,300", "1 bd | 1 ba | -- sqft | Pets", "950 Franklin St APT 59", "5Xj398")
        self.transport.messages = {"msg-1": fake_message(body)}
        result = self.service.sync()
        self.assertEqual(result["skipped_criteria"], 0)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(self.store.rows["zillow-5Xj398"]["Sq ft"], "")

    # -- neighborhood classification via geocoded address ------------------

    def test_sync_classifies_neighborhood_from_geocoded_address(self):
        coords = (37.7785, -122.4250)  # inside the Hayes Valley geo box
        self.service.geocoder = FakeGeocoder({"950 Franklin St APT 59": coords})
        self.transport.messages = {"msg-1": fake_message(REAL_BODY)}
        result = self.service.sync()
        self.assertEqual(result["inserted"], 1)
        expected = craigslist.geo_label(*coords)
        row = self.store.rows["zillow-5Xj398"]
        self.assertEqual(row["Neighborhood"], expected[0])
        self.assertEqual(row["Tier"], expected[1])
        self.assertEqual(
            row["Neighborhood confidence"], zillow.GEOCODE_CONFIDENCE
        )

    def test_sync_marks_in_sf_outside_geo_boxes_as_unranked(self):
        # 255 King St geocodes to South Beach: inside SF, outside every geo
        # box — same fallback the Craigslist classifier uses.
        self.service.geocoder = FakeGeocoder({"950 Franklin St APT 59": (37.7765, -122.3929)})
        self.transport.messages = {"msg-1": fake_message(REAL_BODY)}
        self.service.sync()
        row = self.store.rows["zillow-5Xj398"]
        self.assertEqual(row["Neighborhood"], "Unranked")
        self.assertEqual(row["Tier"], "Unranked")
        self.assertEqual(row["Neighborhood confidence"], zillow.GEOCODE_CONFIDENCE)

    def test_sync_leaves_neighborhood_blank_when_geocode_unresolved(self):
        self.service.geocoder = FakeGeocoder({})  # every lookup unresolved
        self.transport.messages = {"msg-1": fake_message(REAL_BODY)}
        result = self.service.sync()
        self.assertEqual(result["inserted"], 1)
        row = self.store.rows["zillow-5Xj398"]
        self.assertEqual(row.get("Neighborhood", ""), "")
        self.assertEqual(row.get("Tier", ""), "")

    def test_sync_leaves_neighborhood_blank_when_geocoder_raises(self):
        self.service.geocoder = FakeGeocoder(error=RuntimeError("geocoder broken"))
        self.transport.messages = {"msg-1": fake_message(REAL_BODY)}
        result = self.service.sync()
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(self.store.rows["zillow-5Xj398"].get("Neighborhood", ""), "")

    def test_sync_without_geocoder_imports_unclassified(self):
        self.service.geocoder = None
        self.transport.messages = {"msg-1": fake_message(REAL_BODY)}
        self.service.sync()
        self.assertEqual(self.store.rows["zillow-5Xj398"].get("Neighborhood", ""), "")

    def test_geocoding_dedupes_repeated_alerts_for_one_address(self):
        geocoder = FakeGeocoder({"950 Franklin St APT 59": (37.7785, -122.4250)})
        self.service.geocoder = geocoder
        older = REAL_BODY.replace("$4,300/mo", "$4,100/mo").replace(
            "$4,300 per month", "$4,100 per month"
        )
        self.transport.messages = {
            "msg-new": fake_message(REAL_BODY, internal_date="1798464316000"),
            "msg-old": fake_message(older, internal_date="1798000000000"),
        }
        self.service.sync()
        # Both alerts parse, but only the newest row survives to classification.
        self.assertEqual(geocoder.calls.count("950 Franklin St APT 59"), 1)


if __name__ == "__main__":
    unittest.main()
