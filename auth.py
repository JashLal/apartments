#!/usr/bin/env python3
"""App-level login (rivalry pattern, docs/plan-networking.md §1.3).

- scrypt-hashed passwords in MySQL (`users`), bootstrapped from
  JASH_PASSWORD / JENIE_PASSWORD environment variables (accounts are only
  ever created, never reset, by the bootstrap).
- 32-byte random session tokens issued as HttpOnly SameSite=Strict cookies;
  MySQL stores only the SHA-256 hash of the token (`sessions`), with a
  365-day sliding expiry.
- login rate limiting (`login_attempts`): 60 attempts / 15 minutes per IP,
  10 attempts / 15 minutes per account, cleared on success.
- login failures are generic (no account enumeration).
"""

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

# The two accounts (rivalry's model: one per person, Jenie is cc'd on outreach).
ACCOUNTS = ("jash", "jenie")
ENV_PASSWORD_VARS = {name: name.upper() + "_PASSWORD" for name in ACCOUNTS}

SESSION_COOKIE = "apartments_session"
SESSION_MAX_AGE_SECONDS = 365 * 24 * 3600
SESSION_MAX_AGE_SQL = "365 DAY"
# Sliding renewal: a validated session is re-expired at most once a day.
SESSION_RENEWAL_INTERVAL = timedelta(days=1)

MIN_PASSWORD_LENGTH = 12
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32

LOCKOUT_WINDOW_MINUTES = 15
MAX_ATTEMPTS_PER_IP = 60
MAX_ATTEMPTS_PER_ACCOUNT = 10

USERS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
  `username` VARCHAR(64) NOT NULL PRIMARY KEY,
  `password_hash` VARCHAR(255) NOT NULL,
  `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""

SESSIONS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
  `token_hash` CHAR(64) NOT NULL PRIMARY KEY,
  `username` VARCHAR(64) NOT NULL,
  `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  `last_seen_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  `expires_at` DATETIME(6) NOT NULL,
  KEY `idx_sessions_username` (`username`),
  KEY `idx_sessions_expires` (`expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""

