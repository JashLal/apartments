# Apartment dashboard

A Dockerized apartment dashboard backed by MySQL, with app-level login,
embedded Craigslist scraping, Zillow alert ingestion, and Gmail outreach.
The same container image runs in two places (mirroring rivalry-fitness):

- **Production (the PC):** exposed to the internet at
  `https://apartments.uxj.io` through the PC's existing nginx reverse proxy,
  scraping Craigslist hourly and polling Gmail.
- **Development (the laptop):** loopback only, pollers off or on demand.

## Quick start (development)

```bash
cp .env.example .env && chmod 600 .env   # then edit: MySQL + account passwords
docker network create frontend           # once, if it doesn't exist yet
docker-compose up -d --build
```

Open **http://localhost:8000** and sign in. `JASH_PASSWORD` / `JENIE_PASSWORD`
bootstrap the two accounts (`jash`, `jenie`) on first start — they must be at
least 12 characters and differ. Editing them later **never** resets an
existing account; use `scripts/reset_password.py` (below) to change one.

Development defaults: the app binds `127.0.0.1:${APP_PORT:-8000}`, MySQL
binds `127.0.0.1:${MYSQL_PORT:-3306}`, `PUBLIC_URL` is unset (the origin
check is off; plain curls work locally — login is still required), and the
Craigslist poller is off unless `CRAIGSLIST_POLL_SECONDS` is set.

> **Migrating an old volume:** MySQL only applies `MYSQL_PASSWORD` /
> `MYSQL_ROOT_PASSWORD` when it initializes the data volume. If you had the
> stack running before these variables existed, either put the previous
> compose defaults in `.env`, or start fresh:
> `docker-compose down -v && docker-compose up -d --build`. A fresh database
> simply re-scrapes Craigslist on the next run.

## Production deployment (the PC)

1. **Clone and configure:**

   ```bash
   git clone https://github.com/JashLal/apartments && cd apartments
   cp .env.example .env && chmod 600 .env
   ```

   In `.env`, set: strong unique MySQL passwords, `JASH_PASSWORD` and
   `JENIE_PASSWORD`, `PUBLIC_URL=https://apartments.uxj.io`,
   `CRAIGSLIST_POLL_SECONDS=3600`, and the Gmail OAuth credentials (copy
   them from the laptop's `.env`, then remove them there — see
   *Dev/production split* below).

2. **Create the shared proxy network** (rivalry-fitness already uses it on
   the PC — check with `docker network ls | grep frontend`):

   ```bash
   docker network create frontend   # only if missing
   ```

3. **Start the stack:** `docker compose up -d --build` (or `docker-compose`,
   depending on the host). The dashboard joins the `frontend` network with
   the alias `apartments`, so nginx can route to `http://apartments:8000`
   over Docker DNS. The loopback port mapping stays for ops curls.

4. **nginx vhost** — add a plain reverse-proxy server block next to the
   rivalry vhost in the PC's nginx config (no basic auth; the app handles
   login):

   ```nginx
   server {
       listen 443 ssl;
       server_name apartments.uxj.io;

       # same cert setup the rivalry vhost already uses
       ssl_certificate     /etc/nginx/...;
       ssl_certificate_key /etc/nginx/...;

       location / {
           proxy_pass http://apartments:8000;   # resolves via Docker DNS
           proxy_set_header Host              $host;
           proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
       }
   }
   ```

   Reload nginx: `nginx -t && nginx -s reload` (or
   `docker compose exec nginx nginx -s reload`). Point the DNS record for
   `apartments.uxj.io` at the PC (same pattern as the rivalry vhost).

5. **Verify** (§2.5 of docs/plan-networking.md): `curl https://apartments.uxj.io/api/health`
   returns ok; the site serves the login view; both accounts can sign in;
   unauthenticated API calls return 401; a write POST without a matching
   `Origin` header is rejected with 403; the first Craigslist run populates
   listings (`GET /api/craigslist/status` after logging in); one outreach
   send + reply match; one Zillow sync.

### Ops commands on the PC

Manual syncs need a session and — because `PUBLIC_URL` is set — a matching
`Origin` header (loopback is a trusted path for the session check, but the
origin check applies everywhere):

```sh
curl -c /tmp/apartments-cookies.txt -X POST \
  -H 'Content-Type: application/json' -H 'Origin: https://apartments.uxj.io' \
  -d '{"username":"jash","password":"<JASH_PASSWORD>"}' \
  http://127.0.0.1:8000/api/login

curl -b /tmp/apartments-cookies.txt -X POST \
  -H 'Origin: https://apartments.uxj.io' \
  http://127.0.0.1:8000/api/craigslist/sync
```

Or skip it — the hourly poller does the same work automatically.
`GET /api/craigslist/status` reports the last run. `/api/health` stays
public for the container healthcheck.

### Password changes / recovery

```bash
docker compose exec dashboard python scripts/reset_password.py jash
```

