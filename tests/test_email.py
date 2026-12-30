import base64
import http.cookiejar
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor, urlopen

import auth
import email_service
import gmail
from app import DashboardHandler, DashboardServer, EmailService
from test_app import TEST_PASSWORD, InMemoryStore, listing


class FakeTransport:
    """GmailTransport test double: records sends, serves canned messages."""

    from_address = "jlal170700@gmail.com"

    def __init__(self):
        self.sent = []
        self.labeled = []
        self.search_results = []
        self.search_calls = 0
        self.history_result = None
        self.messages = {}

    def label_id(self, name="Apartments"):
        return "LabelId_Apartments"

    def send_message(self, to, subject, body, cc=None,
                     thread_id=None, in_reply_to=None, references=None):
        index = len(self.sent) + 1
        gmail_id = "gm-out-{}".format(index)
        thread = thread_id or "th-{}".format(index)
        self.sent.append({
            "to": to, "subject": subject, "body": body, "cc": cc,
            "thread_id": thread_id, "in_reply_to": in_reply_to,
            "references": references,
        })
        self.messages[gmail_id] = {
            "id": gmail_id,
            "threadId": thread,
            "internalDate": "1790000000000",
            "payload": {"headers": [
                {"name": "From", "value": self.from_address},
                {"name": "To", "value": to},
                {"name": "Subject", "value": subject},
                {"name": "Message-Id", "value": "<out-{}@mail.gmail.com>".format(index)},
            ]},
        }
        return {"id": gmail_id, "threadId": thread, "labelIds": ["SENT"]}

    def get_message(self, gmail_message_id, headers=None):
        return self.messages[gmail_message_id]

    def add_label(self, gmail_message_id, label_id):
        self.labeled.append((gmail_message_id, label_id))

    def history_messages(self, start_history_id):
        if self.history_result is None:
            raise gmail.GmailHistoryExpired(404, "historyId is too old")
        return self.history_result

    def search_messages(self, query=None):
        self.search_calls += 1
        return list(self.search_results)

    def profile(self):
        return {"emailAddress": self.from_address, "historyId": "9000", "messagesTotal": 10}

    def is_from_me(self, message):
        return self.from_address in gmail.get_header(message, "From").lower()


def inbound_message(gmail_id, thread_id, from_address, subject, body, in_reply_to=None):
    headers = [
        {"name": "From", "value": from_address},
        {"name": "To", "value": "jlal170700@gmail.com"},
        {"name": "Subject", "value": subject},
        {"name": "Message-Id", "value": "<{}@landlord.example>".format(gmail_id)},
    ]
    if in_reply_to:
        headers.append({"name": "In-Reply-To", "value": in_reply_to})
    return {
        "id": gmail_id,
        "threadId": thread_id,
        "internalDate": "1790001000000",
        "payload": {
            "mimeType": "text/plain",
            "headers": headers,
            "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
        },
    }


