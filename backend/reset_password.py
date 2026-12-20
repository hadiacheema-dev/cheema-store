"""Choose a new password for a person in the sample store. Run Reset-Password.ps1, not this file."""
import sqlite3
import sys
from getpass import getpass
from pathlib import Path
from uuid import uuid4

from argon2 import PasswordHasher, Type

SAMPLE_STORE = 0x5553444D


def people(db):
    return db.execute("SELECT id,username,full_name,role FROM employees WHERE active=1 ORDER BY role<>'OWNER',id").fetchall()


def change(db, employee_id, password):
    if not 5 <= len(password) <= 128:
        raise ValueError("The password must be 5 or more digits or letters.")
    with db:
        db.execute("UPDATE employees SET password_hash=?,must_change_password=0 WHERE id=?",
                   (PasswordHasher(type=Type.ID).hash(password), employee_id))
        db.execute("DELETE FROM employee_sessions WHERE employee_id=?", (employee_id,))
        db.execute("INSERT INTO employee_activity (action,record,operation_id) VALUES ('PASSWORD_RESET',?,?)",
                   (str(employee_id), str(uuid4())))


def main(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=rw", uri=True, timeout=10)
    if db.execute("PRAGMA application_id").fetchone()[0] != SAMPLE_STORE:
        sys.exit("This tool only works on the sample store.")
    rows = people(db)
    print("\nWhose password do you want to change?\n")
    for number, (_, username, name, role) in enumerate(rows, 1):
        print(f"  {number}. {username}  ({name}, {role.replace('_', ' ').lower()})")
    choice = input("\nType the number and press Enter: ").strip()
    if not choice.isdigit() or not 1 <= int(choice) <= len(rows):
        sys.exit("No such number. Nothing was changed.")
    employee_id, username, *_ = rows[int(choice) - 1]
    print("\nChoose a password of 5 or 6 digits (longer is fine too). It stays hidden while you type.")
    password = getpass("New password: ")
    if password != getpass("Type it again: "):
        sys.exit("The two passwords are different. Nothing was changed.")
    try:
        change(db, employee_id, password)
    except ValueError as problem:
        sys.exit(f"{problem} Nothing was changed.")
    print(f"\nDone. Sign in as {username} with the new password.")


if __name__ == "__main__":
    main(sys.argv[1])
