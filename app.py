#!/usr/bin/env python3
"""Small web server for the MySQL-backed apartment dashboard."""

import json
import mimetypes
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pymysql
from pymysql.cursors import DictCursor

import requests

import auth
import craigslist
import geocode
import gmail
from auth import AuthStoreMixin, AuthService
from email_service import (
    EmailSendDisabledError,
    EmailService,
    EmailValidationError,
    UnknownListingError,
)
from zillow import ZillowService

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
MAX_REQUEST_BYTES = 1024 * 1024
INTERESTED_VALUES = {"1", "checked", "interested", "true", "x", "y", "yes"}
# Every status the dashboard's status dropdown can set.
ALL_STATUSES = {"pending", "interested", "in progress", "unavailable", "uninterested"}
# Statuses a listing must be in for outreach to move it to "in progress".
DECISION_STATUSES = {"pending", "interested", "uninterested"}

# The CSV names remain the public API names used by the frontend. MySQL columns
# use explicit, stable identifiers; all values remain text so imports are lossless.
FIELD_TO_COLUMN = {
    "Date added": "date_added",
    "Date posted": "date_posted",
    "Date updated": "date_updated",
    "New this run (Y/N)": "new_this_run",
    "Posting ID": "posting_id",
    "Title": "title",
    "Address": "address",
    "Unit number": "unit_number",
    "Neighborhood": "neighborhood",
    "Tier": "tier",
    "Neighborhood confidence": "neighborhood_confidence",
    "Bedrooms": "bedrooms",
    "Bathrooms": "bathrooms",
    "Sq ft": "sq_ft",
    "Base rent": "base_rent",
    "Total monthly rent": "total_monthly_rent",
    "Extra fees": "extra_fees",
    "Deposit": "deposit",
    "Availability date": "availability_date",
    "Lease terms": "lease_terms",
    "Laundry (in-unit / on-site / none)": "laundry",
    "Pet policy": "pet_policy",
    "Building amenities": "building_amenities",
    "Direct URL": "direct_url",
    "Contact email": "contact_email",
    "Source": "source",
    "Possible repost": "possible_repost",
    "Scam warning signs": "scam_warning_signs",
    "Missing info": "missing_info",
    "Status": "status",
    "Notes": "notes",
}
LISTING_FIELDS = tuple(FIELD_TO_COLUMN)
# Scraper-managed fields (everything except the dashboard-owned workflow
# status). Used by bulk_upsert for Craigslist/Zillow ingestion; there is no
# CSV import pipeline anymore (docs/plan-networking.md §1.9).
ALLOWED_SOURCES = {"craigslist", "zillow"}
CSV_FIELDS = tuple(field for field in LISTING_FIELDS if field != "Status")

