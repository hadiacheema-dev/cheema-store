"""Verified SQLite backup, retention, and recovery rehearsal primitives."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tempfile
from time import monotonic
import uuid

from backup_encryption import (
    EncryptionError,
    decrypt_file,
    encrypt_file,
    parse_recovery_key,
    protect_user_key,
    recovery_key_text,
    unprotect_user_key,
)


LEGACY_BACKUP_FORMAT = "cheema-sqlite-backup-v1"
BACKUP_FORMAT = "cheema-sqlite-backup-v2"
DEFAULT_RETENTION = {"daily_days": 30, "weekly_weeks": 12, "monthly_months": 12}
CONTROL_DDL = """
CREATE TABLE IF NOT EXISTS backup_settings(
 database_identity TEXT PRIMARY KEY,primary_directory TEXT NOT NULL,secondary_directory TEXT,
 interval_minutes INTEGER NOT NULL,daily_days INTEGER NOT NULL,weekly_weeks INTEGER NOT NULL,
 monthly_months INTEGER NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS backup_runs(
 backup_id TEXT PRIMARY KEY,database_identity TEXT NOT NULL,branch TEXT NOT NULL,environment TEXT NOT NULL,
 database_kind TEXT NOT NULL,schema_version INTEGER,created_at TEXT NOT NULL,primary_path TEXT,
 secondary_path TEXT,bytes INTEGER,sha256 TEXT,integrity_status TEXT NOT NULL,foreign_key_violations INTEGER,
 financial_reconciliation TEXT,retention_tags TEXT NOT NULL,protected INTEGER NOT NULL,
 secondary_status TEXT NOT NULL,status TEXT NOT NULL,error_code TEXT,
 encrypted INTEGER NOT NULL DEFAULT 0,encryption_key_id TEXT);
CREATE INDEX IF NOT EXISTS backup_runs_by_database ON backup_runs(database_identity,created_at);
CREATE TABLE IF NOT EXISTS backup_encryption_keys(
 database_identity TEXT NOT NULL,key_id TEXT NOT NULL,created_at TEXT NOT NULL,
 recovery_key_confirmed INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(database_identity,key_id));
CREATE TABLE IF NOT EXISTS recovery_rehearsals(
 rehearsal_id TEXT PRIMARY KEY,database_identity TEXT NOT NULL,backup_id TEXT NOT NULL,
 started_at TEXT NOT NULL,completed_at TEXT NOT NULL,duration_ms INTEGER NOT NULL,
 status TEXT NOT NULL,error_code TEXT);
CREATE TABLE IF NOT EXISTS recovery_audit(
 operation_id TEXT PRIMARY KEY,database_identity TEXT NOT NULL,operation TEXT NOT NULL,
 backup_id TEXT,actor TEXT NOT NULL,occurred_at TEXT NOT NULL,result TEXT NOT NULL,details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS backup_instances(
 database_key TEXT PRIMARY KEY,database_identity TEXT NOT NULL UNIQUE,database_kind TEXT NOT NULL,
 environment TEXT NOT NULL);
"""


class BackupError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _utc(value=None):
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _control_root():
    configured = os.environ.get("UTILITY_BACKUP_CONTROL_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return (base / "CheemaAttaChakki" / "BackupControl").resolve()


def _default_backup_directory(identity):
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    safe = re.sub(r"[^a-zA-Z0-9_-]", "-", identity["database_identity"])[:16]
    name = f"{identity['database_kind']}-{identity['branch'].lower()}-{identity['environment']}-{safe}"
    return (base / "CheemaAttaChakki" / "Backups" / name).resolve()


def _connect(path, *, read_only=True):
    resolved = Path(path).resolve()
    uri = resolved.as_uri() + ("?mode=ro" if read_only else "?mode=rw")
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection
    except (OSError, sqlite3.Error) as error:
        raise BackupError("DATABASE_UNAVAILABLE") from error


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _central_instance_id(path, control_root=None):
    root = Path(control_root).resolve() if control_root else _control_root()
    root.mkdir(parents=True, exist_ok=True)
    control = root / "backup-control.sqlite3"
    key = sha256(str(Path(path).resolve()).casefold().encode("utf-8")).hexdigest()
    try:
        with closing(sqlite3.connect(control, timeout=30)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS backup_instances(
                database_key TEXT PRIMARY KEY,database_identity TEXT NOT NULL UNIQUE,
                database_kind TEXT NOT NULL,environment TEXT NOT NULL)""")
            row = db.execute("SELECT database_identity FROM backup_instances WHERE database_key=?", (key,)).fetchone()
            if row:
                return row[0]
            identity = uuid.uuid4().hex
            db.execute("INSERT INTO backup_instances VALUES(?,?,?,?)", (key, identity, "central", ""))
            return identity
    except (sqlite3.Error, OSError) as error:
        raise BackupError("BACKUP_CONTROL_UNAVAILABLE") from error


def _stamp_central_identity(path, identity):
    try:
        with closing(sqlite3.connect(path, timeout=30)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS central_backup_identity(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),instance_id TEXT NOT NULL UNIQUE)""")
            existing = db.execute("SELECT instance_id FROM central_backup_identity WHERE singleton=1").fetchone()
            if existing and existing[0] != identity["database_identity"]:
                raise BackupError("BACKUP_IDENTITY_MISMATCH")
            if not existing:
                db.execute("INSERT INTO central_backup_identity VALUES(1,?)", (identity["database_identity"],))
    except BackupError:
        raise
    except (sqlite3.Error, OSError) as error:
        raise BackupError("BACKUP_IDENTITY_UNAVAILABLE") from error


def database_identity(path, *, control_root=None):
    path = Path(path).resolve()
    with closing(_connect(path)) as db:
        tables = _tables(db)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        if "central_meta" in tables:
            environment = db.execute("SELECT environment FROM central_meta").fetchone()
            if not environment:
                raise BackupError("CENTRAL_IDENTITY_UNAVAILABLE")
            if "central_backup_identity" in tables:
                identity = db.execute("SELECT instance_id FROM central_backup_identity WHERE singleton=1").fetchone()
                if not identity:
                    raise BackupError("CENTRAL_IDENTITY_UNAVAILABLE")
                identity_value = identity["instance_id"]
            else:
                identity_value = _central_instance_id(path, control_root)
                root = Path(control_root).resolve() if control_root else _control_root()
                with closing(sqlite3.connect(root / "backup-control.sqlite3", timeout=30)) as control, control:
                    control.execute("""UPDATE backup_instances SET environment=?
                        WHERE database_identity=?""", (environment["environment"], identity_value))
            return {
                "database_identity": identity_value, "database_kind": "central",
                "branch": "CENTRAL", "branch_codes": [], "environment": environment["environment"],
                "schema_version": None, "application_id": app_id,
            }
        if "sync_installation" not in tables:
            if "backup_legacy_identity" in tables:
                marker = db.execute("SELECT * FROM backup_legacy_identity WHERE singleton=1").fetchone()
                if not marker:
                    raise BackupError("DATABASE_IDENTITY_UNAVAILABLE")
                return {
                    "database_identity": marker["database_identity"], "database_kind": "branch",
                    "device_id": None, "branch": marker["branch"], "branch_codes": json.loads(marker["branch_codes"]),
                    "environment": marker["environment"], "schema_version": version, "application_id": app_id,
                }
            if "branches" not in tables:
                raise BackupError("DATABASE_IDENTITY_UNAVAILABLE")
            branches = sorted(row[0] for row in db.execute("SELECT branch_code FROM branches ORDER BY branch_code"))
            identity_value = "legacy-" + sha256(str(path).casefold().encode("utf-8")).hexdigest()[:32]
            from database import DEMO_APPLICATION_ID
            return {
                "database_identity": identity_value, "database_kind": "branch", "device_id": None,
                "branch": branches[0] if len(branches) == 1 else "MULTI", "branch_codes": branches,
                "environment": "demo" if app_id == DEMO_APPLICATION_ID else "original",
                "schema_version": version, "application_id": app_id,
            }
        installed = db.execute("""SELECT installation_id,device_id,branch_id,demo
            FROM sync_installation WHERE singleton=1""").fetchone()
        if not installed:
            raise BackupError("DATABASE_IDENTITY_UNAVAILABLE")
        branches = sorted(row[0] for row in db.execute("SELECT branch_code FROM branches ORDER BY branch_code"))
        selected = db.execute("SELECT branch_code FROM branches WHERE id=?",
                              (installed["branch_id"],)).fetchone() if installed["branch_id"] else None
        return {
            "database_identity": installed["installation_id"], "database_kind": "branch",
            "device_id": installed["device_id"], "branch": selected[0] if selected else "MULTI",
            "branch_codes": branches, "environment": "demo" if installed["demo"] else "original",
            "schema_version": version, "application_id": app_id,
        }


def _stamp_legacy_identity(path, identity):
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS backup_legacy_identity(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),database_identity TEXT NOT NULL,
            branch TEXT NOT NULL,branch_codes TEXT NOT NULL,environment TEXT NOT NULL)""")
        current = db.execute("SELECT database_identity FROM backup_legacy_identity WHERE singleton=1").fetchone()
        if current and current[0] != identity["database_identity"]:
            raise BackupError("BACKUP_IDENTITY_MISMATCH")
        if not current:
            db.execute("INSERT INTO backup_legacy_identity VALUES(1,?,?,?,?)",
                       (identity["database_identity"], identity["branch"],
                        json.dumps(identity["branch_codes"]), identity["environment"]))


def _key_entropy(identity, key_id):
    return f"CheemaAttaChakkiBackupKey:v1:{identity}:{key_id}".encode("utf-8")


def _key_file(control_root, identity, key_id):
    if not re.fullmatch(r"[a-f0-9]{32}", key_id or ""):
        raise BackupError("BACKUP_KEY_ID_INVALID")
    identity_hash = sha256(identity.encode("utf-8")).hexdigest()[:16]
    return Path(control_root) / "backup-encryption" / f"{identity_hash}-{key_id}.dpapi"


def _legacy_key_file(control_root, identity, key_id):
    directory = Path(control_root) / "backup-encryption" / sha256(identity.encode("utf-8")).hexdigest()
    return directory / f"{key_id}.dpapi"


def _remove_local_key(control_root, identity, key_id):
    for path in (_key_file(control_root, identity, key_id),
                 _legacy_key_file(control_root, identity, key_id)):
        path.unlink(missing_ok=True)


def _read_local_key(control_root, identity, key_id):
    path = _key_file(control_root, identity, key_id)
    if not path.exists():
        path = _legacy_key_file(control_root, identity, key_id)
    try:
        protected = path.read_bytes()
        return unprotect_user_key(protected, _key_entropy(identity, key_id))
    except EncryptionError as error:
        raise BackupError(error.code) from error
    except OSError as error:
        raise BackupError("BACKUP_KEY_UNAVAILABLE") from error


