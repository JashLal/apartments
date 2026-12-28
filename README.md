# Apartment dashboard

A Dockerized apartment dashboard backed by MySQL. The scraper's 27-column CSV format is used for bulk imports; workflow statuses and listing reads no longer depend on a CSV file.

## Run MySQL and the dashboard

```bash
docker-compose up -d --build
```

Open **http://localhost:8000**. Both the web port and MySQL port are bound to localhost only. The dashboard waits for MySQL's health check before starting. To use another web port:

```bash
PORT=8080 docker-compose up -d --build
```

Then open `http://localhost:8080`. If your Docker installation uses the Compose plugin, replace `docker-compose` with `docker compose`.

MySQL data is stored in the `mysql-data` named volume. `docker-compose down` preserves it; `docker-compose down -v` deletes the database data.

### Seed MySQL through the bulk API

After the containers are healthy, import the existing file with a raw CSV request:

```bash
curl --fail \
  -H 'Content-Type: text/csv; charset=utf-8' \
  --data-binary @resources/apartments.csv \
  http://127.0.0.1:8000/api/listings/bulk
```

The import is transactional and upserts by `Posting ID`. Every scraper-managed field is updated for existing IDs, new IDs are inserted, and database rows absent from the CSV are not deleted. All 27 scraper columns are required, but column order does not matter. Workflow `Status` is owned by the dashboard: imports preserve it for existing rows and initialize it to `pending` for new rows. For backwards compatibility, legacy `Interested` and `Status` columns are accepted but ignored. Empty CSVs, duplicate posting IDs, unknown columns, and malformed rows are rejected without changing the database. The request body limit is 25 MiB.

Example response:

```json
{
  "ok": true,
  "imported": 194,
  "inserted": 194,
  "updated": 0,
  "count": 194,
  "lastModified": "2026-12-26T22:00:00+00:00"
}
```

Re-run the same command after the scraper produces a new CSV to insert new listings and apply the scraper's updates to old listings without changing workflow statuses.

## Features

- Sort by date added, availability date, or square footage, in either direction.
- Filter by one or more workflow statuses, source (Craigslist or Zillow), tier, neighborhood, base rent, and total monthly rent. A text search is also included.
- See color-coded status pills: pending (grey), interested (green), in progress (yellow), and unavailable or uninterested (red).
- Choose Interested or Uninterested while a listing is pending, interested, or uninterested. In-progress and unavailable listings lock the dropdown.
- See a compact listing table; select a row or its title to see every imported field, including address and pricing.
- Open the original Craigslist or Zillow listing in a new tab via the source favicon in each row.
- Draft decisions for multiple listings, then click **Submit decisions** to save them in one MySQL transaction.
- Refresh from MySQL after running a bulk import. Unsaved drafts are protected by a confirmation prompt.
- **Gmail outreach** (optional, `docs/email-gmail.md`): quick-send landlord emails from a confirmation dialog on each listing row (recipient, Cc, and body are pre-filled and editable), and matched replies appear in the outreach thread modal automatically. Sending outreach moves the listing to `in progress`. Outbound and matched inbound mail are labeled `Apartments` in Gmail.
- **Zillow ingestion** (optional, `docs/zillow.md`): rental-alert emails from `rental-instant-updates@mail.zillow.com` are parsed into listings (price, beds, baths, pets, address, link) with `source=zillow` — either on a background poll (`GMAIL_ZILLOW_POLL_SECONDS`) or via `POST /api/zillow/sync`.

Availability dates are displayed exactly as imported. For sorting, common formats such as `now`, `12/21/26`, `12/23`, `dec 29`, and `January 9, 2027` are normalized. Missing or unrecognized dates always appear at the end.

## Configuration

Compose uses these local-development defaults:

| Setting | Default |
| --- | --- |
| `MYSQL_DATABASE` | `apartments` |
| `MYSQL_USER` | `apartments` |
| `MYSQL_PASSWORD` | `apartments` |
| `MYSQL_ROOT_PASSWORD` | `apartments-root` |
| `MYSQL_PORT` (host) | `3306` |
| `PORT` (dashboard host) | `8000` |
| `GMAIL_OAUTH_CLIENT_ID` / `GMAIL_OAUTH_CLIENT_SECRET` | unset (outreach disabled) |
| `GMAIL_OAUTH_REFRESH_TOKEN` | unset (outreach disabled) |
| `GMAIL_FROM_ADDRESS` | unset (outreach disabled) |
| `GMAIL_POLL_SECONDS` | `60` (`0` disables polling) |

Set passwords through a local `.env` file for any non-local deployment. The MySQL container exposes `127.0.0.1:3306` by default for local administration; remove its `ports` section if only the dashboard should have network access.

## Gmail outreach

The dashboard can send and receive landlord email through the Gmail API using your own account (`docs/email-gmail.md` for the full design). One-time setup:

