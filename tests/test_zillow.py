"""Tests for Zillow alert parsing and ingestion (zillow.py)."""

import unittest
from datetime import datetime, timezone

import gmail
import zillow
from zillow import ZillowService, parse_zillow_email, parse_zillow_message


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


def fake_message(body, internal_date="1798464316000", subject="New Rental Match"):
    return {
        "snippet": body[:80],
        "internalDate": internal_date,
        "payload": {
            "headers": [{"name": "Subject", "value": subject}],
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
        row = parse_zillow_message(message)
        self.assertEqual(row["Date added"], "2026-12-28T13:25:16+00:00")
        self.assertEqual(row["Date posted"], "2026-12-28T13:25:16+00:00")

    def test_parse_message_without_internal_date(self):
        message = fake_message(REAL_BODY, internal_date="")
        row = parse_zillow_message(message)
        self.assertNotIn("Date added", row)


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

    def test_sync_marks_unparseable_messages_seen(self):
        self.transport.messages = {
            "msg-1": fake_message(REAL_BODY),
            "msg-bad": fake_message("Zillow redesigned this email", "completely new template"),
        }
        result = self.service.sync()
        self.assertEqual(result["unparsed"], 1)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(set(self.store.zillow_seen), {"msg-1", "msg-bad"})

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
        self.assertEqual(payload["fromAddress"], zillow.ZILLOW_FROM_ADDRESS)


if __name__ == "__main__":
    unittest.main()