# Gmail outreach threads (docs/email-gmail.md). Outbound rows store the
# identifiers Gmail assigns (message id, threadId, Message-ID header) so
# inbound polling can attribute replies to a posting; inbound rows exist only
# for positively matched messages.
EMAILS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS emails (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `posting_id` VARCHAR(128) NOT NULL,
  `direction` VARCHAR(16) NOT NULL,
  `from_address` VARCHAR(320) NOT NULL DEFAULT '',
  `to_address` VARCHAR(320) NOT NULL DEFAULT '',
  `cc_address` VARCHAR(1000) NOT NULL DEFAULT '',
  `subject` VARCHAR(998) NOT NULL DEFAULT '',
  `body` MEDIUMTEXT NOT NULL,
  `gmail_message_id` VARCHAR(128) NOT NULL DEFAULT '',
  `gmail_thread_id` VARCHAR(128) NOT NULL DEFAULT '',
  `message_id_header` VARCHAR(4000) NOT NULL DEFAULT '',
  `in_reply_to_header` VARCHAR(4000) NOT NULL DEFAULT '',
  `internal_date` DATETIME(6) NULL DEFAULT NULL,
  `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_emails_gmail_message_id` (`gmail_message_id`),
  KEY `idx_emails_posting` (`posting_id`),
  KEY `idx_emails_thread` (`gmail_thread_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""

EMAIL_STATE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS email_sync_state (
  `name` VARCHAR(64) NOT NULL PRIMARY KEY,
  `value` VARCHAR(255) NOT NULL DEFAULT '',
  `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""

# Gmail message ids that were polled once and positively did NOT match an
# apartment thread. Persisting them keeps the poller from re-fetching (and
# re-spending quota on) unrelated personal mail on every pass; rows age out
# with the 7-day search window.
EMAIL_SEEN_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS email_seen (
  `gmail_message_id` VARCHAR(128) NOT NULL PRIMARY KEY,
  `seen_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""

# Zillow alert message ids that were already ingested. Kept separate from
# email_seen on purpose: the outreach poller marks every unmatchable message
# (including Zillow alerts) seen there, which must never suppress ingestion.
ZILLOW_SEEN_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS zillow_seen (
  `gmail_message_id` VARCHAR(128) NOT NULL PRIMARY KEY,
  `posting_id` VARCHAR(128) NOT NULL DEFAULT '',
  `seen_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""

# Address geocode cache for Zillow neighborhood classification
# (geocode.py): successes and failures, so a re-alert never re-spends
# Nominatim quota. Failures older than the retry TTL are re-fetched.
GEOCODE_CACHE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS geocode_cache (
  `normalized_address` VARCHAR(255) NOT NULL PRIMARY KEY,
  `lat` DOUBLE NULL DEFAULT NULL,
  `lon` DOUBLE NULL DEFAULT NULL,
  `status` VARCHAR(16) NOT NULL DEFAULT 'failed',
  `fetched_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""


def is_interested(value):
    return str(value or "").strip().lower() in INTERESTED_VALUES


def normalize_status(value):
    normalized = " ".join(
        str(value or "").strip().lower().replace("_", " ").replace("-", " ").split()
    )
    if not normalized:
        return "pending"
    if normalized in INTERESTED_VALUES:
        return "interested"
    if normalized == "not interested":
        return "uninterested"
    return normalized


def utc_isoformat(value):
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        if getattr(value, "tzinfo", None) is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def chunks(values, size=500):
    for start in range(0, len(values), size):
        yield values[start:start + size]


class UnknownListingsError(ValueError):
    pass


class ApartmentStore(AuthStoreMixin):
    """MySQL persistence for listings and shortlist selections."""

    def __init__(self, connection_config=None):
        self.connection_config = dict(connection_config or {})
        self._schema_sql = self._build_schema_sql()
        self._select_base_sql = self._build_select_sql()
        self._select_sql = self._select_base_sql + " ORDER BY `posting_id`"
        self._listing_rows_sql = self._build_listing_rows_sql()
        # CSV_FIELDS covers every scraper-managed column, including the
        # optional Contact email and Source (empty values never erase stored
        # ones — see _build_upsert_sql).
        self._upsert_sql = self._build_upsert_sql(CSV_FIELDS)

    @classmethod
    def from_environment(cls):
        return cls({
            "host": os.environ.get("MYSQL_HOST", "127.0.0.1"),
            "port": int(os.environ.get("MYSQL_PORT", "3306")),
            "database": os.environ.get("MYSQL_DATABASE", "apartments"),
            "user": os.environ.get("MYSQL_USER", "apartments"),
            "password": os.environ.get("MYSQL_PASSWORD", "apartments"),
        })

    def _connect(self):
        config = {
            "host": "127.0.0.1",
            "port": 3306,
            "database": "apartments",
            "user": "apartments",
            "password": "apartments",
        }
        config.update(self.connection_config)
        return pymysql.connect(
            **config,
            charset="utf8mb4",
            cursorclass=DictCursor,
            autocommit=True,
            connect_timeout=5,
            read_timeout=30,
            write_timeout=30,
        )

    @staticmethod
    def _build_schema_sql():
        definitions = []
        for field, column in FIELD_TO_COLUMN.items():
            if column == "posting_id":
                definition = "`posting_id` VARCHAR(128) NOT NULL PRIMARY KEY"
            elif column == "status":
                definition = "`status` VARCHAR(64) NOT NULL DEFAULT 'pending'"
            elif column == "source":
                # Existing rows predate source tracking and are all Craigslist.
                definition = "`source` VARCHAR(16) NOT NULL DEFAULT 'craigslist'"
            else:
                definition = "`{}` TEXT NOT NULL".format(column)
            definitions.append(definition)
        definitions.extend([
            # Per-listing marker replacing the old cl_cache HTML cache: a
            # detail page is fetched at most once per listing ever.
            "`detail_parsed` DATETIME(6) NULL DEFAULT NULL",
            # Per-listing user-interaction marker: NULL means "New to me";
            # set when the user opens details, clicks the listing link,
            # changes status, or sends outreach. Never cleared by scrapers.
            "`seen_at` DATETIME(6) NULL DEFAULT NULL",
            "`created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)",
            "`updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) "
            "ON UPDATE CURRENT_TIMESTAMP(6)",
        ])
        return (
            "CREATE TABLE IF NOT EXISTS listings (\n  " + ",\n  ".join(definitions) +
            "\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        )

    @staticmethod
    def _build_select_sql():
        columns = [
            "`{}` AS `{}`".format(column, field)
            for field, column in FIELD_TO_COLUMN.items()
        ]
        return "SELECT " + ", ".join(columns) + ", `updated_at`, `seen_at` FROM listings"

    @staticmethod
    def _build_listing_rows_sql():
        """Scraper-shaped rows: CSV field names plus the detail_parsed marker."""
        columns = [
            "`{}` AS `{}`".format(column, field)
            for field, column in FIELD_TO_COLUMN.items()
        ]
        return (
            "SELECT " + ", ".join(columns)
            + ", `detail_parsed` AS `_detail_parsed` FROM listings ORDER BY `posting_id`"
        )

    @staticmethod
    def _build_upsert_sql(fields):
        # Omit status so new rows default to pending and upserts preserve decisions.
        columns = [FIELD_TO_COLUMN[field] for field in fields]
        quoted_columns = ", ".join("`{}`".format(column) for column in columns)
        placeholders = ", ".join(["%s"] * len(columns))
        assignments = []
        for column in columns:
            if column == "posting_id":
                continue
            if column == "contact_email":
                # An empty CSV cell must not erase a previously stored address.
                assignments.append(
                    "`contact_email`="
                    "IF(VALUES(`contact_email`)='', `contact_email`, VALUES(`contact_email`))"
                )
            elif column == "source":
                # An empty Source cell must not erase a previously stored value.
                assignments.append(
                    "`source`=IF(VALUES(`source`)='', `source`, VALUES(`source`))"
                )
            else:
                assignments.append("`{0}`=VALUES(`{0}`)".format(column))
        # Detail-page marker (replaces cl_cache): set once when a detail page
        # was parsed, never cleared by later upserts without a marker.
        assignments.append(
            "`detail_parsed`=COALESCE(VALUES(`detail_parsed`), `detail_parsed`)"
        )
        return (
            "INSERT INTO listings (" + quoted_columns + ", `detail_parsed`) "
            "VALUES (" + placeholders + ", %s) "
            "ON DUPLICATE KEY UPDATE " + ", ".join(assignments) + ", `updated_at`=UTC_TIMESTAMP(6)"
        )

    def initialize(self):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(self._schema_sql)
                self._migrate_status_column(cursor)
                self._migrate_missing_columns(cursor)
                cursor.execute(EMAILS_SCHEMA_SQL)
                self._migrate_emails_columns(cursor)
                cursor.execute(EMAIL_STATE_SCHEMA_SQL)
                cursor.execute(EMAIL_SEEN_SCHEMA_SQL)
                cursor.execute(ZILLOW_SEEN_SCHEMA_SQL)
                cursor.execute(GEOCODE_CACHE_SCHEMA_SQL)
                cursor.execute(auth.USERS_SCHEMA_SQL)
                cursor.execute(auth.SESSIONS_SCHEMA_SQL)
                cursor.execute(auth.LOGIN_ATTEMPTS_SCHEMA_SQL)

    @staticmethod
    def _migrate_missing_columns(cursor):
        """Add scraper columns introduced after the table was created."""
        cursor.execute(
            "SELECT `COLUMN_NAME` FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='listings'"
        )
        existing = {row["COLUMN_NAME"] for row in cursor.fetchall()}
        for field, column in FIELD_TO_COLUMN.items():
            if column in existing:
                continue
            if column == "source":
                cursor.execute(
                    "ALTER TABLE listings ADD COLUMN `source` "
                    "VARCHAR(16) NOT NULL DEFAULT 'craigslist'"
                )
            else:
                cursor.execute(
                    "ALTER TABLE listings ADD COLUMN `{0}` TEXT NOT NULL".format(column)
                )
        if "detail_parsed" not in existing:
            cursor.execute(
                "ALTER TABLE listings ADD COLUMN `detail_parsed` DATETIME(6) "
                "NULL DEFAULT NULL"
            )
        if "seen_at" not in existing:
            cursor.execute(
                "ALTER TABLE listings ADD COLUMN `seen_at` DATETIME(6) "
                "NULL DEFAULT NULL"
            )
            cursor.execute(
                "UPDATE listings SET `seen_at`=UTC_TIMESTAMP(6), `updated_at`=`updated_at` "
                "WHERE `status`!='pending' AND `seen_at` IS NULL"
            )

    @staticmethod
    def _migrate_emails_columns(cursor):
        """Add email columns introduced after the table was created."""
        cursor.execute(
            "SELECT `COLUMN_NAME` FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='emails'"
        )
        existing = {row["COLUMN_NAME"] for row in cursor.fetchall()}
        if "cc_address" not in existing:
            cursor.execute(
                "ALTER TABLE emails ADD COLUMN `cc_address` VARCHAR(1000) "
                "NOT NULL DEFAULT '' AFTER `to_address`"
            )

    @staticmethod
    def _migrate_status_column(cursor):
        """Migrate legacy Interested/Status columns without losing decisions."""
        cursor.execute(
            "SELECT `COLUMN_NAME`, `DATA_TYPE`, `COLUMN_DEFAULT` "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='listings'"
        )
        columns = {row["COLUMN_NAME"]: row for row in cursor.fetchall()}

        if "interested" in columns and "status" not in columns:
            cursor.execute("ALTER TABLE listings RENAME COLUMN `interested` TO `status`")
        elif "interested" in columns:
            cursor.execute("SELECT `posting_id`, `interested`, `status` FROM listings")
            migrations = [
                (
                    "interested" if is_interested(row["interested"])
                    else normalize_status(row["status"]),
                    row["posting_id"],
                )
                for row in cursor.fetchall()
            ]
            if migrations:
                cursor.executemany(
                    "UPDATE listings SET `status`=%s WHERE `posting_id`=%s",
                    migrations,
                )
            cursor.execute("ALTER TABLE listings DROP COLUMN `interested`")

        cursor.execute(
            "UPDATE listings SET `status`=%s WHERE `status` IS NULL OR TRIM(`status`)=''",
            ("pending",),
        )
        cursor.execute(
            "SELECT `COLUMN_NAME`, `DATA_TYPE`, `COLUMN_DEFAULT` "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='listings' "
            "AND COLUMN_NAME='status'"
        )
        status_column = cursor.fetchone()
        if (
            not status_column
            or status_column["DATA_TYPE"] != "varchar"
            or status_column["COLUMN_DEFAULT"] != "pending"
        ):
            cursor.execute(
                "ALTER TABLE listings MODIFY COLUMN `status` "
                "VARCHAR(64) NOT NULL DEFAULT 'pending'"
            )

    def wait_until_ready(self, timeout=90):
        """Wait for Dockerized MySQL, then ensure the schema exists."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.initialize()
                self.health()
                return
            except (OSError, pymysql.MySQLError) as error:
                if time.monotonic() >= deadline:
                    raise
                print("Waiting for MySQL: {}".format(error), flush=True)
                time.sleep(1)

    def health(self):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()

    def snapshot(self):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(self._select_sql)
                database_rows = cursor.fetchall()

        listings = []
        last_modified = None
        for database_row in database_rows:
            row = dict(database_row)
            row["Status"] = normalize_status(row.get("Status"))
            updated_at = row.pop("updated_at")
            seen_at = row.pop("seen_at", None)
            row["Date Scraped"] = utc_isoformat(updated_at)
            row["Seen at"] = utc_isoformat(seen_at) or ""
            if last_modified is None or updated_at > last_modified:
                last_modified = updated_at
            listings.append(row)

        return {
            "count": len(listings),
            "listings": listings,
            "interestedIds": sorted(
                row["Posting ID"] for row in listings if row["Status"] == "interested"
            ),
            "lastModified": utc_isoformat(last_modified),
        }

    def listing_rows(self):
        """All listings in scraper (CSV) field shape, plus _detail_parsed.

        The embedded Craigslist scraper merges these rows with fresh search
        results (fill_blanks semantics) and upserts the merged set back.
        """
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(self._listing_rows_sql)
                database_rows = cursor.fetchall()
        rows = []
        for database_row in database_rows:
            row = dict(database_row)
            row["_detail_parsed"] = utc_isoformat(row.pop("_detail_parsed"))
            rows.append(row)
        return rows

    def update_status(self, changes):
        """Set the status of any listing to any workflow status."""
        updates = {change["postingId"]: change["status"] for change in changes}
        if not updates:
            return

        posting_ids = list(updates)
        placeholders = ", ".join(["%s"] * len(posting_ids))
        with self._connect() as connection:
            try:
                connection.begin()
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT `posting_id` FROM listings "
                        "WHERE `posting_id` IN (" + placeholders + ") FOR UPDATE",
                        posting_ids,
                    )
                    known_ids = {row["posting_id"] for row in cursor.fetchall()}
                    unknown_ids = sorted(set(posting_ids) - known_ids)
                    if unknown_ids:
                        raise UnknownListingsError(
                            "Unknown posting ID(s): " + ", ".join(unknown_ids)
                        )

                    cursor.executemany(
                        "UPDATE listings SET `status`=%s, "
                        "`seen_at`=COALESCE(`seen_at`, UTC_TIMESTAMP(6)), "
                        "`updated_at`=UTC_TIMESTAMP(6) "
                        "WHERE `posting_id`=%s",
                        [
                            (updates[posting_id], posting_id)
                            for posting_id in posting_ids
                        ],
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def mark_seen(self, posting_ids):
        """Mark listings as seen by the user without bumping updated_at."""
        posting_ids = [str(pid).strip() for pid in posting_ids if str(pid or "").strip()]
        if not posting_ids:
            return 0
        changed = 0
        with self._connect() as connection:
            with connection.cursor() as cursor:
                for id_chunk in chunks(posting_ids):
                    placeholders = ", ".join(["%s"] * len(id_chunk))
                    cursor.execute(
                        "UPDATE listings SET `seen_at`=UTC_TIMESTAMP(6), "
                        "`updated_at`=`updated_at` "
                        "WHERE `posting_id` IN (" + placeholders + ") "
                        "AND `seen_at` IS NULL",
                        id_chunk,
                    )
                    changed += cursor.rowcount
        return changed

    def mark_unavailable(self, posting_ids):
        """Mark listings as unavailable (used by the Craigslist scraper for
        postings no longer present in search results).

        'uninterested' is an explicit user decision and is never clobbered;
        rows already 'unavailable' are left alone. Returns how many rows
        changed."""
        posting_ids = list(posting_ids)
        if not posting_ids:
            return 0
        changed = 0
        with self._connect() as connection:
            with connection.cursor() as cursor:
                for id_chunk in chunks(posting_ids):
                    placeholders = ", ".join(["%s"] * len(id_chunk))
                    cursor.execute(
                        "UPDATE listings SET `status`='unavailable', "
                        "`updated_at`=UTC_TIMESTAMP(6) "
                        "WHERE `posting_id` IN (" + placeholders + ") "
                        "AND `status` NOT IN ('unavailable', 'uninterested')",
                        id_chunk,
                    )
                    changed += cursor.rowcount
        return changed

    def update_interested(self, changes):
        """Backward-compatible store adapter for the legacy boolean payload."""
        return self.update_status([
            {
                "postingId": change["postingId"],
                "status": "interested" if change["interested"] else "uninterested",
            }
            for change in changes
        ])

    def bulk_upsert(self, rows):
        """Upsert scraper fields, preserve workflow Status, and keep absent IDs."""
        if not rows:
            raise ValueError("At least one listing is required.")
        posting_ids = [row["Posting ID"] for row in rows]
        if len(set(posting_ids)) != len(posting_ids):
            raise ValueError("Duplicate Posting IDs are not allowed.")

        with self._connect() as connection:
            try:
                connection.begin()
                existing_ids = set()
                with connection.cursor() as cursor:
                    for id_chunk in chunks(posting_ids):
                        placeholders = ", ".join(["%s"] * len(id_chunk))
                        cursor.execute(
                            "SELECT `posting_id` FROM listings WHERE `posting_id` IN (" +
                            placeholders + ")",
                            id_chunk,
                        )
                        existing_ids.update(row["posting_id"] for row in cursor.fetchall())

                    # "Contact email" and "Source" are part of CSV_FIELDS;
                    # an empty Source defaults to craigslist. The detail
                    # marker (set by the Craigslist scraper once a detail
                    # page has been parsed) is written as a naive UTC
                    # datetime, and never cleared by later upserts.
                    values = []
                    for row in rows:
                        source = str(row.get("Source") or "").strip().lower()
                        if source not in ALLOWED_SOURCES:
                            source = "craigslist"
                        record = {field: row.get(field, "") for field in CSV_FIELDS}
                        record["Source"] = source
                        values.append(tuple(
                            [record[field] for field in CSV_FIELDS]
                            + [self._detail_marker(row.get("_detail_parsed"))]
                        ))
                    upsert_sql = self._upsert_sql
                    for value_chunk in chunks(values):
                        cursor.executemany(upsert_sql, value_chunk)
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        updated = len(existing_ids)
        return {
            "imported": len(rows),
            "inserted": len(rows) - updated,
            "updated": updated,
        }

    @staticmethod
    def _detail_marker(value):
        """'_detail_parsed' row value -> naive UTC datetime, or None."""
        if not value:
            return None
        if isinstance(value, datetime):
            parsed = value
        else:
            try:
                parsed = datetime.fromisoformat(str(value))
            except ValueError:
                return None
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed

    # -- email threads -----------------------------------------------------

    def get_listing(self, posting_id):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    self._select_base_sql + " WHERE `posting_id`=%s LIMIT 1",
                    (posting_id,),
                )
                return cursor.fetchone() or None

    @staticmethod
    def _serialize_email_row(row):
        row = dict(row)
        row["internal_date"] = utc_isoformat(row.get("internal_date"))
        row["created_at"] = utc_isoformat(row.get("created_at"))
        return row

    def insert_email(self, email):
        """Insert one thread message; returns the row, or None when a duplicate."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO emails ("
                    "`posting_id`, `direction`, `from_address`, `to_address`, "
                    "`cc_address`, `subject`, `body`, `gmail_message_id`, `gmail_thread_id`, "
                    "`message_id_header`, `in_reply_to_header`, `internal_date`"
                    ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON DUPLICATE KEY UPDATE `id`=`id`",
                    (
                        email["posting_id"], email["direction"],
                        email["from_address"], email["to_address"],
                        email.get("cc_address", ""),
                        email["subject"], email["body"],
                        email["gmail_message_id"], email["gmail_thread_id"],
                        email["message_id_header"], email["in_reply_to_header"],
                        email["internal_date"],
                    ),
                )
                if cursor.rowcount != 1:
                    return None
                cursor.execute(
                    "SELECT * FROM emails WHERE `id`=%s", (cursor.lastrowid,)
                )
                return self._serialize_email_row(cursor.fetchone())

    def list_emails(self, posting_id):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM emails WHERE `posting_id`=%s "
                    "ORDER BY COALESCE(`internal_date`, `created_at`), `id`",
                    (posting_id,),
                )
                rows = cursor.fetchall()
        return [self._serialize_email_row(row) for row in rows]

    def get_email(self, email_id):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT * FROM emails WHERE `id`=%s", (email_id,))
                row = cursor.fetchone()
        return self._serialize_email_row(row) if row else None

    def outreach_posting_ids(self):
        """Distinct posting ids that have at least one outbound email."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT DISTINCT `posting_id` FROM emails "
                    "WHERE `direction`='outbound' ORDER BY `posting_id`"
                )
                return [row["posting_id"] for row in cursor.fetchall()]

    def outreach_thread_counts(self):
        """Total stored email count per posting id for threads with outbound mail."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT `posting_id`, COUNT(*) AS `total` FROM emails "
                    "WHERE `posting_id` IN ("
                    "  SELECT DISTINCT `posting_id` FROM emails WHERE `direction`='outbound'"
                    ") GROUP BY `posting_id`"
                )
                return {row["posting_id"]: int(row["total"]) for row in cursor.fetchall()}

    def mark_outreach_sent(self, posting_id):
        """Move a pending/decided listing to 'in progress' once outreach is sent."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE listings SET `status`='in progress', "
                    "`seen_at`=COALESCE(`seen_at`, UTC_TIMESTAMP(6)), "
                    "`updated_at`=UTC_TIMESTAMP(6) WHERE `posting_id`=%s "
                    "AND `status` IN ('pending', 'interested', 'uninterested')",
                    (posting_id,),
                )

    def known_gmail_message_ids(self):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT `gmail_message_id` FROM emails")
                return {row["gmail_message_id"] for row in cursor.fetchall()}

    def outbound_match_sets(self):
        """(stored outbound Message-ID ids, stored outbound threadIds)."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT `gmail_thread_id`, `message_id_header` FROM emails "
                    "WHERE `direction`='outbound'"
                )
                rows = cursor.fetchall()
        message_ids = set()
        thread_ids = set()
        for row in rows:
            for token in str(row["message_id_header"] or "").split():
                token = token.strip("<>").lower()
                if token:
                    message_ids.add(token)
            if row["gmail_thread_id"]:
                thread_ids.add(row["gmail_thread_id"])
        return message_ids, thread_ids

    def _posting_for(self, condition, parameters):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT `posting_id` FROM emails "
                    "WHERE `direction`='outbound' AND " + condition + " LIMIT 1",
                    parameters,
                )
                row = cursor.fetchone()
        return row["posting_id"] if row else None

    def posting_for_thread_id(self, thread_id):
        return self._posting_for("`gmail_thread_id`=%s", (thread_id,))

    def posting_for_message_id(self, message_id):
        normalized = str(message_id or "").strip("<>").lower()
        if not normalized:
            return None
        return self._posting_for(
            "REPLACE(REPLACE(LOWER(`message_id_header`), '<', ''), '>', '')=%s",
            (normalized,),
        )

    def get_email_state(self, name):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT `value` FROM email_sync_state WHERE `name`=%s", (name,)
                )
                row = cursor.fetchone()
        return row["value"] if row else None

    def set_email_state(self, name, value):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO email_sync_state (`name`, `value`) VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE `value`=%s",
                    (name, value, value),
                )

    def seen_gmail_message_ids(self):
        """Message ids already polled and judged unmatchable (recent window)."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT `gmail_message_id` FROM email_seen "
                    "WHERE `seen_at` >= UTC_TIMESTAMP(6) - INTERVAL 14 DAY"
                )
                return {row["gmail_message_id"] for row in cursor.fetchall()}

    def mark_gmail_message_seen(self, gmail_message_id):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO email_seen (`gmail_message_id`) VALUES (%s) "
                    "ON DUPLICATE KEY UPDATE `seen_at`=CURRENT_TIMESTAMP(6)",
                    (gmail_message_id,),
                )

    def prune_seen_messages(self, days=14):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM email_seen WHERE `seen_at` < UTC_TIMESTAMP(6) - INTERVAL %s DAY",
                    (days,),
                )

    # -- zillow ingestion ----------------------------------------------------

    def zillow_seen_message_ids(self):
        """Alert message ids already ingested (45-day window)."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT `gmail_message_id` FROM zillow_seen "
                    "WHERE `seen_at` >= UTC_TIMESTAMP(6) - INTERVAL 45 DAY"
                )
                return {row["gmail_message_id"] for row in cursor.fetchall()}

    def mark_zillow_message_seen(self, gmail_message_id, posting_id=""):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO zillow_seen (`gmail_message_id`, `posting_id`) "
                    "VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE `seen_at`=CURRENT_TIMESTAMP(6)",
                    (gmail_message_id, posting_id),
                )

    def prune_zillow_seen(self, days=45):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM zillow_seen "
                    "WHERE `seen_at` < UTC_TIMESTAMP(6) - INTERVAL %s DAY",
                    (days,),
                )

    def get_geocode(self, normalized_address):
        """Cached geocode row {lat, lon, status, fetched_at} or None.

        `lat`/`lon` are None for failed lookups; freshness/retry policy
        lives in geocode.Geocoder, which reads `fetched_at`.
        """
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT `lat`, `lon`, `status`, `fetched_at` "
                    "FROM geocode_cache WHERE `normalized_address`=%s",
                    (normalized_address,),
                )
                return cursor.fetchone()

    def put_geocode(self, normalized_address, lat, lon, status):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO geocode_cache "
                    "(`normalized_address`, `lat`, `lon`, `status`) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON DUPLICATE KEY UPDATE `lat`=VALUES(`lat`), "
                    "`lon`=VALUES(`lon`), `status`=VALUES(`status`), "
                    "`fetched_at`=CURRENT_TIMESTAMP(6)",
                    (normalized_address, lat, lon, status),
                )



