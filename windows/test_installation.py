"""Exercise the packaged installation using discarded Windows branch databases."""
import argparse
import ctypes
import json
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

HERE = Path(__file__).resolve().parent
OPENER = build_opener(ProxyHandler({}))
OWNER = "fixture.owner"
PASSWORD = "DisposableFixtureOnly-42!"


def request(base, path, *, data=None, cookie=None):
    headers = {"Accept": "text/html" if path == "/" else "application/json"}
    if data is not None:
        headers.update({"Content-Type": "application/json", "Origin": base})
        data = json.dumps(data).encode()
    if cookie:
        headers["Cookie"] = cookie
    with OPENER.open(Request(base + path, data, headers), timeout=5) as response:
        return response.read(), response.headers


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def snapshot(db_path):
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        return tuple(db.iterdump())


@contextmanager
def service(command, base, stop):
    stop.unlink(missing_ok=True)
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise AssertionError(proc.communicate())
            try:
                assert json.loads(request(base, "/system/mode")[0]) == {"demo_mode": False}
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise AssertionError("Service did not start.")
        yield
    finally:
        stop.touch()
        stdout, stderr = proc.communicate(timeout=50)
        assert proc.returncode == 0, (stdout, stderr)
        assert "Ready at" in stdout


def check_failure(command, fragment):
    result = subprocess.run(command, capture_output=True, text=True, timeout=40)
    assert result.returncode and fragment in result.stderr, result


