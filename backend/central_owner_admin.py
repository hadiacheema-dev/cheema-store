"""Create or rotate central owner credentials without hardcoded passwords."""
import argparse
from contextlib import closing
from getpass import getpass
from pathlib import Path
import re
import sqlite3
from time import time

from argon2 import PasswordHasher, Type

from central_owner import _audit, owner_schema


def set_password(path: Path, username: str):
    normalized = username.lower()
    if not re.fullmatch(r"[a-zA-Z0-9._-]{3,48}", username):
        raise ValueError("Invalid owner username.")
    first = getpass("New central owner password (minimum 12 characters): ")
    second = getpass("Confirm central owner password: ")
    if first != second or len(first) < 12 or len(first) > 1024:
        raise ValueError("The password confirmation did not match or did not meet the length requirement.")
    owner_schema(path)
    password_hash = PasswordHasher(type=Type.ID).hash(first)
    uri = path.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "central_meta" not in tables:
            raise ValueError("The selected file is not a central synchronization database.")
        now = int(time())
        db.execute("BEGIN IMMEDIATE")
        db.execute("""INSERT INTO central_owner_accounts(username,password_hash,created_at,updated_at)
            VALUES(?,?,?,?) ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash,
            updated_at=excluded.updated_at""", (normalized, password_hash, now, now))
        db.execute("UPDATE central_owner_sessions SET revoked_at=? WHERE username=? AND revoked_at IS NULL",
                   (now, normalized))
        _audit(db, normalized, "CREDENTIAL_SET", "local-cli")
        db.commit()
    print("Central owner credentials saved; existing sessions for this account were revoked.")


def main():
    parser = argparse.ArgumentParser(description="Manage central owner dashboard credentials.")
    parser.add_argument("action", choices=("set-password",))
    parser.add_argument("--database", required=True, type=Path,
                        help="Path to the isolated central synchronization database")
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    try:
        set_password(args.database, args.username)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Central owner credential update failed ({type(error).__name__}).\n")


if __name__ == "__main__":
    main()
