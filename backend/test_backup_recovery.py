import json
import backup_manager
from hashlib import sha256
import shutil
import sqlite3
import asyncio
import os
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from backup_manager import (BackupError, BackupManager, _reconcile_branch_events,
                            _reconcile_central_events, _stage_backup, recover_portable_backup,
                            recovery_required, validate_backup)
from backup_encryption import EncryptionError, encrypt_file, protect_user_key
from backup_routes import register_backup_routes
from central_owner import OWNER_HASHER
from central_sync import create_app
from sync_protocol import BRANCHES, fingerprint
from test_central_sync import branch_fixture
from test_products import TEST_PASSWORD
from sync_worker import wire_event


async def asgi_request(app, method, path, body=None, headers=()):
    messages = []
    sent = False
    request_headers = list(headers)
    if body is not None and not any(name.lower() == b"content-type" for name, _ in request_headers):
        request_headers.append((b"content-type", b"application/json"))

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": json.dumps(body).encode() if body is not None else b"",
                "more_body": False}

    async def send(message):
        messages.append(message)

    await app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
               "http_version": "1.1", "method": method, "scheme": "http", "path": path,
               "raw_path": path.encode(), "query_string": b"", "root_path": "",
               "headers": request_headers, "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 80),
               "state": {}}, receive, send)
    body = b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body")
    start = next(item for item in messages if item["type"] == "http.response.start")
    return start["status"], json.loads(body), dict(start["headers"])


