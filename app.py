#!/usr/bin/env python3
"""Small web server for the MySQL-backed apartment dashboard."""

import csv
import io
import json
import mimetypes
import os
import time
from datetime import timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pymysql
from pymysql.cursors import DictCursor

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
MAX_REQUEST_BYTES = 1024 * 1024
MAX_BULK_REQUEST_BYTES = 25 * 1024 * 1024
INTERESTED_VALUES = {"1", "checked", "interested", "true", "x", "y", "yes"}
FORM_STATUSES = {"interested", "uninterested"}
DECISION_STATUSES = FORM_STATUSES | {"pending"}
CSV_CONTENT_TYPES = {"application/csv", "text/csv"}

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
    "Possible repost": "possible_repost",
    "Scam warning signs": "scam_warning_signs",
    "Missing info": "missing_info",
    "Status": "status",
    "Notes": "notes",
}
LISTING_FIELDS = tuple(FIELD_TO_COLUMN)
# Workflow status is owned by /api/status, not by the scraper or bulk imports.
CSV_FIELDS = tuple(field for field in LISTING_FIELDS if field != "Status")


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


def parse_listings_csv(body):
    """Validate scraper rows; legacy Interested/Status columns are ignored."""
    try:
        text = body.decode("utf-8-sig") if isinstance(body, bytes) else body
        reader = csv.DictReader(io.StringIO(text, newline=""))
        fieldnames = reader.fieldnames
        if not fieldnames:
            raise ValueError("The CSV must contain a header row.")

        duplicates = sorted({name for name in fieldnames if fieldnames.count(name) > 1})
        if duplicates:
            raise ValueError("Duplicate CSV column(s): " + ", ".join(duplicates))
        missing = [name for name in CSV_FIELDS if name not in fieldnames]
        if missing:
            raise ValueError("Missing CSV column(s): " + ", ".join(missing))
        allowed_fields = set(CSV_FIELDS) | {"Interested", "Status"}
        unknown = [name for name in fieldnames if name not in allowed_fields]
        if unknown:
            raise ValueError("Unknown CSV column(s): " + ", ".join(unknown))

        rows = []
        seen_ids = set()
        for line_number, source_row in enumerate(reader, start=2):
            if None in source_row:
                raise ValueError("CSV row {} has too many values.".format(line_number))
            row = {name: source_row.get(name) or "" for name in CSV_FIELDS}
            posting_id = row["Posting ID"].strip()
            if not posting_id:
                raise ValueError("CSV row {} has an empty Posting ID.".format(line_number))
            if len(posting_id) > 128:
                raise ValueError("CSV row {} has a Posting ID longer than 128 characters.".format(line_number))
            if posting_id in seen_ids:
                raise ValueError("Duplicate Posting ID in CSV: " + posting_id)
            seen_ids.add(posting_id)
            row["Posting ID"] = posting_id
            rows.append(row)
    except csv.Error as error:
        raise ValueError("Malformed CSV: " + str(error)) from error

    if not rows:
        raise ValueError("The CSV must contain at least one listing.")
    return rows


class UnknownListingsError(ValueError):
    pass


class StatusTransitionError(ValueError):
    pass


