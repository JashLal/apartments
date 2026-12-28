#!/usr/bin/env python3
"""Minimal Gmail API client for the apartment dashboard's email transport.

Implements the polling design from docs/email-gmail.md using only the
standard library: OAuth refresh-token exchange plus the handful of REST
endpoints the dashboard needs (messages.send, messages.get, messages.list,
history.list, labels list/create, users.getProfile).

The transport deliberately never modifies messages it cannot attribute to an
apartment thread (see the privacy note in docs/email-gmail.md).
"""

import base64
import email.message
import email.utils
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://gmail.googleapis.com/gmail/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"

# gmail.send covers send + drafts; gmail.modify covers read + labels.
GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
)
APARTMENTS_LABEL = "Apartments"

ENV_CLIENT_ID = "GMAIL_OAUTH_CLIENT_ID"
ENV_CLIENT_SECRET = "GMAIL_OAUTH_CLIENT_SECRET"
ENV_REFRESH_TOKEN = "GMAIL_OAUTH_REFRESH_TOKEN"
ENV_FROM_ADDRESS = "GMAIL_FROM_ADDRESS"
ENV_SYNC_QUERY = "GMAIL_SYNC_QUERY"

# Fallback query for reply polling (docs/email-gmail.md). The incremental
# history.list path is the primary mechanism and already touches only threads
# the app sent to; this query runs only when the stored historyId is missing
# (first run) or has expired (long offline). It deliberately excludes Gmail's
# bulk categories — real landlord replies are person-to-person Primary mail —
# and avoids `in:inbox` so a reply the user archives before a poll still
# matches. Override with GMAIL_SYNC_QUERY if the shape ever needs tuning.
SEARCH_QUERY = (
    "from:-me newer_than:7d "
    "-category:social -category:promotions "
    "-category:updates -category:forums"
)

_HEADER_CACHE_MARGIN_SECONDS = 60
_HTTP_TIMEOUT_SECONDS = 30


class GmailError(RuntimeError):
    """Base class for every error this module raises."""


class GmailConfigError(GmailError):
    """The GMAIL_* environment variables are missing or incomplete."""


class GmailAuthError(GmailError):
    """The refresh token could not be exchanged for an access token."""


class GmailApiError(GmailError):
    """The Gmail API returned a non-2xx response."""

    def __init__(self, status, message):
        super().__init__("Gmail API error {}: {}".format(status, message))
        self.status = status


class GmailHistoryExpired(GmailApiError):
    """The stored historyId is too old; fall back to the search query."""


def _clean_recipient(value):
    """Accept a pasted mailto: link or bare address; return the address."""
    address = str(value or "").strip()
    if address.lower().startswith("mailto:"):
        address = address[len("mailto:"):].strip()
    address = address.lstrip("<").rstrip(">")
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", address):
        raise ValueError("Enter a valid recipient email address.")
    return address


def clean_cc(value):
    """Validate an optional comma-separated Cc list; '' means no Cc header."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    addresses = [item.strip() for item in raw.split(",") if item.strip()]
    if not addresses:
        return ""
    return ", ".join(_clean_recipient(address) for address in addresses)


def extract_header_ids(value):
    """Pull the <message-id> tokens out of an In-Reply-To/References header."""
    return {token.lower() for token in re.findall(r"<([^<>]+)>", str(value or ""))}


def build_mime_message(from_address, to, subject, body, cc=None,
                       thread_id=None, in_reply_to=None, references=None):
    """Compose the MIME message Gmail's messages.send expects."""
    message = email.message.EmailMessage()
    message["From"] = from_address
    message["To"] = to
    if cc:
        message["Cc"] = cc
    message["Subject"] = str(subject or "").strip() or "(no subject)"
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    if references:
        message["References"] = references
    message.set_content(str(body or "").strip() + "\n")
    return message


def decode_body(data):
    """Decode a base64url payload part as UTF-8 text."""
    if not data:
        return ""
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding).decode("utf-8", "replace")