1. **GCP console** (~30 minutes, see `docs/email-gmail.md` for the detailed checklist): create a project, enable the Gmail API, configure an External OAuth consent screen with the `gmail.send` + `gmail.modify` scopes, add your own address as a test user, and create a **Desktop app** OAuth client.
2. **Authorize once** — this opens a browser, captures a refresh token, and verifies it against `users/me/profile`:

   ```bash
   GMAIL_OAUTH_CLIENT_ID=... GMAIL_OAUTH_CLIENT_SECRET=... \
     python3 scripts/gmail_auth.py
   ```

3. **Store the credentials** in `.env` (gitignored) and rebuild:

   ```dotenv
   GMAIL_OAUTH_CLIENT_ID=...
   GMAIL_OAUTH_CLIENT_SECRET=...
   GMAIL_OAUTH_REFRESH_TOKEN=...
   GMAIL_FROM_ADDRESS=jlal170700@gmail.com
   GMAIL_POLL_SECONDS=60
   ```

4. `docker-compose up -d --build`, then open any listing's details dialog — the **Email thread** section appears with a compose form.

While the consent screen is in **Testing** status, refresh tokens expire after 7 days: either re-run the bootstrap script weekly, or publish the app to production (free; shows an "unverified app" banner that is harmless for single-user use) to make the token durable.

Receiving works by polling — and it only ever *reads* mail the app can attribute to its own sends. The steady-state path is `history.list`: a cheap incremental call that returns new message ids + thread ids (no content); the app fetches full content only for threads it sent to. The broad `from:-me newer_than:7d` header scan is only a fallback for the first run (or after long offline) — it excludes Gmail's bulk categories (`-category:promotions` etc.) so only person-to-person mail is examined, and every message it rejects is recorded in the `email_seen` table so it is never fetched again. Until the first outreach email is sent, no scan runs at all. A background thread (interval `GMAIL_POLL_SECONDS`, `0` disables) drives the loop, capped at 50 candidates per pass to stay inside Gmail's per-minute quota. Replies match a stored outbound `Message-ID` (`In-Reply-To`/`References`) or the Gmail `threadId`; personal mail that does not match is never stored or modified. Set `GMAIL_SYNC_QUERY` to override the fallback query. `POST /api/emails/sync` triggers a sync on demand. An `Apartments` label is applied to outbound sends and matched replies, and the stored `historyId` makes later polls incremental.

## Run the dashboard without Docker

Python 3.8+ and a reachable MySQL 8 server are required.

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

Start only MySQL with `docker-compose up -d mysql` to use the default local connection settings. `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER`, `MYSQL_PASSWORD`, `PORT`, and `HOST` can override the defaults. The app creates the `listings` table if it does not exist.

## Tests

```bash
python3 -m unittest discover -s tests -v
node --check static/app.js
```

The unit tests cover CSV validation, HTTP behavior with an in-memory store, and the Gmail outreach flow (send, reply threading, and the scoped inbound polling) with a fake transport. The Docker seed workflow and API queries exercise the actual MySQL store.

## API

- `GET /api/listings` — current MySQL rows and saved interested IDs.
- `POST /api/status` — atomically set `interested` or `uninterested` when the current status is pending, interested, or uninterested. Requests for in-progress or unavailable listings are rejected without applying any changes. Example:

  ```json
  {
    "changes": [
      {"postingId": "8021233785", "status": "interested"},
      {"postingId": "8021075787", "status": "uninterested"}
    ]
  }
  ```

- `POST /api/interested` — legacy boolean adapter for `/api/status`; `true` maps to interested and `false` to uninterested.
- `POST /api/listings/bulk` — transactionally insert or update listings from a raw `text/csv` or `application/csv` request body without changing workflow statuses.
- `GET /api/health` — checks both the web process and its MySQL connection.
- `GET /api/email/config` — whether Gmail outreach is configured, the sending address, poll interval, and the last sync status.
- `GET /api/emails/outreach` — posting ids that already have at least one outbound outreach email (drives the greyed-out Send buttons).
- `GET /api/emails?postingId=...` — one listing's email thread (outbound + matched inbound), oldest first.
- `POST /api/email/send` — send one outreach or reply. `postingId` and `to` are required (`mailto:` prefixes are accepted); `cc` is an optional comma-separated list (empty string sends without a Cc header); omit `subject`/`body` to use the generated outreach template, and pass `replyToEmailId` to reply within an existing thread (sets `In-Reply-To`/`References` and reuses the Gmail thread). A successful send also moves a pending/interested/uninterested listing to `in progress`. Example:

  ```json
  {
    "postingId": "8021233785",
    "to": "landlord@example.com",
    "cc": "nguyen.jenie@gmail.com",
    "subject": "Apartment inquiry — Sunny studio",
    "body": "Hi, is this still available?"
  }
  ```

  Errors: `400` invalid payload, `409` unknown posting ID, `503` Gmail not configured, `502` Gmail API failure.
- `POST /api/emails/sync` — run one inbound polling pass immediately; returns `{"ok": true, "newMessages": n, "candidates": m}`.
