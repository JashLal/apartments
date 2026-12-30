#!/usr/bin/env python3
"""Email outreach service: send endpoint logic and scoped reply polling.

Glues the MySQL store (ApartmentStore, app.py) to the Gmail transport
(gmail.py) per docs/email-gmail.md:

- outbound sends are recorded with the identifiers Gmail assigns (message id,
  threadId, Message-ID header) so replies can be matched;
- inbound polling only keeps messages that are positively attributable to an
  apartment thread (In-Reply-To/References match a stored outbound Message-ID,
  or the Gmail threadId matches); everything else is fetched for matching
  headers only and never stored or modified.
"""

import re

import email.utils

import gmail
from gmail import (
    APARTMENTS_LABEL,
    GmailConfigError,
    extract_body,
    extract_header_ids,
    get_header,
    parse_internal_date,
)

EMAIL_ADDRESS_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_EMAIL_BODY_CHARS = 50000
# In-Reply-To/References can reference several stored outbound ids; keep the
# column wide enough for realistic chains.
MAX_HEADER_CHARS = 4000
# Cap the number of candidate messages examined per polling pass so one pass
# stays well inside Gmail's 250 quota-units-per-minute-per-user limit; the
# remainder (plus anything newly arrived) is picked up on the next pass.
MAX_CANDIDATES_PER_SYNC = 50


class EmailValidationError(ValueError):
    """The request payload is not a valid outreach request."""


class EmailSendDisabledError(RuntimeError):
    """Sending is disabled on this instance (GMAIL_SEND_DISABLED set)."""


# Placeholder values the scrapers write when a posting doesn't state
# something; treated as absent when composing outreach.
MISSING_LISTING_VALUES = {"", "not listed", "n/a", "na", "unknown", "tbd", "-", "—"}


def _listing_value(listing, key):
    value = (listing.get(key) or "").strip()
    return "" if value.lower() in MISSING_LISTING_VALUES else value


def outreach_address(listing):
    """Address with the unit appended only when the posting states one."""
    address = _listing_value(listing, "Address")
    if not address:
        return ""
    unit = _listing_value(listing, "Unit number")
    if unit:
        return "{} — Unit {}".format(address, unit)
    return address


def default_subject(listing):
    where = outreach_address(listing) or _listing_value(listing, "Title")
    if where:
        return "Apartment inquiry — {}".format(where)
    return "Apartment inquiry"


def default_body(listing):
    """Prefilled outreach draft; address and lease terms come from the listing
    when available, everything else keeps its bracketed placeholder."""
    address = outreach_address(listing) or "[Address]"
    lease = (listing.get("Lease terms") or "").strip() or "[12-month]"
    return "\n".join([
        "Hello,",
        "",
        "I’m interested in renting {}. I’m looking for a {} lease starting "
        "around [Date] for me and my partner, Jenie, as well as her pet "
        "Chihuahua, Mocha.".format(address, lease),
        "",
        "For context, I work full-time as a Software Engineer at Block and "
        "Jenie works full-time as a Business Analyst at Procentrix. We have "
        "good credit scores (766 and 848 respectively) and meet the 3x "
        "monthly income requirement. Happy to provide more details on our "
        "qualifications if desired.",
        "",
        "I’d love to schedule a tour. I’m available to view the unit on "
        "[Day/Time] or [Day/Time]. You can also reach me directly at "
        "(240) 515-5092.",
        "",
        "Best,",
        "Jash Lal",
    ])


def _iso(value):
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def email_api_row(row):
    """Public JSON shape for one stored email row (DB keys -> API keys)."""
    return {
        "id": row["id"],
        "postingId": row["posting_id"],
        "direction": row["direction"],
        "from": row["from_address"],
        "to": row["to_address"],
        "cc": row.get("cc_address", ""),
        "subject": row["subject"],
        "body": row["body"],
        "date": _iso(row["internal_date"]) or _iso(row["created_at"]),
        "messageId": row["message_id_header"],
        "inReplyTo": row["in_reply_to_header"],
    }


def _clean_header(value):
    return str(value or "").strip()[:MAX_HEADER_CHARS]


def _strip_subject_prefix(subject):
    return re.sub(r"^\s*(re|fw|fwd)\s*:\s*", "", str(subject or ""), flags=re.IGNORECASE)