class GmailHelperTests(unittest.TestCase):
    def test_clean_recipient_accepts_mailto_and_rejects_garbage(self):
        self.assertEqual(gmail._clean_recipient("mailto:x@y.z"), "x@y.z")
        self.assertEqual(gmail._clean_recipient(" <x@y.z> "), "x@y.z")
        for bad in ("", "not-an-email", "a@b", "a b@c.d"):
            with self.assertRaises(ValueError):
                gmail._clean_recipient(bad)

    def test_extract_header_ids_and_body(self):
        self.assertEqual(gmail.extract_header_ids("<a@x> <b@y>"), {"a@x", "b@y"})
        message = inbound_message("m1", "t1", "l@example.com", "Hi", "Yes it is available.")
        self.assertEqual(gmail.get_header(message, "Subject"), "Hi")
        self.assertEqual(gmail.extract_body(message["payload"]), "Yes it is available.")

    def test_build_mime_message_sets_thread_headers(self):
        message = gmail.build_mime_message(
            "me@example.com", "l@example.com", "Hello", "Body text",
            in_reply_to="<abc@x>", references="<abc@x>",
        )
        self.assertEqual(message["In-Reply-To"], "<abc@x>")
        self.assertEqual(message["References"], "<abc@x>")
        self.assertNotIn("Cc", message)
        self.assertIn("Body text", message.get_content())

        with_cc = gmail.build_mime_message(
            "me@example.com", "l@example.com", "Hello", "Body text",
            cc="nguyen.jenie@gmail.com",
        )
        self.assertEqual(with_cc["Cc"], "nguyen.jenie@gmail.com")

    def test_clean_cc_accepts_lists_and_rejects_garbage(self):
        self.assertEqual(gmail.clean_cc(""), "")
        self.assertEqual(gmail.clean_cc(None), "")
        self.assertEqual(gmail.clean_cc("a@b.co"), "a@b.co")
        self.assertEqual(
            gmail.clean_cc(" a@b.co , c@d.co "),
            "a@b.co, c@d.co",
        )
        with self.assertRaises(ValueError):
            gmail.clean_cc("a@b.co, not-an-email")

    def test_from_environment_uses_default_and_overridden_sync_query(self):
        environ = {
            "GMAIL_OAUTH_CLIENT_ID": "id",
            "GMAIL_OAUTH_CLIENT_SECRET": "secret",
            "GMAIL_OAUTH_REFRESH_TOKEN": "token",
            "GMAIL_FROM_ADDRESS": "ME@example.com",
        }
        transport = gmail.GmailTransport.from_environment(environ)
        self.assertEqual(transport.from_address, "me@example.com")
        self.assertEqual(transport.sync_query, gmail.SEARCH_QUERY)
        self.assertIn("-category:promotions", transport.sync_query)
        self.assertNotIn("in:inbox", transport.sync_query)

        environ["GMAIL_SYNC_QUERY"] = "from:-me newer_than:1d"
        transport = gmail.GmailTransport.from_environment(environ)
        self.assertEqual(transport.sync_query, "from:-me newer_than:1d")


class DefaultDraftTests(unittest.TestCase):
    def test_subject_and_body_use_address_and_omit_unstated_unit(self):
        row = listing("3001", Title="Sunny studio", Address="555 Ellis St",
                      **{"Unit number": "Not listed"})
        self.assertEqual(email_service.default_subject(row),
                         "Apartment inquiry — 555 Ellis St")
        self.assertIn("renting 555 Ellis St.", email_service.default_body(row))
        self.assertNotIn("Unit", email_service.default_body(row))

    def test_subject_and_body_include_unit_when_stated(self):
        row = listing("3002", Title="Sunny studio", Address="555 Ellis St",
                      **{"Unit number": "4"})
        self.assertEqual(email_service.default_subject(row),
                         "Apartment inquiry — 555 Ellis St — Unit 4")
        self.assertIn("renting 555 Ellis St — Unit 4.",
                      email_service.default_body(row))

    def test_subject_falls_back_to_title_then_plain(self):
        self.assertEqual(email_service.default_subject(listing("3003", Title="Loft")),
                         "Apartment inquiry — Loft")
        self.assertEqual(email_service.default_subject(
            listing("3004", Title="Loft", Address="Not listed")),
            "Apartment inquiry — Loft")
        self.assertEqual(email_service.default_subject(listing("3005", Title="")),
                         "Apartment inquiry")
        self.assertIn("[Address]",
                      email_service.default_body(listing("3005", Title="")))


class EmailOutreachTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore([
            listing("2001", Title="Sunny studio", Neighborhood="Tenderloin",
                    Address="555 Ellis St", Status="interested"),
            listing("2002", Status="pending"),
        ])
        self.transport = FakeTransport()
        self.service = EmailService(self.store, self.transport, poll_seconds=60)
        self.server = DashboardServer(
            ("127.0.0.1", 0), DashboardHandler, self.store, self.service
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = "http://127.0.0.1:{}".format(self.server.server_address[1])
        # Sign in once (all /api routes except /api/login and /api/health
        # require a session) and reuse the cookie jar for every request.
        auth.AuthService(self.store).bootstrap_accounts({
            "JASH_PASSWORD": TEST_PASSWORD,
            "JENIE_PASSWORD": "second-staple-battery",
        })
        self.jar = http.cookiejar.CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.jar))
        self.opener.open(Request(
            self.base_url + "/api/login",
            data=json.dumps({"username": "jash", "password": TEST_PASSWORD}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        ))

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

    def post_json(self, path, payload):
        request = self.request(path, json.dumps(payload).encode("utf-8"))
        with self.opener.open(request) as response:
            return json.load(response)

    def send_outreach(self, posting_id="2001", to="l@example.com", **extra):
        return self.post_json("/api/email/send", {
            "postingId": posting_id, "to": to, **extra
        })

    def test_sync_skips_mailbox_scan_before_any_outreach_exists(self):
        # Nothing has been sent yet, so no scan can match: the transport must
        # not be called at all.
        with self.opener.open(self.request("/api/emails/sync")) as response:
            result = json.load(response)
        self.assertEqual(
            result,
            {"ok": True, "newMessages": 0, "candidates": 0,
             "processed": 0, "deferred": 0},
        )
        self.assertEqual(self.transport.search_calls, 0)

        # After the first send, the fallback query runs and matches.
        self.send_outreach()
        self.transport.search_results = []
        with self.opener.open(self.request("/api/emails/sync")) as response:
            result = json.load(response)
        self.assertEqual(self.transport.search_calls, 1)

    def test_email_config_and_unconfigured_sync(self):
        with self.opener.open(self.base_url + "/api/email/config") as response:
            config = json.load(response)
        self.assertTrue(config["gmailConfigured"])
        self.assertEqual(config["fromAddress"], "jlal170700@gmail.com")

        unconfigured_store = InMemoryStore([listing("2001")])
        unconfigured = DashboardServer(
            ("127.0.0.1", 0), DashboardHandler, unconfigured_store,
            EmailService(unconfigured_store, None),
        )
        thread = threading.Thread(target=unconfigured.serve_forever, daemon=True)
        thread.start()
        try:
            base = "http://127.0.0.1:{}".format(unconfigured.server_address[1])
            auth.AuthService(unconfigured_store).bootstrap_accounts({
                "JASH_PASSWORD": TEST_PASSWORD,
            })
            jar = http.cookiejar.CookieJar()
            opener = build_opener(HTTPCookieProcessor(jar))
            opener.open(Request(
                base + "/api/login",
                data=json.dumps({"username": "jash", "password": TEST_PASSWORD}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            ))
            with opener.open(base + "/api/email/config") as response:
                self.assertFalse(json.load(response)["gmailConfigured"])
            with self.assertRaises(HTTPError) as context:
                opener.open(Request(base + "/api/emails/sync", data=b""))
            self.assertEqual(context.exception.code, 503)
        finally:
            unconfigured.shutdown()
            unconfigured.server_close()
            thread.join(timeout=2)

    def test_send_validates_payload_and_unknown_listing(self):
        cases = [
            {"to": "landlord@example.com"},
            {"postingId": "2001", "to": "not-an-email"},
            {"postingId": "2001", "to": "landlord@example.com", "replyToEmailId": 99},
        ]
        for payload in cases:
            with self.subTest(payload=payload), self.assertRaises(HTTPError) as context:
                self.post_json("/api/email/send", payload)
            self.assertEqual(context.exception.code, 400)

        with self.assertRaises(HTTPError) as context:
            self.send_outreach(posting_id="missing")
        self.assertEqual(context.exception.code, 409)

    def test_send_records_outbound_thread_and_labels_it(self):
        result = self.send_outreach(to="mailto:landlord@example.com")
        self.assertTrue(result["ok"])
        email = result["email"]
        self.assertEqual(email["direction"], "outbound")
        self.assertEqual(email["to"], "landlord@example.com")
        self.assertEqual(email["subject"], "Apartment inquiry — 555 Ellis St")
        self.assertIn("555 Ellis St", email["body"])
        self.assertIn("[12-month] lease", email["body"])
        self.assertIn("Jash Lal", email["body"])
        self.assertEqual(email["postingId"], "2001")

        # The Gmail identifiers were stored so replies can match.
        row = self.store.emails[0]
        self.assertEqual(row["gmail_message_id"], "gm-out-1")
        self.assertEqual(row["gmail_thread_id"], "th-1")
        self.assertEqual(row["message_id_header"], "<out-1@mail.gmail.com>")
        self.assertIn(("gm-out-1", "LabelId_Apartments"), self.transport.labeled)

        with self.opener.open(self.base_url + "/api/emails?postingId=2001") as response:
            thread_view = json.load(response)
        self.assertEqual(len(thread_view["emails"]), 1)
        self.assertEqual(thread_view["emails"][0]["subject"], email["subject"])

        with self.assertRaises(HTTPError) as context:
            self.opener.open(self.base_url + "/api/emails")
        self.assertEqual(context.exception.code, 400)

    def test_send_with_cc_sets_in_progress_and_outreach_status(self):
        result = self.send_outreach(
            to="landlord@example.com",
            cc="nguyen.jenie@gmail.com",
            body="intentionally left empty",
            subject="",
        )
        email = result["email"]
        self.assertEqual(email["cc"], "nguyen.jenie@gmail.com")
        self.assertEqual(email["body"], "intentionally left empty")
        self.assertEqual(self.transport.sent[0]["cc"], "nguyen.jenie@gmail.com")
        self.assertEqual(self.store.emails[0]["cc_address"], "nguyen.jenie@gmail.com")

        # Outreach sent: the listing moves to "in progress" and is reported
        # by the outreach-status endpoint so the UI can grey out Send.
        self.assertEqual(self.store.rows["2001"]["Status"], "in progress")
        with self.opener.open(self.base_url + "/api/emails/outreach") as response:
            status = json.load(response)
        self.assertEqual(status, {"ok": True, "postingIds": ["2001"], "counts": {"2001": 1}})

        # A non-decision status is left untouched.
        self.store.rows["2002"]["Status"] = "unavailable"
        self.send_outreach(posting_id="2002")
        self.assertEqual(self.store.rows["2002"]["Status"], "unavailable")
        with self.opener.open(self.base_url + "/api/emails/outreach") as response:
            status = json.load(response)
        self.assertEqual(status["postingIds"], ["2001", "2002"])
        self.assertEqual(status["counts"], {"2001": 1, "2002": 1})

    def test_send_validates_cc_and_allows_removing_it(self):
        with self.assertRaises(HTTPError) as context:
            self.send_outreach(cc="nguyen.jenie@gmail.com, not-an-email")
        self.assertEqual(context.exception.code, 400)

        # An emptied Cc line sends without a Cc header at all.
        result = self.send_outreach(cc="   ")
        self.assertEqual(result["email"]["cc"], "")
        self.assertIsNone(self.transport.sent[0]["cc"])

    def test_reply_within_thread_sets_in_reply_to_headers(self):
        self.send_outreach()

        result = self.send_outreach(replyToEmailId=1)
        self.assertTrue(result["ok"])
        sent = self.transport.sent[1]
        self.assertEqual(sent["thread_id"], "th-1")
        self.assertEqual(sent["in_reply_to"], "<out-1@mail.gmail.com>")
        self.assertEqual(sent["references"], "<out-1@mail.gmail.com>")
        self.assertTrue(sent["subject"].startswith("Re: "))

    def test_sync_matches_replies_by_thread_and_ignores_others(self):
        self.send_outreach()

        matched = inbound_message(
            "gm-in-1", "th-1", "landlord@example.com",
            "Re: Apartment inquiry — Sunny studio", "Yes, still available!",
            in_reply_to="<out-1@mail.gmail.com>",
        )
        unrelated = inbound_message(
            "gm-in-9", "th-9", "newsletter@example.com", "Weekly digest", "Buy now",
        )
        self.transport.messages["gm-in-1"] = matched
        self.transport.messages["gm-in-9"] = unrelated
        self.transport.search_results = ["gm-in-1", "gm-in-9"]

        with self.opener.open(self.request("/api/emails/sync")) as response:
            result = json.load(response)
        self.assertTrue(result["ok"])
        self.assertEqual(result["newMessages"], 1)
        self.assertEqual(result["candidates"], 2)
        self.assertEqual(self.store.get_email_state("history_id"), "9000")

        directions = [row["direction"] for row in self.store.emails]
        self.assertEqual(directions, ["outbound", "inbound"])
        inbound_row = self.store.emails[1]
        self.assertEqual(inbound_row["from_address"], "landlord@example.com")
        self.assertEqual(inbound_row["body"], "Yes, still available!")
        self.assertEqual(inbound_row["posting_id"], "2001")
        self.assertIn(("gm-in-1", "LabelId_Apartments"), self.transport.labeled)

        # The unrelated message was examined once and marked seen, so it is
        # never fetched again (quota + privacy).
        self.assertIn("gm-in-9", self.store.seen)

        # A second sync finds nothing new (dedupe by Gmail message id).
        with self.opener.open(self.request("/api/emails/sync")) as response:
            result = json.load(response)
        self.assertEqual(result["newMessages"], 0)
        self.assertEqual(result["candidates"], 0)

    def test_sync_matches_by_in_reply_to_without_shared_thread(self):
        self.send_outreach()

        stray_thread = inbound_message(
            "gm-in-2", "th-other", "landlord@example.com",
            "Re: Apartment inquiry", "Here are the photos.",
            in_reply_to="<out-1@mail.gmail.com>",
        )
        self.transport.messages["gm-in-2"] = stray_thread
        self.transport.search_results = ["gm-in-2"]

        with self.opener.open(self.request("/api/emails/sync")) as response:
            result = json.load(response)
        self.assertEqual(result["newMessages"], 1)
        self.assertEqual(self.store.emails[1]["posting_id"], "2001")

    def test_send_disabled_mode_blocks_sends_but_not_sync(self):
        # GMAIL_SEND_DISABLED mode: /api/email/send rejects, but scraping
        # and reply polling keep working through the same transport.
        self.service.send_disabled = True
        request = self.request("/api/email/send", json.dumps({
            "postingId": "2001", "to": "l@example.com", "body": "hi",
        }).encode("utf-8"))
        with self.assertRaises(HTTPError) as context:
            self.opener.open(request)
        self.assertEqual(context.exception.code, 405)
        self.assertEqual(self.transport.sent, [])
        self.assertEqual(self.store.emails, [])
        self.assertEqual(self.store.rows["2001"]["Status"], "interested")

        # The transport stays configured for polling.
        self.assertTrue(self.service.is_configured())
        with self.opener.open(self.request("/api/emails/sync")) as response:
            self.assertEqual(json.load(response)["ok"], True)

    def test_sync_uses_history_path_when_history_id_is_stored(self):
        self.send_outreach()
        self.store.set_email_state("history_id", "8000")

        reply = inbound_message(
            "gm-in-3", "th-1", "landlord@example.com", "Re: inquiry", "Sure, call me.",
        )
        self.transport.messages["gm-in-3"] = reply
        self.transport.search_results = []  # the search path must not run
        self.transport.history_result = (
            [{"id": "gm-in-3", "threadId": "th-1"}], "9001",
        )

        with self.opener.open(self.request("/api/emails/sync")) as response:
            result = json.load(response)
        self.assertEqual(result["newMessages"], 1)
        self.assertEqual(self.store.get_email_state("history_id"), "9001")
        self.assertEqual(self.store.emails[1]["gmail_message_id"], "gm-in-3")


if __name__ == "__main__":
    unittest.main()