def run(package, browser, code):
    assert not ctypes.windll.shell32.IsUserAnAdmin(), "Run under a normal Windows user account."
    print("Testing an offline installation under a normal Windows account.", flush=True)
    with tempfile.TemporaryDirectory(prefix="cheema-win-") as temporary:
        work = Path(temporary)
        extracted = work / "package"
        shutil.unpack_archive(package, extracted)
        assert not any(extracted.rglob("*.db"))
        assert not any(extracted.rglob("*.sqlite3"))
        version = (extracted / "VERSION").read_text().strip()
        update = version + "1"
        branch = work / code
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        manage = [sys.executable, "-B", str(extracted / "manage.py")]

        def action(command, *arguments, target=branch):
            subprocess.run([*manage, command, "--root", str(target), *map(str, arguments)],
                           check=True, stdout=subprocess.DEVNULL)

        action("install", "--branch", code, "--port", port, "--no-shortcuts")
        release = branch / "releases" / version
        runtime = release / "runtime" / "Scripts" / "python.exe"
        db = branch / "data" / "branch.sqlite3"
        config = branch / "data" / "branch.json"
        config_bytes = config.read_bytes()
        identity = """
from pathlib import Path
import sys, sqlite3
from unittest.mock import patch
sys.path[:0] = [str(Path(sys.argv[1]) / 'backend'), sys.argv[1]]
from common import set_environment, load_config, data_path
from synchronization import bind_installation
from migrate import upgrade
from setup_employees import setup
from backup_manager import BackupManager
root = Path(sys.argv[2])
set_environment(root, load_config(root))
path = data_path(root)
from auth import EmployeeEdit, save_employee
from database import make_engine
with patch('builtins.input', side_effect=['Fixture Owner', sys.argv[3]]), patch('setup_employees.getpass', return_value=sys.argv[4]):
    setup(path)
engine = make_engine(path)
with engine.begin() as connection:
    branch_id = connection.exec_driver_sql("SELECT branch_id FROM sync_installation").scalar_one()
    save_employee(connection, EmployeeEdit(full_name="Test Cashier", username="test.cashier", role="CASHIER",
                                           branch_ids=[branch_id]), password=sys.argv[4])
engine.dispose()
manager = BackupManager(path)
key = manager.setup_encryption(username=sys.argv[3], password=sys.argv[4])['recovery_key']
manager.confirm_recovery_key(key)
for code in ('PF', 'PWD', 'GT'):
    other = path.with_name(code + '.fixture')
    with sqlite3.connect(other) as conn:
        conn.execute('CREATE TABLE products(id INTEGER PRIMARY KEY,name TEXT,barcode TEXT,category TEXT,unit TEXT,purchase_price INTEGER,selling_price INTEGER,stock_quantity INTEGER,minimum_stock INTEGER)')
    upgrade(other)
    assert bind_installation(other, code)
"""
        stop = work / "stop"
        start = [str(runtime), "-I", "-B", str(release / "desktop.py"), str(branch), "--headless",
                 "--stop-file", str(stop)]
        config.rename(config.with_suffix(".missing"))
        check_failure(start, "configuration is missing")
        config.with_suffix(".missing").rename(config)
        with socket.socket() as occupied:
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            occupied.bind(("127.0.0.1", port))
            occupied.listen()
            check_failure(start, "occupied")
        subprocess.run([str(runtime), "-I", "-B", "-c", identity, str(release), str(branch), OWNER, PASSWORD],
                       check=True)
        with closing(sqlite3.connect(db)) as conn:
            device = conn.execute("SELECT device_id FROM sync_installation").fetchone()[0]
            assert conn.execute("SELECT COUNT(*) FROM products").fetchone() == (0,)
            assert conn.execute("SELECT COUNT(*) FROM sales").fetchone() == (0,)
        for sibling in ("PF", "PWD", "GT"):
            with closing(sqlite3.connect(db.with_name(sibling + ".fixture"))) as conn:
                row = conn.execute("SELECT branch_code,device_id FROM sync_installation JOIN branches ON branch_id=id").fetchone()
                assert row[0] == sibling and row[1] != device
        with service(start, base, stop):
            check_failure(start, "already running")
            homepage, _ = request(base, "/")
            for form in (release / "frontend" / "onboarding").iterdir():
                assert request(base, "/onboarding/" + form.name)[0] == form.read_bytes()
            assert b"Cheema Atta Chakki" in homepage and b"/assets/" in homepage and b"/@vite/" not in homepage
            if browser:
                subprocess.run(["node.exe", str(HERE / "browser_smoke.mjs"), base, browser, OWNER, PASSWORD], check=True)
            _, headers = request(base, "/auth/login", data={"username": OWNER, "password": PASSWORD})
            cookie = headers["Set-Cookie"].split(";", 1)[0]
            branches, _ = request(base, "/branches", cookie=cookie)
            assert [branch["branch_code"] for branch in json.loads(branches)] == [code]
            request(base, "/products", cookie=cookie)
            request(base, "/pos/sales", cookie=cookie)
            cashier, _ = request(base, "/auth/login", data={"username": "test.cashier", "password": PASSWORD})
            assert json.loads(cashier)["role"] == "CASHIER"
        print("Clean install, startup guards, browser and branch API checks passed.", flush=True)
        before = snapshot(db)
        runner = [sys.executable, "-I", "-B", str(branch / "scheduled_backup.py")]
        if (branch / "scheduled_backup.py").is_file():
            subprocess.run(runner, check=True)
            subprocess.run(runner, check=True)
            schedule_log = (branch / "data" / "logs" / "scheduled-backup.log").read_text()
            assert "Verified scheduled backup" in schedule_log and "Backup not due" in schedule_log
            assert snapshot(db) == before
            if code == "PF":
                result = subprocess.run(["powershell.exe", "-NoProfile", "-File",
                                         str(branch / "setup_backup_task.ps1"), "-InstallationRoot",
                                         str(branch), "-PythonPath", str(runtime)], capture_output=True,
                                        text=True, check=True)
                assert "Preview only" in result.stdout and "15 minutes" in result.stdout
        with service(start, base, stop):
            assert request(base, "/auth/me", cookie=cookie)[0]
        assert snapshot(db) == before
        # A second staged release exercises switching without introducing schema changes.
        (extracted / "VERSION").write_text(update + "\n", encoding="ascii")
        action("update", "--package", extracted)
        assert (branch / "active-version").read_text().strip() == update
        assert list((branch / "data" / "backups").glob("*.enc"))
        assert snapshot(db) == before
        action("rollback", "--version", version)
        assert (branch / "active-version").read_text().strip() == version
        assert config.read_bytes() == config_bytes and snapshot(db) == before
        action("uninstall", "--no-shortcuts")
        assert not (branch / "releases").exists()
        assert config.read_bytes() == config_bytes and snapshot(db) == before
        assert list((branch / "data" / "backups").glob("*.enc"))
        print(code, "Windows package smoke test passed (normal user, clean install, branch identities, loopback, owner, inventory, POS, startup errors, restart, backup, update, rollback and uninstall).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--browser", help="Edge CDP port on a disposable local browser profile")
    parser.add_argument("--branch", choices=("PF", "PWD", "GT"), default="PF")
    args = parser.parse_args()
    run(args.package.resolve(), args.browser, args.branch)

