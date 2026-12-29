import http.cookiejar
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor, urlopen

import auth
from app import (
    CSV_FIELDS,
    DashboardHandler,
    DashboardServer,
    EmailService,
    UnknownListingsError,
)
from tests.test_zillow import REAL_BODY, FakeTransport, fake_message
from zillow import ZillowService

TEST_PASSWORD = "correct-horse-battery"
JENIE_PASSWORD = "second-staple-battery"


def listing(posting_id="1001", **values):
    row = {field: "" for field in CSV_FIELDS}
    row.update({"Posting ID": posting_id, "Title": "Test apartment"})
    row.update(values)
    return row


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
        # auth state
        self.users = {}
        self.sessions = {}
        self.login_attempts = []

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

    def listing_rows(self):
        return [dict(self.rows[key]) for key in sorted(self.rows)]

    def update_status(self, changes):
        updates = {change["postingId"]: change["status"] for change in changes}
        unknown = sorted(set(updates) - set(self.rows))
        if unknown:
            raise UnknownListingsError("Unknown posting ID(s): " + ", ".join(unknown))
        for posting_id, status in updates.items():
            self.rows[posting_id]["Status"] = status
            if not self.rows[posting_id].get("Seen at"):
                self.rows[posting_id]["Seen at"] = "2026-12-29T00:00:00+00:00"

    def mark_seen(self, posting_ids):
        changed = 0
        for posting_id in posting_ids:
            row = self.rows.get(posting_id)
            if row and not row.get("Seen at"):
                row["Seen at"] = "2026-12-29T00:00:00+00:00"
                changed += 1
        return changed

    def mark_unavailable(self, posting_ids):
        """Scraper-set unavailable status; mirrors the MySQL WHERE guard."""
        changed = 0
        for posting_id in posting_ids:
            row = self.rows.get(posting_id)
            if not row or row.get("Status") in ("unavailable", "uninterested"):
                continue
            row["Status"] = "unavailable"
            changed += 1
        return changed

    def bulk_upsert(self, rows):
        existing = sum(row["Posting ID"] in self.rows for row in rows)
        for row in rows:
            posting_id = row["Posting ID"]
            stored = dict(self.rows.get(posting_id, {}))
            # Workflow status (and the detail marker's set-once semantics) are
            # owned by the store, mirroring the SQL upsert.
            stored.update(
                {key: value for key, value in row.items() if key != "Status"}
            )
            stored.setdefault("Status", "pending")
            if not str(stored.get("Source") or "").strip():
                stored["Source"] = "craigslist"
            if row.get("_detail_parsed"):
                stored["_detail_parsed"] = row["_detail_parsed"]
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

    def outreach_thread_counts(self):
        outbound_ids = set(self.outreach_posting_ids())
        counts = {}
        for row in self.emails:
            pid = row["posting_id"]
            if pid in outbound_ids:
                counts[pid] = counts.get(pid, 0) + 1
        return counts

    def mark_outreach_sent(self, posting_id):
        row = self.rows.get(posting_id)
        if row and row.get("Status") in {"pending", "interested", "uninterested"}:
            row["Status"] = "in progress"
            if not row.get("Seen at"):
                row["Seen at"] = "2026-12-29T00:00:00+00:00"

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

    # -- auth store --------------------------------------------------------

    def create_user(self, username, password_hash):
        if username in self.users:
            return False
        self.users[username] = password_hash
        return True

    def get_user(self, username):
        if username not in self.users:
            return None
        return {"username": username, "password_hash": self.users[username]}

    def set_user_password(self, username, password_hash):
        if username not in self.users:
            return False
        self.users[username] = password_hash
        return True

    def create_session(self, username, token_hash):
        self.sessions[token_hash] = {
            "username": username,
            "last_seen_at": None,
            "expires_at": "3000-01-01 00:00:00",
        }

    def get_session(self, token_hash):
        return dict(self.sessions[token_hash]) if token_hash in self.sessions else None

    def touch_session(self, token_hash):
        if token_hash in self.sessions:
            self.sessions[token_hash]["last_seen_at"] = "2026-01-01 00:00:00"

    def delete_session(self, token_hash):
        self.sessions.pop(token_hash, None)

    def delete_user_sessions(self, username):
        self.sessions = {
            token_hash: session
            for token_hash, session in self.sessions.items()
            if session["username"] != username
        }

    def record_login_failure(self, ip, username):
        self.login_attempts.append({"ip": ip, "username": username})

    def login_failure_counts(self, ip, username):
        return (
            sum(1 for attempt in self.login_attempts if attempt["ip"] == ip),
            sum(1 for attempt in self.login_attempts if attempt["username"] == username),
        )

    def clear_login_failures(self, ip, username):
        self.login_attempts = [
            attempt for attempt in self.login_attempts
            if not (attempt["ip"] == ip and attempt["username"] == username)
        ]


