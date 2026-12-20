"""Shared configuration and lifecycle checks for the Windows installation."""
import json
import msvcrt
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

BRANCHES = {"PF": "Police Foundation", "PWD": "PWD", "GT": "Ghori Town"}
NAME = "Cheema Atta Chakki & Store"
URDU = "\u0686\u06cc\u0645\u06c1 \u0622\u0679\u0627 \u0686\u06a9\u06cc \u0627\u06cc\u0646\u0688 \u0633\u0679\u0648\u0631"


def atomic_text(path, value):
    pending = path.with_suffix(".pending")
    with pending.open("w", encoding="utf-8") as output:
        output.write(value)
        output.flush()
        os.fsync(output.fileno())
    pending.replace(path)


def data_path(root):
    return root / "data" / "branch.sqlite3"


def load_config(root):
    try:
        config = json.loads((root / "data" / "branch.json").read_text(encoding="utf-8"))
        branch, port = config["branch"], config["port"]
        if branch not in BRANCHES or type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError()
        if not Path(config["backup_directory"]).is_absolute():
            raise ValueError()
        url = urlsplit(config["sync_url"])
        if config["sync_url"] and (url.scheme != "https" or not url.hostname or
                                   url.username or url.password or url.query or url.fragment):
            raise ValueError()
    except FileNotFoundError:
        raise ValueError("Branch configuration is missing. Run the installer or contact the owner.") from None
    except (ValueError, TypeError, KeyError):
        raise ValueError("Branch configuration is invalid. Check data\\branch.json.") from None
    return config


def active_release(root):
    try:
        version = (root / "active-version").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        raise ValueError("No application version is active. Complete installation or rollback.") from None
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("The active application version is invalid.")
    release = root / "releases" / version
    if not (release / "frontend" / "index.html").is_file():
        raise ValueError("The active application files are missing.")
    return release


@contextmanager
def exclusive_installation(root):
    lock = root / "data" / "branch.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError("The branch application is already running or being maintained.") from None
        yield


def check_database(root, config, schema):
    try:
        with closing(sqlite3.connect(data_path(root).as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != schema:
                raise ValueError("The database schema does not match this application version.")
            row = db.execute("""SELECT b.branch_code, i.demo FROM sync_installation i
                JOIN branches b ON b.id=i.branch_id WHERE i.singleton=1 AND b.is_active=1""").fetchone()
            if row != (config["branch"], 0):
                raise ValueError("The database is not an original installation for this branch.")
    except sqlite3.Error:
        raise ValueError("The branch database is missing or unavailable. Contact the owner.") from None


def set_environment(root, config):
    os.environ.update(
        UTILITY_STORE_DB_PATH=str(data_path(root)),
        UTILITY_STORE_BRANCH_CODE=config["branch"],
        UTILITY_STORE_WEB_ORIGINS=f"http://127.0.0.1:{config['port']}",
        UTILITY_BACKUP_CONTROL_DIR=str(root / "data" / "backup-control"),
        UTILITY_BACKUP_DIRECTORY=config["backup_directory"],
        UTILITY_SYNC_URL=config["sync_url"],
    )