class BackupRecoveryTests(unittest.TestCase):
    @staticmethod
    def configure_encryption(manager, username="test.owner"):
        key = manager.setup_encryption(username=username, password=TEST_PASSWORD)
        manager.confirm_recovery_key(key["recovery_key"])
        return key["recovery_key"]

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.branch = self.root / "pf-demo.db"
        branch_fixture(self.branch, "PF")
        self.manager = BackupManager(self.branch, control_root=self.root / "control",
                                     primary_directory=self.root / "backups")
        self.recovery_key = self.configure_encryption(self.manager)

    def tearDown(self):
        self.temp.cleanup()

    def make_central(self, path=None):
        path = path or self.root / "central-demo.db"
        self.central_app = create_app(path, "demo", "fixture-central-admin-token-long-enough-123456",
                                      ["http://localhost:5173"])
        return path

    @staticmethod
    def add_device(central, branch_path):
        with closing(sqlite3.connect(branch_path)) as local:
            identity = local.execute(
                "SELECT installation_id,device_id,branch_id FROM sync_installation WHERE singleton=1"
            ).fetchone()
            branch = local.execute("SELECT branch_code FROM branches WHERE id=?", (identity[2],)).fetchone()[0]
        with closing(sqlite3.connect(central)) as db, db:
            db.execute("INSERT INTO devices(device_id,branch,installation_id,token_hash,registered_at) VALUES(?,?,?,?,?)",
                       (identity[1], branch, identity[0], "0" * 64, "2026-01-01T00:00:00Z"))

    def test_online_backup_manifest_and_restore_rehearsal(self):
        backup = self.manager.create_backup()
        self.assertEqual(backup["integrity_check"], "ok")
        self.assertEqual(backup["foreign_key_violations"], 0)
        self.assertTrue(backup["financial_reconciliation"]["matches"])
        manifest = validate_backup(backup["path"], self.manager.identity,
                                   control_root=self.manager.control_root)
        self.assertEqual(manifest["sha256"], backup["sha256"])
        rehearsal = self.manager.rehearse_restore(backup["backup_id"])
        self.assertEqual(rehearsal["status"], "SUCCESS")
        self.assertEqual(rehearsal["details"]["integrity_check"], "ok")
        self.assertEqual(rehearsal["details"]["foreign_key_violations"], 0)
        health = self.manager.status()
        self.assertEqual(health["latest_successful_rehearsal"]["status"], "SUCCESS")
        self.assertFalse(recovery_required(self.branch))

    def test_authenticated_encryption_wrong_key_corruption_and_interruption(self):
        backup = self.manager.create_backup()
        manifest_path = Path(backup["path"] + ".manifest.json")
        manifest_text = manifest_path.read_text(encoding="utf-8")
        self.assertNotIn(self.recovery_key, manifest_text)
        self.assertTrue(backup["path"].endswith(".db.enc"))
        with self.assertRaisesRegex(BackupError, "ENCRYPTED_BACKUP_AUTHENTICATION_FAILED"):
            validate_backup(backup["path"], control_root=self.manager.control_root,
                            recovery_key="0" * 64)

        encrypted = bytearray(Path(backup["path"]).read_bytes())
        encrypted[-1] ^= 0x01
        Path(backup["path"]).write_bytes(encrypted)
        manifest = json.loads(manifest_text)
        manifest["file_size"] = len(encrypted)
        manifest["sha256"] = sha256(encrypted).hexdigest()
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(BackupError, "ENCRYPTED_BACKUP_AUTHENTICATION_FAILED"):
            validate_backup(backup["path"], control_root=self.manager.control_root)

        source = self.root / "source.sqlite3"
        destination = self.root / "interrupted.db.enc"
        source.write_bytes(b"fixture database bytes")
        with patch("backup_encryption.os.fsync", side_effect=OSError("interrupted write")):
            with self.assertRaisesRegex(EncryptionError, "ENCRYPTED_BACKUP_WRITE_FAILED"):
                encrypt_file(source, destination, bytes.fromhex(self.recovery_key), b"test associated data")
        self.assertFalse(destination.exists())

    def test_key_storage_supports_long_paths_and_reads_existing_dpapi_keys(self):
        identity = self.manager.identity["database_identity"]
        key_id = uuid4().hex
        key = bytes(range(32))
        legacy_path = (self.root / "legacy-control" / "backup-encryption" /
                       sha256(identity.encode("utf-8")).hexdigest() / f"{key_id}.dpapi")
        legacy_path.parent.mkdir(parents=True)
        legacy_path.write_bytes(protect_user_key(key, backup_manager._key_entropy(identity, key_id)))
        self.assertEqual(backup_manager._read_local_key(
            self.root / "legacy-control", identity, key_id), key)

        control_root = self.root / ("long-control-" + "x" * 70)
        manager = BackupManager(self.branch, control_root=control_root,
                                primary_directory=self.root / "long-path-backups")
        self.configure_encryption(manager)
        self.assertTrue(manager.encryption_status()["ready"])

    def test_attachment_blobs_are_hashed_and_restored(self):
        with closing(sqlite3.connect(self.branch)) as db, db:
            account_id = db.execute("SELECT id FROM receiving_accounts ORDER BY id LIMIT 1").fetchone()[0]
            owner_id = db.execute("SELECT id FROM employees WHERE username='test.owner'").fetchone()[0]
            db.execute("""INSERT INTO closing_statements(branch_id,account_id,day,actor_id,reference,actual,
                expected,last_entry,reason,mime,attachment)
                VALUES(1,?,'2026-01-01',?,'TEST-ATTACHMENT',1,'{}',0,'Isolated backup fixture',
                'application/pdf',?)""", (account_id, owner_id, b"isolated attachment content"))
        backup = self.manager.create_backup()
        self.assertEqual(len(backup["attachment_checksums"]), 1)
        with TemporaryDirectory() as temp:
            staged = Path(temp) / "restored.sqlite3"
            manifest = validate_backup(backup["path"], control_root=self.manager.control_root)
            _stage_backup(backup["path"], staged, manifest, control_root=self.manager.control_root)
            with closing(sqlite3.connect(staged)) as db:
                body = db.execute("SELECT attachment FROM closing_statements").fetchone()[0]
        self.assertEqual(body, b"isolated attachment content")

    def test_portable_recovery_supports_missing_and_explicitly_corrupt_targets(self):
        central = self.make_central()
        self.add_device(central, self.branch)
        backup = self.manager.create_backup()
        identity = self.manager.identity
        missing_target = self.root / "replacement" / "store.db"
        recovered_control = self.root / "replacement-control"
        result = recover_portable_backup(
            backup["path"], missing_target, recovery_key=self.recovery_key,
            expected_identity=identity["database_identity"], expected_branch="PF",
            expected_environment="demo", username="test.owner", password=TEST_PASSWORD,
            confirmation=f"RECOVER {identity['database_identity']} TO {missing_target.name}",
            control_root=recovered_control,
        )
        self.assertEqual(result["status"], "RESTORED_RECOVERY_REQUIRED")
        self.assertTrue(recovery_required(missing_target))
        recovered_manager = BackupManager(missing_target, control_root=recovered_control)
        self.assertTrue(recovered_manager.encryption_status()["ready"])
        with self.assertRaisesRegex(BackupError, "RECOVERY_REQUIRED"):
            recovered_manager.create_backup()
        resumed = recovered_manager.authorize_resume(
            username="test.owner", password=TEST_PASSWORD, central_database=central)
        self.assertEqual(resumed["status"], "NORMAL_OPERATIONS_AUTHORIZED")
        self.assertFalse(recovery_required(missing_target))

        damaged_target = self.root / "damaged" / "store.db"
        damaged_target.parent.mkdir()
        damaged_target.write_bytes(b"preserve corrupt original media")
        confirmation = f"RECOVER {identity['database_identity']} TO {damaged_target.name}"
        with self.assertRaisesRegex(BackupError, "CORRUPT_TARGET_REQUIRES_EXPLICIT_REPLACEMENT"):
            recover_portable_backup(
                backup["path"], damaged_target, recovery_key=self.recovery_key,
                expected_identity=identity["database_identity"], expected_branch="PF",
                expected_environment="demo", username="test.owner", password=TEST_PASSWORD,
                confirmation=confirmation, control_root=self.root / "damaged-control",
            )
        self.assertEqual(damaged_target.read_bytes(), b"preserve corrupt original media")
        with self.assertRaisesRegex(BackupError, "SERVICES_MUST_BE_STOPPED"):
            recover_portable_backup(
                backup["path"], damaged_target, recovery_key=self.recovery_key,
                expected_identity=identity["database_identity"], expected_branch="PF",
                expected_environment="demo", username="test.owner", password=TEST_PASSWORD,
                confirmation=confirmation, control_root=self.root / "damaged-control",
                replace_corrupt=True,
            )
        recovered = recover_portable_backup(
            backup["path"], damaged_target, recovery_key=self.recovery_key,
            expected_identity=identity["database_identity"], expected_branch="PF",
            expected_environment="demo", username="test.owner", password=TEST_PASSWORD,
            confirmation=confirmation, control_root=self.root / "damaged-control",
            replace_corrupt=True, services_stopped=True,
        )
        self.assertTrue(Path(recovered["quarantined_files"][0]).is_file())
        self.assertEqual(Path(recovered["quarantined_files"][0]).read_bytes(),
                         b"preserve corrupt original media")
        self.assertTrue(recovery_required(damaged_target))

    def test_portable_recovery_rejects_wrong_branch_and_demo_original_mismatch(self):
        backup = self.manager.create_backup()
        target = self.root / "wrong-branch.db"
        confirmation = f"RECOVER {self.manager.identity['database_identity']} TO {target.name}"
        with self.assertRaisesRegex(BackupError, "RESTORE_TARGET_MISMATCH"):
            recover_portable_backup(
                backup["path"], target, recovery_key=self.recovery_key,
                expected_identity=self.manager.identity["database_identity"], expected_branch="PWD",
                expected_environment="demo", username="test.owner", password=TEST_PASSWORD,
                confirmation=confirmation, control_root=self.root / "wrong-control",
            )
        with self.assertRaisesRegex(BackupError, "RESTORE_TARGET_MISMATCH"):
            recover_portable_backup(
                backup["path"], target, recovery_key=self.recovery_key,
                expected_identity=self.manager.identity["database_identity"], expected_branch="PF",
                expected_environment="original", username="test.owner", password=TEST_PASSWORD,
                confirmation=confirmation, control_root=self.root / "wrong-control",
            )
        self.assertFalse(target.exists())

    def test_secondary_destination_failures_keep_verified_primary(self):
        for failure, expected_status in (
                ("read_only", "FAILED"), ("interrupted", "FAILED"),
                ("corrupted", "CORRUPTED"), ("unavailable_during_backup", "UNAVAILABLE")):
            with self.subTest(failure=failure):
                secondary = self.root / f"secondary-{failure}"
                secondary.mkdir()
                manager = BackupManager(
                    self.branch, control_root=self.root / f"secondary-control-{failure}",
                    primary_directory=self.root / f"primary-{failure}",
                    secondary_directory=secondary,
                )
                self.configure_encryption(manager)
                if failure == "read_only":
                    real_open = open

                    def denied_open(path, *args, **kwargs):
                        if str(path).startswith(str(secondary)):
                            raise PermissionError("fixture read-only destination")
                        return real_open(path, *args, **kwargs)

                    with patch("builtins.open", side_effect=denied_open):
                        backup = manager.create_backup()
                elif failure == "interrupted":
                    with patch("backup_manager.shutil.copyfileobj", side_effect=OSError("fixture interruption")):
                        backup = manager.create_backup()
                elif failure == "corrupted":
                    verify = backup_manager.validate_backup

                    def corrupted_secondary(path, *args, **kwargs):
                        if str(path).startswith(str(secondary)) and str(path).endswith(".partial"):
                            raise BackupError("ENCRYPTED_BACKUP_AUTHENTICATION_FAILED")
                        return verify(path, *args, **kwargs)

                    with patch("backup_manager.validate_backup", side_effect=corrupted_secondary):
                        backup = manager.create_backup()
                else:
                    original_is_dir = Path.is_dir

                    def unavailable(path):
                        if path == secondary:
                            return False
                        return original_is_dir(path)

                    with patch.object(Path, "is_dir", unavailable):
                        backup = manager.create_backup()
                self.assertEqual(backup["secondary_status"], expected_status)
                self.assertTrue(Path(backup["path"]).is_file())
                self.assertEqual(validate_backup(
                    backup["path"], control_root=manager.control_root)["integrity_check"], "ok")

    def test_backup_status_warns_when_storage_cannot_fit_a_verified_copy(self):
        destination = Path(self.manager.settings()["primary_directory"])
        destination.mkdir(parents=True)
        usage = shutil._ntuple_diskusage(1024, 1024, 0)
        with patch("backup_manager.shutil.disk_usage", return_value=usage):
            status = self.manager.status()
        self.assertTrue(status["primary_available"])
        self.assertTrue(status["insufficient_storage"])

    def test_scheduled_backup_runs_when_due_and_skips_until_next_interval(self):
        now = datetime.now(timezone.utc)
        first = self.manager.scheduled_backup(now=now)
        self.assertTrue(first["due"])
        self.assertEqual(first["backup"]["integrity_check"], "ok")
        later = self.manager.scheduled_backup(now=now + timedelta(minutes=30))
        self.assertFalse(later["due"])

    def test_manual_and_scheduled_backup_share_a_cross_connection_gate(self):
        with self.manager._backup_operation():
            for attempt in (self.manager.create_backup, self.manager.scheduled_backup):
                with self.assertRaisesRegex(BackupError, "BACKUP_IN_PROGRESS"):
                    attempt()
        self.assertTrue(self.manager.scheduled_backup()["due"])
        self.assertFalse(self.manager.scheduled_backup()["due"])

    def test_scheduled_cli_runs_headlessly_against_isolated_database(self):
        environment = os.environ.copy()
        environment["UTILITY_BACKUP_CONTROL_DIR"] = str(self.manager.control_root)
        environment["UTILITY_BACKUP_DIRECTORY"] = str(self.root / "backups")
        result = subprocess.run(
            [sys.executable, "-B", "backup_manager.py", "scheduled", "--database", str(self.branch)],
            cwd=Path(__file__).parent, env=environment, capture_output=True, text=True, timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        output = json.loads(result.stdout)
        self.assertTrue(output["due"])
        self.assertEqual(output["backup"]["integrity_check"], "ok")

    def test_online_snapshot_excludes_uncommitted_wal_changes(self):
        with closing(sqlite3.connect(self.branch)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE backup_activity_probe(id INTEGER PRIMARY KEY)")
            writer.execute("INSERT INTO backup_activity_probe VALUES(1)")
            writer.commit()
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("INSERT INTO backup_activity_probe VALUES(2)")
            backup = self.manager.create_backup()
            with TemporaryDirectory() as temp:
                manifest = validate_backup(backup["path"], control_root=self.manager.control_root)
                staged = Path(temp) / "snapshot.sqlite3"
                _stage_backup(backup["path"], staged, manifest, control_root=self.manager.control_root)
                with closing(sqlite3.connect(staged)) as snapshot:
                    self.assertEqual(snapshot.execute("SELECT id FROM backup_activity_probe ORDER BY id").fetchall(),
                                     [(1,)])
            writer.commit()
            self.assertEqual(writer.execute("SELECT count(*) FROM backup_activity_probe").fetchone()[0], 2)

    def test_checksum_and_manifest_identity_mismatch_are_rejected(self):
        backup = self.manager.create_backup()
        with open(backup["path"], "ab") as output:
            output.write(b"damage")
        with self.assertRaisesRegex(BackupError, "BACKUP_CHECKSUM_MISMATCH"):
            validate_backup(backup["path"], control_root=self.manager.control_root)

        pwd_path = self.root / "pwd-demo.db"
        branch_fixture(pwd_path, "PWD")
        pwd_manager = BackupManager(pwd_path, control_root=self.root / "pwd-control",
                                    primary_directory=self.root / "pwd-backups")
        self.configure_encryption(pwd_manager)
        pwd_backup = pwd_manager.create_backup()
        with self.assertRaisesRegex(BackupError, "RESTORE_TARGET_MISMATCH"):
            validate_backup(pwd_backup["path"], self.manager.identity, control_root=pwd_manager.control_root)

        original_path = self.root / "pf-original.db"
        branch_fixture(original_path, "PF")
        with closing(sqlite3.connect(original_path)) as db, db:
            db.execute("DROP TRIGGER sync_installation_identity")
            db.execute("UPDATE sync_installation SET demo=0 WHERE singleton=1")
        original_manager = BackupManager(original_path, control_root=self.root / "original-control",
                                         primary_directory=self.root / "original-backups")
        self.configure_encryption(original_manager)
        original_backup = original_manager.create_backup()
        with self.assertRaisesRegex(BackupError, "RESTORE_TARGET_MISMATCH"):
            validate_backup(original_backup["path"], self.manager.identity,
                            control_root=original_manager.control_root)

    def test_unsupported_schema_and_corrupt_database_are_rejected(self):
        backup = self.manager.create_backup()
        manifest_path = Path(backup["path"] + ".manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["schema_version"] = 999
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(BackupError, "ENCRYPTED_BACKUP_AUTHENTICATION_FAILED"):
            validate_backup(backup["path"], control_root=self.manager.control_root)

        corrupt = self.root / "corrupt.db"
        corrupt.write_bytes(b"not sqlite")
        corrupt_manifest = json.loads(Path(backup["path"] + ".manifest.json").read_text(encoding="utf-8"))
        corrupt_manifest["file_size"] = corrupt.stat().st_size
        corrupt_manifest["sha256"] = sha256(corrupt.read_bytes()).hexdigest()
        Path(str(corrupt) + ".manifest.json").write_text(json.dumps(corrupt_manifest), encoding="utf-8")
        with self.assertRaisesRegex(BackupError, "ENCRYPTED_BACKUP_CORRUPTED"):
            validate_backup(corrupt, control_root=self.manager.control_root)

    def test_storage_failure_is_reported_and_previous_backup_is_preserved(self):
        first = self.manager.create_backup()
        before = Path(first["path"]).read_bytes()
        usage = shutil._ntuple_diskusage(1024, 1024, 0)
        with patch("backup_manager.shutil.disk_usage", return_value=usage):
            with self.assertRaisesRegex(BackupError, "INSUFFICIENT_STORAGE"):
                self.manager.create_backup()
        self.assertEqual(Path(first["path"]).read_bytes(), before)
        history = self.manager.history()
        self.assertEqual([row["status"] for row in history[:2]], ["FAILED", "SUCCESS"])
        self.assertFalse(list(Path(first["path"]).parent.glob("*.partial")))

    def test_missing_secondary_preserves_verified_primary(self):
        missing = self.root / "unmounted-drive" / "backups"
        manager = BackupManager(self.branch, control_root=self.root / "control-secondary",
                                primary_directory=self.root / "primary", secondary_directory=missing)
        self.configure_encryption(manager)
        backup = manager.create_backup()
        self.assertEqual(backup["secondary_status"], "UNAVAILABLE")
        self.assertTrue(Path(backup["path"]).is_file())
        self.assertEqual(validate_backup(backup["path"], control_root=manager.control_root)["integrity_check"], "ok")

    def test_retention_removes_only_managed_expired_copy_and_keeps_good_copy(self):
        now = datetime.now(timezone.utc)
        old = now - timedelta(days=100)
        while old.weekday() == 6 or old.day == 1:
            old -= timedelta(days=1)
        old_backup = self.manager.create_backup(backup_class="scheduled", protected=False, now=old)
        protected = self.manager.create_backup(backup_class="manual", protected=True)
        unrelated = Path(self.manager.settings()["primary_directory"]) / "notes.txt"
        unrelated.write_text("keep", encoding="utf-8")
        current = self.manager.create_backup(backup_class="scheduled", protected=False, now=now)
        self.assertFalse(Path(old_backup["path"]).exists())
        self.assertFalse(Path(old_backup["path"] + ".manifest.json").exists())
        self.assertTrue(Path(protected["path"]).is_file())
        self.assertTrue(Path(current["path"]).is_file())
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")

    def test_branch_restore_requires_matching_central_history_and_resume_authorization(self):
        central = self.make_central()
        self.add_device(central, self.branch)
        backup = self.manager.create_backup()
        with self.assertRaisesRegex(BackupError, "OWNER_REAUTHENTICATION_FAILED"):
            self.manager.restore_offline(
                backup["backup_id"], username="test.owner", password="wrong-password",
                confirmation=f"RESTORE {backup['backup_id']} TO {self.manager.identity['database_identity']}",
                central_database=central,
            )
        self.assertFalse(recovery_required(self.branch))
        result = self.manager.restore_offline(
            backup["backup_id"], username="test.owner", password=TEST_PASSWORD,
            confirmation=f"RESTORE {backup['backup_id']} TO {self.manager.identity['database_identity']}",
            central_database=central,
        )
        self.assertEqual(result["status"], "RESTORED_RECOVERY_REQUIRED")
        self.assertTrue(recovery_required(self.branch))
        resumed = self.manager.authorize_resume(username="test.owner", password=TEST_PASSWORD,
                                                central_database=central)
        self.assertEqual(resumed["status"], "NORMAL_OPERATIONS_AUTHORIZED")
        self.assertFalse(recovery_required(self.branch))

    def test_branch_restore_refuses_central_ahead_of_restored_outbox(self):
        central = self.make_central()
        self.add_device(central, self.branch)
        backup = self.manager.create_backup()
        with closing(sqlite3.connect(central)) as db, db:
            db.execute("""INSERT INTO accepted_events(event_id,branch,device_id,sequence,digest,body,accepted_at)
                SELECT 'a' || printf('%031d',1),branch,device_id,1,?, '{}','2026-01-01T00:00:00Z'
                FROM devices WHERE branch='PF'""", ("0" * 64,))
        original = self.branch.read_bytes()
        with self.assertRaisesRegex(BackupError, "CENTRAL_AHEAD_OR_EVENT_DIVERGENCE"):
            self.manager.restore_offline(
                backup["backup_id"], username="test.owner", password=TEST_PASSWORD,
                confirmation=f"RESTORE {backup['backup_id']} TO {self.manager.identity['database_identity']}",
                central_database=central,
            )
        self.assertEqual(self.branch.read_bytes(), original)
        self.assertFalse(recovery_required(self.branch))

    def test_interrupted_restore_rolls_back_without_leaving_recovery_gate(self):
        central = self.make_central()
        self.add_device(central, self.branch)
        backup = self.manager.create_backup()
        with closing(sqlite3.connect(self.branch)) as db, db:
            before = db.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        replace = __import__("os").replace

        def fail_staged_replacement(source, destination):
            if str(source).endswith(".restore-staging"):
                raise OSError("simulated interrupted restore")
            return replace(source, destination)

        with patch("backup_manager.os.replace", side_effect=fail_staged_replacement):
            with self.assertRaisesRegex(BackupError, "DATABASE_NOT_QUIESCENT"):
                self.manager.restore_offline(
                    backup["backup_id"], username="test.owner", password=TEST_PASSWORD,
                    confirmation=f"RESTORE {backup['backup_id']} TO {self.manager.identity['database_identity']}",
                    central_database=central,
                )
        self.assertFalse(recovery_required(self.branch))
        with closing(sqlite3.connect(self.branch)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM products").fetchone()[0], before)
        self.assertEqual(validate_backup(backup["path"], control_root=self.manager.control_root)["integrity_check"], "ok")

    def test_outbox_pending_and_lost_acknowledgement_are_idempotently_reconciled(self):
        central = self.make_central()
        self.add_device(central, self.branch)
        with closing(sqlite3.connect(self.branch)) as local, local:
            local.row_factory = sqlite3.Row
            installation = local.execute("SELECT installation_id,device_id,branch_id FROM sync_installation").fetchone()
            branch_wire_id = local.execute("SELECT global_id FROM sync_branches WHERE local_id=?",
                                           (installation["branch_id"],)).fetchone()[0]
            entity_id = uuid4().hex
            local.execute("INSERT INTO sync_entities(entity_type,local_id,branch_id,global_id) VALUES(?,?,?,?)",
                          ("test-recovery-event", 1, installation["branch_id"], entity_id))
            local.execute("""INSERT INTO sync_outbox(event_id,event_type,entity_id,revision,branch_id,
                installation_id,device_id,schema_version,created_at,dependencies,payload)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (uuid4().hex, "TEST_RECOVERY_EVENT", entity_id, 1, branch_wire_id,
                 installation["installation_id"], installation["device_id"], 21,
                 "2026-01-01T00:00:00Z", "{}", "{}"))
            pending = dict(local.execute("SELECT * FROM sync_outbox").fetchone())
        event = wire_event(pending)
        result = _reconcile_branch_events(self.branch, central)
        self.assertEqual(result["pending_events"], 1)
        with closing(sqlite3.connect(central)) as db, db:
            db.execute("""INSERT INTO accepted_events(event_id,branch,device_id,sequence,digest,body,accepted_at)
                VALUES(?,?,?,?,?,?,?)""",
                (event["event_id"], "PF", event["device_id"], event["sequence"],
                 fingerprint(event), json.dumps(event), "2026-01-01T00:00:00Z"))
        matched = _reconcile_branch_events(self.branch, central)
        self.assertEqual(matched["accepted_events_matched"], 1)
        self.assertEqual(matched["pending_events"], 0)

    def test_backup_routes_reject_non_owner_and_allow_owner_actions(self):
        app = FastAPI()
        state = {"role": "CASHIER"}

        def actor():
            return {"role": state["role"], "active": True}

        def schema():
            return None

        register_backup_routes(app, schema, actor, self.branch)
        route_manager = BackupManager(self.branch, control_root=self.root / "route-control",
                                      primary_directory=self.root / "route-backups")
        self.configure_encryption(route_manager)
        with patch.dict("os.environ", {"UTILITY_BACKUP_CONTROL_DIR": str(self.root / "route-control"),
                                       "UTILITY_BACKUP_DIRECTORY": str(self.root / "route-backups")}):
            status, _, _ = asyncio.run(asgi_request(app, "GET", "/owner/backups"))
            self.assertEqual(status, 403)
            status, _, _ = asyncio.run(asgi_request(app, "POST", "/owner/backups"))
            self.assertEqual(status, 403)
            status, _, _ = asyncio.run(asgi_request(
                app, "POST", "/owner/backups/encryption/setup",
                {"username": "test.owner", "password": TEST_PASSWORD}))
            self.assertEqual(status, 403)
            state["role"] = "OWNER"
            status, _, _ = asyncio.run(asgi_request(app, "GET", "/owner/backups"))
            self.assertEqual(status, 200)
            status, result, _ = asyncio.run(asgi_request(app, "POST", "/owner/backups"))
            self.assertEqual(status, 200, result)
            self.assertEqual(result["integrity_check"], "ok")

    def test_central_backup_identity_and_three_branch_reconciliation(self):
        central = self.make_central()
        branch_paths = {}
        for code in BRANCHES:
            branch_path = self.root / f"central-{code.lower()}-demo.db"
            branch_fixture(branch_path, code)
            self.add_device(central, branch_path)
            branch_paths[code] = branch_path
        with closing(sqlite3.connect(central)) as db, db:
            db.execute("""INSERT INTO central_owner_accounts(username,password_hash,created_at,updated_at)
                VALUES(?,?,0,0)""", ("owner", OWNER_HASHER.hash(TEST_PASSWORD)))
        with patch.dict("os.environ", {"UTILITY_BACKUP_CONTROL_DIR": str(self.root / "central-route-control"),
                                       "UTILITY_BACKUP_DIRECTORY": str(self.root / "central-route-backups")}):
            status, _, _ = asyncio.run(asgi_request(self.central_app, "GET", "/owner/backups"))
            self.assertEqual(status, 401)
            status, login, headers = asyncio.run(asgi_request(
                self.central_app, "POST", "/owner/auth/login",
                {"username": "owner", "password": TEST_PASSWORD},
                [(b"origin", b"http://localhost:5173")]))
            self.assertEqual(status, 200, login)
            cookie = headers[b"set-cookie"].split(b";", 1)[0]
            status, central_status, _ = asyncio.run(asgi_request(
                self.central_app, "GET", "/owner/backups", headers=[(b"cookie", cookie)]))
            self.assertEqual(status, 200, central_status)
            status, setup_key, setup_headers = asyncio.run(asgi_request(
                self.central_app, "POST", "/owner/backups/encryption/setup",
                {"username": "owner", "password": TEST_PASSWORD},
                [(b"cookie", cookie), (b"origin", b"http://localhost:5173")]))
            self.assertEqual(status, 200, setup_key)
            self.assertIn(b"no-store", setup_headers[b"cache-control"])
            status, encryption_status, _ = asyncio.run(asgi_request(
                self.central_app, "POST", "/owner/backups/encryption/confirm",
                {"recovery_key": setup_key["recovery_key"]},
                [(b"cookie", cookie), (b"origin", b"http://localhost:5173")]))
            self.assertEqual(status, 200, encryption_status)
            self.assertTrue(encryption_status["ready"])
        central_manager = BackupManager(central, control_root=self.root / "central-control",
                                        primary_directory=self.root / "central-backups")
        self.configure_encryption(central_manager, username="owner")
        with closing(sqlite3.connect(central)) as db:
            tables_before_backup = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        backup = central_manager.create_backup()
        with closing(sqlite3.connect(central)) as db:
            self.assertEqual({row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}, tables_before_backup)
        self.assertEqual(validate_backup(backup["path"], central_manager.identity,
                                         control_root=central_manager.control_root)["database_kind"], "central")
        result = _reconcile_central_events(central, branch_paths)
        self.assertEqual(set(result), set(BRANCHES))
        self.assertTrue(central_manager.rehearse_restore(backup["backup_id"])["status"] == "SUCCESS")
        restored = central_manager.restore_offline(
            backup["backup_id"], username="owner", password=TEST_PASSWORD,
            confirmation=f"RESTORE {backup['backup_id']} TO {central_manager.identity['database_identity']}",
            branch_databases=branch_paths,
        )
        self.assertEqual(restored["status"], "RESTORED_RECOVERY_REQUIRED")
        self.assertTrue(recovery_required(central))
        resumed = central_manager.authorize_resume(username="owner", password=TEST_PASSWORD,
                                                   branch_databases=branch_paths)
        self.assertEqual(resumed["status"], "NORMAL_OPERATIONS_AUTHORIZED")
        self.assertFalse(recovery_required(central))


if __name__ == "__main__":
    unittest.main()