def extract_body(payload):
    """Best-effort plain-text body extraction from a message payload."""
    if not payload:
        return ""
    body = payload.get("body") or {}
    if body.get("data") and "plain" in str(payload.get("mimeType", "")):
        return decode_body(body["data"]).strip()
    for part in payload.get("parts") or []:
        text = extract_body(part)
        if text:
            return text
    if body.get("data"):
        return decode_body(body["data"]).strip()
    return ""


def get_header(message, name):
    """Case-insensitive header lookup on a Gmail message payload."""
    for header in (message.get("payload") or {}).get("headers") or []:
        if str(header.get("name", "")).lower() == name.lower():
            return str(header.get("value", "")).strip()
    return ""


def parse_internal_date(message):
    """Convert Gmail's epoch-millis internalDate to a UTC datetime, or None."""
    raw = str(message.get("internalDate") or "")
    if not raw.isdigit():
        return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(int(raw) / 1000, tz=timezone.utc)


class _AccessToken:
    """Caches the OAuth access token and refreshes it when near expiry."""

    def __init__(self, client_id, client_secret, refresh_token):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self._lock = threading.Lock()
        self._token = None
        self._expires_at = 0.0

    def get(self):
        with self._lock:
            if self._token and time.monotonic() < self._expires_at:
                return self._token
            payload = urllib.parse.urlencode({
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }).encode("utf-8")
            request = urllib.request.Request(
                TOKEN_URL,
                data=payload,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            try:
                with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT_SECONDS) as response:
                    data = json.load(response)
            except urllib.error.HTTPError as error:
                detail = _read_error_body(error)
                raise GmailAuthError(
                    "Could not refresh the Gmail access token: {} {}".format(
                        error.code, detail
                    )
                ) from error
            except OSError as error:
                raise GmailAuthError(
                    "Could not reach Google's token endpoint: " + str(error)
                ) from error
            self._token = data.get("access_token")
            expires_in = data.get("expires_in") or 3600
            self._expires_at = (
                time.monotonic() + int(expires_in) - _HEADER_CACHE_MARGIN_SECONDS
            )
            if not self._token:
                raise GmailAuthError("Google's token response contained no access token.")
            return self._token

    def invalidate(self):
        with self._lock:
            self._token = None
            self._expires_at = 0.0


def _read_error_body(error):
    try:
        body = error.read().decode("utf-8", "replace")
        message = json.loads(body).get("error", {}).get("message")
        if message:
            return message
        return body[:300]
    except Exception:
        return ""


