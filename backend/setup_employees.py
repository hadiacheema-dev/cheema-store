"""Create the first owner locally or seed accounts only in a marked training database."""
import argparse
from getpass import getpass
from pathlib import Path
from secrets import token_urlsafe

from auth import EmployeeEdit, GRANTS, audit, save_employee
from database import DEMO_APPLICATION_ID, SCHEMA_VERSION, make_engine


def setup(path, demo=False):
    if not path.is_file():
        raise ValueError("Select an existing database file.")
    if not demo:
        name = input("Owner full name: ")
        username = input("Owner username: ")
        password = getpass("Owner password (at least 5 characters): ")
        if password != getpass("Repeat password: ") or not 5 <= len(password) <= 128:
            raise ValueError("Passwords must match and contain 12 to 128 characters.")
    engine = make_engine(path)
    credentials = []
    try:
        with engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if db.exec_driver_sql("PRAGMA user_version").scalar_one() != SCHEMA_VERSION:
                raise ValueError("Migrate this database before creating accounts.")
            marked = db.exec_driver_sql("PRAGMA application_id").scalar_one() == DEMO_APPLICATION_ID
            if demo != marked:
                raise ValueError("Training account setup requires a marked training database. Use owner setup for the original.")
            if db.exec_driver_sql("SELECT COUNT(*) FROM employees").scalar_one():
                raise ValueError("Accounts already exist. Sign in as an owner to manage them.")
            branches = db.exec_driver_sql("""SELECT b.id FROM branches b JOIN sync_installation i ON i.singleton=1
                WHERE b.is_active=1 AND (i.branch_id IS NULL OR i.branch_id=b.id) ORDER BY b.id""").scalars().all()
            if not branches:
                raise ValueError("Create an active branch before setting up accounts.")
            if demo:
                demos = [
                    ("Dildar Cheema", "demo.owner", "OWNER", branches, set()),
                    ("Muhammad Usman", "demo.manager", "BRANCH_MANAGER", branches[:1], GRANTS),
                    ("Muhammad Usman", "demo.cashier", "CASHIER", branches[:1], set()),
                    ("Muhammad Bilal", "demo.chakki", "CHAKKI_WORKER", branches[:1], set()),
                ]
                for full_name, user, role, assigned, grants in demos:
                    secret = token_urlsafe(16)
                    employee = EmployeeEdit(full_name=full_name, username=user, role=role, branch_ids=assigned, grants=grants)
                    actor = save_employee(db, employee, password=secret)
                    audit(db, actor, "DEMO_ACCOUNT_SETUP", actor)
                    credentials.append((user, secret))
            else:
                employee = EmployeeEdit(full_name=name, username=username, role="OWNER", branch_ids=branches)
                actor = save_employee(db, employee, password=password)
                audit(db, actor, "FIRST_OWNER_SETUP", actor)
    finally:
        engine.dispose()
    return credentials


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--demo-accounts", action="store_true")
    args = parser.parse_args()
    try:
        rows = setup(args.database.resolve(), args.demo_accounts)
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    if rows:
        print("TRAINING ONLY. Passwords are shown once.")
        for username, password in rows:
            print(username, password)
    else:
        print("Initial owner created.")