class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "ApartmentDashboard/3.0"

    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )

    def _send_json(self, status, payload, set_cookie=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_error_json(self, status, message):
        self._send_json(status, {"error": message})

    # -- authentication / CSRF -------------------------------------------

    def _current_token(self):
        """The session cookie's token, or None."""
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == auth.SESSION_COOKIE:
                return value
        return None

    def _require_session(self):
        """True when a valid session cookie is present; otherwise sends 401."""
        try:
            username = self.server.auth.session_user(self._current_token())
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not read sessions from MySQL: %s", error)
            self._send_error_json(500, "Could not verify the session: " + str(error))
            return False
        if not username:
            self._send_error_json(401, "Sign in to use the dashboard API.")
            return False
        return True

    def _check_origin(self):
        """CSRF defense (rivalry-style): non-GET/HEAD requests must carry an
        Origin header exactly matching PUBLIC_URL. Dev (PUBLIC_URL unset)
        skips the check entirely."""
        public_url = self.server.public_url
        if not public_url:
            return True
        if self.headers.get("Origin") == public_url:
            return True
        self._send_error_json(
            403, "Forbidden: Origin header does not match the allowed origin."
        )
        return False

    def _login(self):
        try:
            payload = self._read_json_body()
            if payload is None:
                return
            if not isinstance(payload, dict):
                self._send_error_json(400, "Expected a JSON object with username and password.")
                return
            username = payload.get("username")
            password = payload.get("password")
            if not isinstance(username, str) or not isinstance(password, str):
                self._send_error_json(400, "Username and password are required.")
                return
            token = self.server.auth.login(
                username, password, ip=self.client_address[0]
            )
        except auth.InvalidCredentialsError:
            self._send_error_json(401, "Invalid username or password.")
        except auth.LoginRateLimitedError:
            self._send_error_json(
                429, "Too many attempts. Try again in a few minutes."
            )
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            self._send_error_json(400, "Invalid request: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not log in against MySQL: %s", error)
            self._send_error_json(500, "Could not sign in: " + str(error))
        else:
            cookie = (
                "{}={}; Path=/; HttpOnly; SameSite=Strict; Max-Age={}".format(
                    auth.SESSION_COOKIE, token, auth.SESSION_MAX_AGE_SECONDS
                )
            )
            if (self.server.public_url or "").lower().startswith("https://"):
                cookie += "; Secure"
            self._send_json(
                200, {"ok": True}, set_cookie=cookie
            )

    def _logout(self):
        token = self._current_token()
        if token:
            try:
                self.server.auth.logout(token)
            except (OSError, pymysql.MySQLError) as error:
                self.log_error("Could not delete the session from MySQL: %s", error)
                self._send_error_json(500, "Could not sign out: " + str(error))
                return
        expire_cookie = "{}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0".format(
            auth.SESSION_COOKIE
        )
        self._send_json(200, {"ok": True}, set_cookie=expire_cookie)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/health":
            try:
                self.server.store.health()
                self._send_json(200, {"status": "ok"})
            except (OSError, pymysql.MySQLError) as error:
                self.log_error("MySQL health check failed: %s", error)
                self._send_error_json(503, "MySQL is unavailable: " + str(error))
            return
        # Every other /api/* route requires a valid session; the static
        # shell stays public and swaps to a login view on any 401.
        if path.startswith("/api/"):
            if not self._require_session():
                return
            if path == "/api/listings":
                try:
                    self._send_json(200, self.server.store.snapshot())
                except (OSError, pymysql.MySQLError) as error:
                    self.log_error("Could not read listings from MySQL: %s", error)
                    self._send_error_json(503, "Could not read listings from MySQL: " + str(error))
                return
            if path == "/api/email/config":
                self._send_json(200, self.server.emails.config_payload())
                return
            if path == "/api/emails/outreach":
                try:
                    self._send_json(200, self.server.emails.outreach_status())
                except (OSError, pymysql.MySQLError) as error:
                    self.log_error("Could not read outreach status from MySQL: %s", error)
                    self._send_error_json(500, "Could not read outreach status: " + str(error))
                return
            if path == "/api/zillow/sync":
                self._send_json(200, self.server.zillow.status_payload())
                return
            if path == "/api/craigslist/status":
                self._send_json(200, self.server.craigslist.status_payload())
                return
            if path == "/api/emails":
                self._list_emails()
                return
            self._send_error_json(404, "API endpoint not found.")
            return
        self._serve_static(path)

    def do_POST(self):
        path = urlsplit(self.path).path
        # CSRF: every non-GET/HEAD request (login included) must carry an
        # Origin header exactly matching PUBLIC_URL when it is set.
        if not self._check_origin():
            return
        if path == "/api/login":
            self._login()
            return
        if path.startswith("/api/") and not self._require_session():
            return
        if path in {"/api/status", "/api/interested"}:
            self._update_status()
            return
        if path == "/api/seen":
            self._mark_seen()
            return
        if path == "/api/logout":
            self._logout()
            return
        if path == "/api/email/send":
            self._send_email()
            return
        if path == "/api/emails/sync":
            self._sync_emails()
            return
        if path == "/api/zillow/sync":
            self._sync_zillow()
            return
        if path == "/api/craigslist/sync":
            self._sync_craigslist()
            return
        self._send_error_json(404, "API endpoint not found.")

    def _update_status(self):
        try:
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                self._send_error_json(415, "Content-Type must be application/json.")
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_REQUEST_BYTES:
                self._send_error_json(413, "Request body is empty or too large.")
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            changes = self._validate_changes(payload)
            self.server.store.update_status(changes)
            response = self.server.store.snapshot()
            response.update({"ok": True, "updated": len(changes)})
            self._send_json(200, response)
        except UnknownListingsError as error:
            self._send_error_json(409, str(error) + " Refresh the listings and try again.")
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            self._send_error_json(400, "Invalid request: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not save status decisions to MySQL: %s", error)
            self._send_error_json(500, "Could not save selections: " + str(error))

    def _mark_seen(self):
        try:
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                self._send_error_json(415, "Content-Type must be application/json.")
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_REQUEST_BYTES:
                self._send_error_json(413, "Request body is empty or too large.")
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object.")
            if "postingIds" in payload:
                raw_ids = payload["postingIds"]
                if not isinstance(raw_ids, list):
                    raise ValueError("postingIds must be a list.")
                posting_ids = [str(pid).strip() for pid in raw_ids if str(pid or "").strip()]
            elif "postingId" in payload:
                pid = str(payload["postingId"] or "").strip()
                posting_ids = [pid] if pid else []
            else:
                raise ValueError("Expected postingId or postingIds.")
            if not posting_ids:
                raise ValueError("At least one postingId is required.")
            updated = self.server.store.mark_seen(posting_ids)
            self._send_json(200, {"ok": True, "updated": updated})
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            self._send_error_json(400, "Invalid request: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not mark listings seen in MySQL: %s", error)
            self._send_error_json(500, "Could not mark listing as seen: " + str(error))

    def _sync_craigslist(self):
        try:
            self._send_json(200, self.server.craigslist.sync())
        except craigslist.SyncInProgressError as error:
            self._send_error_json(409, str(error))
        except requests.RequestException as error:
            self.log_error("Craigslist sync failed: %s", error)
            self._send_error_json(502, "Craigslist sync failed: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not save Craigslist listings to MySQL: %s", error)
            self._send_error_json(500, "Could not save listings: " + str(error))

    def _read_json_body(self):
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._send_error_json(415, "Content-Type must be application/json.")
            return None
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_REQUEST_BYTES:
            self._send_error_json(413, "Request body is empty or too large.")
            return None
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _list_emails(self):
        try:
            posting_id = (parse_qs(urlsplit(self.path).query).get("postingId") or [""])[0].strip()
            if not posting_id or len(posting_id) > 128:
                self._send_error_json(400, "A non-empty postingId query parameter is required.")
                return
            self._send_json(200, self.server.emails.list_thread(posting_id))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not read emails from MySQL: %s", error)
            self._send_error_json(500, "Could not read emails: " + str(error))

    def _send_email(self):
        try:
            payload = self._read_json_body()
            if payload is None:
                return
            email_row = self.server.emails.send(payload)
            self._send_json(200, {"ok": True, "email": email_row})
        except UnknownListingError as error:
            self._send_error_json(409, str(error) + " Refresh the listings and try again.")
        except (EmailValidationError, ValueError, TypeError, json.JSONDecodeError) as error:
            self._send_error_json(400, "Invalid request: " + str(error))
        except gmail.GmailConfigError as error:
            self._send_error_json(503, str(error))
        except EmailSendDisabledError as error:
            self._send_error_json(405, str(error))
        except gmail.GmailError as error:
            self.log_error("Gmail send failed: %s", error)
            self._send_error_json(502, "Gmail send failed: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not save the email to MySQL: %s", error)
            self._send_error_json(500, "Could not save the email: " + str(error))

    def _sync_emails(self):
        try:
            self._send_json(200, self.server.emails.sync())
        except gmail.GmailConfigError as error:
            self._send_error_json(503, str(error))
        except gmail.GmailError as error:
            self.log_error("Gmail sync failed: %s", error)
            self._send_error_json(502, "Gmail sync failed: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not save synced emails to MySQL: %s", error)
            self._send_error_json(500, "Could not save synced emails: " + str(error))

    def _sync_zillow(self):
        try:
            self._send_json(200, self.server.zillow.sync())
        except gmail.GmailConfigError as error:
            self._send_error_json(503, str(error))
        except gmail.GmailError as error:
            self.log_error("Zillow sync failed: %s", error)
            self._send_error_json(502, "Zillow sync failed: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not save Zillow listings to MySQL: %s", error)
            self._send_error_json(500, "Could not save Zillow listings: " + str(error))

    @staticmethod
    def _validate_changes(payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("changes"), list):
            raise ValueError("Expected a JSON object containing a 'changes' array.")
        changes = payload["changes"]
        if not changes or len(changes) > 5000:
            raise ValueError("The 'changes' array must contain 1 to 5000 items.")

        validated = []
        seen = set()
        for change in changes:
            if not isinstance(change, dict):
                raise ValueError("Each change must be an object.")
            posting_id = change.get("postingId")
            has_status = "status" in change
            has_interested = "interested" in change
            if not isinstance(posting_id, str) or not posting_id.strip():
                raise ValueError("Each change needs a non-empty postingId.")
            if len(posting_id) > 128:
                raise ValueError("A postingId is too long.")
            if has_status == has_interested:
                raise ValueError("Each change needs exactly one status or legacy interested value.")
            if has_interested:
                if not isinstance(change["interested"], bool):
                    raise ValueError("The interested value must be true or false.")
                target_status = "interested" if change["interested"] else "uninterested"
            else:
                target_status = change["status"]
                if not isinstance(target_status, str) or target_status.strip().lower() not in ALL_STATUSES:
                    raise ValueError(
                        "Status must be one of: " + ", ".join(sorted(ALL_STATUSES)) + "."
                    )
                target_status = target_status.strip().lower()
            if posting_id in seen:
                raise ValueError("Duplicate postingId: " + posting_id)
            seen.add(posting_id)
            validated.append({"postingId": posting_id, "status": target_status})
        return validated

    def _serve_static(self, request_path):
        if request_path == "/":
            request_path = "/index.html"
        try:
            candidate = (STATIC_DIR / unquote(request_path).lstrip("/")).resolve()
            candidate.relative_to(str(STATIC_DIR.resolve()))
        except (ValueError, OSError):
            self._send_error_json(403, "Invalid path.")
            return

        if not candidate.is_file():
            self._send_error_json(404, "File not found.")
            return

        try:
            body = candidate.read_bytes()
        except OSError:
            self._send_error_json(404, "File not found.")
            return
        content_type = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {
            "application/javascript", "application/json", "image/svg+xml"
        }:
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, store, emails=None, zillow=None,
                 craigslist_service=None, auth_service=None, public_url=None):
        self.store = store
        self.emails = emails if emails is not None else EmailService(store)
        self.zillow = zillow if zillow is not None else ZillowService(store)
        self.craigslist = (
            craigslist_service
            if craigslist_service is not None
            else craigslist.CraigslistService(store)
        )
        self.auth = auth_service if auth_service is not None else AuthService(store)
        # When set (production), every non-GET/HEAD request must carry an
        # Origin header exactly matching this URL (CSRF defense).
        self.public_url = public_url
        super().__init__(address, handler)


