"""First install and verified-update operations under the maintenance lock."""
import argparse
from contextlib import closing
import sqlite3
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent / "backend")]
from common import check_database, data_path, load_config, set_environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("initialize", "verify", "backup", "owner", "scheduled"))
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    config = load_config(root)
    set_environment(root, config)
    from database import SCHEMA_VERSION
    from backup_manager import BackupError, BackupManager, recovery_required

    path = data_path(root)
    if args.action == "initialize":
        if path.exists():
            raise ValueError("This installation already has a database.")
        from migrate import upgrade
        from synchronization import bind_installation
        pending = path.with_suffix(".new")
        with pending.open("xb"):
            pass
        with closing(sqlite3.connect(pending)) as db, db:
            db.execute("""CREATE TABLE products(id INTEGER PRIMARY KEY, name TEXT, barcode TEXT,
                category TEXT, unit TEXT, purchase_price INTEGER, selling_price INTEGER,
                stock_quantity INTEGER, minimum_stock INTEGER)""")
        upgrade(pending)
        bind_installation(pending, config["branch"])
        pending.rename(path)
    check_database(root, config, SCHEMA_VERSION)
    if recovery_required(path):
        raise ValueError("Finish authorized recovery before continuing.")
    if args.action == "owner":
        from setup_employees import setup
        setup(path)
        print("Initial owner created.")
    if args.action == "scheduled":
        try:
            result = BackupManager(path).scheduled_backup()
        except BackupError as error:
            if error.code != "BACKUP_IN_PROGRESS":
                raise
            print("Another backup is already running. The next scheduled check will retry if due.")
            return
        if result["due"]:
            backup = result["backup"]
            print(f"Verified scheduled backup {backup['backup_id']}; secondary: {backup['secondary_status']}")
        else:
            print(f"Backup not due. Next scheduled time: {result['next_scheduled_backup']}")
    if args.action == "backup":
        result = BackupManager(path).create_backup(backup_class="safety", protected=True)
        if result["integrity_check"] != "ok" or not result["encrypted"] or result["foreign_key_violations"]:
            raise ValueError("A verified encrypted pre-update backup is required.")
        print("Verified pre-change backup:", result["backup_id"])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        from backup_manager import BackupError
        if isinstance(error, BackupError):
            raise SystemExit(f"Backup or recovery check could not complete ({error.code}).") from None
        else:
            raise


