import csv
import base64
import io
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import gmail
from app import (
    CSV_FIELDS,
    DashboardHandler,
    DashboardServer,
    EmailService,
    StatusTransitionError,
    UnknownListingsError,
    parse_listings_csv,
)
from zillow import ZillowService
from tests.test_zillow import REAL_BODY, FakeTransport, fake_message


def listing(posting_id="1001", **values):
    row = {field: "" for field in CSV_FIELDS}
    row.update({"Posting ID": posting_id, "Title": "Test apartment"})
    row.update(values)
    return row


def csv_bytes(rows, extra_fields=()):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(CSV_FIELDS) + list(extra_fields))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


class InMemoryStore:
    """Store test double for HTTP and validation tests (MySQL is smoke-tested separately)."""

    def __init__(self, rows):
        self.rows = {}
        for row in rows:
            stored = dict(row)
            stored.pop("Interested", None)
            stored.setdefault("Status", "pending")
            self.rows[stored["Posting ID"]] = stored
        self.emails = []
        self.email_state = {}
        self.seen = []
        self.zillow_seen = {}

    def health(self):
        pass

    def snapshot(self):
        listings = [dict(self.rows[key]) for key in sorted(self.rows)]
        return {
            "count": len(listings),
            "listings": listings,
            "interestedIds": sorted(
                row["Posting ID"] for row in listings if row["Status"] == "interested"
            ),
            "lastModified": "2026-12-25T00:00:00+00:00",
        }

    def update_status(self, changes):
        updates = {change["postingId"]: change["status"] for change in changes}
        unknown = sorted(set(updates) - set(self.rows))
        if unknown:
            raise UnknownListingsError("Unknown posting ID(s): " + ", ".join(unknown))
        locked = sorted(
            key for key in updates
            if self.rows[key]["Status"] not in {"pending", "interested", "uninterested"}
        )
        if locked:
            raise StatusTransitionError(
                "Status must be pending, interested, or uninterested to change interest: " +
                ", ".join(locked)
            )
        for posting_id, status in updates.items():
            self.rows[posting_id]["Status"] = status

    def bulk_upsert(self, rows):
        existing = sum(row["Posting ID"] in self.rows for row in rows)
        for row in rows:
            posting_id = row["Posting ID"]
            stored = dict(self.rows.get(posting_id, {}))
            stored.update(row)
            stored.setdefault("Status", "pending")
            if not str(stored.get("Source") or "").strip():
                stored["Source"] = "craigslist"
            self.rows[posting_id] = stored
        return {"imported": len(rows), "inserted": len(rows) - existing, "updated": existing}

    # -- email thread store ----------------------------------------------

    def get_listing(self, posting_id):
        row = self.rows.get(posting_id)
        return dict(row) if row else None

    def insert_email(self, email):
        if any(row["gmail_message_id"] == email["gmail_message_id"] for row in self.emails):
            return None
        row = {
            "id": len(self.emails) + 1,
            "created_at": "2026-12-28T12:00:00+00:00",
            **email,
        }
        self.emails.append(row)
        return dict(row)

    def list_emails(self, posting_id):
        return [dict(row) for row in self.emails if row["posting_id"] == posting_id]

    def outreach_posting_ids(self):
        return sorted({
            row["posting_id"] for row in self.emails if row["direction"] == "outbound"
        })

    def mark_outreach_sent(self, posting_id):
        row = self.rows.get(posting_id)
        if row and row.get("Status") in {"pending", "interested", "uninterested"}:
            row["Status"] = "in progress"

    def get_email(self, email_id):
        for row in self.emails:
            if row["id"] == email_id:
                return dict(row)
        return None

    def known_gmail_message_ids(self):
        return {row["gmail_message_id"] for row in self.emails}

    def outbound_match_sets(self):
        message_ids, thread_ids = set(), set()
        for row in self.emails:
            if row["direction"] != "outbound":
                continue
            if row["gmail_thread_id"]:
                thread_ids.add(row["gmail_thread_id"])
            for token in str(row["message_id_header"] or "").split():
                token = token.strip("<>").lower()
                if token:
                    message_ids.add(token)
        return message_ids, thread_ids

    def posting_for_thread_id(self, thread_id):
        for row in self.emails:
            if row["direction"] == "outbound" and row["gmail_thread_id"] == thread_id:
                return row["posting_id"]
        return None

    def posting_for_message_id(self, message_id):
        normalized = str(message_id or "").strip("<>").lower()
        for row in self.emails:
            if row["direction"] != "outbound":
                continue
            tokens = {
                token.strip("<>").lower()
                for token in str(row["message_id_header"] or "").split()
            }
            if normalized in tokens:
                return row["posting_id"]
        return None

    def get_email_state(self, name):
        return self.email_state.get(name)

    def set_email_state(self, name, value):
        self.email_state[name] = value

    def seen_gmail_message_ids(self):
        return set(self.seen)

    def mark_gmail_message_seen(self, gmail_message_id):
        self.seen.append(gmail_message_id)

    def prune_seen_messages(self, days=14):
        pass

    def zillow_seen_message_ids(self):
        return set(self.zillow_seen)

    def mark_zillow_message_seen(self, gmail_message_id, posting_id=""):
        self.zillow_seen[gmail_message_id] = posting_id

    def prune_zillow_seen(self, days=45):
        pass


