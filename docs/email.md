# Programmatic email: options research

Goal (from `plan.txt`): auto-send outreach for listings marked interested, and collect/summarize landlord replies.

Two viable architectures once the app is exposed to the internet:

| | A. Mailbox + SMTP/IMAP | B. Transactional API + inbound webhook |
|---|---|---|
| Sending | `smtplib` over provider SMTP | HTTP API (Postmark/SendGrid/etc.) |
| Receiving | Poll mailbox via IMAP | Provider POSTs parsed email to `/api/email/inbound` webhook |
| Latency | Poll interval (e.g. 1–5 min) | Instant push |
| Parsing | MIME parsing on our side (`imap-tools`) | Provider delivers parsed JSON/fields |
| Public URL needed | No | Yes (only for receiving) |
| Cost | Domain ~$10/yr + Zoho free (or Fastmail $5/mo) | Domain + provider plan (small volume ≈ free tier) |
| Manual access from phone | Yes (it's a real mailbox) | Only if provider UI keeps copies (Postmark does for outbound, not inbound) |

## Option A — Custom domain + mailbox, SMTP send + IMAP poll

- Domain: Porkbun/Cloudflare, ~$10/yr.
- Mailbox: `apartments@yourdomain.com` on **Zoho Mail free** (custom domains + IMAP) or **Fastmail** ($5/mo, easiest setup). Set MX records per the provider wizard, enable IMAP/SMTP, generate an app password.
- Send: `smtplib` + app password, stamp a `Message-ID`, save to the `emails` table.
- Receive: background thread or cron job (same pattern as the scraper) polling `UNSEEN` with `imap-tools`, matched to listings via `In-Reply-To`/`References` or a `[listing-<posting_id>]` subject tag.
- Pros: no public endpoint required for receiving; human-looking From address; full mailbox also usable from a phone; cheap.
- Cons: MIME parsing fiddliness; deliverability tied to mailbox provider.

## Option B — Transactional email API + inbound webhook (requires public app)

Architecture:

```
landlord reply ──> provider MX (your domain)
                      │ inbound parse
                      ▼
        POST https://app.yourdomain.com/api/email/inbound
                      │ verify + parse + match
                      ▼
                 MySQL emails table ──> dashboard thread view
```

### Providers compared (send API + inbound webhook)

| Provider | Send | Receive | Notes |
|---|---|---|---|
| **Postmark** | HTTP API, excellent deliverability, bounce/complaint + open/tracking webhooks | Inbound processing: POSTs full JSON (headers, body, attachments) to your URL | Best overall DX and quality; clean parsed JSON. ~$15/mo per 10k messages; verify current pricing. Outbound copies visible in their UI. |
| **SendGrid** (Twilio) | HTTP API, mature | Inbound Parse: POSTs `multipart/form-data` (raw MIME in `email` field; you parse) | Generous free tier (~100 sent/day). Parse payload is less convenient than Postmark's JSON. |
| **Mailgun** | HTTP API | Routes: forward/POST/store inbound, flexible rules | Solid, slightly more console-centric; check current free/trial terms. |
| **Cloudflare Email Workers** | (send via Workers/other) | Free: route domain email to a Worker that POSTs to your app | $0 inbound, unlimited-ish; pairs well if the domain is on Cloudflare; you write the Worker yourself. Good budget inbound leg paired with any send API. |
| **Amazon SES** | $0.10/1k, very cheap | Receiving requires SES → S3 → Lambda/notifications plumbing | Cheapest at volume, worst developer experience. Not worth it at this scale. |
| **Resend** | Modern, nice DX, free tier | Inbound still limited/beta | Great for send-only; not the pick if inbound matters. |

**Recommendation within B:** Postmark if you want the best experience and don't mind ~$15/mo; SendGrid free tier + Cloudflare Email Worker (or SendGrid Inbound Parse) if you want $0.

### Webhook handler design (either provider)

- `POST /api/email/inbound` — accepts the provider's payload, extracts from/subject/body/attachments/message-id/in-reply-to, matches to a listing, inserts into `emails`.
- Matching: send outbound mail with `Message-ID: <posting-<id>-<uuid>@yourdomain.com>` and match replies on `In-Reply-To`/`References`; fall back to `[listing-<posting_id>]` subject tag or matching the `To:` address back to the thread.
- Also handle provider event webhooks (`/api/email/events`) for bounces/complaints — mark the listing's outreach as bounced.

### Webhook endpoint security (important)

The inbound webhook is a public, unauthenticated POST endpoint by design. Protect it:

1. **Unguessable URL token**: `/api/email/inbound/<64-hex-random>` — treat the path as a shared secret, stored in env. (SendGrid also supports HTTP basic auth embedded in the URL.)
2. **Provider IP allowlist** (Postmark/Mailgun publish their ranges) as a second layer if feasible.
3. **HTTPS only** — terminate TLS at the reverse proxy or use Cloudflare Tunnel.
4. Validate payload shape; ignore/log anything that fails the token check.
5. Idempotency: dedupe on provider message ID in case of retries.

### Exposing the app — prerequisite checklist

Before exposing to the internet (needed for Option B receiving; good hygiene either way):

- **Authentication**: the dashboard currently has no login. Add auth first — either at the reverse proxy (Caddy/nginx `basic_auth`) or app-level sessions. Otherwise your MySQL data is public.
- **HTTPS**: Caddy (automatic Let's Encrypt) or nginx + certbot in front of the Python server, or Cloudflare Tunnel (free, no open ports, gives you a hostname + TLS + DDoS layer).
- Bind the app port to the proxy network instead of `127.0.0.1` on the host.
- The MySQL port can stay `127.0.0.1`-only; don't expose it.

### Human access to mail

None of these providers offer a real inbox UI — they're pipelines, not mailboxes:

- **Postmark**: activity UI shows sent messages, bounces, and an *Inbound* activity stream where received messages can be inspected — but it's read-only logging for debugging, no reply/compose.
- **SendGrid**: activity feed is outbound events only; Inbound Parse has no UI beyond webhook settings.
- **Mailgun**: routes log only.

To get human access alongside webhooks, use the hybrid pattern: forward a copy of inbound mail to a personal mailbox (Mailgun Routes forwards natively; Cloudflare Email Workers can POST to the app *and* forward for free; for Postmark/SendGrid, have the webhook handler re-send a copy via the send API). Outbound "human access" = replying through the app's thread view, since the provider keeps sent copies.

### Pros/cons of B overall

- Pros: instant inbound, provider-parsed payloads (no MIME wrangling), bounce handling, no stored mailbox credentials, scales to a real product.
- Cons: requires public URL + auth work upfront; vendor lock-in on payload format; per-message cost; no human mailbox UI (see above — use the forwarding hybrid if you also want phone access).

## Recommendation

1. Buy the domain; decide Zoho/Fastmail (A) vs Postmark/SendGrid (B) based on whether the phone-accessible mailbox matters to you.
2. Either way, the internal design is identical: `emails` table keyed to `posting_id`, send endpoint, matching by `In-Reply-To`, thread view on the dashboard. Only the transport layer differs, so it's reasonable to build the schema + UI now and keep the transport pluggable (a small `EmailTransport` interface with `send()` and `fetch_new()`: SMTP+IMAP impl and webhook/API impl).
3. If going with B, do the auth + HTTPS work first regardless — it's needed before any public exposure.
