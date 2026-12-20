"""Verify portable recovery into a clean packaged Windows installation."""
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

WINDOWS = Path(__file__).resolve().parent

REHEARSAL = """
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

release, root = map(Path, sys.argv[1:3])
sys.path[:0] = [str(release), str(release / "backend")]
from common import load_config, set_environment, data_path
from backup_manager import BackupError, BackupManager, recover_portable_backup, recovery_required
from migrate import upgrade
from setup_employees import setup
from synchronization import bind_installation

config = load_config(root)
set_environment(root, config)
target = data_path(root)
assert not target.exists()
source = root.parent / "source.sqlite3"
with closing(sqlite3.connect(source)) as db, db:
    db.execute("CREATE TABLE products(id INTEGER PRIMARY KEY,name TEXT,barcode TEXT,category TEXT,unit TEXT,purchase_price INTEGER,selling_price INTEGER,stock_quantity INTEGER,minimum_stock INTEGER)")
upgrade(source)
bind_installation(source, config["branch"])
username, password = "fixture.owner", "IsolatedTestOnly-49!"
with patch("builtins.input", side_effect=["Fixture Owner", username]), patch("setup_employees.getpass", return_value=password):
    setup(source)
manager = BackupManager(source, control_root=root.parent / "old-control",
                        primary_directory=root.parent / "backup-media")
key = manager.setup_encryption(username=username, password=password)["recovery_key"]
manager.confirm_recovery_key(key)
backup = manager.create_backup()
identity = manager.identity["database_identity"]
parameters = dict(recovery_key=key, expected_identity=identity, expected_branch=config["branch"],
                  expected_environment="original", username=username, password=password,
                  confirmation=f"RECOVER {identity} TO {target.name}",
                  control_root=root / "data" / "backup-control")
source.unlink()

for changed in ({"recovery_key": "0" * 64}, {"expected_branch": "GT"}):
    try:
        recover_portable_backup(backup["path"], target, **(parameters | changed))
    except BackupError:
        assert not target.exists()
    else:
        raise AssertionError("Invalid recovery was accepted.")
result = recover_portable_backup(backup["path"], target, **parameters)
assert result["status"] == "RESTORED_RECOVERY_REQUIRED" and recovery_required(target)
with closing(sqlite3.connect(target)) as db:
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert db.execute("SELECT username FROM employees").fetchone() == (username,)

corrupt = root / "data" / "damaged.sqlite3"
corrupt.write_bytes(b"preserved corrupt bytes")
result = recover_portable_backup(backup["path"], corrupt, **(parameters | dict(
    confirmation=f"RECOVER {identity} TO {corrupt.name}", replace_corrupt=True, services_stopped=True)))
assert Path(result["quarantined_files"][0]).read_bytes() == b"preserved corrupt bytes"
assert recovery_required(corrupt)
print("Packaged replacement rehearsal passed: unavailable source, missing/corrupt targets, wrong key and wrong branch.")
"""


def run(package):
    with TemporaryDirectory(prefix="cheema-replacement-") as temporary:
        work = Path(temporary)
        extracted = work / "package"
        shutil.unpack_archive(package, extracted)
        root = work / "replacement"
        subprocess.run([sys.executable, str(extracted / "manage.py"), "install", "--branch", "PF",
                        "--root", str(root), "--recovery-install", "--no-shortcuts"],
                       check=True, stdout=subprocess.DEVNULL)
        release = root / "releases" / (root / "active-version").read_text().strip()
        subprocess.run([str(release / "runtime" / "Scripts" / "python.exe"), "-I", "-B", "-c",
                        REHEARSAL, str(release), str(root)], check=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