class AuthenticatedTestCase(unittest.TestCase):
    """Starts a dashboard server with bootstrapped accounts and a cookie jar.

    The jar signs in as 'jash' once; every request through self.opener
    carries the session cookie automatically.
    """

    def start_server(self, store, **server_kwargs):
        auth.AuthService(store).bootstrap_accounts({
            "JASH_PASSWORD": TEST_PASSWORD,
            "JENIE_PASSWORD": JENIE_PASSWORD,
        })
        self.store = store
        self.server = DashboardServer(
            ("127.0.0.1", 0), DashboardHandler, store, **server_kwargs
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = "http://127.0.0.1:{}".format(self.server.server_address[1])
        self.jar = http.cookiejar.CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.jar))
        login_headers = {"Content-Type": "application/json"}
        if getattr(self.server, "public_url", None):
            # With PUBLIC_URL set even the login POST needs a matching Origin.
            login_headers["Origin"] = self.server.public_url
        with self.opener.open(Request(
            self.base_url + "/api/login",
            data=json.dumps({"username": "jash", "password": TEST_PASSWORD}).encode(),
            headers=login_headers,
            method="POST",
        )) as response:
            # Keep the raw cookie pair too: production marks it Secure, and
            # cookie jars rightly refuse to send Secure cookies over http.
            self.session_cookie = (response.headers.get("Set-Cookie") or "").split(";", 1)[0]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, path, body=b"", content_type="application/json"):
        return Request(
            self.base_url + path,
            data=body,
            headers={"Content-Type": content_type},
            method="POST",
        )

    def login_request(self, username, password, base_url=None):
        return Request(
            (base_url or self.base_url) + "/api/login",
            data=json.dumps({"username": username, "password": password}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )


class RequestValidationTests(unittest.TestCase):
    def test_request_validation_accepts_status_and_legacy_boolean(self):
        validated = DashboardHandler._validate_changes({"changes": [
            {"postingId": "1001", "status": "interested"},
            {"postingId": "1002", "interested": False},
        ]})
        self.assertEqual(validated[0]["status"], "interested")
        self.assertEqual(validated[1]["status"], "uninterested")

    def test_request_validation_accepts_every_workflow_status(self):
        for status in ("pending", "interested", "in progress", "unavailable", "uninterested"):
            with self.subTest(status=status):
                validated = DashboardHandler._validate_changes(
                    {"changes": [{"postingId": "1001", "status": status}]}
                )
                self.assertEqual(validated[0]["status"], status)

    def test_request_validation_rejects_ambiguous_or_invalid_changes(self):
        invalid_payloads = [
            {},
            {"changes": []},
            {"changes": [{"postingId": "1001", "interested": "yes"}]},
            {"changes": [{"postingId": "1001", "status": "archived"}]},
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


class AuthenticationTests(AuthenticatedTestCase):
    def setUp(self):
        self.start_server(InMemoryStore([]))

    def test_health_is_public_and_login_sets_cookie(self):
        with urlopen(self.base_url + "/api/health") as response:
            self.assertEqual(json.load(response), {"status": "ok"})
        # start_server() already logged in through the jar.
        self.assertTrue(
            any(cookie.name == auth.SESSION_COOKIE for cookie in self.jar)
        )

    def test_unauthenticated_api_calls_return_401(self):
        for path in ("/api/listings", "/api/email/config", "/api/emails", "/api/zillow/sync"):
            with self.subTest(path=path):
                with self.assertRaises(HTTPError) as context:
                    urlopen(self.base_url + path)
                self.assertEqual(context.exception.code, 401)

    def test_login_rejects_wrong_password_and_unknown_user_identically(self):
        fresh_jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(fresh_jar))
        for username, password in (("jash", "wrong password"), ("nobody", TEST_PASSWORD)):
            with self.subTest(username=username):
                with self.assertRaises(HTTPError) as context:
                    opener.open(self.login_request(username, password))
                self.assertEqual(context.exception.code, 401)
                body = context.exception.read().decode()
                self.assertIn("Invalid username or password.", body)
                # No enumeration: identical message for both cases.
                self.assertEqual(body.count("Invalid"), 1)

    def test_second_account_can_sign_in(self):
        fresh_jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(fresh_jar))
        with opener.open(self.login_request("jenie", JENIE_PASSWORD)) as response:
            self.assertTrue(json.load(response)["ok"])

    def test_logout_revokes_the_session(self):
        with self.opener.open(self.request("/api/logout")) as response:
            self.assertTrue(json.load(response)["ok"])
        # The cookie may still be in the jar, but the session is gone.
        with self.assertRaises(HTTPError) as context:
            self.opener.open(self.base_url + "/api/listings")
        self.assertEqual(context.exception.code, 401)

    def test_login_rate_limit_locks_the_account(self):
        fresh_jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(fresh_jar))
        for _ in range(auth.MAX_ATTEMPTS_PER_ACCOUNT):
            with self.assertRaises(HTTPError) as context:
                opener.open(self.login_request("jash", "wrong password"))
            self.assertEqual(context.exception.code, 401)
        # The 11th attempt is locked out even with the correct password.
        with self.assertRaises(HTTPError) as context:
            opener.open(self.login_request("jash", TEST_PASSWORD))
        self.assertEqual(context.exception.code, 429)

    def test_successful_login_clears_the_attempt_budget(self):
        fresh_jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(fresh_jar))
        for _ in range(auth.MAX_ATTEMPTS_PER_ACCOUNT - 1):
            with self.assertRaises(HTTPError):
                opener.open(self.login_request("jenie", "wrong password"))
        # A successful login resets the count...
        with opener.open(self.login_request("jenie", JENIE_PASSWORD)):
            pass
        # ...so one more failure is still just a 401, not a lockout.
        with self.assertRaises(HTTPError) as context:
            opener.open(self.login_request("jenie", "wrong password"))
        self.assertEqual(context.exception.code, 401)