class GmailTransport:
    """The narrow Gmail surface used by the dashboard (send + scoped polling)."""

    def __init__(self, client_id, client_secret, refresh_token, from_address,
                 sync_query=SEARCH_QUERY):
        self.from_address = str(from_address or "").strip().lower()
        self.sync_query = sync_query
        self._token = _AccessToken(client_id, client_secret, refresh_token)
        self._label_cache = {}

    @staticmethod
    def is_configured(environ=None):
        environ = os.environ if environ is None else environ
        return all(environ.get(name) for name in (
            ENV_CLIENT_ID, ENV_CLIENT_SECRET, ENV_REFRESH_TOKEN, ENV_FROM_ADDRESS,
        ))

    @classmethod
    def from_environment(cls, environ=None):
        environ = os.environ if environ is None else environ
        missing = [
            name for name in (
                ENV_CLIENT_ID, ENV_CLIENT_SECRET, ENV_REFRESH_TOKEN, ENV_FROM_ADDRESS,
            ) if not environ.get(name)
        ]
        if missing:
            raise GmailConfigError(
                "Missing GMAIL_* environment variable(s): " + ", ".join(missing)
            )
        return cls(
            environ[ENV_CLIENT_ID],
            environ[ENV_CLIENT_SECRET],
            environ[ENV_REFRESH_TOKEN],
            environ[ENV_FROM_ADDRESS],
            sync_query=environ.get(ENV_SYNC_QUERY) or SEARCH_QUERY,
        )

    def request(self, method, path, body=None, params=None):
        """Call the Gmail API; refresh the token once on a 401 and retry."""
        url = API_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        for attempt in range(2):
            request = urllib.request.Request(
                url,
                method=method,
                data=json.dumps(body).encode("utf-8") if body is not None else None,
                headers={
                    "Authorization": "Bearer " + self._token.get(),
                    "Content-Type": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(
                    request, timeout=_HTTP_TIMEOUT_SECONDS
                ) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                detail = _read_error_body(error)
                if error.code == 401 and attempt == 0:
                    self._token.invalidate()
                    continue
                if error.code == 404 and path.startswith("/users/me/history"):
                    raise GmailHistoryExpired(404, detail or "historyId is too old")
                raise GmailApiError(error.code, detail or "request failed") from error
            except OSError as error:
                raise GmailApiError(0, "could not reach Gmail: " + str(error)) from error
        raise GmailApiError(500, "unreachable")

    def profile(self):
        return self.request("GET", "/users/me/profile")

    def label_id(self, name=APARTMENTS_LABEL):
        """Return the label's id, creating the label if it does not exist."""
        if name in self._label_cache:
            return self._label_cache[name]
        labels = self.request("GET", "/users/me/labels").get("labels") or []
        for label in labels:
            if label.get("name") == name:
                self._label_cache[name] = label["id"]
                return label["id"]
        created = self.request("POST", "/users/me/labels", body={
            "name": name,
            "labelListVisibility": "labelShow",
            "messageListVisibility": "show",
        })
        self._label_cache[name] = created["id"]
        return created["id"]

    def send_message(self, to, subject, body, cc=None,
                     thread_id=None, in_reply_to=None, references=None):
        """Send a message; returns {id, threadId, labelIds} from the API."""
        message = build_mime_message(
            self.from_address, to, subject, body, cc=cc,
            thread_id=thread_id, in_reply_to=in_reply_to, references=references,
        )
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        payload = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
        return self.request("POST", "/users/me/messages/send", body=payload)

    def get_message(self, gmail_message_id, headers=None):
        """Fetch a message: metadata-only for a header list, else the full body."""
        params = {"format": "metadata"} if headers else {"format": "full"}
        if headers:
            params["metadataHeaders"] = headers
        return self.request(
            "GET", "/users/me/messages/" + urllib.parse.quote(gmail_message_id),
            params=params,
        )

    def add_label(self, gmail_message_id, label_id):
        return self.request(
            "POST",
            "/users/me/messages/{}/modify".format(urllib.parse.quote(gmail_message_id)),
            body={"addLabelIds": [label_id]},
        )

    def history_messages(self, start_history_id):
        """messages added since a historyId: ([{id, threadId}], latestHistoryId)."""
        messages = []
        page_token = None
        latest_history_id = None
        while True:
            params = {
                "startHistoryId": start_history_id,
                "historyTypes": "messageAdded",
                "maxResults": 500,
            }
            if page_token:
                params["pageToken"] = page_token
            data = self.request("GET", "/users/me/history", params=params)
            latest_history_id = data.get("historyId") or latest_history_id
            seen = {item["id"] for item in messages}
            for record in data.get("history") or []:
                for item in record.get("messages") or []:
                    if item["id"] not in seen:
                        messages.append({
                            "id": item["id"],
                            "threadId": item.get("threadId", ""),
                        })
                        seen.add(item["id"])
            page_token = data.get("nextPageToken")
            if not page_token:
                return messages, latest_history_id

    def search_messages(self, query=None):
        """Message ids matching a search query (ids only, no content fetched)."""
        if query is None:
            query = self.sync_query
        message_ids = []
        page_token = None
        while True:
            params = {"q": query, "maxResults": 500}
            if page_token:
                params["pageToken"] = page_token
            data = self.request("GET", "/users/me/messages", params=params)
            message_ids.extend(
                item["id"] for item in data.get("messages") or []
            )
            page_token = data.get("nextPageToken")
            if not page_token:
                return message_ids

    def is_from_me(self, message):
        from_header = get_header(message, "From").lower()
        return bool(self.from_address) and self.from_address in from_header