def _email_poll_loop(service, interval):
    """Background inbound polling (docs/email-gmail.md: the poller)."""
    while True:
        try:
            result = service.sync()
            if result["newMessages"]:
                print(
                    "Email poll: {} new matched repl{}".format(
                        result["newMessages"],
                        "y" if result["newMessages"] == 1 else "ies",
                    ),
                    flush=True,
                )
        except gmail.GmailError as error:
            print("Email poll failed: " + str(error), flush=True)
        except (OSError, pymysql.MySQLError) as error:
            print("Email poll could not reach MySQL: " + str(error), flush=True)
        time.sleep(interval)


def _zillow_poll_loop(service, interval):
    """Background Zillow rental-alert ingestion (docs/zillow.md)."""
    while True:
        try:
            result = service.sync()
            if result["inserted"]:
                print(
                    "Zillow sync: {} new listing{} imported".format(
                        result["inserted"],
                        "" if result["inserted"] == 1 else "s",
                    ),
                    flush=True,
                )
        except gmail.GmailError as error:
            print("Zillow sync failed: " + str(error), flush=True)
        except (OSError, pymysql.MySQLError) as error:
            print("Zillow sync could not reach MySQL: " + str(error), flush=True)
        time.sleep(interval)


def _craigslist_poll_loop(service, interval):
    """Background Craigslist scraping (docs/plan-networking.md §1.9)."""
    while True:
        try:
            result = service.sync()
            print(
                "Craigslist poll: {} inserted, {} existing, {} new this run".format(
                    result["inserted"], result["updated"], result["newThisRun"]
                ),
                flush=True,
            )
        except craigslist.SyncInProgressError as error:
            print("Craigslist poll skipped: " + str(error), flush=True)
        except requests.RequestException as error:
            print("Craigslist poll failed: " + str(error), flush=True)
        except (OSError, pymysql.MySQLError) as error:
            print("Craigslist poll could not reach MySQL: " + str(error), flush=True)
        time.sleep(interval)