def _write_local_key(control_root, identity, key_id, key):
    path = _key_file(control_root, identity, key_id)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".partial")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        protected = protect_user_key(key, _key_entropy(identity, key_id))
        with open(temp, "xb") as output:
            output.write(protected)
            output.flush()
            os.fsync(output.fileno())
        os.link(temp, path)
    except EncryptionError as error:
        raise BackupError(error.code) from error
    except FileExistsError as error:
        raise BackupError("BACKUP_KEY_ALREADY_EXISTS") from error
    except OSError as error:
        raise BackupError("BACKUP_KEY_STORE_WRITE_FAILED") from error
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _aad(manifest):
    fields = ("format", "backup_id", "created_at", "database_identity", "database_kind",
              "branch", "branch_codes", "environment", "schema_version", "application_id",
              "backup_class", "encryption_key_id", "migration_step",
              "backup_policy", "recovery_profile", "external_files", "attachment_checksums")
    return json.dumps({field: manifest.get(field) for field in fields},
                      ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _activity(path, identity):
    with closing(_connect(path)) as db:
        tables = _tables(db)
        result = {"last_activity_at": None, "event_watermark": None, "business_date": None}
        if identity["database_kind"] == "branch" and "sync_outbox" in tables:
            row = db.execute("SELECT max(sequence),max(created_at) FROM sync_outbox").fetchone()
            result["event_watermark"], result["last_activity_at"] = row[0], row[1]
        if identity["database_kind"] == "central" and "accepted_events" in tables:
            result["event_watermark"] = db.execute("SELECT max(sequence) FROM accepted_events").fetchone()[0]
            result["last_activity_at"] = db.execute("SELECT max(accepted_at) FROM accepted_events").fetchone()[0]
        if "general_ledger" in {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}:
            result["business_date"] = db.execute("SELECT max(business_date) FROM general_ledger").fetchone()[0]
        return result


def _attachment_checksums(path):
    checksums = []
    with closing(_connect(path)) as db:
        tables = _tables(db)
        for table, key_column, blob_column in (
                ("expense_receipts", "expense_id", "body"),
                ("closing_statements", "id", "attachment")):
            if table not in tables:
                continue
            for row in db.execute(
                    f"SELECT {key_column}, {blob_column} FROM {table} WHERE {blob_column} IS NOT NULL"):
                checksums.append({
                    "table": table, "record_id": row[0],
                    "sha256": sha256(bytes(row[1])).hexdigest(),
                })
    return sorted(checksums, key=lambda item: (item["table"], item["record_id"]))


def financial_reconciliation(path, identity):
    if identity["database_kind"] == "central":
        with closing(_connect(path)) as db:
            tables = _tables(db)
            if not {"entities", "balances"} <= tables:
                return {"available": False, "matches": False, "branches_checked": 0}
            expected = {}
            journals_balanced = True
            for row in db.execute("SELECT branch,record FROM entities WHERE kind='JOURNAL_POSTED'"):
                record = json.loads(row["record"])
                lines = record["payload"]["lines"]
                if sum(int(line["amount"]) for line in lines) != 0:
                    journals_balanced = False
                for line in lines:
                    key = (row["branch"], line["code"])
                    expected[key] = expected.get(key, 0) + int(line["amount"])
            actual = {(row["branch"], row["code"]): int(row["amount"])
                      for row in db.execute("SELECT branch,code,amount FROM balances")}
            keys = set(expected) | set(actual)
            balances_match = all(expected.get(key, 0) == actual.get(key, 0) for key in keys)
            clearing = sum(actual.get((branch, code), 0) for branch in {key[0] for key in keys}
                           for code in ("INTERBRANCH_DUE_FROM", "INTERBRANCH_DUE_TO"))
            stock_expected = {}
            for row in db.execute("SELECT branch,record FROM entities WHERE kind='STOCK_MOVEMENT' AND record IS NOT NULL"):
                record = json.loads(row["record"])
                key = (row["branch"], record["dependencies"]["product_id"])
                sequence = int(record.get("sequence", 0))
                previous = stock_expected.get(key)
                if previous is None or sequence >= previous[0]:
                    stock_expected[key] = (sequence, int(record["payload"]["resulting_quantity"]))
            stock_actual = {(row["branch"], row["product_id"]): int(row["quantity"])
                            for row in db.execute("SELECT branch,product_id,quantity FROM inventory_quantities")}
            inventory_matches = (set(stock_actual) == set(stock_expected)
                                 and all(stock_actual.get(key) == value[1]
                                         for key, value in stock_expected.items()))
            clearing_matches = clearing == 0
            matches = balances_match and journals_balanced and inventory_matches and clearing_matches
            return {"available": True, "matches": matches, "branches_checked": len({key[0] for key in keys}),
                    "journal_entries_checked": sum(1 for _ in db.execute(
                        "SELECT 1 FROM entities WHERE kind='JOURNAL_POSTED'")),
                    "inventory_products_checked": len(stock_expected), "inventory_matches": inventory_matches,
                    "interbranch_clearing_matches": clearing_matches, "journal_balances_match": journals_balanced}

    version = identity["schema_version"]
    if version != 23:
        return {"available": False, "matches": False, "branches_checked": 0}
    from sqlalchemy import create_engine
    from sync_protocol import CONTROLS
    from sync_worker import source_controls

    engine = create_engine(f"sqlite:///{Path(path).resolve().as_posix()}")
    try:
        with engine.connect() as connection:
            branch_rows = connection.exec_driver_sql("SELECT id,branch_code FROM branches ORDER BY id").all()
            checked = 0
            matches = True
            journal_checks = 0
            financial_checks = 0
            for branch_id, _ in branch_rows:
                expected = source_controls(connection, branch_id)
                totals = {}
                for code, amount in connection.exec_driver_sql(
                        "SELECT code,amount FROM general_ledger WHERE branch_id=?", (branch_id,)):
                    totals[code] = totals.get(code, 0) + int(amount)
                if any(int(expected[label]) != totals.get(code, 0) for label, code in CONTROLS.items()):
                    matches = False
                from accounting import pk_date
                from financial_reports import BranchReport
                today = pk_date()
                report = BranchReport(connection, {"id": branch_id, "name": str(branch_id)},
                                      "0001-01-01", today, today, "dashboard")
                report.statements()
                # Invoice settlement also computes deposits and funds clearing.
                # Use the same complete pipeline as the financial reports.
                report.invoices("0001-01-01")
                report.supplier_obligations()
                report.inventory("dashboard")
                report_checks = report.comparisons()
                financial_checks += len(report_checks)
                journal_checks += report.journals
                if report.journal_errors or any(item["difference"] not in (0, None) for item in report_checks):
                    matches = False
                checked += 1
            return {"available": True, "matches": matches, "branches_checked": checked,
                    "financial_checks": financial_checks, "journal_entries_checked": journal_checks}
    finally:
        engine.dispose()


def _verify_sqlite(path):
    try:
        with closing(_connect(path)) as db:
            integrity = db.execute("PRAGMA integrity_check").fetchall()
            foreign = db.execute("PRAGMA foreign_key_check").fetchall()
            if len(integrity) != 1 or integrity[0][0] != "ok":
                raise BackupError("INTEGRITY_CHECK_FAILED")
            if foreign:
                raise BackupError("FOREIGN_KEY_CHECK_FAILED")
            return len(foreign)
    except BackupError:
        raise
    except sqlite3.Error as error:
        raise BackupError("INTEGRITY_CHECK_FAILED") from error


def _sqlite_backup(source_path, destination_path):
    source_path, destination_path = Path(source_path).resolve(), Path(destination_path).resolve()
    if not source_path.is_file():
        raise BackupError("DATABASE_UNAVAILABLE")
    if destination_path.exists():
        raise BackupError("BACKUP_DESTINATION_EXISTS")
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(_connect(source_path)) as source, closing(sqlite3.connect(destination_path, timeout=30)) as target:
            source.backup(target, pages=256, sleep=0.05)
            target.commit()
        if not destination_path.is_file() or destination_path.stat().st_size == 0:
            raise BackupError("BACKUP_INCOMPLETE")
        _verify_sqlite(destination_path)
    except BackupError:
        raise
    except (OSError, sqlite3.Error) as error:
        raise BackupError("BACKUP_COPY_FAILED") from error


def _stage_backup(source_path, destination_path, manifest, *, control_root=None, recovery_key=None):
    try:
        if manifest.get("format") == BACKUP_FORMAT:
            key = parse_recovery_key(recovery_key) if recovery_key is not None else _read_local_key(
                control_root or _control_root(), manifest["database_identity"],
                manifest["encryption_key_id"],
            )
            decrypt_file(source_path, destination_path, key, _aad(manifest))
        else:
            shutil.copyfile(source_path, destination_path)
        _verify_sqlite(destination_path)
        if manifest.get("format") == BACKUP_FORMAT and \
                _attachment_checksums(destination_path) != manifest.get("attachment_checksums", []):
            raise BackupError("BACKUP_ATTACHMENT_CHECKSUM_MISMATCH")
    except EncryptionError as error:
        raise BackupError(error.code) from error
    except OSError as error:
        raise BackupError("BACKUP_READ_FAILED") from error


def _file_hash(path):
    digest = sha256()
    try:
        with open(path, "rb") as source:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError as error:
        raise BackupError("BACKUP_READ_FAILED") from error
    return digest.hexdigest()


def _manifest_path(path):
    return Path(str(path) + ".manifest.json")


def _write_json_atomic(path, value):
    path = Path(path)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".partial")
    try:
        with open(temp, "x", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, path)
    except (OSError, TypeError, ValueError) as error:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise BackupError("MANIFEST_WRITE_FAILED") from error


def _load_manifest(path):
    manifest_path = _manifest_path(path)
    try:
        with open(manifest_path, encoding="utf-8") as source:
            manifest = json.load(source)
    except (OSError, ValueError, TypeError) as error:
        raise BackupError("BACKUP_MANIFEST_INVALID") from error
    if not isinstance(manifest, dict) or manifest.get("format") not in {BACKUP_FORMAT, LEGACY_BACKUP_FORMAT}:
        raise BackupError("BACKUP_MANIFEST_INVALID")
    return manifest


def validate_backup(path, expected=None, *, supported_schema=23, control_root=None, recovery_key=None):
    path = Path(path).resolve()
    if not path.is_file():
        raise BackupError("BACKUP_NOT_FOUND")
    manifest = _load_manifest(path)
    if path.stat().st_size != manifest.get("file_size") or _file_hash(path) != manifest.get("sha256"):
        raise BackupError("BACKUP_CHECKSUM_MISMATCH")
    if manifest["format"] == BACKUP_FORMAT:
        encryption = manifest.get("encryption")
        if not isinstance(encryption, dict) or encryption.get("algorithm") != "AES-256-GCM":
            raise BackupError("BACKUP_ENCRYPTION_FORMAT_INVALID")
        key_id = encryption.get("key_id")
        if key_id != manifest.get("encryption_key_id"):
            raise BackupError("BACKUP_ENCRYPTION_FORMAT_INVALID")
        root = Path(control_root).resolve() if control_root else _control_root()
        try:
            key = parse_recovery_key(recovery_key) if recovery_key is not None \
                else _read_local_key(root, manifest["database_identity"], key_id)
        except EncryptionError as error:
            raise BackupError(error.code) from error
        except KeyError as error:
            raise BackupError("BACKUP_ENCRYPTION_FORMAT_INVALID") from error
        with tempfile.TemporaryDirectory(prefix="cheema-backup-verify-") as directory:
            staged = Path(directory) / "verified.sqlite3"
            try:
                decrypt_file(path, staged, key, _aad(manifest))
            except EncryptionError as error:
                raise BackupError(error.code) from error
            _verify_sqlite(staged)
            actual = database_identity(staged, control_root=root)
            if _attachment_checksums(staged) != manifest.get("attachment_checksums", []):
                raise BackupError("BACKUP_ATTACHMENT_CHECKSUM_MISMATCH")
            reconciliation = financial_reconciliation(staged, actual)
            if reconciliation["available"] and not reconciliation["matches"]:
                raise BackupError("FINANCIAL_RECONCILIATION_FAILED")
    elif manifest["format"] == LEGACY_BACKUP_FORMAT:
        _verify_sqlite(path)
        actual = database_identity(path, control_root=control_root)
    else:
        raise BackupError("BACKUP_FORMAT_UNSUPPORTED")
    for field in ("database_identity", "database_kind", "branch", "branch_codes", "environment",
                  "schema_version", "application_id"):
        if actual.get(field) != manifest.get(field):
            raise BackupError("BACKUP_IDENTITY_MISMATCH")
    if expected:
        for field in ("database_identity", "database_kind", "branch", "environment"):
            if expected.get(field) != actual.get(field):
                raise BackupError("RESTORE_TARGET_MISMATCH")
    if actual["database_kind"] == "branch" and (
            not isinstance(actual["schema_version"], int)
            or actual["schema_version"] < 1
            or actual["schema_version"] > supported_schema):
        raise BackupError("UNSUPPORTED_SCHEMA_VERSION")
    if actual["database_kind"] == "central" and manifest.get("format") != BACKUP_FORMAT:
        if manifest.get("format") != LEGACY_BACKUP_FORMAT:
            raise BackupError("UNSUPPORTED_CENTRAL_BACKUP")
    return {**manifest, "encrypted": manifest["format"] == BACKUP_FORMAT}