LOGIN_ATTEMPTS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS login_attempts (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `ip` VARCHAR(64) NOT NULL DEFAULT '',
  `username` VARCHAR(64) NOT NULL DEFAULT '',
  `attempted_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (`id`),
  KEY `idx_login_attempts_ip` (`ip`, `attempted_at`),
  KEY `idx_login_attempts_username` (`username`, `attempted_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""


class InvalidCredentialsError(Exception):
    """Generic login failure (identical for unknown users and bad passwords)."""


class LoginRateLimitedError(Exception):
    """Too many attempts; the caller should wait for the lockout window."""


def hash_password(password):
    """scrypt hash, stored as '<salt hex>:<digest hex>'."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN,
    )
    return salt.hex() + ":" + digest.hex()


def verify_password(password, stored):
    try:
        salt_hex, digest_hex = str(stored).split(":", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, AttributeError):
        return False
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN,
    )
    return hmac.compare_digest(digest, expected)


def new_session_token():
    return secrets.token_urlsafe(32)


def hash_session_token(token):
    """MySQL stores only the SHA-256 of the cookie token."""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


class AuthStoreMixin:
    """MySQL persistence for accounts, sessions, and login attempts.

    Mixed into ApartmentStore (app.py); the schema is created by the store's
    initialize() alongside the other tables.
    """

    def create_user(self, username, password_hash):
        """Insert one account; returns True when a new row was created."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT IGNORE INTO users (`username`, `password_hash`) "
                    "VALUES (%s, %s)",
                    (username, password_hash),
                )
                return cursor.rowcount == 1

    def get_user(self, username):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT `username`, `password_hash` FROM users "
                    "WHERE `username`=%s",
                    (username,),
                )
                return cursor.fetchone() or None

    def set_user_password(self, username, password_hash):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE users SET `password_hash`=%s WHERE `username`=%s",
                    (password_hash, username),
                )
                return cursor.rowcount == 1

    def create_session(self, username, token_hash):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO sessions (`token_hash`, `username`, `expires_at`) "
                    "VALUES (%s, %s, UTC_TIMESTAMP(6) + INTERVAL " + SESSION_MAX_AGE_SQL + ")",
                    (token_hash, username),
                )

    def get_session(self, token_hash):
        """A live session row (expiry enforced in SQL), or None."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM sessions WHERE `token_hash`=%s "
                    "AND `expires_at` <= UTC_TIMESTAMP(6)",
                    (token_hash,),
                )
                cursor.execute(
                    "SELECT `username`, `last_seen_at`, `expires_at` FROM sessions "
                    "WHERE `token_hash`=%s",
                    (token_hash,),
                )
                return cursor.fetchone() or None

    def touch_session(self, token_hash):
        """Sliding renewal: push the expiry a full interval into the future."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE sessions SET `last_seen_at`=UTC_TIMESTAMP(6), "
                    "`expires_at`=UTC_TIMESTAMP(6) + INTERVAL " + SESSION_MAX_AGE_SQL + " "
                    "WHERE `token_hash`=%s",
                    (token_hash,),
                )

    def delete_session(self, token_hash):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM sessions WHERE `token_hash`=%s", (token_hash,)
                )

    def delete_user_sessions(self, username):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM sessions WHERE `username`=%s", (username,)
                )

    def record_login_failure(self, ip, username):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO login_attempts (`ip`, `username`) VALUES (%s, %s)",
                    (ip, username),
                )
                # Keep the table small: anything older than a day can never
                # matter for a 15-minute window.
                cursor.execute(
                    "DELETE FROM login_attempts "
                    "WHERE `attempted_at` < UTC_TIMESTAMP(6) - INTERVAL 1 DAY"
                )

    def login_failure_counts(self, ip, username):
        """(attempts from this IP, attempts on this account) in the window."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT "
                    "SUM(`ip`=%s) AS ip_count, "
                    "SUM(`username`=%s) AS account_count "
                    "FROM login_attempts "
                    "WHERE `attempted_at` > "
                    "UTC_TIMESTAMP(6) - INTERVAL %s MINUTE",
                    (ip, username, LOCKOUT_WINDOW_MINUTES),
                )
                row = cursor.fetchone()
        return (
            int(row["ip_count"] or 0),
            int(row["account_count"] or 0),
        )

    def clear_login_failures(self, ip, username):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM login_attempts WHERE `ip`=%s AND `username`=%s",
                    (ip, username),
                )


class AuthService:
    """Dashboard-level authentication for the HTTP handlers and pollers."""

    def __init__(self, store):
        self.store = store

    # -- bootstrap ----------------------------------------------------------

    def bootstrap_accounts(self, environ=None):
        """Create missing accounts from the *_PASSWORD environment variables.

        Existing accounts are never reset by editing .env (rivalry behavior).
        Returns human-readable log lines.
        """
        environ = os.environ if environ is None else environ
        passwords = {
            name: str(environ.get(var, "") or "")
            for name, var in ENV_PASSWORD_VARS.items()
        }
        set_passwords = {name: value for name, value in passwords.items() if value}
        if not set_passwords:
            return [
                "Login accounts: no bootstrap passwords set "
                "({}); existing accounts remain.".format(
                    ", ".join(sorted(ENV_PASSWORD_VARS.values()))
                )
            ]
        for name, password in set_passwords.items():
            if len(password) < MIN_PASSWORD_LENGTH:
                raise ValueError(
                    "{} must be at least {} characters.".format(
                        ENV_PASSWORD_VARS[name], MIN_PASSWORD_LENGTH
                    )
                )
        if (
            len(set_passwords) == len(ACCOUNTS)
            and len(set(set_passwords.values())) != len(set_passwords)
        ):
            raise ValueError(
                "The account bootstrap passwords must differ "
                "({} and {}).".format(*sorted(ENV_PASSWORD_VARS.values()))
            )

        lines = []
        for name in ACCOUNTS:
            if name in set_passwords:
                if self.store.create_user(name, hash_password(set_passwords[name])):
                    lines.append("Login accounts: created '{}'.".format(name))
                else:
                    lines.append(
                        "Login accounts: '{}' already exists; password unchanged.".format(name)
                    )
            else:
                lines.append(
                    "Login accounts: {} not set; account '{}' not bootstrapped.".format(
                        ENV_PASSWORD_VARS[name], name
                    )
                )
        return lines

    # -- login / logout -------------------------------------------------------

    def login(self, username, password, ip=""):
        """Verify credentials; returns a fresh session token.

        Raises InvalidCredentialsError (generic, no enumeration) or
        LoginRateLimitedError when the attempt budget is exhausted.
        """
        username = str(username or "").strip().lower()
        password = str(password or "")
        if not username or len(username) > 64 or not password:
            raise InvalidCredentialsError()

        ip_count, account_count = self.store.login_failure_counts(
            str(ip or ""), username
        )
        if ip_count >= MAX_ATTEMPTS_PER_IP or account_count >= MAX_ATTEMPTS_PER_ACCOUNT:
            raise LoginRateLimitedError()

        user = self.store.get_user(username)
        if user is None or not verify_password(password, user["password_hash"]):
            self.store.record_login_failure(str(ip or ""), username)
            raise InvalidCredentialsError()

        self.store.clear_login_failures(str(ip or ""), username)
        token = new_session_token()
        self.store.create_session(username, hash_session_token(token))
        return token

    def logout(self, token):
        self.store.delete_session(hash_session_token(token or ""))

    # -- session validation -----------------------------------------------------

    def session_user(self, token):
        """The username for a live session token, or None.

        Sliding renewal: sessions older than a day since their last use get
        their expiry pushed forward a full 365 days.
        """
        token = str(token or "")
        if not token:
            return None
        token_hash = hash_session_token(token)
        session = self.store.get_session(token_hash)
        if session is None:
            return None
        last_seen = session.get("last_seen_at")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if isinstance(last_seen, datetime):
            if last_seen.tzinfo is not None:
                last_seen = last_seen.replace(tzinfo=None)
            needs_renewal = now - last_seen >= SESSION_RENEWAL_INTERVAL
        else:
            # Unknown or missing last-seen value: renew conservatively.
            needs_renewal = True
        if needs_renewal:
            self.store.touch_session(token_hash)
        return session["username"]

    # -- password recovery --------------------------------------------------------

    def reset_password(self, username, password):
        """Set a new password (scripts/reset_password.py) and revoke sessions."""
        username = str(username or "").strip().lower()
        if username not in ACCOUNTS:
            raise ValueError(
                "Unknown account '{}'. Valid accounts: {}.".format(
                    username, ", ".join(ACCOUNTS)
                )
            )
        password = str(password or "")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(
                "The new password must be at least {} characters.".format(
                    MIN_PASSWORD_LENGTH
                )
            )
        if not self.store.set_user_password(username, hash_password(password)):
            raise ValueError(
                "Account '{}' does not exist yet; start the dashboard once with "
                "its bootstrap password set first.".format(username)
            )
        self.store.delete_user_sessions(username)