def main():
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "0.0.0.0")
    startup_timeout = int(os.environ.get("MYSQL_STARTUP_TIMEOUT", "90"))
    store = ApartmentStore.from_environment()
    store.wait_until_ready(timeout=startup_timeout)

    # Login accounts bootstrap from the environment: missing accounts are
    # created, existing ones are never reset (rivalry behavior).
    auth_service = AuthService(store)
    try:
        for line in auth_service.bootstrap_accounts():
            print(line, flush=True)
    except ValueError as error:
        print("Login account bootstrap skipped: " + str(error), flush=True)

    # Production sets PUBLIC_URL (e.g. https://apartments.uxj.io): write
    # requests must then carry a matching Origin header, and session cookies
    # are marked Secure. Dev (unset) skips the origin check entirely.
    public_url = os.environ.get("PUBLIC_URL", "").strip() or None
    if public_url:
        print("Origin check: non-GET requests require Origin: " + public_url, flush=True)

    transport = None
    poll_seconds = 0
    if gmail.GmailTransport.is_configured():
        transport = gmail.GmailTransport.from_environment()
        poll_seconds = int(os.environ.get("GMAIL_POLL_SECONDS", "60"))
        print("Gmail outreach: sending as " + transport.from_address, flush=True)
    else:
        print("Gmail outreach disabled: GMAIL_* environment variables not set.", flush=True)
    # Local/testing mode: GMAIL_SEND_DISABLED keeps Gmail available for
    # Zillow scraping and reply polling while blocking any real sends.
    send_disabled = bool(os.environ.get("GMAIL_SEND_DISABLED", "").strip())
    if send_disabled:
        print("Email sending DISABLED (GMAIL_SEND_DISABLED set); scrape/poll only.", flush=True)
    emails = EmailService(store, transport, poll_seconds or None, send_disabled=send_disabled)
    zillow_poll_seconds = int(os.environ.get("GMAIL_ZILLOW_POLL_SECONDS", "600"))
    # Address geocoding for Zillow neighborhood classification (geocode.py);
    # opt out with ZILLOW_GEOCODE=0 (listings import with a blank neighborhood).
    zillow_geocoder = None
    if os.environ.get("ZILLOW_GEOCODE", "1").strip() != "0":
        zillow_geocoder = geocode.Geocoder(store)
    zillow = ZillowService(
        store, transport, zillow_poll_seconds or None, geocoder=zillow_geocoder
    )
    craigslist_poll_seconds = int(os.environ.get("CRAIGSLIST_POLL_SECONDS", "0"))
    craigslist_service = craigslist.CraigslistService(
        store, craigslist_poll_seconds or None
    )

    server = DashboardServer(
        (host, port), DashboardHandler, store, emails, zillow,
        craigslist_service, auth_service, public_url,
    )
    print("Apartment dashboard: http://{}:{}".format(host, port), flush=True)
    print(
        "MySQL: {}:{}/{}".format(
            store.connection_config["host"],
            store.connection_config["port"],
            store.connection_config["database"],
        ),
        flush=True,
    )
    if transport and poll_seconds > 0:
        threading.Thread(
            target=_email_poll_loop, args=(emails, poll_seconds),
            daemon=True, name="gmail-poller",
        ).start()
        print(
            "Email polling: every {} seconds; POST /api/emails/sync to sync now.".format(
                poll_seconds
            ),
            flush=True,
        )
    if transport and zillow_poll_seconds > 0:
        threading.Thread(
            target=_zillow_poll_loop, args=(zillow, zillow_poll_seconds),
            daemon=True, name="zillow-poller",
        ).start()
        print(
            "Zillow ingestion: every {} seconds; POST /api/zillow/sync to sync now.".format(
                zillow_poll_seconds
            ),
            flush=True,
        )
    if craigslist_poll_seconds > 0:
        threading.Thread(
            target=_craigslist_poll_loop, args=(craigslist_service, craigslist_poll_seconds),
            daemon=True, name="craigslist-poller",
        ).start()
        print(
            "Craigslist scraping: every {} seconds; "
            "POST /api/craigslist/sync to run now, GET /api/craigslist/status for state.".format(
                craigslist_poll_seconds
            ),
            flush=True,
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