class CsvValidationTests(unittest.TestCase):
    def test_parse_preserves_all_fields_and_multiline_values(self):
        body = b"\xef\xbb\xbf" + csv_bytes([
            listing("1001", Notes="Line one\nLine two", **{"Base rent": "$2,500"}),
        ])
        rows = parse_listings_csv(body)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Posting ID"], "1001")
        self.assertEqual(rows[0]["Base rent"], "$2,500")
        self.assertEqual(rows[0]["Notes"], "Line one\nLine two")

    def test_legacy_interested_and_status_columns_are_ignored(self):
        self.assertEqual(len(CSV_FIELDS), 28)
        self.assertNotIn("Status", CSV_FIELDS)
        self.assertNotIn("Contact email", CSV_FIELDS)
        body = csv_bytes(
            [listing("1001", Interested="Y", Status="unavailable")],
            extra_fields=("Interested", "Status"),
        )
        rows = parse_listings_csv(body)
        self.assertNotIn("Interested", rows[0])
        self.assertNotIn("Status", rows[0])

    def test_parse_accepts_optional_contact_email_column(self):
        body = csv_bytes(
            [listing("1001", **{"Contact email": "relay@craigslist.org"})],
            extra_fields=("Contact email",),
        )
        rows = parse_listings_csv(body)
        self.assertEqual(rows[0]["Contact email"], "relay@craigslist.org")
        # Files without the column keep working and don't carry the key.
        rows = parse_listings_csv(csv_bytes([listing("1001")]))
        self.assertNotIn("Contact email", rows[0])

    def test_parse_accepts_optional_source_column(self):
        rows = parse_listings_csv(csv_bytes(
            [listing("1001", Source="zillow"), listing("1002", Source="")],
            extra_fields=("Source",),
        ))
        self.assertEqual(rows[0]["Source"], "zillow")
        self.assertEqual(rows[1]["Source"], "")
        # Files without the column keep working and don't carry the key.
        rows = parse_listings_csv(csv_bytes([listing("1001")]))
        self.assertNotIn("Source", rows[0])

    def test_parse_rejects_unknown_source_values(self):
        with self.assertRaisesRegex(ValueError, "unknown Source"):
            parse_listings_csv(csv_bytes(
                [listing("1001", Source="trulia")], extra_fields=("Source",)
            ))

    def test_parse_rejects_duplicate_ids_and_missing_columns(self):
        with self.assertRaisesRegex(ValueError, "Duplicate Posting ID"):
            parse_listings_csv(csv_bytes([listing("1001"), listing("1001")]))
        with self.assertRaisesRegex(ValueError, "Missing CSV column"):
            parse_listings_csv(b"Posting ID,Interested\n1001,Y\n")

    def test_parse_rejects_empty_files_empty_ids_and_extra_values(self):
        with self.assertRaisesRegex(ValueError, "at least one listing"):
            parse_listings_csv(csv_bytes([]))
        with self.assertRaisesRegex(ValueError, "empty Posting ID"):
            parse_listings_csv(csv_bytes([listing("")]))

        malformed = csv_bytes([listing("1001")]).decode("utf-8").splitlines()
        malformed[1] += ",extra"
        with self.assertRaisesRegex(ValueError, "too many values"):
            parse_listings_csv("\n".join(malformed))

    def test_request_validation_accepts_status_and_legacy_boolean(self):
        validated = DashboardHandler._validate_changes({"changes": [
            {"postingId": "1001", "status": "interested"},
            {"postingId": "1002", "interested": False},
        ]})
        self.assertEqual(validated[0]["status"], "interested")
        self.assertEqual(validated[1]["status"], "uninterested")

    def test_request_validation_rejects_ambiguous_or_invalid_changes(self):
        invalid_payloads = [
            {},
            {"changes": []},
            {"changes": [{"postingId": "1001", "interested": "yes"}]},
            {"changes": [{"postingId": "1001", "status": "pending"}]},
            {"changes": [{"postingId": "1001", "status": "unavailable"}]},
            {"changes": [{"postingId": "1001", "status": "interested", "interested": True}]},
            {"changes": [{"postingId": "", "status": "interested"}]},
            {"changes": [
                {"postingId": "1001", "status": "interested"},
                {"postingId": "1001", "status": "uninterested"},
            ]},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                DashboardHandler._validate_changes(payload)


class DashboardApiTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore([
            listing("2001", Notes="Unchanged"),
            listing("2002", Status="interested"),
        ])
        self.server = DashboardServer(("127.0.0.1", 0), DashboardHandler, self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = "http://127.0.0.1:{}".format(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, path, body, content_type):
        return Request(
            self.base_url + path,
            data=body,
            headers={"Content-Type": content_type},
            method="POST",
        )

    def status_request(self, posting_id, status, path="/api/status"):
        return self.request(
            path,
            json.dumps({"changes": [{"postingId": posting_id, "status": status}]}).encode("utf-8"),
            "application/json",
        )

    def test_get_and_status_round_trip(self):
        with urlopen(self.base_url + "/api/listings") as response:
            initial = json.load(response)
        self.assertEqual(initial["interestedIds"], ["2002"])
        self.assertEqual(initial["listings"][0]["Status"], "pending")
        self.assertNotIn("Interested", initial["listings"][0])

        with urlopen(self.status_request("2001", "interested")) as response:
            saved = json.load(response)
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["updated"], 1)
        self.assertEqual(saved["interestedIds"], ["2001", "2002"])
        self.assertEqual(saved["listings"][0]["Status"], "interested")
        self.assertEqual(saved["listings"][0]["Notes"], "Unchanged")

    def test_status_can_toggle_between_interested_and_uninterested(self):
        with urlopen(self.status_request("2002", "uninterested")) as response:
            saved = json.load(response)
        self.assertEqual(saved["listings"][1]["Status"], "uninterested")
        self.assertEqual(saved["interestedIds"], [])

        with urlopen(self.status_request("2002", "interested")) as response:
            saved = json.load(response)
        self.assertEqual(saved["listings"][1]["Status"], "interested")
        self.assertEqual(saved["interestedIds"], ["2002"])

    def test_status_cannot_change_in_progress_or_unavailable(self):
        for locked_status in ("in progress", "unavailable"):
            with self.subTest(status=locked_status):
                self.store.rows["2002"]["Status"] = locked_status
                with self.assertRaises(HTTPError) as context:
                    urlopen(self.status_request("2002", "interested"))
                self.assertEqual(context.exception.code, 409)
                self.assertIn("pending, interested, or uninterested", context.exception.read().decode())
                self.assertEqual(self.store.rows["2002"]["Status"], locked_status)

    def test_legacy_interested_endpoint_maps_to_status(self):
        body = json.dumps({"changes": [{"postingId": "2001", "interested": False}]}).encode()
        with urlopen(self.request("/api/interested", body, "application/json")) as response:
            saved = json.load(response)
        self.assertEqual(saved["listings"][0]["Status"], "uninterested")
        self.assertEqual(saved["interestedIds"], ["2002"])

    def test_bulk_endpoint_inserts_and_upserts_without_changing_status(self):
        request = self.request(
            "/api/listings/bulk",
            csv_bytes([listing("3001", Title="New apartment")]),
            "text/csv; charset=utf-8",
        )
        with urlopen(request) as response:
            imported = json.load(response)
        self.assertEqual(imported["imported"], 1)
        self.assertEqual(imported["inserted"], 1)
        self.assertEqual(imported["updated"], 0)
        self.assertEqual(imported["count"], 3)
        self.assertEqual(self.store.rows["3001"]["Status"], "pending")
        self.assertEqual(self.store.rows["3001"]["Source"], "craigslist")

        self.store.rows["3001"]["Status"] = "interested"
        request = self.request(
            "/api/listings/bulk",
            csv_bytes([listing("3001", Title="Updated apartment")]),
            "application/csv",
        )
        with urlopen(request) as response:
            imported = json.load(response)
        self.assertEqual(imported["updated"], 1)
        self.assertEqual(imported["inserted"], 0)
        self.assertEqual(self.store.rows["3001"]["Title"], "Updated apartment")
        self.assertEqual(self.store.rows["3001"]["Status"], "interested")

    def test_bulk_rejects_wrong_content_type_and_invalid_csv_without_changes(self):
        before = self.store.snapshot()
        cases = [
            (csv_bytes([listing("3001")]), "text/plain", 415),
            (b"Posting ID,Interested\n3001,Y\n", "text/csv", 400),
            (csv_bytes([listing("3001"), listing("3001")]), "text/csv", 400),
        ]
        for body, content_type, status in cases:
            with self.subTest(content_type=content_type, status=status):
                with self.assertRaises(HTTPError) as context:
                    urlopen(self.request("/api/listings/bulk", body, content_type))
                self.assertEqual(context.exception.code, status)
                self.assertEqual(self.store.snapshot(), before)

    def test_status_requires_json_and_unknown_ids_return_conflict(self):
        with self.assertRaises(HTTPError) as context:
            urlopen(self.request("/api/status", b"{}", "text/plain"))
        self.assertEqual(context.exception.code, 415)

        with self.assertRaises(HTTPError) as context:
            urlopen(self.status_request("missing", "interested"))
        self.assertEqual(context.exception.code, 409)

    def test_health_endpoint(self):
        with urlopen(self.base_url + "/api/health") as response:
            payload = json.load(response)
        self.assertEqual(payload, {"status": "ok"})


class ZillowSyncApiTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore([])
        self.transport = FakeTransport({
            "msg-1": fake_message(REAL_BODY),
            "msg-2": fake_message(
                REAL_BODY.replace("5Xj398", "8Xy123")
                .replace("950 Franklin St APT 59", "255 King St #T2-305")
                .replace("$4,300/mo", "$4,485/mo")
                .replace("$4,300 per month", "$4,485 per month")
            ),
        })
        self.server = DashboardServer(
            ("127.0.0.1", 0), DashboardHandler, self.store,
            zillow=ZillowService(self.store, self.transport, 600),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = "http://127.0.0.1:{}".format(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_post_sync_ingests_zillow_listings(self):
        with urlopen(Request(
            self.base_url + "/api/zillow/sync", data=b"", method="POST"
        )) as response:
            payload = json.load(response)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["inserted"], 2)
        row = self.store.rows["zillow-5Xj398"]
        self.assertEqual(row["Source"], "zillow")
        self.assertEqual(row["Address"], "950 Franklin St APT 59")
        self.assertEqual(row["Base rent"], "4300")
        self.assertEqual(row["Pet policy"], "Pets")
        self.assertEqual(
            row["Direct URL"],
            "https://www.zillow.com/apartments/san-francisco-ca/950-franklin-street/5Xj398/",
        )

        # Repeated syncs are idempotent (alerts already marked seen).
        with urlopen(Request(
            self.base_url + "/api/zillow/sync", data=b"", method="POST"
        )) as response:
            payload = json.load(response)
        self.assertEqual(payload["candidates"], 0)
        self.assertEqual(payload["inserted"], 0)

    def test_get_sync_reports_status(self):
        with urlopen(self.base_url + "/api/zillow/sync") as response:
            payload = json.load(response)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["gmailConfigured"])
        self.assertEqual(payload["pollSeconds"], 600)

    def test_sync_without_gmail_returns_service_unavailable(self):
        server = DashboardServer(
            ("127.0.0.1", 0), DashboardHandler, self.store,
            zillow=ZillowService(self.store, None),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = "http://127.0.0.1:{}".format(server.server_address[1])
        try:
            with self.assertRaises(HTTPError) as context:
                urlopen(Request(
                    base_url + "/api/zillow/sync", data=b"", method="POST"
                ))
            self.assertEqual(context.exception.code, 503)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
