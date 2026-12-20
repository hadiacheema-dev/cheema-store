"""Stable, noninteractive scheduled backup entry point for an installed branch."""
import logging
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from common import active_release


def main():
    logs = ROOT / "data" / "logs"
    logs.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[RotatingFileHandler(logs / "scheduled-backup.log", maxBytes=1_000_000,
                                      backupCount=3, encoding="utf-8")],
    )
    try:
        release = active_release(ROOT)
        runtime = release / "runtime" / "Scripts" / "python.exe"
        result = subprocess.run([str(runtime), "-I", "-B", str(release / "provision.py"),
                                 "scheduled", str(ROOT)], creationflags=subprocess.CREATE_NO_WINDOW,
                                capture_output=True, text=True)
        # The worker emits fixed messages and public backup IDs only.
        if result.returncode:
            logging.error("Scheduled backup failed. Worker exit code %s.", result.returncode)
            if result.stderr.strip().startswith("Backup or recovery check could not complete ("):
                logging.error("%s", result.stderr.strip().splitlines()[0])
        elif result.stdout.strip():
            logging.info("%s", result.stdout.strip())
        return result.returncode
    except (OSError, ValueError):
        logging.error("The installed release or runtime is unavailable.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
