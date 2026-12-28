# Gmail option: design doc

Scopes using Gmail as the mail backend for outreach + replies. Companion to `docs/email.md` (Options A/B there; this expands the former Option C). **Decision: use the Gmail API with polling for inbound** — no Pub/Sub, no push endpoint, no public URL needed for receiving.

## Account choice

**Decision: use an existing personal account — `jlal170700@gmail.com`.**

| | Personal account (chosen) | Dedicated consumer Gmail | Google Workspace ($6/user/mo) |
|---|---|---|---|
| Address | `jlal170700@gmail.com` | `you.apartments@gmail.com` | `apartments@yourdomain.com` |
| Send limit | ~500/day (shared with normal use) | ~500/day | ~2,000/day |
| Cost | Free | Free | $6/mo + domain (~$10/yr) |
| Landlord optics | Personal Gmail From — reads as a real person | Same | Custom domain — more formal |

Implications of using the personal account:

- **The OAuth token grants app access to the entire personal mailbox** (scope `gmail.modify`), so the app must be deliberately narrow: never ingest or modify anything it can't positively attribute to an apartment thread. Polling queries must be scoped (below), and the app never marks messages read/deleted outside its matched threads.
- **Inbox hygiene**: the `Apartments` label matters more now. Apply it to all outbound outreach, and add a Gmail filter rule (UI: Settings → Filters → "from:me" won't work; instead filter replies to threads, or rely on the app labeling matched replies) so outreach threads don't interleave with personal mail in the primary inbox.
- **Human access is now automatic**: replies land in the mailbox you already check — the single biggest convenience win of this choice.
- **500/day send cap is shared** with normal usage; at apartment-outreach volume this is irrelevant.

## Integration approaches (pick per direction)

Four mechanisms; send and receive can be mixed independently:

| Mechanism | Send | Receive | Public URL needed | Auth |
|---|---|---|---|---|
| SMTP + app password | ✅ | — | No | App password (requires 2FA on the account) |
| IMAP + app password | — | ✅ | No | App password |
| IMAP/SMTP + XOAUTH2 | ✅ | ✅ | No | OAuth token (no app password) |
| Gmail API (REST) | ✅ | ✅ (poll or push) | No for polling; yes for Pub/Sub push | OAuth token |

### 1. SMTP/IMAP with app passwords — the quick path

- Turn on 2FA → create an app password → use `smtplib`/`imaplib` (or `imap-tools`) exactly as in Option A.
- **Zero Google Cloud setup.** Works while the app is localhost-only or public.
- Caveats: Google treats app passwords as legacy and has been progressively disabling password-based access ("Less secure apps" already killed; app passwords survive but are on borrowed time). Fine for a prototype; don't build the long-term plan on them.

### 2. XOAUTH2 over IMAP/SMTP — OAuth without app passwords

- Same code as (1), but the password argument becomes `OAuth2 token` (SASL XOAUTH2). `imaplib` supports this via `authenticate()`; `imap-tools` needs a small custom XOAUTH2 wrapper.
- No public URL needed; no app password; uses a standard OAuth refresh token (setup below).
- This is the best **no-public-URL** Gmail configuration.

### 3. Gmail API (REST) — the first-class path

Setup (one-time, ~30 min of console clicking):

### OAuth setup checklist (do this first)

1. **Account**: reuse the existing personal account `jlal170700@gmail.com` (see "Account choice" above — no 2FA/app-password needed for the OAuth path; it IS recommended to have 2FA on your Google account generally).
2. **Create the GCP project**: console.cloud.google.com → project picker → "New project" → e.g. `apartment-dashboard`. Billing is NOT required for Gmail API at this volume.
3. **Enable the Gmail API**: "APIs & Services → Library" → search "Gmail API" → Enable.
4. **Configure the OAuth consent screen** ("APIs & Services → OAuth consent screen"):
   - User type: **External**. App name/support email: anything (it only shows on your own consent screen).
   - Scopes: add **`gmail.send`** and **`gmail.modify`** (`gmail.modify` covers read + labels + mark-read; skip `gmail.readonly` and the full-IMAP `https://mail.google.com/` scope — we don't need them).
   - Test users: add `jlal170700@gmail.com`.
   - Leave publishing status = **Testing** while you build.
5. **Create the OAuth client** ("APIs & Services → Credentials → Create credentials → OAuth client ID"):
   - Application type: **Desktop app** (simplest for a self-hosted app — the one-time bootstrap script runs on your machine and uses a localhost redirect).
   - Name it; then copy the **Client ID** and **Client secret** (or download the JSON).
6. **Run the one-time authorization bootstrap**: `scripts/gmail_auth.py` opens a browser → you pick the account → consent → it captures the **refresh token** and prints it (then verifies it against `users/me/profile`). Desktop-client refresh tokens don't expire on a schedule *in production mode*.
7. **Store credentials as env vars** in `.env` (gitignored) and pass through `docker-compose.yml`:
   - `GMAIL_OAUTH_CLIENT_ID`, `GMAIL_OAUTH_CLIENT_SECRET`, `GMAIL_OAUTH_REFRESH_TOKEN`, `GMAIL_FROM_ADDRESS=jlal170700@gmail.com`
8. **Verify** before building anything else: exchange the refresh token for an access token and call `GET https://gmail.googleapis.com/gmail/v1/users/me/profile` — should return the account's emailAddress and historyId.

**Known gotcha — the 7-day refresh-token expiry**: while the consent screen is in **Testing**, refresh tokens expire after 7 days, even if actively used. For a single-user personal app the fix is: once the flow works, go to the OAuth consent screen and **Publish to production**. Gmail's scopes are "restricted", so unverified production apps show an "unverified app" warning on consent and cap at 100 users — both harmless for you alone, and refresh tokens then stop expiring after 7 days. If you prefer staying in Testing, the app just needs a re-auth every 7 days (the bootstrap script makes that a 30-second chore).

### Reference: API details

1. Create a GCP project; enable the **Gmail API**.
2. OAuth consent screen: "External" + add your own Google account as a test user (test-mode consent is fine for personal use; no verification review needed as long as it stays in testing).
3. Create an OAuth client (type: "Desktop app" or "Web app"; desktop is simpler for a self-hosted app).
4. Request scopes: `gmail.send` (send + create drafts), `gmail.readonly` or `gmail.modify` (read + labels; `modify` also needed to mark read), and `https://mail.google.com/` if doing full IMAP XOAUTH2.
5. Run the one-time authorization flow (browser consent) → store the **refresh token**. Refresh tokens for test-mode external apps can expire after 7 days of inactivity — either publish the app (still free, unverified banner) or just re-auth occasionally; a frequently-running app won't hit this.

Runtime:

- **Send**: `POST /gmail/v1/users/me/messages/send` with a base64url MIME message. We rely on Gmail-assigned identifiers (`Message-ID`, `threadId`) rather than stamping a custom `Message-ID` — Gmail's native thread grouping is the more reliable match signal. (Note: even a custom `Message-ID` would be invisible to recipients — it's metadata shown only in Gmail's "Show original" debug view — so it's a safe technique if ever needed.) Set `In-Reply-To`/`References` when the app itself replies within a thread.
- **Receive (polling — the chosen mechanism)**: because this is the personal mailbox, polling must be **scoped to apartment threads only** — never a blanket `in:inbox` sweep. No custom Message-ID domains or extra accounts are involved: the app simply records, for each outbound send, the identifiers Gmail itself assigns — the API response's message ID, the message's `Message-ID` header, and the **Gmail `threadId`**. The poller then searches `users.messages.list?q=from:-me newer_than:7d` (replies, not our own sends) and locally keeps only messages that (a) carry an `In-Reply-To`/`References` matching a stored outbound `Message-ID`, or (b) share a `threadId` with an outbound message — Gmail groups replies into the sender's thread automatically. Track the Gmail-native `historyId` for incremental sync. No public URL, no GCP messaging setup, works identically local or deployed. Cost: 1–5 min inbound latency, which is fine for landlord replies.
- **Receive (push — optional future upgrade, not planned)**: Gmail has no direct webhook; notifications only flow through Cloud Pub/Sub (`users.watch` → topic → push subscription → your HTTPS endpoint → then `history.list` to fetch what changed). Skipped: three-system setup (watch expiry/re-issue, IAM grant, subscription), a public unauthenticated endpoint, and near-content-free pings. Polling gets the same data with the existing cron pattern. Revisit only if instant inbound ever matters.
- **Quotas**: 250 quota units/user/second — a messages cycle costs ~100–200 units; at personal-app volume you will never notice.

## Recommended Gmail configuration

- **Send**: Gmail API `messages.send` (cleanest, no SMTP deliverability quirks, drafts visible in the Gmail UI).
- **Receive**: **polling** via a background thread or the existing hourly cron pattern — `messages.list` + `messages.get`, incremental via `historyId`. Runs fine whether the app is localhost-only or public; no webhook endpoint exposed.
- **Human access**: it's Gmail — full phone/web UI over the same mailbox, for free. This is Gmail's biggest structural advantage over the transactional providers.
- **Labels**: apply an `Apartments` label to outbound + filter inbound to it, so programmatic mail doesn't clutter the primary inbox but stays visible in the UI.

### Optional: Pub/Sub push (future upgrade, out of scope)

If instant inbound is ever needed: `users.watch` a Pub/Sub topic (granting `gmail-api-push@system.gserviceaccount.com` publish rights), add a push subscription pointing at `https://app.yourdomain.com/api/email/gmail-push`, and have that handler trigger the same `history.list` sync the poller runs. Same security pattern as any provider webhook (`docs/email.md`): token-in-path, HTTPS-only, idempotent; watches expire after 7 days and must be re-issued. The polling code remains as the fallback/initial-sync path either way.

## Security notes

- No webhook endpoint is exposed in the polling design, so the webhook rules (token-in-path, HTTPS-only, idempotency) only apply if the Pub/Sub upgrade is ever added.
- Store the OAuth client ID/secret + refresh token as env vars in `docker-compose.yml` / `.env` (never in the repo). The refresh token is effectively account access — treat like a password.
- Auth for the dashboard itself (basic auth at the proxy, per `docs/email.md`) is still a prerequisite before exposing anything.

## Gmail vs the other options

| | Gmail (API+poll) | Zoho/Fastmail (A) | Postmark/SendGrid (B) |
|---|---|---|---|
| Human UI | ✅ full Gmail (free) | ✅ full mailbox | ❌ logs only |
| Inbound latency | Minutes (poll interval) | Poll interval | Instant (webhook) |
| Parsing | You parse MIME from API responses (mild) | You parse MIME (same) | Provider-parsed JSON |
| Setup weight | GCP project + OAuth — moderate | DNS records + app password — lightest | API key + webhook URL |
| Vendor coupling | Moderate (Gmail-specific APIs, historyId) | Minimal (standard IMAP/SMTP) | Provider payload format |
| Cost | Free (or $6/mo Workspace) | ~Free–$5/mo | Free–$15/mo |
| Risk | Google deprecations (app passwords on the way out; IMAP rumored long-term) and OAuth test-mode token expiry quirks | Provider lock-in mild | Provider lock-in mild |

**Assessment**: Gmail with polling gives you a real human mailbox UI *and* a first-class API, and dropping Pub/Sub removes most of the setup weight that made it the heaviest option. Remaining coupling: the GCP/OAuth bootstrap and Gmail-specific fetch semantics. If you already live in Gmail and want replies on your phone, it's a great fit. If you'd rather avoid GCP/OAuth choreography entirely, Fastmail (A) or Postmark (B) stay simpler.

## Migration path note

All options share the same internal design (`emails` table keyed to `posting_id`, `Message-ID`/`In-Reply-To` matching, transport interface with `send()`/`fetch_new()`). Gmail's `In-Reply-To`/`References` handling is standard, so switching transports later doesn't touch the schema or the dashboard UI. The Gmail transport implementation is just `GmailApiTransport` (send via API, fetch via history polling) — no extra endpoints.

## Concrete build plan (Gmail, polling path)

**Status: implemented.** Item 1 is `app.py` (the `emails` table + store methods) plus the `/api/emails`, `/api/email/send`, and `/api/email/config` endpoints and the thread view in the listing dialog; items 3–4 are `gmail.py` (transport) and `email_service.py` (send + incremental polling, historyId-first with the scoped `from:-me newer_than:7d` query as bootstrap/expiry fallback) with the background poller in `app.py`; item 2 is `scripts/gmail_auth.py`. The `Apartments` label is created on demand and applied to outbound sends and matched replies.

1. `emails` table + send endpoint + thread view (transport-agnostic core). Dashboard auth + HTTPS only needed once the app itself is exposed — not a prerequisite for the polling design.
2. GCP project, OAuth consent, client, one-time refresh-token script → env vars.
3. `GmailApiTransport.send()`; label outbound with `Apartments`.
4. Polling `fetch_new()`: background thread or cron job calling `messages.list` + `messages.get`, incremental via `historyId`; match replies by stored outbound `Message-ID` (`In-Reply-To`/`References`) or shared `threadId`; `Apartments` label on matched mail for processed/unprocessed tracking.
5. Optional: bounce/delivery info — watch for NDR emails in the `Apartments` label.
6. Optional future upgrade: Pub/Sub push (see above), reusing the same history-sync code as the poller.
