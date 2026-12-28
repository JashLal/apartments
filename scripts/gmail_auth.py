#!/usr/bin/env python3
"""One-time Gmail OAuth bootstrap for the apartment dashboard (docs/email-gmail.md).

What it does:

1. Opens Google's consent screen in your browser (scopes: gmail.send,
   gmail.modify) using the Desktop OAuth client you created in the GCP console.
2. Captures the authorization code on a localhost redirect.
3. Exchanges it for a **refresh token** and prints it.
4. Verifies the token works by exchanging it for an access token and calling
   GET /gmail/v1/users/me/profile.

Usage:

    python3 scripts/gmail_auth.py                    # full browser flow
    python3 scripts/gmail_auth.py --verify-only      # step 4 only

Credentials are read, in order, from --client-id/--client-secret/--refresh-token
options, the environment (sourced env vars), or the repository's .env file
(KEY=VALUE lines). So both of these work once .env contains the keys:

    set -a; source .env; set +a; python3 scripts/gmail_auth.py
    python3 scripts/gmail_auth.py    # picks up .env directly

The refresh token is printed once — store it in .env and never commit it.
"""

import argparse
import http.server
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(REPO_ROOT, ".env")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
]
ENV_KEYS = {
    "client_id": "GMAIL_OAUTH_CLIENT_ID",
    "client_secret": "GMAIL_OAUTH_CLIENT_SECRET",
    "refresh_token": "GMAIL_OAUTH_REFRESH_TOKEN",
}


def load_dot_env():
    values = {}
    if os.path.isfile(ENV_FILE):
        with open(ENV_FILE, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, value = line.partition("=")
                    values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve(options):
    dotenv = load_dot_env()
    env = os.environ
    credentials = {}
    for name, env_key in ENV_KEYS.items():
        value = getattr(options, name) or env.get(env_key) or dotenv.get(env_key)
        if value:
            credentials[name] = value
    return credentials


def token_request(parameters):
    payload = urllib.parse.urlencode(parameters).encode("utf-8")
    request = urllib.request.Request(
        TOKEN_URL,
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        print("Token exchange failed ({}): {}".format(error.code, body), file=sys.stderr)
        sys.exit(1)


def verify(refresh_token, client_id, client_secret):
    tokens = token_request({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        "client_secret": client_secret,
    })
    access_token = tokens.get("access_token")
    if not access_token:
        print("The token response contained no access token.", file=sys.stderr)
        sys.exit(1)
    request = urllib.request.Request(
        PROFILE_URL, headers={"Authorization": "Bearer " + access_token}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            profile = json.load(response)
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        print("Profile check failed ({}): {}".format(error.code, body), file=sys.stderr)
        sys.exit(1)
    print("Verification succeeded.")
    print("  emailAddress : {}".format(profile.get("emailAddress")))
    print("  historyId    : {}".format(profile.get("historyId")))
    print("  messagesTotal: {}".format(profile.get("messagesTotal")))


class CallbackHandler(http.server.BaseHTTPRequestHandler):
    result = {}

    def do_GET(self):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        CallbackHandler.result = {
            "code": (query.get("code") or [""])[0],
            "error": (query.get("error") or [""])[0],
        }
        body = (
            "<h2>Authorization complete.</h2>"
            "<p>You can close this tab and return to the terminal.</p>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def wait_for_code(port):
    server = http.server.HTTPServer(("127.0.0.1", port), CallbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for _ in range(300):  # wait up to 5 minutes for the browser
            if CallbackHandler.result:
                break
            time.sleep(1)
        return dict(CallbackHandler.result)
    finally:
        server.shutdown()
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--client-id", help="OAuth client ID (env GMAIL_OAUTH_CLIENT_ID)")
    parser.add_argument("--client-secret", help="OAuth client secret")
    parser.add_argument("--refresh-token", help="existing refresh token to verify")
    parser.add_argument("--port", type=int, default=8099,
                        help="localhost port for the OAuth redirect (default 8099)")
    parser.add_argument("--verify-only", action="store_true",
                        help="skip the browser flow; only verify the refresh token")
    options = parser.parse_args()

    credentials = resolve(options)
    client_id = credentials.get("client_id")
    client_secret = credentials.get("client_secret")
    if not client_id or not client_secret:
        print(
            "Missing OAuth client credentials. Do one of the following:\n"
            "  * pass --client-id/--client-secret,\n"
            "  * put GMAIL_OAUTH_CLIENT_ID / GMAIL_OAUTH_CLIENT_SECRET in " + ENV_FILE + ",\n"
            "  * or source them into your shell first:\n"
            "      set -a; source .env; set +a; python3 scripts/gmail_auth.py",
            file=sys.stderr,
        )
        sys.exit(1)

    if options.verify_only:
        refresh_token = credentials.get("refresh_token")
        if not refresh_token:
            print(
                "No refresh token found to verify. Put GMAIL_OAUTH_REFRESH_TOKEN in "
                + ENV_FILE + ", or source your .env first "
                "(set -a; source .env; set +a).",
                file=sys.stderr,
            )
            sys.exit(1)
        verify(refresh_token, client_id, client_secret)
        return

    redirect_uri = "http://localhost:{}".format(options.port)
    auth_url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
    })
    print("Opening the consent screen in your browser…")
    print("If it does not open, visit:\n\n  {}\n".format(auth_url))
    print("Waiting for the redirect on {} …".format(redirect_uri))
    webbrowser.open(auth_url)

    result = wait_for_code(options.port)
    if result.get("error"):
        print("Google returned an error: " + result["error"], file=sys.stderr)
        sys.exit(1)
    if not result.get("code"):
        print("No authorization code arrived within 5 minutes.", file=sys.stderr)
        sys.exit(1)

    tokens = token_request({
        "grant_type": "authorization_code",
        "code": result["code"],
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    })
    refresh_token = tokens.get("refresh_token")
    if not refresh_token:
        print(
            "Google returned no refresh token. Re-run this script and make sure "
            "you approve the consent screen (prompt=consent is already requested).",
            file=sys.stderr,
        )
        sys.exit(1)

    print("\nAuthorization succeeded. Add the following to your .env file:\n")
    print("GMAIL_OAUTH_CLIENT_ID=" + client_id)
    print("GMAIL_OAUTH_CLIENT_SECRET=" + client_secret)
    print("GMAIL_OAUTH_REFRESH_TOKEN=" + refresh_token)
    print("GMAIL_FROM_ADDRESS=<your Gmail address>\n")
    print("Refresh tokens are account access — treat this value like a password.")
    print("\nVerifying the refresh token…")
    verify(refresh_token, client_id, client_secret)
    print("\nNext: docker-compose up -d --build, then open the dashboard and send")
    print("your first outreach from a listing's details dialog.")
    print("To re-check the token later: set -a; source .env; set +a;")
    print("python3 scripts/gmail_auth.py --verify-only")


if __name__ == "__main__":
    main()
