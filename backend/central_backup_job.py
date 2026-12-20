"""Run the central backup due check with a redacted service log."""
import os
import sys
from pathlib import Path

from backup_manager import BackupError, BackupManager


def main():
    try:
        manager = BackupManager(Path(os.environ["UTILITY_SYNC_CENTRAL_DB"]))
        if manager.identity["database_kind"] != "central":
            raise BackupError("CENTRAL_DATABASE_REQUIRED")
        result = manager.scheduled_backup()
        if result["due"]:
            backup = result["backup"]
            print(f"Verified encrypted backup {backup['backup_id']}; secondary: {backup['secondary_status']}")
        else:
            print(f"Backup not due; next check needed after {result['next_scheduled_backup']}.")
    except BackupError as error:
        if error.code == "BACKUP_IN_PROGRESS":
            print("Backup already in progress; the next timer run will check again.")
            return 0
        print(f"Central backup failed ({error.code}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
