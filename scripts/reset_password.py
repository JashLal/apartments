#!/usr/bin/env python3
"""Set a new password for one dashboard account and revoke its sessions.

The in-app password change is deferred (docs/plan-networking.md §1.3); this
script is the recovery path. Passwords bootstrap from .env only CREATE
missing accounts, so this is also the only way to change one.

Run inside the running dashboard container (reads the password from stdin,
hidden):

    docker compose exec dashboard python scripts/reset_password.py jash

Or on the host with the MySQL connection settings in the environment
(MYSQL_HOST/PORT/DATABASE/USER/PASSWORD).
"""

import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auth  # noqa: E402
from app import ApartmentStore  # noqa: E402


def main():
    if len(sys.argv) != 2 or sys.argv[1].strip().lower() not in auth.ACCOUNTS:
        print(
            "Usage: {} {{{}}}".format(
                sys.argv[0], ",".join(auth.ACCOUNTS)
            ),
            file=sys.stderr,
        )
        return 2
    username = sys.argv[1].strip().lower()
    password = getpass.getpass("New password for '{}': ".format(username))
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("Passwords do not match.", file=sys.stderr)
        return 2

    store = ApartmentStore.from_environment()
    store.wait_until_ready(timeout=90)
    try:
        auth.AuthService(store).reset_password(username, password)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(
        "Password for '{}' updated; its existing sessions were revoked.".format(
            username
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