class OriginCheckTests(AuthenticatedTestCase):
    """CSRF defense: with PUBLIC_URL set, writes need a matching Origin."""

    PUBLIC_URL = "https://apartments.uxj.io"

    def setUp(self):
        self.start_server(InMemoryStore([listing("2001")]), public_url=self.PUBLIC_URL)

    def post_status(self, origin=None):
        headers = {"Content-Type": "application/json", "Cookie": self.session_cookie}
        if origin is not None:
            headers["Origin"] = origin
        return Request(
            self.base_url + "/api/status",
            data=json.dumps(
                {"changes": [{"postingId": "2001", "status": "interested"}]}
            ).encode(),
            headers=headers,
            method="POST",
        )

    def test_missing_or_wrong_origin_is_rejected(self):
        for origin in (None, "https://evil.example"):
            with self.subTest(origin=origin):
                with self.assertRaises(HTTPError) as context:
                    urlopen(self.post_status(origin))
                self.assertEqual(context.exception.code, 403)
        self.assertEqual(self.store.rows["2001"]["Status"], "pending")

    def test_matching_origin_is_accepted(self):
        with urlopen(self.post_status(self.PUBLIC_URL)) as response:
            payload = json.load(response)
        self.assertTrue(payload["ok"])
        self.assertEqual(self.store.rows["2001"]["Status"], "interested")

    def test_login_also_requires_the_origin_header(self):
        fresh_jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(fresh_jar))
        request = self.login_request("jash", TEST_PASSWORD)
        request.add_header("Origin", "https://evil.example")
        with self.assertRaises(HTTPError) as context:
            opener.open(request)
        self.assertEqual(context.exception.code, 403)


