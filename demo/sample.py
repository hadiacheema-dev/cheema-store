"""Unpack the sample store and move its dates so that it looks like the shop is trading now."""
import gzip, os, re, sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PACKED = Path(__file__).resolve().parent / "sample.sql.gz"
PAKISTAN = timezone(timedelta(hours=5))
DATES = re.compile(r"(?<!\d)20\d\d-\d\d-\d\d(?!\d)")


def statements(packed=PACKED):
    waiting = ""
    with gzip.open(packed, "rt", encoding="utf-8", newline="") as lines:
        for line in lines:
            waiting += line
            if line.endswith(";\n") and sqlite3.complete_statement(waiting):
                yield waiting
                waiting = ""
    assert not waiting.strip()


def last_sale(packed=PACKED):
    newest = ""
    for text in statements(packed):
        if text.startswith('INSERT INTO "sales" '):
            newest = max(newest, *re.findall(r"20\d\d-\d\d-\d\d \d\d:\d\d:\d\d", text))
    return datetime.fromisoformat(newest).replace(tzinfo=timezone.utc).astimezone(PAKISTAN)


def next_reset():
    """Just after the time of the sample's last sale, so its last day can count as today."""
    now = datetime.now(PAKISTAN)
    at = now.replace(hour=14, minute=10, second=0, microsecond=0)
    return (at if at > now else at + timedelta(days=1)).timestamp()


def unpack(target, now=None, packed=PACKED):
    """Write a fresh store to target. Its last trading day becomes today, or yesterday when that time has not come yet."""
    now = (now or datetime.now(PAKISTAN)).astimezone(PAKISTAN)
    end = last_sale(packed)
    today = now.date() if now.time() > end.time() else now.date() - timedelta(days=1)
    days = today - end.date()
    known = {}

    def move(match):
        text = match.group()
        if text not in known:
            try:
                known[text] = (date.fromisoformat(text) + days).isoformat()
            except ValueError:
                known[text] = text
        return known[text]

    target = Path(target)
    fresh = target.with_name(target.name + ".new")
    fresh.unlink(missing_ok=True)
    with closing(sqlite3.connect(fresh, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        for text in statements(packed):
            db.execute(DATES.sub(move, text) if text.startswith("INSERT") else text)
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok" and not db.execute("PRAGMA foreign_key_check").fetchall()
        db.execute("PRAGMA journal_mode=DELETE")
    # Leftovers of the old store must never be read into the new one.
    for ending in ("-wal", "-shm", "-journal"):
        target.with_name(target.name + ending).unlink(missing_ok=True)
    os.replace(fresh, target)
    return today