class ApartmentStore:
    """MySQL persistence for listings and shortlist selections."""

    def __init__(self, connection_config=None):
        self.connection_config = dict(connection_config or {})
        self._schema_sql = self._build_schema_sql()
        self._select_sql = self._build_select_sql()
        self._upsert_sql = self._build_upsert_sql()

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
            else:
                definition = "`{}` TEXT NOT NULL".format(column)
            definitions.append(definition)
        definitions.extend([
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
        return "SELECT " + ", ".join(columns) + ", `updated_at` FROM listings ORDER BY `posting_id`"

    @staticmethod
    def _build_upsert_sql():
        # Omit status so new rows default to pending and upserts preserve decisions.
        columns = [FIELD_TO_COLUMN[field] for field in CSV_FIELDS]
        quoted_columns = ", ".join("`{}`".format(column) for column in columns)
        placeholders = ", ".join(["%s"] * len(columns))
        assignments = ", ".join(
            "`{0}`=VALUES(`{0}`)".format(column)
            for column in columns if column != "posting_id"
        )
        return (
            "INSERT INTO listings (" + quoted_columns + ") VALUES (" + placeholders + ") "
            "ON DUPLICATE KEY UPDATE " + assignments + ", `updated_at`=UTC_TIMESTAMP(6)"
        )

    def initialize(self):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(self._schema_sql)
                self._migrate_status_column(cursor)
                self._migrate_missing_columns(cursor)

    @staticmethod
    def _migrate_missing_columns(cursor):
        """Add scraper columns introduced after the table was created."""
        cursor.execute(
            "SELECT `COLUMN_NAME` FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='listings'"
        )
        existing = {row["COLUMN_NAME"] for row in cursor.fetchall()}
        for field, column in FIELD_TO_COLUMN.items():
            if column not in existing:
                cursor.execute(
                    "ALTER TABLE listings ADD COLUMN `{0}` TEXT NOT NULL".format(column)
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
            row["Date Scraped"] = utc_isoformat(updated_at)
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

    def update_status(self, changes):
        """Set interest while a listing is pending, interested, or uninterested."""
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
                        "SELECT `posting_id`, `status` FROM listings "
                        "WHERE `posting_id` IN (" + placeholders + ") FOR UPDATE",
                        posting_ids,
                    )
                    rows = {row["posting_id"]: row for row in cursor.fetchall()}
                    unknown_ids = sorted(set(posting_ids) - set(rows))
                    if unknown_ids:
                        raise UnknownListingsError(
                            "Unknown posting ID(s): " + ", ".join(unknown_ids)
                        )
                    locked = sorted(
                        posting_id for posting_id in posting_ids
                        if normalize_status(rows[posting_id]["status"]) not in DECISION_STATUSES
                    )
                    if locked:
                        raise StatusTransitionError(
                            "Status must be pending, interested, or uninterested to change interest: " +
                            ", ".join(locked)
                        )

                    cursor.executemany(
                        "UPDATE listings SET `status`=%s, `updated_at`=UTC_TIMESTAMP(6) "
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

                    values = [
                        tuple(row[field] for field in CSV_FIELDS)
                        for row in rows
                    ]
                    for value_chunk in chunks(values):
                        cursor.executemany(self._upsert_sql, value_chunk)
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


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "ApartmentDashboard/2.0"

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

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_error_json(self, status, message):
        self._send_json(status, {"error": message})

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/listings":
            try:
                self._send_json(200, self.server.store.snapshot())
            except (OSError, pymysql.MySQLError) as error:
                self.log_error("Could not read listings from MySQL: %s", error)
                self._send_error_json(503, "Could not read listings from MySQL: " + str(error))
            return
        if path == "/api/health":
            try:
                self.server.store.health()
                self._send_json(200, {"status": "ok"})
            except (OSError, pymysql.MySQLError) as error:
                self.log_error("MySQL health check failed: %s", error)
                self._send_error_json(503, "MySQL is unavailable: " + str(error))
            return
        if path.startswith("/api/"):
            self._send_error_json(404, "API endpoint not found.")
            return
        self._serve_static(path)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path in {"/api/status", "/api/interested"}:
            self._update_status()
            return
        if path == "/api/listings/bulk":
            self._bulk_import()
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
        except (UnknownListingsError, StatusTransitionError) as error:
            self._send_error_json(409, str(error) + " Refresh the listings and try again.")
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            self._send_error_json(400, "Invalid request: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not save status decisions to MySQL: %s", error)
            self._send_error_json(500, "Could not save selections: " + str(error))

    def _bulk_import(self):
        try:
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type not in CSV_CONTENT_TYPES:
                self._send_error_json(415, "Content-Type must be text/csv.")
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_BULK_REQUEST_BYTES:
                self._send_error_json(413, "CSV body is empty or exceeds 25 MiB.")
                return
            rows = parse_listings_csv(self.rfile.read(length))
            result = self.server.store.bulk_upsert(rows)
            snapshot = self.server.store.snapshot()
            self._send_json(200, {
                "ok": True,
                **result,
                "count": snapshot["count"],
                "lastModified": snapshot["lastModified"],
            })
        except (ValueError, TypeError) as error:
            self._send_error_json(400, "Invalid CSV: " + str(error))
        except (OSError, pymysql.MySQLError) as error:
            self.log_error("Could not import CSV into MySQL: %s", error)
            self._send_error_json(500, "Could not import listings: " + str(error))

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
                if not isinstance(target_status, str) or target_status.strip().lower() not in FORM_STATUSES:
                    raise ValueError("Status must be interested or uninterested.")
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

    def __init__(self, address, handler, store):
        self.store = store
        super().__init__(address, handler)


def main():
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "0.0.0.0")
    startup_timeout = int(os.environ.get("MYSQL_STARTUP_TIMEOUT", "90"))
    store = ApartmentStore.from_environment()
    store.wait_until_ready(timeout=startup_timeout)
    server = DashboardServer((host, port), DashboardHandler, store)
    print("Apartment dashboard: http://{}:{}".format(host, port), flush=True)
    print(
        "MySQL: {}:{}/{}".format(
            store.connection_config["host"],
            store.connection_config["port"],
            store.connection_config["database"],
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
