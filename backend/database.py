from os import environ
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.orm import declarative_base, sessionmaker

LIVE_DB_PATH = Path(__file__).resolve().parent / "store.db"
DB_PATH = Path(environ.get("UTILITY_STORE_DB_PATH", str(LIVE_DB_PATH))).resolve()
SCHEMA_VERSION = 23
INITIAL_BRANCH_CODE = "PF"
DEMO_APPLICATION_ID = 0x5553444D


def make_engine(path: Path):
    engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys = ON").close()

    @event.listens_for(engine, "commit")
    def close_capture_group(connection):
        if connection.info.pop("sync_capture_group", False):
            connection.connection.driver_connection.execute("DELETE FROM sync_capture_context").close()

    @event.listens_for(engine, "rollback")
    def discard_capture_group(connection):
        connection.info.pop("sync_capture_group", None)

    return engine


engine = make_engine(DB_PATH)
SessionLocal = sessionmaker(autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    with SessionLocal() as db:
        try:
            yield db
        except Exception:
            db.rollback()
            raise