class DashboardApiTests(AuthenticatedTestCase):
    def setUp(self):
        self.start_server(InMemoryStore([
            listing("2001", Notes="Unchanged"),
            listing("2002", Status="interested"),
        ]))

    def status_request(self, posting_id, status, path="/api/status"):
        return self.request(
            path,
            json.dumps({"changes": [{"postingId": posting_id, "status": status}]}).encode("utf-8"),
        )

    def test_get_and_status_round_trip(self):
        with self.opener.open(self.base_url + "/api/listings") as response:
            initial = json.load(response)
        self.assertEqual(initial["interestedIds"], ["2002"])
        self.assertEqual(initial["listings"][0]["Status"], "pending")
        self.assertNotIn("Interested", initial["listings"][0])

        with self.opener.open(self.status_request("2001", "interested")) as response:
            saved = json.load(response)
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["updated"], 1)
        self.assertEqual(saved["interestedIds"], ["2001", "2002"])
        self.assertEqual(saved["listings"][0]["Status"], "interested")
        self.assertEqual(saved["listings"][0]["Notes"], "Unchanged")

    def test_status_can_toggle_between_interested_and_uninterested(self):
        with self.opener.open(self.status_request("2002", "uninterested")) as response:
            saved = json.load(response)
        self.assertEqual(saved["listings"][1]["Status"], "uninterested")
        self.assertEqual(saved["interestedIds"], [])

        with self.opener.open(self.status_request("2002", "interested")) as response:
            saved = json.load(response)
        self.assertEqual(saved["listings"][1]["Status"], "interested")
        self.assertEqual(saved["interestedIds"], ["2002"])

    def test_status_can_change_in_progress_or_unavailable(self):
        for locked_status in ("in progress", "unavailable"):
            with self.subTest(status=locked_status):
                self.store.rows["2002"]["Status"] = locked_status
                with self.opener.open(self.status_request("2002", "interested")) as response:
                    saved = json.load(response)
                self.assertEqual(saved["listings"][1]["Status"], "interested")
                self.assertEqual(self.store.rows["2002"]["Status"], "interested")

    def test_status_can_set_every_workflow_status(self):
        for status in ("pending", "in progress", "unavailable"):
            with self.subTest(status=status):
                with self.opener.open(self.status_request("2001", status)) as response:
                    saved = json.load(response)
                self.assertEqual(saved["listings"][0]["Status"], status)
                self.store.rows["2001"]["Status"] = "pending"

    def test_legacy_interested_endpoint_maps_to_status(self):
        body = json.dumps({"changes": [{"postingId": "2001", "interested": False}]}).encode()
        with self.opener.open(self.request("/api/interested", body)) as response:
            saved = json.load(response)
        self.assertEqual(saved["listings"][0]["Status"], "uninterested")
        self.assertEqual(saved["interestedIds"], ["2002"])

    def test_status_requires_json_and_unknown_ids_return_conflict(self):
        with self.assertRaises(HTTPError) as context:
            self.opener.open(self.request("/api/status", b"{}", "text/plain"))
        self.assertEqual(context.exception.code, 415)

        with self.assertRaises(HTTPError) as context:
            self.opener.open(self.status_request("missing", "interested"))
        self.assertEqual(context.exception.code, 409)

    def test_health_endpoint(self):
        with urlopen(self.base_url + "/api/health") as response:
            payload = json.load(response)
        self.assertEqual(payload, {"status": "ok"})

    def test_mark_seen_is_idempotent(self):
        body = json.dumps({"postingId": "2001"}).encode("utf-8")
        with self.opener.open(self.request("/api/seen", body)) as response:
            payload = json.load(response)
        self.assertEqual(payload, {"ok": True, "updated": 1})
        self.assertTrue(self.store.rows["2001"]["Seen at"])

        with self.opener.open(self.request("/api/seen", body)) as response:
            payload = json.load(response)
        self.assertEqual(payload, {"ok": True, "updated": 0})


class ZillowSyncApiTests(AuthenticatedTestCase):
    def setUp(self):
        store = InMemoryStore([])
        transport = FakeTransport({
            "msg-1": fake_message(REAL_BODY),
            "msg-2": fake_message(
                REAL_BODY.replace("5Xj398", "8Xy123")
                .replace("950 Franklin St APT 59", "255 King St #T2-305")
                .replace("$4,300/mo", "$4,485/mo")
                .replace("$4,300 per month", "$4,485 per month")
            ),
        })
        self.start_server(
            store,
            zillow=ZillowService(store, transport, 600),
        )

    def test_post_sync_ingests_zillow_listings(self):
        with self.opener.open(self.request("/api/zillow/sync")) as response:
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
        with self.opener.open(self.request("/api/zillow/sync")) as response:
            payload = json.load(response)
        self.assertEqual(payload["candidates"], 0)
        self.assertEqual(payload["inserted"], 0)

    def test_get_sync_reports_status(self):
        with self.opener.open(self.base_url + "/api/zillow/sync") as response:
            payload = json.load(response)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["gmailConfigured"])
        self.assertEqual(payload["pollSeconds"], 600)

    def test_sync_without_gmail_returns_service_unavailable(self):
        store = InMemoryStore([])
        server = DashboardServer(
            ("127.0.0.1", 0), DashboardHandler, store,
            zillow=ZillowService(store, None),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = "http://127.0.0.1:{}".format(server.server_address[1])
        jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(jar))
        try:
            auth.AuthService(store).bootstrap_accounts({
                "JASH_PASSWORD": TEST_PASSWORD,
                "JENIE_PASSWORD": JENIE_PASSWORD,
            })
            opener.open(Request(
                base_url + "/api/login",
                data=json.dumps({"username": "jash", "password": TEST_PASSWORD}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            ))
            with self.assertRaises(HTTPError) as context:
                opener.open(Request(base_url + "/api/zillow/sync", data=b"", method="POST"))
            self.assertEqual(context.exception.code, 503)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
