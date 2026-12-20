"""Save the built demo store as demo/sample.sql.gz, the small file the online demo starts from.

    python demo/build_demo.py --days 30 --until 2026-12-19T14:00 --replace
    python demo/export_sample.py
"""
import gzip, os, sqlite3
from contextlib import closing
from pathlib import Path
from secrets import token_urlsafe

from argon2 import PasswordHasher

HERE = Path(__file__).resolve().parent
SOURCE, OUTPUT, WORK = HERE / "data" / "store.db", HERE / "sample.sql.gz", HERE / "data" / "export.db"
WORK.unlink(missing_ok=True)
with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(WORK)) as db:
    source.backup(db)
    triggers = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")]
    kept = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger'").fetchall()
    for name in triggers:
        db.execute(f'DROP TRIGGER "{name}"')
    # The online demo never talks to other branches' computers, so the queue of messages for them is left out.
    for table in ("sync_delivery", "sync_event_groups", "sync_outbox", "employee_sessions", "employee_login_limits"):
        db.execute(f"DELETE FROM {table}")
    # Random and never written down: visitors press a button instead of typing a password.
    db.execute("UPDATE employees SET password_hash=?, last_login=NULL, must_change_password=0", (PasswordHasher().hash(token_urlsafe(32)),))
    for (sql,) in kept:
        db.execute(sql)
    db.commit()
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
    with gzip.GzipFile(OUTPUT, "wb", 9, mtime=0) as packed:
        for pragma in ("application_id", "user_version"):
            packed.write(f"PRAGMA {pragma}={db.execute('PRAGMA ' + pragma).fetchone()[0]};\n".encode())
        for line in db.iterdump():
            packed.write((line + "\n").encode())
os.remove(WORK)
print(OUTPUT, OUTPUT.stat().st_size // 1024, "KB")
