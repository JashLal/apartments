"""Tests for app-level login (auth.py): hashing, bootstrap, sessions, limits."""

import unittest

import auth
from tests.test_app import InMemoryStore, JENIE_PASSWORD, TEST_PASSWORD


class PasswordHashingTests(unittest.TestCase):
    def test_hash_and_verify_round_trip(self):
        stored = auth.hash_password("a long enough password")
        self.assertIn(":", stored)
        self.assertTrue(auth.verify_password("a long enough password", stored))
        self.assertFalse(auth.verify_password("a different password", stored))

    def test_verify_rejects_malformed_hashes_without_raising(self):
        for stored in ("", "nocolon", "zz:zz", None):
            with self.subTest(stored=stored):
                self.assertFalse(auth.verify_password("whatever", stored))

    def test_hashes_are_salted(self):
        self.assertNotEqual(
            auth.hash_password("same password"), auth.hash_password("same password")
        )


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore([])
        self.service = auth.AuthService(self.store)

    def test_bootstrap_creates_both_accounts(self):
        lines = self.service.bootstrap_accounts({
            "JASH_PASSWORD": TEST_PASSWORD,
            "JENIE_PASSWORD": JENIE_PASSWORD,
        })
        self.assertEqual(len(lines), 2)
        self.assertEqual(set(self.store.users), set(auth.ACCOUNTS))
        self.assertTrue(auth.verify_password(TEST_PASSWORD, self.store.users["jash"]))
        self.assertTrue(auth.verify_password(JENIE_PASSWORD, self.store.users["jenie"]))

    def test_bootstrap_never_resets_existing_accounts(self):
        self.service.bootstrap_accounts({"JASH_PASSWORD": TEST_PASSWORD})
        lines = self.service.bootstrap_accounts({"JASH_PASSWORD": "changed password 123"})
        self.assertTrue(any("password unchanged" in line for line in lines))
        self.assertTrue(auth.verify_password(TEST_PASSWORD, self.store.users["jash"]))

    def test_bootstrap_validates_lengths_and_difference(self):
        with self.assertRaises(ValueError):
            self.service.bootstrap_accounts({"JASH_PASSWORD": "short"})
        with self.assertRaises(ValueError):
            self.service.bootstrap_accounts({
                "JASH_PASSWORD": TEST_PASSWORD,
                "JENIE_PASSWORD": TEST_PASSWORD,
            })
        self.assertEqual(self.store.users, {})

    def test_bootstrap_without_passwords_reports_and_creates_nothing(self):
        lines = self.service.bootstrap_accounts({})
        self.assertEqual(len(lines), 1)
        self.assertEqual(self.store.users, {})


class LoginSessionTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore([])
        self.service = auth.AuthService(self.store)
        self.service.bootstrap_accounts({
            "JASH_PASSWORD": TEST_PASSWORD,
            "JENIE_PASSWORD": JENIE_PASSWORD,
        })

    def test_login_returns_token_whose_hash_only_is_stored(self):
        token = self.service.login("jash", TEST_PASSWORD, ip="127.0.0.1")
        self.assertNotIn(token, self.store.sessions)
        self.assertIn(auth.hash_session_token(token), self.store.sessions)
        self.assertEqual(self.service.session_user(token), "jash")
        self.assertIsNone(self.service.session_user("forged-token"))

    def test_login_failure_is_generic_and_recorded(self):
        for username, password in (("jash", "nope"), ("ghost", TEST_PASSWORD)):
            with self.subTest(username=username):
                with self.assertRaises(auth.InvalidCredentialsError):
                    self.service.login(username, password, ip="10.0.0.1")
        self.assertEqual(len(self.store.login_attempts), 2)

    def test_logout_revokes_only_that_session(self):
        first = self.service.login("jash", TEST_PASSWORD)
        second = self.service.login("jash", TEST_PASSWORD)
        self.service.logout(first)
        self.assertIsNone(self.service.session_user(first))
        self.assertEqual(self.service.session_user(second), "jash")

    def test_rate_limit_locks_after_ten_account_failures(self):
        for _ in range(auth.MAX_ATTEMPTS_PER_ACCOUNT):
            with self.assertRaises(auth.InvalidCredentialsError):
                self.service.login("jash", "wrong", ip="10.0.0.1")
        with self.assertRaises(auth.LoginRateLimitedError):
            self.service.login("jash", TEST_PASSWORD, ip="10.0.0.2")

    def test_rate_limit_locks_after_sixty_ip_failures(self):
        for index in range(auth.MAX_ATTEMPTS_PER_IP):
            with self.assertRaises(auth.InvalidCredentialsError):
                self.service.login("user{}".format(index), "wrong", ip="10.0.0.1")
        with self.assertRaises(auth.LoginRateLimitedError):
            self.service.login("jash", TEST_PASSWORD, ip="10.0.0.1")

    def test_success_clears_the_budget_for_that_ip_and_account(self):
        for _ in range(auth.MAX_ATTEMPTS_PER_ACCOUNT - 1):
            with self.assertRaises(auth.InvalidCredentialsError):
                self.service.login("jash", "wrong", ip="10.0.0.1")
        self.service.login("jash", TEST_PASSWORD, ip="10.0.0.1")
        self.assertEqual(
            self.store.login_failure_counts("10.0.0.1", "jash"), (0, 0)
        )

    def test_reset_password_sets_hash_and_revokes_sessions(self):
        token = self.service.login("jenie", JENIE_PASSWORD)
        self.service.reset_password("jenie", "brand new password 42")
        self.assertIsNone(self.service.session_user(token))
        self.service.login("jenie", "brand new password 42")
        with self.assertRaises(auth.InvalidCredentialsError):
            self.service.login("jenie", JENIE_PASSWORD)

    def test_reset_password_validates_account_and_length(self):
        with self.assertRaises(ValueError):
            self.service.reset_password("ghost", "brand new password 42")
        with self.assertRaises(ValueError):
            self.service.reset_password("jash", "short")


if __name__ == "__main__":
    unittest.main()
