"""Seed clearly fictional receiving accounts in a marked training database only."""
import argparse
from pathlib import Path

from accounting import account
from database import DEMO_APPLICATION_ID, SCHEMA_VERSION, make_engine

def seed(path: Path):
    if not path.is_file():
        raise ValueError("Select an existing training database.")
    engine = make_engine(path)
    try:
        with engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if db.exec_driver_sql("PRAGMA application_id").scalar_one() != DEMO_APPLICATION_ID:
                raise ValueError("Fictional accounts can be seeded only in a marked training database.")
            if db.exec_driver_sql("PRAGMA user_version").scalar_one() != SCHEMA_VERSION:
                raise ValueError("Migrate the training database before creating receiving accounts.")
            branches = db.exec_driver_sql("SELECT id FROM branches WHERE is_active=1").scalars().all()
            for branch_id in branches:
                for method,name,hint in (
                    ("CASH","Main Cash Register",None), ("JAZZCASH","JazzCash Collections","DJ01"),
                    ("EASYPAISA","EasyPaisa Collections","DE01"), ("BANK_TRANSFER","Business Bank Account","DB01"),
                ):
                    db.exec_driver_sql("""INSERT INTO receiving_accounts (branch_id,name,method,identifier_last4)
                        VALUES (?,?,?,?) ON CONFLICT(branch_id,name) DO NOTHING""", (branch_id,name,method,hint))
                    account_id = db.exec_driver_sql("SELECT id FROM receiving_accounts WHERE branch_id=? AND name=?",
                                                    (branch_id,name)).scalar_one()
                    account(db,branch_id,f"FUNDS:{account_id}")
    finally:
        engine.dispose()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    try:
        seed(args.database.resolve())
    except ValueError as error:
        parser.exit(2, str(error)+"\n")
    print("Fictional training accounts are ready.")
