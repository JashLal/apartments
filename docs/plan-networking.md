# Plan: Production networking like rivalry-fitness (hosted on the PC, exposed to the internet)

Research only — no changes made yet. The PC becomes production; the laptop becomes the dev environment.

## Research findings

### How rivalry-fitness is deployed (the pattern to copy)

- **One `compose.yaml`** with a single app container (Node 24 + SQLite volume) and an **optional Caddy profile** (`--profile https`).
- **`.env` / `.env.example` split**: `.env.example` holds placeholders (`PUBLIC_URL`, account passwords, `APP_BIND`, `APP_PORT`, `DOMAIN`); real `.env` is gitignored, `chmod 600`.
- **Binding pattern:** the app never publishes directly to the internet. It binds `127.0.0.1:8080` on the host (`APP_BIND`/`APP_PORT`), and an HTTPS reverse proxy in front owns ports 80/443. Two supported proxies:
  - the host's **existing reverse proxy** via an **external `frontend` Docker network** (the app joins it with a network alias like `rivalry` — mirrors `compose.proxy.yaml`), or
  - the **bundled Caddy container** (`deploy/Caddyfile`, `DOMAIN`, auto certs).
- **Container hardening:** `init: true`, `read_only: true` + `tmpfs /tmp`, `cap_drop: ALL`, `no-new-privileges`, non-root user, healthcheck, `json-file` log rotation (10m × 3).
- **App-level security** (in `server/app.ts`): per-user password accounts, cookie sessions, a **`PUBLIC_URL` origin check that rejects non-GET/HEAD requests whose `Origin` doesn't match** (CSRF defense), request limits, hardened headers.
- **Ops:** healthcheck endpoint (`/healthz`), in-container backup command with off-server copies, password reset tool, "source change ≠ deploy" discipline.

### Current state of the apartments app