The password is read from stdin; the account's sessions are revoked. The
in-app password change is deferred (see docs/plan-networking.md).

### Backups

```bash
scripts/backup_db.sh            # writes backups/apartments-<timestamp>.sql.gz
```

Schedule it on the PC (cron/systemd timer) and copy the dumps off the
machine (the script prints an example `scp` line).

## Dev/production split

Only the production instance should touch the real Gmail account and scrape
Craigslist, to avoid double sends, competing `historyId` state, and
duplicate scraping. While the **laptop** remains the only running instance,
its `.env` may keep the pollers on; once the **PC** is live, the laptop's
`.env` should set `CRAIGSLIST_POLL_SECONDS=0`, `GMAIL_POLL_SECONDS=0`,
`GMAIL_ZILLOW_POLL_SECONDS=0` (or unset the `GMAIL_*` variables) and remove
the Gmail OAuth credentials — the PC's `.env` carries them instead. Manual
triggers (`POST /api/craigslist/sync`, `POST /api/zillow/sync`) still work
on demand for testing (log in first).

## Features

- **Login** (`jash` / `jenie`): session cookies (`HttpOnly`,
  `SameSite=Strict`, `Secure` in production), 365-day sliding expiry,
  login rate limiting (10 per account / 60 per IP per 15 minutes), generic
  401s (no account enumeration).
- **Craigslist scraping, embedded:** an in-app poller
  (`CRAIGSLIST_POLL_SECONDS`, hourly on the PC) searches Craigslist (SF,
  studio/1BR ≤ $4,500, ≥ 450 sqft, dogs OK, 4.2 mi around 37.7642,
  -122.4532), fetches each posting's detail page once ever (a
  `detail_parsed` marker in MySQL replaces the old HTML cache), and merges
  into MySQL with fill-only semantics: blank/"Not listed" cells get filled,
  nothing is ever overwritten, and `Notes` is never touched. Workflow
  statuses are owned by the dashboard and preserved. Status via
  `GET /api/craigslist/status`, manual run via `POST /api/craigslist/sync`.
- **Zillow ingestion** (optional, `docs/zillow.md`): rental-alert emails
  from any sender at `@mail.zillow.com` — one-listing instant updates and
  multi-listing digests — are parsed into listings with `source=zillow`
  (every listing in an email is imported); listings under the scraper's
  shared 450 sq ft minimum are skipped, and each address is geocoded
  (Nominatim, cached in MySQL) to fill neighborhood/tier via the same geo
  boxes the Craigslist scraper uses (`ZILLOW_GEOCODE=0` disables);
  background poll (`GMAIL_ZILLOW_POLL_SECONDS`) or
  `POST /api/zillow/sync`.
- Sort by date added, availability date, or square footage, in either direction.
- Filter by one or more workflow statuses, source (Craigslist or Zillow), tier, neighborhood, base rent, and total monthly rent. A text search is also included.
- Per-listing status dropdowns with every workflow status (Pending, Interested, In progress, Unavailable, Uninterested), color-coded to match.
- Draft decisions for multiple listings, then **Submit decisions** to save them in one MySQL transaction. Filter selections persist in a cookie across visits.
- **Gmail outreach** (optional, `docs/email-gmail.md`): quick-send landlord
  emails from a confirmation dialog on each listing row (recipient, Cc, and
  body are pre-filled and editable), and matched replies appear in the
  outreach thread modal automatically. Sending outreach moves the listing
  to `in progress`. Outbound and matched inbound mail are labeled
  `Apartments` in Gmail.

## Security model

Three layers, matching rivalry-fitness (details in docs/plan-networking.md):

1. **Session auth** — who may talk to the app. All `/api/*` routes require
   a valid session except `/api/login` and `/api/health`. The static shell
   is public; the frontend swaps to a login view on any 401.
2. **Origin check (CSRF)** — which websites may trigger writes. When
   `PUBLIC_URL` is set, every non-GET/HEAD request must carry an `Origin`
   header exactly matching it, else 403. Unset (dev) skips the check.
3. **`SameSite=Strict` cookies** — browsers won't send the session cookie
   cross-site in the first place.

Plus container hardening in compose: `init: true`, `read_only: true` with a
`/tmp` tmpfs, `cap_drop: ALL`, `no-new-privileges`, non-root user, and
`json-file` log rotation (10m × 3) on both services. The app never publishes
directly to the internet — it binds loopback, and the HTTPS reverse proxy
owns ports 80/443.

## Configuration

Everything lives in `.env` (see `.env.example` for annotated placeholders):