def _retention_tags(created_at):
    stamp = datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(timezone.utc)
    tags = ["daily"]
    if stamp.weekday() == 6:
        tags.append("weekly")
    if stamp.day == 1:
        tags.append("monthly")
    return tags


class BackupManager:
    def __init__(self, database_path, *, control_root=None, primary_directory=None, secondary_directory=None):
        self.database_path = Path(database_path).resolve()
        root = Path(control_root).resolve() if control_root else _control_root()
        self.identity = database_identity(self.database_path, control_root=root)
        self.control_root = root
        try:
            root.mkdir(parents=True, exist_ok=True)
            self.control_path = root / "backup-control.sqlite3"
            self._initialize()
        except (sqlite3.Error, OSError) as error:
            raise BackupError("BACKUP_CONTROL_UNAVAILABLE") from error
        self._env_primary = primary_directory
        self._env_secondary = secondary_directory

    def _initialize(self):
        with closing(sqlite3.connect(self.control_path, timeout=30)) as db, db:
            db.executescript(CONTROL_DDL)
            columns = {row[1] for row in db.execute("PRAGMA table_info(backup_runs)")}
            if "encrypted" not in columns:
                db.execute("ALTER TABLE backup_runs ADD COLUMN encrypted INTEGER NOT NULL DEFAULT 0")
            if "encryption_key_id" not in columns:
                db.execute("ALTER TABLE backup_runs ADD COLUMN encryption_key_id TEXT")

    def _control(self):
        db = sqlite3.connect(self.control_path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def encryption_status(self):
        with closing(self._control()) as db:
            rows = db.execute("""SELECT key_id,recovery_key_confirmed FROM backup_encryption_keys
                WHERE database_identity=? ORDER BY created_at DESC""",
                (self.identity["database_identity"],)).fetchall()
        confirmed = next((row for row in rows if row["recovery_key_confirmed"]), None)
        pending = next((row for row in rows if not row["recovery_key_confirmed"]), None)
        key_id = confirmed["key_id"] if confirmed else pending["key_id"] if pending else None
        available = False
        if key_id:
            try:
                _read_local_key(self.control_root, self.identity["database_identity"], key_id)
                available = True
            except BackupError:
                pass
        return {
            "configured": bool(confirmed), "ready": bool(confirmed and available),
            "key_available": available, "key_id": key_id,
            "recovery_key_confirmed": bool(confirmed),
            "setup_pending": bool(pending and not confirmed),
        }

    def setup_encryption(self, *, username, password):
        _verify_owner(self.database_path, self.identity["database_kind"], username, password)
        status = self.encryption_status()
        if status["ready"]:
            raise BackupError("BACKUP_ENCRYPTION_ALREADY_CONFIGURED")
        if status["setup_pending"]:
            raise BackupError("BACKUP_ENCRYPTION_SETUP_PENDING")
        if status["recovery_key_confirmed"]:
            raise BackupError("BACKUP_KEY_STORE_UNAVAILABLE")
        return self._create_pending_encryption_key()

    def bootstrap_encryption(self, confirmation):
        phrase = f"INITIALIZE BACKUP ENCRYPTION FOR {self.identity['database_identity']}"
        if confirmation != phrase:
            raise BackupError("BACKUP_ENCRYPTION_CONFIRMATION_MISMATCH")
        with closing(_connect(self.database_path)) as db:
            tables = _tables(db)
            if self.identity["database_kind"] == "branch" and "employees" in tables:
                exists = db.execute("SELECT 1 FROM employees WHERE role='OWNER' AND active=1 LIMIT 1").fetchone()
                if exists:
                    raise BackupError("OWNER_REAUTHENTICATION_REQUIRED")
            elif self.identity["database_kind"] == "central" and "central_owner_accounts" in tables:
                exists = db.execute("SELECT 1 FROM central_owner_accounts LIMIT 1").fetchone()
                if exists:
                    raise BackupError("OWNER_REAUTHENTICATION_REQUIRED")
        status = self.encryption_status()
        if status["ready"] or status["setup_pending"]:
            raise BackupError("BACKUP_ENCRYPTION_ALREADY_CONFIGURED")
        return self._create_pending_encryption_key()

    def _create_pending_encryption_key(self):
        key = secrets.token_bytes(32)
        key_id = uuid.uuid4().hex
        _write_local_key(self.control_root, self.identity["database_identity"], key_id, key)
        try:
            with closing(self._control()) as db, db:
                db.execute("INSERT INTO backup_encryption_keys VALUES(?,?,?,0)",
                           (self.identity["database_identity"], key_id, _utc()))
        except sqlite3.Error as error:
            try:
                _remove_local_key(self.control_root, self.identity["database_identity"], key_id)
            except OSError:
                pass
            raise BackupError("BACKUP_KEY_STORE_WRITE_FAILED") from error
        return {"key_id": key_id, "recovery_key": recovery_key_text(key),
                "recovery_key_confirmed": False}

    def confirm_recovery_key(self, recovery_key):
        supplied = parse_recovery_key(recovery_key)
        with closing(self._control()) as db:
            row = db.execute("""SELECT key_id FROM backup_encryption_keys
                WHERE database_identity=? AND recovery_key_confirmed=0 ORDER BY created_at DESC LIMIT 1""",
                (self.identity["database_identity"],)).fetchone()
        if not row:
            raise BackupError("BACKUP_KEY_SETUP_NOT_PENDING")
        stored = _read_local_key(self.control_root, self.identity["database_identity"], row["key_id"])
        if not hmac.compare_digest(stored, supplied):
            raise BackupError("BACKUP_RECOVERY_KEY_MISMATCH")
        with closing(self._control()) as db, db:
            db.execute("""UPDATE backup_encryption_keys SET recovery_key_confirmed=1
                WHERE database_identity=? AND key_id=?""",
                (self.identity["database_identity"], row["key_id"]))
        return self.encryption_status()

    def reset_pending_encryption(self, *, username, password):
        _verify_owner(self.database_path, self.identity["database_kind"], username, password)
        with closing(self._control()) as db:
            row = db.execute("""SELECT key_id FROM backup_encryption_keys
                WHERE database_identity=? AND recovery_key_confirmed=0 ORDER BY created_at DESC LIMIT 1""",
                (self.identity["database_identity"],)).fetchone()
        if not row:
            raise BackupError("BACKUP_KEY_SETUP_NOT_PENDING")
        with closing(self._control()) as db:
            used = db.execute("""SELECT 1 FROM backup_runs
                WHERE database_identity=? AND encryption_key_id=? LIMIT 1""",
                (self.identity["database_identity"], row["key_id"])).fetchone()
        if used:
            raise BackupError("BACKUP_KEY_ALREADY_IN_USE")
        try:
            _remove_local_key(self.control_root, self.identity["database_identity"], row["key_id"])
        except OSError as error:
            raise BackupError("BACKUP_KEY_STORE_WRITE_FAILED") from error
        with closing(self._control()) as db, db:
            db.execute("DELETE FROM backup_encryption_keys WHERE database_identity=? AND key_id=?",
                       (self.identity["database_identity"], row["key_id"]))
        return self.encryption_status()

    def _active_key(self):
        with closing(self._control()) as db:
            row = db.execute("""SELECT key_id FROM backup_encryption_keys
                WHERE database_identity=? AND recovery_key_confirmed=1 ORDER BY created_at DESC LIMIT 1""",
                (self.identity["database_identity"],)).fetchone()
        if not row:
            raise BackupError("BACKUP_ENCRYPTION_NOT_CONFIGURED")
        return row["key_id"], _read_local_key(
            self.control_root, self.identity["database_identity"], row["key_id"])

    def _key_for_id(self, key_id, recovery_key=None):
        if recovery_key is not None:
            try:
                return parse_recovery_key(recovery_key)
            except EncryptionError as error:
                raise BackupError(error.code) from error
        return _read_local_key(self.control_root, self.identity["database_identity"], key_id)

    def _import_recovery_key(self, key_id, key):
        path = _key_file(self.control_root, self.identity["database_identity"], key_id)
        if path.exists():
            try:
                existing = _read_local_key(self.control_root, self.identity["database_identity"], key_id)
            except BackupError:
                try:
                    path.unlink()
                except OSError as error:
                    raise BackupError("BACKUP_KEY_STORE_WRITE_FAILED") from error
                _write_local_key(self.control_root, self.identity["database_identity"], key_id, key)
            else:
                if not hmac.compare_digest(existing, key):
                    raise BackupError("BACKUP_RECOVERY_KEY_MISMATCH")
        else:
            _write_local_key(self.control_root, self.identity["database_identity"], key_id, key)
        with closing(self._control()) as db, db:
            db.execute("""INSERT INTO backup_encryption_keys(database_identity,key_id,created_at,recovery_key_confirmed)
                VALUES(?,?,?,1) ON CONFLICT(database_identity,key_id)
                DO UPDATE SET recovery_key_confirmed=1""",
                (self.identity["database_identity"], key_id, _utc()))

    def import_recovery_key(self, backup_id, recovery_key, *, username, password):
        _verify_owner(self.database_path, self.identity["database_kind"], username, password)
        record = next((item for item in self.history(500)
                       if item["backup_id"] == backup_id
                       and item["status"] in {"SUCCESS", "UNVERIFIED"}), None)
        if not record or not record["primary_path"]:
            raise BackupError("BACKUP_NOT_AVAILABLE")
        manifest = validate_backup(
            record["primary_path"], self.identity, control_root=self.control_root,
            recovery_key=recovery_key,
        )
        if not manifest.get("encrypted"):
            raise BackupError("BACKUP_ENCRYPTION_NOT_AVAILABLE")
        try:
            key = parse_recovery_key(recovery_key)
        except EncryptionError as error:
            raise BackupError(error.code) from error
        self._import_recovery_key(manifest["encryption_key_id"], key)
        return self.encryption_status()

    def settings(self):
        with closing(self._control()) as db:
            row = db.execute("SELECT * FROM backup_settings WHERE database_identity=?",
                             (self.identity["database_identity"],)).fetchone()
        if row:
            return dict(row)
        primary = self._env_primary or os.environ.get(
            "UTILITY_CENTRAL_BACKUP_DIRECTORY" if self.identity["database_kind"] == "central"
            else "UTILITY_BACKUP_DIRECTORY")
        if not primary:
            primary = _default_backup_directory(self.identity)
        secondary = self._env_secondary or os.environ.get("UTILITY_BACKUP_SECONDARY_DIRECTORY")
        return {
            "database_identity": self.identity["database_identity"], "primary_directory": str(Path(primary).resolve()),
            "secondary_directory": str(Path(secondary).resolve()) if secondary else None,
            "interval_minutes": 1440, **DEFAULT_RETENTION,
        }

    def update_settings(self, *, primary_directory, secondary_directory=None, interval_minutes=1440,
                        daily_days=30, weekly_weeks=12, monthly_months=12):
        if not isinstance(interval_minutes, int) or not 60 <= interval_minutes <= 10080:
            raise BackupError("INVALID_BACKUP_INTERVAL")
        limits = (("daily_days", daily_days, 1, 3650), ("weekly_weeks", weekly_weeks, 1, 520),
                  ("monthly_months", monthly_months, 1, 120))
        for _, value, minimum, maximum in limits:
            if type(value) is not int or not minimum <= value <= maximum:
                raise BackupError("INVALID_RETENTION_POLICY")
        primary = Path(primary_directory).expanduser()
        if not primary.is_absolute():
            raise BackupError("BACKUP_PATH_MUST_BE_ABSOLUTE")
        primary = primary.resolve()
        if primary == self.database_path.parent or self.database_path in primary.parents:
            raise BackupError("BACKUP_DESTINATION_UNSAFE")
        if secondary_directory:
            secondary = Path(secondary_directory).expanduser()
            if not secondary.is_absolute():
                raise BackupError("BACKUP_PATH_MUST_BE_ABSOLUTE")
            secondary = secondary.resolve()
            if secondary == primary:
                raise BackupError("BACKUP_DESTINATIONS_MUST_DIFFER")
        else:
            secondary = None
        if primary.exists() and not primary.is_dir():
            raise BackupError("BACKUP_DESTINATION_INVALID")
        if primary.exists():
            self._test_writable(primary)
        if secondary and secondary.exists() and secondary.is_dir():
            self._test_writable(secondary)
        stamp = _utc()
        with closing(self._control()) as db, db:
            db.execute("""INSERT INTO backup_settings VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(database_identity) DO UPDATE SET primary_directory=excluded.primary_directory,
                secondary_directory=excluded.secondary_directory,interval_minutes=excluded.interval_minutes,
                daily_days=excluded.daily_days,weekly_weeks=excluded.weekly_weeks,
                monthly_months=excluded.monthly_months,updated_at=excluded.updated_at""",
                (self.identity["database_identity"], str(primary), str(secondary) if secondary else None,
                 interval_minutes, daily_days, weekly_weeks, monthly_months, stamp))
        return self.settings()

    @staticmethod
    def _test_writable(directory):
        probe = Path(directory) / (".cheema-backup-write-" + uuid.uuid4().hex)
        try:
            with open(probe, "xb") as output:
                output.write(b"ok")
                output.flush()
                os.fsync(output.fileno())
            probe.unlink()
        except OSError as error:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass
            raise BackupError("BACKUP_DESTINATION_UNAVAILABLE") from error

    def history(self, limit=100, *, verify_files=False):
        with closing(self._control()) as db:
            rows = db.execute("""SELECT backup_id,branch,environment,database_kind,schema_version,created_at,
                primary_path,secondary_path,bytes,sha256,integrity_status,foreign_key_violations,
                financial_reconciliation,retention_tags,protected,secondary_status,status,error_code,
                encrypted,encryption_key_id
                FROM backup_runs WHERE database_identity=? ORDER BY created_at DESC LIMIT ?""",
                (self.identity["database_identity"], min(max(int(limit), 1), 500))).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            if item["financial_reconciliation"]:
                item["financial_reconciliation"] = json.loads(item["financial_reconciliation"])
            item["retention_tags"] = json.loads(item["retention_tags"])
            item["protected"] = bool(item["protected"])
            result.append(item)
        if verify_files:
            for item in result:
                if item["status"] not in {"SUCCESS", "CORRUPTED", "UNVERIFIED"}:
                    continue
                try:
                    if not item["primary_path"]:
                        raise BackupError("BACKUP_NOT_FOUND")
                    manifest = validate_backup(item["primary_path"], self.identity, control_root=self.control_root)
                    if manifest.get("backup_id") != item["backup_id"] or manifest.get("sha256") != item["sha256"]:
                        raise BackupError("BACKUP_MANIFEST_INVALID")
                    item["integrity_status"] = "ok"
                    if item["status"] in {"CORRUPTED", "UNVERIFIED"}:
                        item["status"] = "SUCCESS"
                        item["error_code"] = None
                    primary_status = item["status"]
                except BackupError as error:
                    if error.code == "BACKUP_KEY_UNAVAILABLE":
                        primary_status = "UNVERIFIED"
                        item["integrity_status"] = "key_unavailable"
                    else:
                        primary_status = "CORRUPTED"
                        item["integrity_status"] = "missing" if error.code == "BACKUP_NOT_FOUND" else "corrupted"
                    item["status"] = primary_status
                    item["error_code"] = error.code
                if item["secondary_path"]:
                    try:
                        secondary_manifest = validate_backup(
                            item["secondary_path"], self.identity, control_root=self.control_root)
                        if secondary_manifest.get("backup_id") != item["backup_id"]:
                            raise BackupError("BACKUP_MANIFEST_INVALID")
                        item["secondary_status"] = "SUCCESS"
                    except BackupError:
                        item["secondary_status"] = "UNAVAILABLE" if not Path(item["secondary_path"]).is_file() else "CORRUPTED"
                with closing(self._control()) as db, db:
                    db.execute("""UPDATE backup_runs SET status=?,integrity_status=?,error_code=?,
                        secondary_status=? WHERE backup_id=?""",
                        (item["status"], item["integrity_status"], item["error_code"],
                         item["secondary_status"], item["backup_id"]))
        return result

    def status(self, now=None, *, verify_files=False):
        try:
            return self._status(now, verify_files=verify_files)
        except BackupError:
            raise
        except (sqlite3.Error, OSError) as error:
            raise BackupError("BACKUP_STATUS_UNAVAILABLE") from error

    def _status(self, now=None, *, verify_files=False):
        now = now or datetime.now(timezone.utc)
        settings = self.settings()
        history = self.history(verify_files=verify_files)
        successes = [item for item in history if item["status"] == "SUCCESS" and item["integrity_status"] == "ok"]
        failures = [item for item in history if item["status"] == "FAILED"]
        corrupted = [item for item in history if item["status"] == "CORRUPTED"]
        last = successes[0] if successes else None
        last_failure = failures[0] if failures else None
        last_time = datetime.fromisoformat(last["created_at"].replace("Z", "+00:00")) if last else None
        next_time = last_time + timedelta(minutes=settings["interval_minutes"]) if last_time else now
        free = None
        primary_available = False
        minimum_free_bytes = None
        try:
            destination = Path(settings["primary_directory"])
            if destination.is_dir():
                free = shutil.disk_usage(destination).free
                primary_available = True
            estimated = max(1, self.database_path.stat().st_size)
            minimum_free_bytes = estimated + max(1024 * 1024, estimated // 20)
        except OSError:
            pass
        secondary_configured = bool(settings["secondary_directory"])
        secondary_available = False
        if secondary_configured:
            try:
                secondary_available = Path(settings["secondary_directory"]).is_dir()
            except OSError:
                secondary_available = False
        secondary_backup_problem = bool(secondary_configured and (
            not secondary_available or any(item["secondary_status"] in {"UNAVAILABLE", "CORRUPTED", "FAILED"}
                                           for item in history if item["secondary_path"])))
        overdue = not last or now.astimezone(timezone.utc) >= next_time
        return {
            "database_identity": self.identity["database_identity"], "database_kind": self.identity["database_kind"],
            "branch": self.identity["branch"], "branch_codes": self.identity["branch_codes"],
            "environment": self.identity["environment"], "schema_version": self.identity["schema_version"],
            "encryption": self.encryption_status(),
            "destination": settings["primary_directory"], "secondary_destination": settings["secondary_directory"],
            "secondary_available": secondary_available if secondary_configured else None,
            "secondary_backup_problem": secondary_backup_problem,
            "primary_available": primary_available, "available_bytes": free,
            "minimum_required_bytes": minimum_free_bytes,
            "insufficient_storage": bool(free is not None and minimum_free_bytes is not None
                                         and free < minimum_free_bytes), "retention": {
                "daily_days": settings["daily_days"], "weekly_weeks": settings["weekly_weeks"],
                "monthly_months": settings["monthly_months"]},
            "interval_minutes": settings["interval_minutes"], "last_successful_backup": last,
            "last_failed_backup": last_failure, "next_scheduled_backup": _utc(next_time),
            "overdue": overdue, "latest_recovery_rehearsal": self._latest_rehearsal(),
            "latest_successful_rehearsal": self._latest_rehearsal("SUCCESS"),
            "corrupted_backups": corrupted, "backup_history": history,
        }

    def _record_run(self, values):
        with closing(self._control()) as db, db:
            db.execute("""INSERT INTO backup_runs(backup_id,database_identity,branch,environment,database_kind,
                schema_version,created_at,primary_path,secondary_path,bytes,sha256,integrity_status,
                foreign_key_violations,financial_reconciliation,retention_tags,protected,
                secondary_status,status,error_code,encrypted,encryption_key_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (values["backup_id"], self.identity["database_identity"], self.identity["branch"],
                 self.identity["environment"], self.identity["database_kind"], self.identity["schema_version"],
                 values["created_at"], values.get("primary_path"), values.get("secondary_path"), values.get("bytes"),
                 values.get("sha256"), values.get("integrity_status", "not_run"), values.get("foreign_key_violations"),
                 json.dumps(values.get("financial_reconciliation"), separators=(",", ":")),
                 json.dumps(values.get("retention_tags", [])), int(values.get("protected", False)),
                 values.get("secondary_status", "not_configured"), values["status"], values.get("error_code"),
                 int(values.get("encrypted", False)), values.get("encryption_key_id")))

    @contextmanager
    def _backup_operation(self):
        # A separate lock database keeps the cross-process gate independent
        # of backup history and settings writes. SQLite releases it on exit.
        identity = sha256(self.identity["database_identity"].encode()).hexdigest()
        lock_path = self.control_root / f"backup-{identity}.lock.sqlite3"
        with closing(sqlite3.connect(lock_path, timeout=0)) as gate:
            try:
                gate.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                    raise BackupError("BACKUP_IN_PROGRESS") from error
                raise BackupError("BACKUP_CONTROL_UNAVAILABLE") from error
            yield

    def create_backup(self, *, backup_class="manual", protected=True, now=None, migration_step=None):
        with self._backup_operation():
            return self._create_backup(backup_class=backup_class, protected=protected, now=now,
                                       migration_step=migration_step)

    def _create_backup(self, *, backup_class, protected, now, migration_step):
        stamp = _utc(now)
        backup_id = uuid.uuid4().hex
        settings = self.settings()
        directory = Path(settings["primary_directory"])
        safe = re.sub(r"[^a-zA-Z0-9_-]", "-", self.identity["database_identity"])[:16]
        final = directory / f"cheema_{self.identity['database_kind']}_{safe}_{stamp.replace(':','').replace('-','')}_{backup_id[:10]}.db.enc"
        encrypted_temp = final.with_name(final.name + ".partial")
        second_temp = None
        started = {"backup_id": backup_id, "created_at": stamp, "status": "FAILED",
                   "primary_path": str(final), "secondary_path": None, "backup_class": backup_class,
                   "protected": protected, "secondary_status": "not_configured", "encrypted": True}
        published = False
        try:
            if recovery_required(self.database_path):
                raise BackupError("RECOVERY_REQUIRED")
            key_id, key = self._active_key()
            started["encryption_key_id"] = key_id
            directory.mkdir(parents=True, exist_ok=True)
            estimated = max(1, self.database_path.stat().st_size)
            overhead = len(b"CHMABK02") + 12 + 16
            if shutil.disk_usage(directory).free < estimated + overhead + max(1024 * 1024, estimated // 20):
                raise BackupError("INSUFFICIENT_STORAGE")
            if final.exists() or _manifest_path(final).exists():
                raise BackupError("BACKUP_DESTINATION_EXISTS")
            with tempfile.TemporaryDirectory(prefix="cheema-backup-plain-") as work:
                plain = Path(work) / "snapshot.sqlite3"
                verified = Path(work) / "verified.sqlite3"
                _sqlite_backup(self.database_path, plain)
                if self.identity["database_kind"] == "central":
                    _stamp_central_identity(plain, self.identity)
                elif self.identity["database_identity"].startswith("legacy-"):
                    _stamp_legacy_identity(plain, self.identity)
                target_identity = database_identity(plain, control_root=self.control_root)
                if target_identity != self.identity:
                    raise BackupError("BACKUP_IDENTITY_MISMATCH")
                reconciliation = financial_reconciliation(plain, target_identity)
                integrity_fk = _verify_sqlite(plain)
                tags = _retention_tags(stamp) if backup_class == "scheduled" else []
                manifest = {
                    "format": BACKUP_FORMAT, "backup_id": backup_id, "created_at": stamp,
                    **{field: self.identity[field] for field in ("database_identity", "database_kind", "branch",
                                                                    "branch_codes", "environment", "schema_version",
                                                                    "application_id")},
                    "encrypted": True, "encryption_key_id": key_id,
                    "encryption": {"algorithm": "AES-256-GCM", "key_id": key_id},
                    "integrity_check": "ok", "foreign_key_violations": integrity_fk,
                    "financial_reconciliation": reconciliation,
                    "activity": _activity(plain, target_identity), "backup_class": backup_class,
                    "retention_tags": tags, "protected": bool(protected),
                    "migration_step": str(migration_step) if migration_step is not None else None,
                    "backup_policy": {
                        "interval_minutes": settings["interval_minutes"],
                        "daily_days": settings["daily_days"],
                        "weekly_weeks": settings["weekly_weeks"],
                        "monthly_months": settings["monthly_months"],
                    },
                    "recovery_profile": {
                        "database_identity": self.identity["database_identity"],
                        "database_kind": self.identity["database_kind"],
                        "branch": self.identity["branch"],
                        "branch_codes": self.identity["branch_codes"],
                        "environment": self.identity["environment"],
                        "schema_version": self.identity["schema_version"],
                        "application_id": self.identity["application_id"],
                        "backup_configuration": {
                            "interval_minutes": settings["interval_minutes"],
                            "daily_days": settings["daily_days"],
                            "weekly_weeks": settings["weekly_weeks"],
                            "monthly_months": settings["monthly_months"],
                            "secondary_destination_configured": bool(settings["secondary_directory"]),
                        },
                        "external_files_required": [],
                        "secret_configuration_must_be_reprovisioned": True,
                    },
                    "external_files": [],
                    "attachment_checksums": _attachment_checksums(plain),
                }
                cipher = encrypt_file(plain, encrypted_temp, key, _aad(manifest))
                manifest.update(file_size=cipher["file_size"], sha256=cipher["sha256"])
                try:
                    decrypt_file(encrypted_temp, verified, key, _aad(manifest))
                except EncryptionError as error:
                    raise BackupError(error.code) from error
                _verify_sqlite(verified)
                verified_identity = database_identity(verified, control_root=self.control_root)
                if verified_identity != self.identity:
                    raise BackupError("BACKUP_IDENTITY_MISMATCH")
                verified_financials = financial_reconciliation(verified, verified_identity)
                if verified_financials["available"] and not verified_financials["matches"]:
                    raise BackupError("FINANCIAL_RECONCILIATION_FAILED")
            os.replace(encrypted_temp, final)
            published = True
            _write_json_atomic(_manifest_path(final), manifest)
            validate_backup(final, self.identity, control_root=self.control_root)
            started.update(primary_path=str(final), bytes=manifest["file_size"], sha256=manifest["sha256"],
                           integrity_status="ok", encrypted=True, encryption_key_id=key_id,
                           foreign_key_violations=integrity_fk, financial_reconciliation=reconciliation,
                           retention_tags=tags, status="SUCCESS")
            secondary = settings["secondary_directory"]
            if secondary:
                second = Path(secondary) / final.name
                second_temp = second.with_name(second.name + "." + uuid.uuid4().hex + ".partial")
                second_manifest_temp = _manifest_path(second_temp)
                second_published = False
                started.update(secondary_path=str(second), secondary_status="FAILED")
                try:
                    secondary_path = Path(secondary)
                    if not secondary_path.is_dir():
                        raise BackupError("SECONDARY_DESTINATION_UNAVAILABLE")
                    if second.exists() or _manifest_path(second).exists():
                        raise BackupError("SECONDARY_DESTINATION_EXISTS")
                    with open(final, "rb") as source, open(second_temp, "xb") as target:
                        shutil.copyfileobj(source, target, 1024 * 1024)
                        target.flush()
                        os.fsync(target.fileno())
                    if _file_hash(second_temp) != manifest["sha256"]:
                        raise BackupError("SECONDARY_CHECKSUM_MISMATCH")
                    _write_json_atomic(second_manifest_temp, manifest)
                    validate_backup(second_temp, self.identity, control_root=self.control_root)
                    os.replace(second_temp, second)
                    second_published = True
                    os.replace(second_manifest_temp, _manifest_path(second))
                    started["secondary_status"] = "SUCCESS"
                except BackupError as error:
                    started["secondary_status"] = (
                        "UNAVAILABLE" if error.code == "SECONDARY_DESTINATION_UNAVAILABLE"
                        else "CORRUPTED" if error.code in {
                            "SECONDARY_CHECKSUM_MISMATCH", "ENCRYPTED_BACKUP_AUTHENTICATION_FAILED",
                            "INTEGRITY_CHECK_FAILED", "FOREIGN_KEY_CHECK_FAILED",
                        } else "FAILED"
                    )
                except OSError:
                    started["secondary_status"] = "FAILED"
                finally:
                    if second_published and started["secondary_status"] != "SUCCESS":
                        for item in (second, _manifest_path(second)):
                            try:
                                item.unlink(missing_ok=True)
                            except OSError:
                                pass
                    for leftover in (second_temp, second_manifest_temp):
                        try:
                            leftover.unlink(missing_ok=True)
                        except OSError:
                            pass
            self._record_run(started)
            published = False
            if backup_class == "scheduled":
                try:
                    self._apply_retention(settings)
                except (OSError, sqlite3.Error, BackupError):
                    started["retention_warning"] = "RETENTION_CLEANUP_FAILED"
                try:
                    self.history(verify_files=True)
                except (OSError, sqlite3.Error, BackupError):
                    started["verification_warning"] = "HISTORY_VERIFICATION_FAILED"
            return {**manifest, "path": str(final), "secondary_status": started["secondary_status"]}
        except EncryptionError as error:
            if published:
                for path in (final, _manifest_path(final)):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
            started["error_code"] = error.code
            self._record_run(started)
            raise BackupError(error.code) from error
        except BackupError as error:
            if published:
                for path in (final, _manifest_path(final)):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
            started["error_code"] = error.code
            self._record_run(started)
            raise
        except (OSError, sqlite3.Error) as error:
            if published:
                for path in (final, _manifest_path(final)):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
            started["error_code"] = "BACKUP_FAILED"
            self._record_run(started)
            raise BackupError("BACKUP_FAILED") from error
        finally:
            for path in (encrypted_temp,):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _apply_retention(self, settings, now=None):
        now = now or datetime.now(timezone.utc)
        history = self.history(500)
        candidates = [item for item in history if item["status"] == "SUCCESS" and not item["protected"]]
        remove = []
        for item in candidates:
            tags = item["retention_tags"]
            if not tags:
                continue
            created = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00"))
            keep = (("daily" in tags and created >= now - timedelta(days=settings["daily_days"]))
                    or ("weekly" in tags and created >= now - timedelta(weeks=settings["weekly_weeks"]))
                    or ("monthly" in tags and created >= now - timedelta(days=31 * settings["monthly_months"])))
            if not keep:
                remove.append(item)
        known_good = [item for item in history if item["status"] == "SUCCESS"
                      and item["integrity_status"] == "ok" and item["primary_path"]
                      and Path(item["primary_path"]).is_file()]
        good_remaining = len(known_good)
        if good_remaining <= 1:
            return []
        deleted = []
        for item in remove:
            if good_remaining <= 1:
                break
            paths = [item["primary_path"], item["secondary_path"]]
            manifest = None
            primary = Path(item["primary_path"]) if item["primary_path"] else None
            if primary and primary.is_file():
                try:
                    manifest = _load_manifest(primary)
                except BackupError:
                    continue
            if not manifest or manifest.get("backup_id") != item["backup_id"] or manifest.get("protected"):
                continue
            for raw in paths:
                if not raw:
                    continue
                candidate = Path(raw)
                try:
                    candidate_manifest = _load_manifest(candidate)
                    if candidate_manifest.get("backup_id") != item["backup_id"]:
                        continue
                    candidate.unlink()
                    _manifest_path(candidate).unlink(missing_ok=True)
                except (OSError, BackupError):
                    continue
            with closing(self._control()) as db, db:
                db.execute("UPDATE backup_runs SET status='RETAINED_OUT',primary_path=NULL,secondary_path=NULL WHERE backup_id=?",
                           (item["backup_id"],))
            good_remaining -= 1
            deleted.append(item["backup_id"])
        return deleted

    def rehearse_restore(self, backup_id):
        started = datetime.now(timezone.utc)
        start = monotonic()
        record = next((item for item in self.history(500) if item["backup_id"] == backup_id), None)
        status = "FAILED"
        code = None
        details = {}
        try:
            if not record or record["status"] != "SUCCESS" or not record["primary_path"]:
                raise BackupError("BACKUP_NOT_AVAILABLE")
            source = Path(record["primary_path"])
            manifest = validate_backup(source, self.identity, control_root=self.control_root)
            if record["schema_version"] is not None and record["schema_version"] != self.identity["schema_version"]:
                raise BackupError("UNSUPPORTED_SCHEMA_VERSION")
            with tempfile.TemporaryDirectory(prefix="cheema-restore-rehearsal-") as temp_dir:
                staged = Path(temp_dir) / "staged.db"
                _stage_backup(source, staged, manifest, control_root=self.control_root)
                staged_identity = database_identity(staged, control_root=self.control_root)
                if staged_identity != self.identity:
                    raise BackupError("RESTORE_TARGET_MISMATCH")
                reconciliation = financial_reconciliation(staged, staged_identity)
                if reconciliation["available"] and not reconciliation["matches"]:
                    raise BackupError("FINANCIAL_RECONCILIATION_FAILED")
                details = {
                    "integrity_check": "ok", "foreign_key_violations": _verify_sqlite(staged),
                    "financial_reconciliation": reconciliation,
                    "event_watermark": manifest.get("activity", {}).get("event_watermark"),
                    "estimated_data_loss": _data_loss_estimate(self.database_path, manifest),
                }
            status = "SUCCESS"
        except BackupError as error:
            code = error.code
        except (OSError, sqlite3.Error):
            code = "RECOVERY_REHEARSAL_FAILED"
        completed = datetime.now(timezone.utc)
        rehearsal_id = uuid.uuid4().hex
        with closing(self._control()) as db, db:
            db.execute("INSERT INTO recovery_rehearsals VALUES(?,?,?,?,?,?,?,?)",
                       (rehearsal_id, self.identity["database_identity"], backup_id, _utc(started),
                        _utc(completed), int((monotonic() - start) * 1000), status, code))
            self._audit(db, "RESTORE_REHEARSAL", backup_id, "owner", status, details)
        if status != "SUCCESS":
            raise BackupError(code or "RECOVERY_REHEARSAL_FAILED")
        return {"rehearsal_id": rehearsal_id, "status": status, "started_at": _utc(started),
                "completed_at": _utc(completed), "duration_ms": int((monotonic() - start) * 1000),
                "details": details}

    def restore_offline(self, backup_id, *, username, password, confirmation, central_database=None,
                        branch_databases=None):
        record = next((item for item in self.history(500) if item["backup_id"] == backup_id), None)
        details = {"database_identity": self.identity["database_identity"]}
        marker = recovery_marker_path(self.database_path)
        staged = None
        moved = []
        rollback_path = None
        try:
            if recovery_required(self.database_path):
                raise BackupError("RECOVERY_ALREADY_REQUIRED")
            if not record or record["status"] != "SUCCESS" or not record["primary_path"]:
                raise BackupError("BACKUP_NOT_AVAILABLE")
            backup = Path(record["primary_path"])
            manifest = validate_backup(backup, self.identity, control_root=self.control_root)
            expected_confirmation = f"RESTORE {backup_id} TO {self.identity['database_identity']}"
            if confirmation != expected_confirmation:
                raise BackupError("RESTORE_CONFIRMATION_MISMATCH")
            _verify_owner(self.database_path, self.identity["database_kind"], username, password)
            with tempfile.TemporaryDirectory(prefix="cheema-restore-reconcile-") as reconciliation_dir:
                reconciliation_source = Path(reconciliation_dir) / "backup.sqlite3"
                _stage_backup(backup, reconciliation_source, manifest, control_root=self.control_root)
                if self.identity["database_kind"] == "branch":
                    if not central_database:
                        raise BackupError("CENTRAL_RECONCILIATION_REQUIRED")
                    _reconcile_branch_events(reconciliation_source, central_database)
                elif not branch_databases:
                    raise BackupError("BRANCH_RECONCILIATION_REQUIRED")
                else:
                    _reconcile_central_events(reconciliation_source, branch_databases)
            estimated = _data_loss_estimate(self.database_path, manifest)
            details["estimated_data_loss"] = estimated
            safety = self.create_backup(backup_class="safety", protected=True)
            details["pre_restore_backup_id"] = safety["backup_id"]
            target_identity = database_identity(self.database_path, control_root=self.control_root)
            if target_identity != self.identity:
                raise BackupError("RESTORE_TARGET_CHANGED")
            with closing(sqlite3.connect(self.database_path, timeout=30)) as db:
                checkpoint = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if checkpoint and checkpoint[0] != 0:
                    raise BackupError("DATABASE_NOT_QUIESCENT")
            staged = self.database_path.with_name(
                f".{self.database_path.name}.{uuid.uuid4().hex}.restore-staging")
            _stage_backup(backup, staged, manifest, control_root=self.control_root)
            staged_identity = database_identity(staged, control_root=self.control_root)
            if staged_identity != self.identity:
                raise BackupError("RESTORE_TARGET_MISMATCH")
            reconciliation = financial_reconciliation(staged, staged_identity)
            if reconciliation["available"] and not reconciliation["matches"]:
                raise BackupError("FINANCIAL_RECONCILIATION_FAILED")

            marker_data = {"state": "restore_in_progress", "database_identity": self.identity["database_identity"],
                           "backup_id": backup_id, "created_at": _utc(), "reason": "RESTORE_PENDING_RECONCILIATION"}
            _write_json_atomic(marker, marker_data)
            rollback_path = self.database_path.with_name(
                f"{self.database_path.name}.pre-restore-{backup_id}.db")
            failed_restore_path = self.database_path.with_name(
                f"{self.database_path.name}.failed-restore-{backup_id}.db")
            if rollback_path.exists() or failed_restore_path.exists():
                raise BackupError("ROLLBACK_DESTINATION_EXISTS")
            try:
                os.replace(self.database_path, rollback_path)
                moved.append((rollback_path, self.database_path))
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(self.database_path) + suffix)
                    if sidecar.exists():
                        archived = Path(str(rollback_path) + suffix)
                        os.replace(sidecar, archived)
                        moved.append((archived, sidecar))
                os.replace(staged, self.database_path)
                staged = None
                _verify_sqlite(self.database_path)
                if database_identity(self.database_path, control_root=self.control_root) != self.identity:
                    raise BackupError("RESTORE_TARGET_MISMATCH")
                final_reconciliation = financial_reconciliation(self.database_path, self.identity)
                if final_reconciliation["available"] and not final_reconciliation["matches"]:
                    raise BackupError("FINANCIAL_RECONCILIATION_FAILED")
            except (OSError, sqlite3.Error, BackupError) as error:
                if self.database_path.exists() and moved:
                    os.replace(self.database_path, failed_restore_path)
                for source, destination in reversed(moved):
                    if source.exists():
                        os.replace(source, destination)
                if self.database_path.exists():
                    marker.unlink(missing_ok=True)
                if isinstance(error, BackupError):
                    raise
                raise BackupError("DATABASE_NOT_QUIESCENT") from error
            marker_data["state"] = "recovery_required"
            marker_data["reason"] = "SYNC_RECONCILIATION_REQUIRED"
            _write_json_atomic(marker, marker_data)
            details["rollback_database"] = str(rollback_path)
            details["recovery_required"] = True
            self._write_recovery_audit("RESTORE", backup_id, username, "SUCCESS", details)
            return {"status": "RESTORED_RECOVERY_REQUIRED", "backup_id": backup_id,
                    "database_identity": self.identity["database_identity"],
                    "estimated_data_loss": estimated, "rollback_database": str(rollback_path),
                    "recovery_marker": str(marker)}
        except BackupError as error:
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass
            details["error_code"] = error.code
            self._write_recovery_audit("RESTORE", backup_id, username or "unknown", "FAILED", details)
            raise
        except (OSError, sqlite3.Error) as error:
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass
            details["error_code"] = "RESTORE_FAILED"
            self._write_recovery_audit("RESTORE", backup_id, username or "unknown", "FAILED", details)
            raise BackupError("RESTORE_FAILED") from error

    def authorize_resume(self, *, username, password, central_database=None, branch_databases=None):
        marker = recovery_marker_path(self.database_path)
        if not marker.is_file():
            raise BackupError("RECOVERY_NOT_REQUIRED")
        _verify_owner(self.database_path, self.identity["database_kind"], username, password)
        details = {"database_identity": self.identity["database_identity"]}
        if self.identity["database_kind"] == "branch":
            if not central_database:
                raise BackupError("CENTRAL_RECONCILIATION_REQUIRED")
            result = _reconcile_branch_events(self.database_path, central_database)
        else:
            if not branch_databases:
                raise BackupError("BRANCH_RECONCILIATION_REQUIRED")
            result = _reconcile_central_events(
                self.database_path, branch_databases, control_root=self.control_root)
        details["synchronization_reconciliation"] = result
        with closing(self._control()) as db, db:
            self._audit(db, "RECOVERY_RESUME_AUTHORIZED", None, username, "SUCCESS", details)
        marker.unlink()
        return {"status": "NORMAL_OPERATIONS_AUTHORIZED", "database_identity": self.identity["database_identity"],
                "synchronization_reconciliation": result}

    def _write_recovery_audit(self, operation, backup_id, actor, result, details):
        with closing(self._control()) as db, db:
            self._audit(db, operation, backup_id, actor, result, details)

    def _latest_rehearsal(self, status=None):
        with closing(self._control()) as db:
            query = """SELECT backup_id,started_at,completed_at,duration_ms,status,error_code
                FROM recovery_rehearsals WHERE database_identity=?"""
            values = [self.identity["database_identity"]]
            if status:
                query += " AND status=?"
                values.append(status)
            query += " ORDER BY completed_at DESC LIMIT 1"
            row = db.execute(query, values).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _audit(db, operation, backup_id, actor, result, details):
        db.execute("INSERT INTO recovery_audit VALUES(?,?,?,?,?,?,?,?)",
                   (uuid.uuid4().hex, details.get("database_identity", ""), operation, backup_id, actor,
                    _utc(), result, json.dumps(details, separators=(",", ":"), default=str)))

    def scheduled_backup(self, now=None):
        now = now or datetime.now(timezone.utc)
        with self._backup_operation():
            status = self.status(now, verify_files=True)
            if not status["overdue"]:
                return {"due": False, "next_scheduled_backup": status["next_scheduled_backup"]}
            return {"due": True, "backup": self._create_backup(backup_class="scheduled",
                                                               protected=False, now=now, migration_step=None)}


def create_migration_backup(source_path, step):
    source_path = Path(source_path).resolve()
    manager = BackupManager(source_path)
    try:
        manager._active_key()
    except BackupError as error:
        if error.code != "BACKUP_ENCRYPTION_NOT_CONFIGURED":
            raise
        legacy_identity = "legacy-" + sha256(str(source_path).casefold().encode("utf-8")).hexdigest()[:32]
        with closing(manager._control()) as db:
            row = db.execute("""SELECT key_id FROM backup_encryption_keys
                WHERE database_identity=? AND recovery_key_confirmed=1 ORDER BY created_at DESC LIMIT 1""",
                (legacy_identity,)).fetchone()
        if not row:
            raise BackupError("BACKUP_ENCRYPTION_NOT_CONFIGURED") from error
        key = _read_local_key(manager.control_root, legacy_identity, row["key_id"])
        _write_local_key(manager.control_root, manager.identity["database_identity"], row["key_id"], key)
        with closing(manager._control()) as db, db:
            db.execute("INSERT INTO backup_encryption_keys VALUES(?,?,?,1)",
                       (manager.identity["database_identity"], row["key_id"], _utc()))
    try:
        result = manager.create_backup(backup_class="migration", protected=True, migration_step=step)
        return Path(result["path"])
    except BackupError as error:
        raise BackupError(error.code) from error


def recovery_marker_path(database_path):
    return Path(str(Path(database_path).resolve()) + ".recovery-required.json")


def recovery_required(database_path):
    return recovery_marker_path(database_path).exists()


def _portable_recovery_audit(control_root, identity, backup_id, actor, result, details):
    root = Path(control_root).resolve() if control_root else _control_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(root / "backup-control.sqlite3", timeout=30)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS recovery_audit(
                operation_id TEXT PRIMARY KEY,database_identity TEXT NOT NULL,operation TEXT NOT NULL,
                backup_id TEXT,actor TEXT NOT NULL,occurred_at TEXT NOT NULL,result TEXT NOT NULL,
                details TEXT NOT NULL)""")
            db.execute("INSERT INTO recovery_audit VALUES(?,?,?,?,?,?,?,?)",
                       (uuid.uuid4().hex, identity, "PORTABLE_RECOVERY", backup_id, actor,
                        _utc(), result, json.dumps(details, separators=(",", ":"), default=str)))
    except (OSError, sqlite3.Error) as error:
        raise BackupError("RECOVERY_AUDIT_FAILED") from error


def _data_loss_estimate(current_path, manifest):
    current = _activity(current_path, database_identity(current_path))
    restored = manifest.get("activity", {})
    current_watermark = current.get("event_watermark") or 0
    restored_watermark = restored.get("event_watermark") or 0
    latest = current.get("last_activity_at")
    restored_latest = restored.get("last_activity_at")
    seconds = None
    if latest and restored_latest:
        try:
            seconds = max(0, int((datetime.fromisoformat(latest.replace("Z", "+00:00"))
                                 - datetime.fromisoformat(restored_latest.replace("Z", "+00:00"))).total_seconds()))
        except (ValueError, TypeError):
            seconds = None
    return {"potentially_missing_events": max(0, current_watermark - restored_watermark),
            "latest_activity_gap_seconds": seconds, "current_watermark": current_watermark,
            "backup_watermark": restored_watermark, "estimate_is_lower_bound": True}


def recover_portable_backup(backup_path, target_path, *, recovery_key, expected_identity, expected_branch,
                            expected_environment, username, password, confirmation, control_root=None,
                            replace_corrupt=False, services_stopped=False, allow_legacy_plaintext=False):
    backup = Path(backup_path).resolve()
    target = Path(target_path).resolve()
    if not all(isinstance(value, str) and value for value in (
            expected_identity, expected_branch, expected_environment, username, password, confirmation)):
        raise BackupError("RECOVERY_CONFIGURATION_REQUIRED")
    manifest = _load_manifest(backup)
    if manifest.get("database_identity") != expected_identity \
            or manifest.get("branch") != expected_branch \
            or manifest.get("environment") != expected_environment:
        raise BackupError("RESTORE_TARGET_MISMATCH")
    if manifest.get("database_kind") not in {"branch", "central"}:
        raise BackupError("BACKUP_IDENTITY_MISMATCH")
    if manifest["database_kind"] == "branch" and expected_branch == "CENTRAL":
        raise BackupError("RESTORE_TARGET_MISMATCH")
    if manifest["database_kind"] == "central" and expected_branch != "CENTRAL":
        raise BackupError("RESTORE_TARGET_MISMATCH")
    if manifest.get("format") == LEGACY_BACKUP_FORMAT and not allow_legacy_plaintext:
        raise BackupError("LEGACY_PLAINTEXT_BACKUP_REQUIRES_CONFIRMATION")
    if manifest.get("external_files", []):
        raise BackupError("BACKUP_EXTERNAL_FILES_UNSUPPORTED")
    expected = {
        "database_identity": expected_identity, "database_kind": manifest["database_kind"],
        "branch": expected_branch, "environment": expected_environment,
    }
    key = None
    if manifest["format"] == BACKUP_FORMAT:
        try:
            key = parse_recovery_key(recovery_key)
        except EncryptionError as error:
            raise BackupError(error.code) from error
    elif recovery_key:
        raise BackupError("UNEXPECTED_RECOVERY_KEY_FOR_PLAINTEXT_BACKUP")
    validate_backup(backup, expected, control_root=control_root, recovery_key=recovery_key)
    if manifest["database_kind"] == "branch" and manifest.get("schema_version") != 23:
        raise BackupError("UNSUPPORTED_SCHEMA_VERSION")
    if confirmation != f"RECOVER {expected_identity} TO {target.name}":
        raise BackupError("RESTORE_CONFIRMATION_MISMATCH")

    target.parent.mkdir(parents=True, exist_ok=True)
    marker = recovery_marker_path(target)
    marker_data = None
    marker_created = False
    if marker.is_file():
        try:
            marker_data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise BackupError("RECOVERY_MARKER_INVALID") from error
        if marker_data.get("state") == "recovery_required":
            raise BackupError("RECOVERY_ALREADY_REQUIRED")
        if marker_data.get("state") != "portable_restore_in_progress" \
                or marker_data.get("database_identity") != expected_identity \
                or marker_data.get("backup_id") != manifest.get("backup_id"):
            raise BackupError("RECOVERY_MARKER_MISMATCH")

    quarantine = []
    target_created = False
    target_present = target.exists()
    if target_present:
        try:
            _verify_sqlite(target)
            current_identity = database_identity(target, control_root=control_root)
        except (BackupError, sqlite3.Error):
            current_identity = None
        if current_identity:
            if current_identity.get("database_identity") != expected_identity:
                raise BackupError("RESTORE_TARGET_MISMATCH")
            raise BackupError("TARGET_DATABASE_VALID_USE_OFFLINE_RESTORE")
        if not replace_corrupt:
            raise BackupError("CORRUPT_TARGET_REQUIRES_EXPLICIT_REPLACEMENT")
        if not services_stopped:
            raise BackupError("SERVICES_MUST_BE_STOPPED")

    with tempfile.TemporaryDirectory(prefix="cheema-portable-recovery-") as work:
        staged = Path(work) / "restored.sqlite3"
        try:
            if key is not None:
                try:
                    decrypt_file(backup, staged, key, _aad(manifest))
                except EncryptionError as error:
                    raise BackupError(error.code) from error
            else:
                shutil.copyfile(backup, staged)
            _verify_sqlite(staged)
            actual = database_identity(staged, control_root=control_root)
            if any(actual.get(field) != value for field, value in expected.items()):
                raise BackupError("RESTORE_TARGET_MISMATCH")
            reconciliation = financial_reconciliation(staged, actual)
            if reconciliation["available"] and not reconciliation["matches"]:
                raise BackupError("FINANCIAL_RECONCILIATION_FAILED")
            _verify_owner(staged, actual["database_kind"], username, password)
            if actual["database_kind"] == "branch" and actual["schema_version"] != 23:
                raise BackupError("UNSUPPORTED_SCHEMA_VERSION")

            if actual["database_kind"] == "branch" and "central_database" in manifest:
                raise BackupError("BACKUP_MANIFEST_INVALID")
            start_marker = {
                "state": "portable_restore_in_progress", "database_identity": expected_identity,
                "backup_id": manifest["backup_id"], "created_at": _utc(),
            }
            _write_json_atomic(marker, start_marker)
            marker_created = True
            if target_present:
                quarantine_base = target.with_name(
                    f"{target.name}.corrupt-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}")
                for original in (target, Path(str(target) + "-wal"), Path(str(target) + "-shm")):
                    if original.exists():
                        archived = Path(str(quarantine_base) + original.name[len(target.name):])
                        os.replace(original, archived)
                        quarantine.append((archived, original))
            if target.exists():
                raise BackupError("RECOVERY_TARGET_APPEARED")
            with open(staged, "rb") as source:
                with open(target, "xb") as destination:
                    target_created = True
                    shutil.copyfileobj(source, destination, 1024 * 1024)
                    destination.flush()
                    os.fsync(destination.fileno())
            _verify_sqlite(target)
            if database_identity(target, control_root=control_root) != actual:
                raise BackupError("RESTORE_TARGET_MISMATCH")

            manager = BackupManager(target, control_root=control_root)
            if key is not None:
                manager._import_recovery_key(manifest["encryption_key_id"], key)
            start_marker["state"] = "recovery_required"
            start_marker["reason"] = "SYNC_RECONCILIATION_REQUIRED"
            _write_json_atomic(marker, start_marker)
            manager._write_recovery_audit(
                "PORTABLE_RECOVERY", manifest["backup_id"], username, "SUCCESS",
                {"database_identity": expected_identity, "database_kind": actual["database_kind"],
                 "branch": expected_branch, "environment": expected_environment,
                 "backup_created_at": manifest["created_at"], "backup_activity": manifest.get("activity", {}),
                 "financial_reconciliation": reconciliation, "encrypted": key is not None,
                 "quarantined_files": [str(path) for path, _ in quarantine]},
            )
            return {
                "status": "RESTORED_RECOVERY_REQUIRED", "backup_id": manifest["backup_id"],
                "database_identity": expected_identity, "database_kind": actual["database_kind"],
                "branch": expected_branch, "environment": expected_environment,
                "target": str(target), "recovery_marker": str(marker),
                "financial_reconciliation": reconciliation,
                "backup_activity": manifest.get("activity", {}),
                "potential_data_loss_window": {
                    "backup_timestamp": manifest["created_at"],
                    "unsynchronized_activity_after_backup": "unknown until branch/central reconciliation",
                },
                "encryption": {"encrypted": key is not None,
                               "key_id": manifest.get("encryption_key_id")},
                "quarantined_files": [str(path) for path, _ in quarantine],
            }
        except (OSError, BackupError, sqlite3.Error) as error:
            try:
                if target_created and target.exists():
                    target.unlink()
                for archived, original in reversed(quarantine):
                    if archived.exists() and not original.exists():
                        os.replace(archived, original)
                if marker_created and (not quarantine or all(original.exists() for _, original in quarantine)):
                    marker.unlink(missing_ok=True)
            except OSError as rollback_error:
                raise BackupError("PORTABLE_RECOVERY_ROLLBACK_FAILED") from rollback_error
            code = error.code if isinstance(error, BackupError) else "PORTABLE_RECOVERY_FAILED"
            _portable_recovery_audit(
                control_root, expected_identity, manifest.get("backup_id"), username, "FAILED",
                {"error_code": code, "target": str(target), "backup_created_at": manifest.get("created_at")},
            )
            if isinstance(error, BackupError):
                raise
            raise BackupError("PORTABLE_RECOVERY_FAILED") from error


def _verify_owner(path, kind, username, password):
    if not isinstance(username, str) or not isinstance(password, str) or not username or not password:
        raise BackupError("OWNER_REAUTHENTICATION_FAILED")
    try:
        with closing(_connect(path)) as db:
            if kind == "branch":
                row = db.execute("""SELECT password_hash FROM employees
                    WHERE username=? AND role='OWNER' AND active=1""", (username,)).fetchone()
                from auth import verify_password
                valid = bool(row and verify_password(row["password_hash"], password))
            else:
                row = db.execute("SELECT password_hash FROM central_owner_accounts WHERE username=?",
                                 (username.lower(),)).fetchone()
                from argon2.exceptions import VerificationError
                from central_owner import OWNER_HASHER
                try:
                    valid = bool(row and OWNER_HASHER.verify(row["password_hash"], password))
                except (VerificationError, ValueError):
                    valid = False
    except BackupError:
        raise
    except (sqlite3.Error, OSError):
        valid = False
    if not valid:
        raise BackupError("OWNER_REAUTHENTICATION_FAILED")


def _reconcile_branch_events(branch_path, central_path):
    branch_identity = database_identity(branch_path)
    if branch_identity["database_kind"] != "branch":
        raise BackupError("BRANCH_DATABASE_REQUIRED")
    central_identity = database_identity(central_path)
    if central_identity["database_kind"] != "central" or central_identity["environment"] != branch_identity["environment"]:
        raise BackupError("CENTRAL_ENVIRONMENT_MISMATCH")
    reconciliation = financial_reconciliation(branch_path, branch_identity)
    if reconciliation["available"] and not reconciliation["matches"]:
        raise BackupError("FINANCIAL_RECONCILIATION_FAILED")
    from sync_protocol import fingerprint
    from sync_worker import wire_event

    with closing(_connect(branch_path)) as local, closing(_connect(central_path)) as central:
        device = central.execute("SELECT branch,installation_id,revoked_at FROM devices WHERE device_id=?",
                                 (branch_identity["device_id"],)).fetchone()
        if not device or device["branch"] != branch_identity["branch"] \
                or device["installation_id"] != branch_identity["database_identity"]:
            raise BackupError("CENTRAL_DEVICE_IDENTITY_MISMATCH")
        if device["revoked_at"]:
            raise BackupError("CENTRAL_DEVICE_REVOKED")
        local_rows = {row["sequence"]: row for row in local.execute("SELECT * FROM sync_outbox")}
        accepted = central.execute("""SELECT event_id,sequence,digest FROM accepted_events
            WHERE device_id=? ORDER BY sequence""", (branch_identity["device_id"],)).fetchall()
        accepted_sequences = set()
        for event in accepted:
            source = local_rows.get(event["sequence"])
            if source is None or source["event_id"] != event["event_id"] \
                    or fingerprint(wire_event(source)) != event["digest"]:
                raise BackupError("CENTRAL_AHEAD_OR_EVENT_DIVERGENCE")
            accepted_sequences.add(event["sequence"])
        maximum = max((event["sequence"] for event in accepted), default=0)
        local_maximum = max(local_rows, default=0)
        if maximum > local_maximum:
            raise BackupError("CENTRAL_AHEAD_OR_EVENT_DIVERGENCE")
        acknowledged = {row[0] for row in local.execute(
            "SELECT sequence FROM sync_delivery WHERE status='ACKNOWLEDGED'")}
        if any(sequence > maximum for sequence in acknowledged):
            raise BackupError("CENTRAL_BEHIND_ACKNOWLEDGED_EVENTS")
        return {"branch": branch_identity["branch"], "central_watermark": maximum,
                "local_watermark": local_maximum, "accepted_events_matched": len(accepted),
                "pending_events": sum(1 for sequence in local_rows if sequence > maximum)}


def _reconcile_central_events(central_path, branch_databases, *, control_root=None):
    central_identity = database_identity(central_path, control_root=control_root)
    if central_identity["database_kind"] != "central":
        raise BackupError("CENTRAL_DATABASE_REQUIRED")
    reconciliation = financial_reconciliation(central_path, central_identity)
    if reconciliation["available"] and not reconciliation["matches"]:
        raise BackupError("FINANCIAL_RECONCILIATION_FAILED")
    if not isinstance(branch_databases, dict) or set(branch_databases) != {"PF", "PWD", "GT"}:
        raise BackupError("ALL_BRANCH_DATABASES_REQUIRED")
    from sync_protocol import fingerprint
    from sync_worker import wire_event

    checked = {}
    with closing(_connect(central_path)) as central:
        for branch_code, path in branch_databases.items():
            identity = database_identity(path)
            if identity["database_kind"] != "branch" or identity["branch"] != branch_code \
                    or identity["environment"] != central_identity["environment"]:
                raise BackupError("BRANCH_IDENTITY_MISMATCH")
            device = central.execute("SELECT device_id,installation_id,revoked_at FROM devices WHERE branch=?",
                                     (branch_code,)).fetchone()
            if not device or device["installation_id"] != identity["database_identity"]:
                raise BackupError("CENTRAL_DEVICE_IDENTITY_MISMATCH")
            if device["revoked_at"]:
                raise BackupError("CENTRAL_DEVICE_REVOKED")
            with closing(_connect(path)) as local:
                local_rows = {row["sequence"]: row for row in local.execute("SELECT * FROM sync_outbox")}
                accepted = central.execute("""SELECT event_id,sequence,digest FROM accepted_events
                    WHERE device_id=? ORDER BY sequence""", (device["device_id"],)).fetchall()
                for event in accepted:
                    source = local_rows.get(event["sequence"])
                    if source is None or source["event_id"] != event["event_id"] \
                            or fingerprint(wire_event(source)) != event["digest"]:
                        raise BackupError("CENTRAL_AHEAD_OR_EVENT_DIVERGENCE")
                accepted_max = max((event["sequence"] for event in accepted), default=0)
                acknowledged = {row[0] for row in local.execute(
                    "SELECT sequence FROM sync_delivery WHERE status='ACKNOWLEDGED'")}
                if any(sequence > accepted_max for sequence in acknowledged):
                    raise BackupError("CENTRAL_BEHIND_ACKNOWLEDGED_EVENTS")
                checked[branch_code] = {"central_watermark": accepted_max,
                                        "local_watermark": max(local_rows, default=0),
                                        "accepted_events_matched": len(accepted)}
    return checked


def run_scheduled_backup(database_path):
    manager = BackupManager(database_path)
    return manager.scheduled_backup()


def _branch_arguments(values):
    result = {}
    for value in values or ():
        if "=" not in value:
            raise BackupError("INVALID_BRANCH_DATABASE_ARGUMENT")
        branch, path = value.split("=", 1)
        if branch not in {"PF", "PWD", "GT"} or branch in result or not path:
            raise BackupError("INVALID_BRANCH_DATABASE_ARGUMENT")
        result[branch] = Path(path).resolve()
    return result


def _cli():
    import argparse
    from getpass import getpass

    parser = argparse.ArgumentParser(description="Cheema Atta Chakki verified backup and recovery utility")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("backup", "scheduled", "status", "rehearse"):
        command = commands.add_parser(name)
        command.add_argument("--database", required=True)
        if name == "rehearse":
            command.add_argument("--backup-id", required=True)
    restore = commands.add_parser("restore")
    restore.add_argument("--database", required=True)
    restore.add_argument("--backup-id", required=True)
    restore.add_argument("--central-database")
    restore.add_argument("--branch-database", action="append", default=[], metavar="CODE=PATH")
    restore.add_argument("--apply", action="store_true")
    resume = commands.add_parser("authorize-resume")
    resume.add_argument("--database", required=True)
    resume.add_argument("--central-database")
    resume.add_argument("--branch-database", action="append", default=[], metavar="CODE=PATH")
    key_init = commands.add_parser("key-init")
    key_init.add_argument("--database", required=True)
    key_init.add_argument("--bootstrap-legacy", action="store_true")
    recovery = commands.add_parser("recover")
    recovery.add_argument("--backup", required=True)
    recovery.add_argument("--target", required=True)
    recovery.add_argument("--database-identity", required=True)
    recovery.add_argument("--branch", required=True)
    recovery.add_argument("--environment", choices=("original", "demo"), required=True)
    recovery.add_argument("--replace-corrupt", action="store_true")
    recovery.add_argument("--services-stopped", action="store_true")
    recovery.add_argument("--allow-legacy-plaintext", action="store_true")
    arguments = parser.parse_args()
    try:
        if arguments.command == "recover":
            username = input("Owner username: ").strip()
            password = getpass("Owner password from the selected backup (input hidden): ")
            manifest = _load_manifest(arguments.backup)
            recovery_key = None
            if manifest.get("format") == BACKUP_FORMAT:
                recovery_key = getpass("Offline backup recovery key (input hidden): ")
            phrase = f"RECOVER {arguments.database_identity} TO {Path(arguments.target).name}"
            if arguments.replace_corrupt and not arguments.services_stopped:
                raise BackupError("SERVICES_MUST_BE_STOPPED")
            print(f"Type exactly to confirm: {phrase}")
            confirmation = input("Confirmation: ")
            result = recover_portable_backup(
                arguments.backup, arguments.target, recovery_key=recovery_key,
                expected_identity=arguments.database_identity, expected_branch=arguments.branch,
                expected_environment=arguments.environment, username=username, password=password,
                confirmation=confirmation, replace_corrupt=arguments.replace_corrupt,
                services_stopped=arguments.services_stopped,
                allow_legacy_plaintext=arguments.allow_legacy_plaintext,
            )
            print(json.dumps(result, ensure_ascii=True, indent=2))
            return 0
        manager = BackupManager(arguments.database)
        if arguments.command == "status":
            print(json.dumps(manager.status(), ensure_ascii=True, indent=2))
            return 0
        if arguments.command == "key-init":
            if arguments.bootstrap_legacy:
                phrase = f"INITIALIZE BACKUP ENCRYPTION FOR {manager.identity['database_identity']}"
                print(f"Type exactly to confirm local recovery-key initialization: {phrase}")
                initialized = manager.bootstrap_encryption(input("Confirmation: "))
            else:
                username = input("Owner username: ").strip()
                password = getpass("Owner password (input hidden): ")
                initialized = manager.setup_encryption(username=username, password=password)
            print("Store this recovery key in the owner's secure password vault or other approved offline location.")
            print(f"Recovery key (shown once): {initialized['recovery_key']}")
            confirmation_key = getpass("Re-enter the saved recovery key to confirm (input hidden): ")
            status = manager.confirm_recovery_key(confirmation_key)
            print(json.dumps({"key_id": initialized["key_id"], "encryption": status}, indent=2))
            return 0
        if arguments.command == "backup":
            result = manager.create_backup()
        elif arguments.command == "scheduled":
            result = manager.scheduled_backup()
        elif arguments.command == "rehearse":
            result = manager.rehearse_restore(arguments.backup_id)
        elif arguments.command == "restore":
            if not arguments.apply:
                result = manager.rehearse_restore(arguments.backup_id)
                print(json.dumps(result, ensure_ascii=True, indent=2))
                print("Restore is rehearsal-only. Repeat with --apply for the offline restore workflow.")
                return 0
            username = input("Owner username: ").strip()
            password = getpass("Owner password (input hidden): ")
            phrase = f"RESTORE {arguments.backup_id} TO {manager.identity['database_identity']}"
            print(f"Type exactly to confirm: {phrase}")
            confirmation = input("Confirmation: ")
            result = manager.restore_offline(arguments.backup_id, username=username, password=password,
                                             confirmation=confirmation,
                                             central_database=arguments.central_database,
                                             branch_databases=_branch_arguments(arguments.branch_database))
        else:
            username = input("Owner username: ").strip()
            password = getpass("Owner password (input hidden): ")
            result = manager.authorize_resume(username=username, password=password,
                                              central_database=arguments.central_database,
                                              branch_databases=_branch_arguments(arguments.branch_database))
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except BackupError as error:
        print(f"Backup/recovery operation failed: {error.code}")
        return 2
    except (OSError, sqlite3.Error):
        print("Backup/recovery operation failed: LOCAL_IO_ERROR")
        return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