- Two-container stack on the laptop: `mysql:8.4` + Python dashboard, **both ports already bound to `127.0.0.1`** (good baseline, matches rivalry's default bind).
- **No authentication and no CSRF/origin protection.** `app.py` is a plain `ThreadingHTTPServer`; write endpoints (`/api/listings/bulk`, `/api/status`, `/api/email/send`, `/api/emails/sync`) are fully open. Exposing this to the internet as-is would let anyone edit listings and **send email from Jash's Gmail address**.
- **No file writes** in the dashboard container — all state (listings, `email_seen`, outreach threads) lives in MySQL. So `read_only: true` + tmpfs is feasible for the dashboard container (not MySQL).
- **Secrets:** real Gmail OAuth credentials currently sit in the laptop's `.env` (gitignored, good). There is **no `.env.example`** — compose defaults hardcode weak MySQL passwords (`apartments` / `apartments-root`).
- **Cron scraper** on the laptop (`scripts/update_listings.sh`, hourly) pushes the CSV to `http://127.0.0.1:8000/api/listings/bulk`; the URL is overridable via `DASHBOARD_URL`. Zillow ingestion runs inside the dashboard via Gmail polling, so it follows the container.
- Healthcheck (`/api/health`) and MySQL healthcheck already exist.

## 1. Repo groundwork (done on the laptop, before any deployment)

1. **`.env.example`** with placeholders for every setting: MySQL database/user/passwords, `APP_BIND`/`APP_PORT`, `PUBLIC_URL`, `DOMAIN`, and the five Gmail/Zillow vars. Real values stay in gitignored `.env` (`chmod 600`). Change compose from hardcoded weak defaults to `${VAR:?Set VAR in .env}` for passwords (rivalry pattern).
2. **CSRF/origin protection — strict, rivalry-style:** add a `PUBLIC_URL` env var; every non-GET/HEAD request must carry an `Origin` header exactly matching it, else 403 (port `server/app.ts`'s check into `app.py`'s `do_POST`). With the scraper embedded and the bulk API removed there are no scripted HTTP clients left — browser `fetch()` always sends a matching `Origin` (including the login POST), and the pollers bypass HTTP entirely — so the strict rule holds. The only manual case is ops curls on the PC, which add one header (see §1.7a for the logged-in curl incantation; loopback is a trusted path). Dev (`PUBLIC_URL` unset) skips the check entirely. It complements session auth (auth = who may talk to the app; origin check = which websites may trigger writes; SameSite=Strict cookies add a third layer).
3. **Authentication — app-level login, ported from rivalry** (chosen; supersedes the earlier basic-auth idea):
   - **Two accounts, `jash` and `jenie`**, matching rivalry's model. Passwords bootstrap from `.env` (`JASH_PASSWORD` / `JENIE_PASSWORD`, ≥12 chars, must differ) and create missing accounts **only** — editing `.env` never resets an existing account (rivalry behavior).
   - **Password storage:** `hashlib.scrypt` with a 16-byte random salt, stored `salt:hash`; verification via `hmac.compare_digest`. In-app password change is deferred; v1 ships env bootstrap plus a small `scripts/reset_password.py` (password via stdin, revokes that account's sessions).
   - **Sessions:** 32-byte random token in a cookie (`Path=/; HttpOnly; SameSite=Strict; Max-Age; Secure` when `PUBLIC_URL` is https); MySQL stores only the SHA-256 hash of the token. 365-day expiry with sliding renewal; logout deletes the session and expires the cookie. MySQL tables `users`, `sessions`, `login_attempts` created by the store's existing `initialize()` pattern.
   - **Route protection (rivalry's model):** all `/api/*` routes require a valid session except `/api/login` and `/api/health`. The static shell stays public — the SPA shows a login view and every data call returns 401 until authenticated; the frontend swaps to the login view on any 401 (port rivalry's `SignIn` + `useAppData` 401 handling into `static/`).
   - **Rate limiting:** `login_attempts` buckets per-IP (60) and per-account (10), 15-minute lockout, cleared on success — same limits as rivalry. Login failures return a generic 401 (no account enumeration).
   - **Endpoints:** `POST /api/login`, `POST /api/logout`; logout button placement left to implementation.
   - **Tests:** login success/failure, cookie required, logout revokes, rate-limit lockout, generic 401s, origin check still strict — in the existing unittest + fake-store pattern.
4. **Compose hardening** to match rivalry: `init: true`, `read_only: true` + `tmpfs: /tmp` and `cap_drop: ALL` + `no-new-privileges` on the dashboard service; `json-file` log rotation on both services; keep existing healthchecks. MySQL container keeps its volume and gets log rotation only (it can't be read-only).
5. **External frontend network + alias** in `compose.yaml`, mirroring rivalry's pattern: the dashboard joins the existing `frontend` network with **alias `apartments`** (rivalry uses alias `rivalry`), so the PC's reverse proxy can route to `http://apartments:8000`. Keep the `127.0.0.1:${APP_PORT}:8000` mapping for the no-proxy / direct-bind case.
6. **No bundled Caddy profile.** Rivalry's optional Caddy (`--profile https`) is only a fallback for servers with no existing HTTPS proxy. The PC already runs one, so this stack only needs a new hostname added to the existing proxy's config pointing at `http://apartments:8000`. `deploy/` Caddy files are unnecessary.
7. **nginx vhost: plain reverse proxy, no basic auth** (superseded by app-level auth in §1.3 — dropped to avoid double prompts and htpasswd maintenance). A new `server` block (alongside rivalry's), no `auth_basic`:

   ```nginx
   # in the PC's existing nginx config, next to the rivalry vhost
   server {
       listen 443 ssl;
       server_name apartments.uxj.io;

       # same cert setup the rivalry vhost already uses (certbot or manual)
       ssl_certificate     /etc/nginx/...;
       ssl_certificate_key /etc/nginx/...;

       location / {
           proxy_pass http://apartments:8000;   # resolves via Docker DNS on the frontend network
           proxy_set_header Host              $host;
           proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
       }
   }
   ```

   No htpasswd file, no extra container mounts — if the PC's nginx mounts its config directory (as rivalry's vhost implies), adding this file and reloading is the whole nginx step. Reload with `nginx -t && nginx -s reload` (or `docker compose exec nginx nginx -s reload`).

   7a. **Ops curls now need a session.** Manual syncs on the PC log in first and reuse the cookie jar (strict `Origin` header per §1.2):
   ```sh
   curl -c /tmp/apartments-cookies.txt -X POST \
     -H 'Content-Type: application/json' -H 'Origin: https://apartments.uxj.io' \
     -d '{"username":"jash","password":"<JASH_PASSWORD>"}' \
     http://127.0.0.1:8000/api/login
   curl -b /tmp/apartments-cookies.txt -X POST \
     -H 'Origin: https://apartments.uxj.io' \
     http://127.0.0.1:8000/api/craigslist/sync
   ```
   Or skip it: the hourly poller does the same work automatically. `/api/health` stays public for the container healthcheck.
8. **MySQL backup path:** a `scripts/backup_db.sh` (mysqldump via `docker compose exec`, piped off-server) or document the manual command in the README, matching rivalry's backup story.
9. **Embed the Craigslist scraper in the app; retire the CSV pipeline entirely** (no CSV, no bulk API, no host cron):
   - Refactor `resources/cl_apartments.py` into an importable module: keep the search/parse/geo/classification logic, replace `load_csv`/`write_csv` with MySQL reads/writes via the store — read current rows (new store method returning CSV-shaped dicts; `snapshot()` is close but DB-keyed), merge in memory with the existing `fill_blanks` semantics (kept forever, blanks filled, never overwritten, `Notes` untouched), then `store.bulk_upsert()` the merged set. Recompute "New this run (Y/N)", "Possible repost", and "Missing info" across the full row set each run, as today.
   - **No cl_cache — replace it with a MySQL marker.** Today's pid-keyed HTML cache never expires and `fill_blanks` never overwrites, so each detail page is effectively parsed once per listing ever; all parsed results already live in the row. Add a per-listing `detail_parsed` flag/timestamp column, set atomically with the upsert, and skip the detail fetch when set. Outcome-identical, with no 8.4 MB volume, a fully `read_only` container, and "force refetch" becoming a data operation (clear the marker) instead of cache-file deletion. Note (unchanged from today): edits to a live Craigslist listing are never re-read; edit detection would be a separate future feature (e.g. refetch by marker age).
   - **Invocation mirrors the Gmail/Zillow pollers:** a daemon thread with `CRAIGSLIST_POLL_SECONDS` (default `3600` on the PC, `0` on dev) plus a manual `POST /api/craigslist/sync` endpoint. A run-in-progress lock prevents overlapping scrapes (full runs with new detail pages take minutes).
   - **Dependencies:** add `requests` + `beautifulsoup4` to `requirements.txt`; copy the module in the Dockerfile.
   - **Observability (replaces cron logs):** `GET /api/craigslist/status` reporting last run time and inserted/updated counts, mirroring `/api/email/config`; plus `docker compose logs`.
   - **Removal detection:** existing Craigslist-sourced listings absent from a run's search results are marked `Status=unavailable` (the scraper's only touch on the otherwise dashboard-owned workflow Status; `uninterested` keeps the user's decision, Zillow rows are untouched). Absence is judged before the geo/criteria re-checks so a still-live-but-out-of-criteria posting is never flagged, and marking is skipped entirely for a run in which any geo-cluster sub-fetch failed (the results could then be missing live postings).
   - **Remove the CSV and bulk API:** delete the `POST /api/listings/bulk` endpoint and `parse_listings_csv` (plus its tests and the README's bulk-seed docs). `store.bulk_upsert()` stays as an internal method — `zillow.py` already calls it in-process (line 302), and the embedded scraper will too.
   - **Remove related artifacts and skills:** `scripts/update_listings.sh`, `resources/apartments.csv` as a live artifact, the now-pointless `.gitignore` entries, and the `.agents/skills/update-craigslist-listings` and `.agents/skills/view-cron-logs` skills (cron and CSV flow no longer exist; `update-zillow-listings` survives — it is endpoint-based). The README documents the one-curl manual trigger instead of a skill.
   - **First invocation on the PC = fresh scrape:** the DB starts with only currently-listed apartments (all `Date added` = that day, status `pending`); all-time rows no longer in search results are not carried over. Dev on the laptop likewise starts from a fresh scrape.

## 2. Production deployment (on the PC)

1. Clone `JashLal/apartments` on the PC; `cp .env.example .env && chmod 600 .env`; set strong MySQL passwords, `JASH_PASSWORD` + `JENIE_PASSWORD` (different, ≥12 chars — they bootstrap the two accounts on first start), `PUBLIC_URL=https://apartments.uxj.io`, `CRAIGSLIST_POLL_SECONDS=3600`, and copy the Gmail OAuth credentials there, removing them from the laptop's `.env` (see §3).
2. **Data: fresh scrape on first invocation** (chosen; no CSV import — the bulk API is removed per §1.9). Start the stack and either wait for the first hourly poll or trigger it manually via the logged-in ops curls in §1.7a (strict origin check per §1.2; sync endpoints require a session per §1.3). The DB starts with only currently-listed apartments — all `Date added` = that day, status `pending`; all-time rows no longer in search results are not carried over. Email threads start fresh.
3. **Exposure:** join the existing `frontend` network (alias `apartments`, already wired in §1.5) and add the nginx `server` block from §1.7 to the PC's nginx config with `server_name apartments.uxj.io;`, routing to `http://apartments:8000` — plain `reverse_proxy`, no basic auth (app-level login per §1.3). No Caddy, no published ports. Reload nginx (`nginx -t && nginx -s reload` or `docker compose exec nginx nginx -s reload`, depending on how it runs). DNS for `apartments.uxj.io` must point at the PC (same record pattern the rivalry vhost uses).
4. **Craigslist scraping: in-app poller** (§1.9). No crontab on the PC and no host Python dependencies — set `CRAIGSLIST_POLL_SECONDS=3600` in the PC's `.env` and the dashboard scrapes hourly, writing straight to MySQL. Trigger/status via `POST /api/craigslist/sync` / `GET /api/craigslist/status`.
5. **Verify:** `/api/health` via curl, `https://apartments.uxj.io` serves the login view, sign-in works for both accounts, unauthenticated API calls return 401, a write POST with a missing/wrong `Origin` is rejected with 403, the first in-app Craigslist run (ops curls per §1.7a or the first hourly poll, then `GET /api/craigslist/status`), one Gmail outreach send + reply match, Zillow sync (`POST /api/zillow/sync`).
6. **Backups:** schedule the mysqldump script; keep a copy off the PC.

## 3. Dev environment (the laptop)

1. Same repo, same `docker-compose up -d --build`, but with a **dev `.env`**: local-only MySQL passwords, throwaway `JASH_PASSWORD`/`JENIE_PASSWORD`, `APP_BIND=127.0.0.1`, no `PUBLIC_URL` (origin check off — plain curls work locally; login still required), `CRAIGSLIST_POLL_SECONDS=0`, and **Gmail polling disabled** (`GMAIL_POLL_SECONDS=0`, `GMAIL_ZILLOW_POLL_SECONDS=0`) or Gmail vars unset — only the PC instance should touch the real Gmail account or scrape Craigslist, to avoid double sends, competing `historyId` state, and duplicate scraping. Manual triggers (`POST /api/craigslist/sync`, `/api/zillow/sync`) work on demand for testing (log in first).
2. Optionally a `compose.dev.yaml` override with a separate `mysql-data-dev` volume so dev data never gets confused with (or restored over) production data.
3. **Craigslist scraper:** embedded in the app (§1.9) — no CSV, no cron, no host Python deps; the dashboard polls Craigslist hourly (`CRAIGSLIST_POLL_SECONDS`) and writes directly to MySQL. The laptop's crontab entry and `update_listings.sh` are retired.
4. Dev test workflow unchanged: `python3 -m unittest discover -s tests`, `node --check static/app.js`, plus a quick manual pass at `http://127.0.0.1:8000`.
5. Document the laptop-vs-PC split in the README (mirroring rivalry's "local development" vs "self-host" sections).

## Auth notes: app-level login (rivalry pattern, chosen)

- **Why it won over proxy basic auth:** real logout, revocable per-device sessions, per-account rate limiting, no htpasswd file or nginx container mounts, and an identical security posture to rivalry-fitness (which already runs behind the same nginx). Basic auth was the earlier "zero-code" choice; with two accounts wanted (Jenie is cc'd on outreach), the app-level port became the better fit.
- **What it is:** scrypt-hashed passwords in MySQL (`users`), SHA-256-hashed session tokens in MySQL (`sessions`) issued as `HttpOnly; SameSite=Strict` cookies (365-day sliding expiry), login rate limiting (`login_attempts`), a public static shell with fully protected `/api/*` except `/api/login` and `/api/health`, and a frontend login view triggered by any 401.
- **Layering:** session auth answers "who is this"; the strict `PUBLIC_URL` origin check (§1.2) answers "which websites may trigger writes"; `SameSite=Strict` cookies are the third layer. Together they close the internet-exposure gaps (`/api/email/send` sending as Jash, sync triggers, status edits).
- **Deferred:** in-app password change (rivalry's Settings flow) — v1 ships env bootstrap + `scripts/reset_password.py` (stdin, revokes that account's sessions).

## Decisions (all open questions resolved)

1. **Proxy:** the PC's reverse proxy is **nginx** on the `frontend` network; this stack joins with alias `apartments`; routing via the plain `server` block in §1.7. No bundled Caddy, no proxy-level auth.
2. **Hostname:** `https://apartments.uxj.io` (`PUBLIC_URL`, `server_name`, DNS record pointing at the PC).
3. **Craigslist scraping:** embedded in the app — in-app hourly poller, no CSV, no cron, direct MySQL writes (§1.9); laptop cron removed, nothing installed on the PC host.
4. **Data:** fresh scrape on first PC invocation (§2.2); the bulk CSV API and CSV artifacts are removed (§1.9) — only currently-listed apartments carry over, statuses start `pending`, no email-thread migration.
5. **Auth:** app-level login ported from rivalry (§1.3) — two accounts (`jash`, `jenie`) with env-bootstrapped scrypt-hashed passwords, MySQL-backed cookie sessions with sliding renewal, login rate limiting, and a frontend login view on 401. No proxy-level auth. In-app password change deferred; `scripts/reset_password.py` covers recovery.