| Setting | Default | Notes |
| --- | --- | --- |
| `MYSQL_DATABASE` / `MYSQL_USER` | `apartments` | |
| `MYSQL_PASSWORD` / `MYSQL_ROOT_PASSWORD` | — | **required** (compose refuses to start) |
| `MYSQL_PORT` (host) | `3306` | loopback bind only |
| `APP_BIND` / `APP_PORT` | `127.0.0.1` / `8000` | loopback bind only |
| `JASH_PASSWORD` / `JENIE_PASSWORD` | unset | bootstrap the two accounts (≥12 chars, must differ); never reset existing ones |
| `PUBLIC_URL` | unset | e.g. `https://apartments.uxj.io`; enables the origin check and `Secure` cookies |
| `CRAIGSLIST_POLL_SECONDS` | `0` | embedded scraper interval |
| `GMAIL_OAUTH_CLIENT_ID` / `GMAIL_OAUTH_CLIENT_SECRET` / `GMAIL_OAUTH_REFRESH_TOKEN` / `GMAIL_FROM_ADDRESS` | unset | Gmail outreach + Zillow ingestion disabled without them |
| `GMAIL_POLL_SECONDS` | `60` | `0` disables reply polling |
| `GMAIL_ZILLOW_POLL_SECONDS` | `600` | `0` disables Zillow alert polling |
| `ZILLOW_GEOCODE` | `1` | `0` disables address geocoding for Zillow neighborhood classification |
| `GMAIL_SYNC_QUERY` | unset | override the inbound fallback search query |

## Gmail setup

One-time setup (details in `docs/email-gmail.md`): create a GCP project,
enable the Gmail API, configure an External OAuth consent screen with
`gmail.send` + `gmail.modify` scopes, add your address as a test user,
create a **Desktop app** OAuth client, then:

```bash
GMAIL_OAUTH_CLIENT_ID=... GMAIL_OAUTH_CLIENT_SECRET=... \
  python3 scripts/gmail_auth.py
```

Store the resulting credentials in `.env` and restart the stack. While the
consent screen is in **Testing** status, refresh tokens expire after 7
days: re-run the bootstrap weekly, or publish the app to production (free,
harmless "unverified app" banner for single-user use) for a durable token.

Inbound polling only ever *reads* mail the app can attribute to its own
sends: `history.list` incremental sync in steady state, a scoped
`from:-me newer_than:7d` header scan as fallback, matching by stored
`Message-ID`/thread id. Everything else is marked seen and never stored.

## Run the dashboard without Docker

Python 3.8+ and a reachable MySQL 8 server are required.

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

`MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER`,
`MYSQL_PASSWORD`, `PORT`, and `HOST` can override the defaults; the app
creates its tables if they do not exist. `JASH_PASSWORD`/`JENIE_PASSWORD`,
`PUBLIC_URL`, and `CRAIGSLIST_POLL_SECONDS` work the same as in compose.

## Tests

```bash
python3 -m unittest discover -s tests -v
node --check static/app.js
```

The unit tests cover login/session/rate-limit/origin-check behavior, the
HTTP API with an in-memory store, the embedded Craigslist merge logic with
injected fetchers, and the Gmail outreach flow (send, reply threading,
scoped inbound polling) with a fake transport.

## API

All routes except `/api/login` and `/api/health` require a valid session
cookie. When `PUBLIC_URL` is set, non-GET/HEAD requests additionally need
an `Origin` header matching it exactly.

- `POST /api/login` — `{"username": "...", "password": "..."}`; sets the
  session cookie. Generic 401 on bad credentials; 429 when rate-limited.
- `POST /api/logout` — deletes the session and expires the cookie.
- `GET /api/health` — checks the web process and its MySQL connection (public).
- `GET /api/listings` — current MySQL rows and saved interested IDs.
- `POST /api/status` — atomically set `interested` or `uninterested` while
  the current status is pending, interested, or uninterested. Example:

  ```json
  {
    "changes": [
      {"postingId": "8021233785", "status": "interested"},
      {"postingId": "8021075787", "status": "uninterested"}
    ]
  }
  ```

- `POST /api/interested` — legacy boolean adapter for `/api/status`.
- `GET /api/craigslist/status` — last Craigslist run (time, counts, error).
- `POST /api/craigslist/sync` — run a full Craigslist scrape now; 409 if
  one is already in progress.
- `GET /api/zillow/sync` / `POST /api/zillow/sync` — Zillow alert ingestion
  status / one pass on demand.
- `GET /api/email/config` — whether Gmail outreach is configured, the
  sending address, poll interval, and the last sync status.
- `GET /api/emails/outreach` — posting ids with at least one outbound email.
- `GET /api/emails?postingId=...` — one listing's email thread, oldest first.
- `POST /api/email/send` — send one outreach or reply. `postingId` and `to`
  are required (`mailto:` prefixes accepted); `cc` is an optional
  comma-separated list; omit `subject`/`body` for the generated template;
  `replyToEmailId` replies within an existing thread. Moves the listing to
  `in progress`. Errors: 400 invalid payload, 409 unknown posting id, 503
  Gmail not configured, 502 Gmail API failure.
- `POST /api/emails/sync` — run one inbound polling pass immediately.