class EmailService:
    """Dashboard-level email operations shared by the HTTP handlers and poller."""

    def __init__(self, store, transport=None, poll_seconds=None, send_disabled=False):
        self.store = store
        self.transport = transport
        self.poll_seconds = poll_seconds
        self.send_disabled = bool(send_disabled)
        self._sync_status = {
            "lastSyncAt": None,
            "lastNewMessages": 0,
            "lastError": None,
        }

    # -- configuration / status ------------------------------------------

    def is_configured(self):
        return self.transport is not None

    def config_payload(self):
        return {
            "ok": True,
            "gmailConfigured": self.transport is not None,
            "sendDisabled": self.send_disabled,
            "fromAddress": self.transport.from_address if self.transport else None,
            "pollSeconds": self.poll_seconds,
            "apartmentsLabel": APARTMENTS_LABEL,
            **self._sync_status,
        }

    def list_thread(self, posting_id):
        return {
            "ok": True,
            "postingId": posting_id,
            "emails": [email_api_row(row) for row in self.store.list_emails(posting_id)],
        }

    def outreach_status(self):
        """Posting ids that already have at least one outbound outreach email."""
        posting_ids = self.store.outreach_posting_ids()
        counts_fn = getattr(self.store, "outreach_thread_counts", None)
        counts = counts_fn() if callable(counts_fn) else {pid: 1 for pid in posting_ids}
        return {
            "ok": True,
            "postingIds": posting_ids,
            "counts": counts,
        }

    # -- sending ----------------------------------------------------------

    def send(self, payload):
        """Validate, send, and record one outreach (or in-thread reply) email."""
        if not isinstance(payload, dict):
            raise EmailValidationError("Expected a JSON object.")
        if self.send_disabled:
            raise EmailSendDisabledError(
                "Sending is disabled on this instance (GMAIL_SEND_DISABLED is set); "
                "email scraping and reply polling still run."
            )
        if self.transport is None:
            raise GmailConfigError(
                "Gmail is not configured. Set the GMAIL_* environment variables."
            )

        posting_id = str(payload.get("postingId") or "").strip()
        if not posting_id or len(posting_id) > 128:
            raise EmailValidationError("A non-empty postingId is required.")
        recipient = gmail._clean_recipient(payload.get("to"))
        try:
            cc = gmail.clean_cc(payload.get("cc"))
        except ValueError as error:
            raise EmailValidationError("Invalid Cc address: " + str(error)) from error

        reply_to_id = payload.get("replyToEmailId")
        reply_email = None
        if reply_to_id is not None:
            if isinstance(reply_to_id, bool) or not str(reply_to_id).isdigit():
                raise EmailValidationError("replyToEmailId must be a number.")
            reply_email = self.store.get_email(int(reply_to_id))
            if reply_email is None or reply_email["posting_id"] != posting_id:
                raise EmailValidationError(
                    "replyToEmailId does not belong to this listing's thread."
                )

        subject = str(payload.get("subject") or "").strip()
        body = str(payload.get("body") or "").strip()
        if len(body) > MAX_EMAIL_BODY_CHARS:
            raise EmailValidationError("The message body is too long.")

        listing = self.store.get_listing(posting_id)
        if listing is None:
            raise UnknownListingError(
                "Unknown posting ID: " + posting_id
            )

        if not subject:
            if reply_email:
                subject = "Re: " + _strip_subject_prefix(reply_email["subject"])
            else:
                subject = default_subject(listing)
        if not body:
            if reply_email:
                quoted = _strip_subject_prefix(reply_email["subject"])
                body = "Hi,\n\nThank you for getting back to me about \"{}\".".format(quoted)
            else:
                body = default_body(listing)

        sent = self.transport.send_message(
            recipient,
            subject,
            body,
            cc=cc or None,
            thread_id=(reply_email or {}).get("gmail_thread_id") or None,
            in_reply_to=(reply_email or {}).get("message_id_header") or None,
            references=(reply_email or {}).get("message_id_header") or None,
        )

        # Pull the identifiers Gmail assigned so future replies match.
        metadata = self.transport.get_message(
            sent["id"], headers=["Message-Id"]
        )
        message_id_header = _clean_header(get_header(metadata, "Message-Id"))
        internal_date = parse_internal_date(metadata)

        row = self.store.insert_email({
            "posting_id": posting_id,
            "direction": "outbound",
            "from_address": self.transport.from_address,
            "to_address": recipient,
            "cc_address": cc,
            "subject": subject[:998],
            "body": body,
            "gmail_message_id": sent["id"],
            "gmail_thread_id": sent.get("threadId", ""),
            "message_id_header": message_id_header,
            "in_reply_to_header": _clean_header(
                (reply_email or {}).get("message_id_header")
            ),
            "internal_date": internal_date,
        })
        # Outbound outreach is always apartment mail: label it.
        try:
            self.transport.add_label(sent["id"], self.transport.label_id())
        except gmail.GmailError:
            # Sending succeeded; labeling is cosmetic. Keep the row.
            pass
        # First outreach moves a pending/decided listing into "in progress".
        self.store.mark_outreach_sent(posting_id)
        return email_api_row(row)

    # -- inbound polling ---------------------------------------------------

    def sync(self):
        """One polling pass; returns a summary dict. See the module docstring."""
        if self.transport is None:
            raise GmailConfigError(
                "Gmail is not configured. Set the GMAIL_* environment variables."
            )
        outbound_message_ids, outbound_thread_ids = self.store.outbound_match_sets()
        if not outbound_message_ids and not outbound_thread_ids:
            # No outreach recorded yet, so no inbound message can match one of
            # our threads: skip the mailbox scan entirely.
            self._sync_status.update({
                "lastSyncAt": _utc_now_isoformat(),
                "lastNewMessages": 0,
                "lastError": None,
            })
            return {
                "ok": True,
                "newMessages": 0,
                "candidates": 0,
                "processed": 0,
                "deferred": 0,
            }
        skip_ids = self.store.known_gmail_message_ids() | self.store.seen_gmail_message_ids()
        candidates = []
        latest_history_id = None

        history_id = (
            self.store.get_email_state("history_id") if outbound_thread_ids else None
        )
        used_history = False
        if history_id:
            try:
                history_messages, latest_history_id = (
                    self.transport.history_messages(history_id)
                )
                used_history = True
                # Privacy pre-filter: thread ids arrive without fetching any
                # content; only threads we sent to become candidates.
                candidates = [
                    item["id"] for item in history_messages
                    if item.get("threadId") in outbound_thread_ids
                    and item["id"] not in skip_ids
                ]
            except gmail.GmailHistoryExpired:
                used_history = False

        if not used_history:
            # Bootstrap path (or the historyId expired): scoped search that
            # returns only message ids, never content.
            search_ids = self.transport.search_messages()
            candidates = [item for item in search_ids if item not in skip_ids]
            try:
                latest_history_id = self.transport.profile().get("historyId")
            except gmail.GmailError:
                pass

        new_messages = 0
        processed = 0
        capped = False
        for gmail_message_id in candidates:
            if processed >= MAX_CANDIDATES_PER_SYNC:
                # Stay inside the per-minute quota; the next pass continues
                # from where this one stopped (already-processed ids are
                # either stored or marked seen).
                capped = True
                break
            processed += 1
            if self._ingest_candidate(
                gmail_message_id, outbound_message_ids, outbound_thread_ids
            ):
                new_messages += 1

        # Only advance the history cursor when every candidate was examined;
        # otherwise the skipped remainder would never be listed again.
        if latest_history_id and not capped:
            self.store.set_email_state("history_id", str(latest_history_id))

        self.store.prune_seen_messages()
        self._sync_status.update({
            "lastSyncAt": _utc_now_isoformat(),
            "lastNewMessages": new_messages,
            "lastError": None,
        })
        return {
            "ok": True,
            "newMessages": new_messages,
            "candidates": len(candidates),
            "processed": processed,
            "deferred": len(candidates) - processed,
        }

    def _ingest_candidate(self, gmail_message_id, outbound_message_ids,
                          outbound_thread_ids):
        """Fetch headers first; store only messages that match a stored thread."""
        metadata = self.transport.get_message(
            gmail_message_id,
            headers=["From", "To", "Subject", "Message-Id", "In-Reply-To", "References"],
        )
        if self.transport.is_from_me(metadata):
            # Our own mail from another path: nothing to ingest, never refetch.
            self.store.mark_gmail_message_seen(gmail_message_id)
            return None
        thread_id = str(metadata.get("threadId") or "")
        reply_ids = extract_header_ids(get_header(metadata, "In-Reply-To"))
        reply_ids |= extract_header_ids(get_header(metadata, "References"))
        matched = (
            thread_id and thread_id in outbound_thread_ids
        ) or bool(reply_ids & outbound_message_ids)
        if not matched:
            # Positively unattributable: never store, never modify, and mark
            # seen so this candidate is not refetched on every later poll.
            self.store.mark_gmail_message_seen(gmail_message_id)
            return None

        full = self.transport.get_message(gmail_message_id)
        row = self.store.insert_email({
            "posting_id": self._posting_for_thread(thread_id, reply_ids,
                                                   outbound_message_ids),
            "direction": "inbound",
            "from_address": _sender_address(get_header(full, "From")),
            "to_address": _sender_address(get_header(full, "To")),
            "subject": _clean_header(get_header(full, "Subject"))[:998],
            "body": extract_body(full.get("payload")),
            "gmail_message_id": gmail_message_id,
            "gmail_thread_id": thread_id,
            "message_id_header": _clean_header(get_header(full, "Message-Id")),
            "in_reply_to_header": _clean_header(get_header(full, "In-Reply-To")),
            "internal_date": parse_internal_date(full),
        })
        if row is None:
            # A concurrent insert recorded this message already.
            return None
        try:
            self.transport.add_label(
                gmail_message_id, self.transport.label_id()
            )
        except gmail.GmailError:
            pass
        return row

    def _posting_for_thread(self, thread_id, reply_ids, outbound_message_ids):
        """Resolve which posting a matched reply belongs to."""
        if thread_id:
            posting_id = self.store.posting_for_thread_id(thread_id)
            if posting_id:
                return posting_id
        for message_id in reply_ids:
            posting_id = self.store.posting_for_message_id(message_id)
            if posting_id:
                return posting_id
        for message_id in outbound_message_ids:
            posting_id = self.store.posting_for_message_id(message_id)
            if posting_id:
                return posting_id
        raise RuntimeError("Matched reply could not be attributed to a posting.")


def _sender_address(header_value):
    _, address = email.utils.parseaddr(str(header_value or ""))
    return (address or str(header_value or "").strip())[:320]


def _utc_now_isoformat():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


class UnknownListingError(ValueError):
    """The postingId does not exist in the listings table."""
