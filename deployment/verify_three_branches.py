"""Run from an isolated source copy. Uses disposable databases and loopback TLS."""
import asyncio
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch

from verify_loopback import certificate, HERE
from backup_manager import database_identity, financial_reconciliation
from sync_worker import Transport, Worker, local_db, prepare_snapshot, submit_snapshot, next_group
from test_central_sync import CentralSyncTests, branch_fixture
from central_owner import build_dashboard


@contextmanager
def receiver(root, port, admin):
    # The Windows venv launcher is a separate small process. Obtain the actual
    # interpreter PID directly from the interpreter running the receiver.
    entry = ("import os, runpy; print(os.getpid(), flush=True); "
             "runpy.run_module('uvicorn', run_name='__main__', alter_sys=True)")
    command = [sys.executable, "-B", "-c", entry, "central_sync:factory", "--factory",
               "--host", "127.0.0.1", "--port", str(port), "--no-access-log", "--log-level", "error",
               "--ssl-keyfile", str(root/"tls.key"), "--ssl-certfile", str(root/"tls.pem")]
    process = subprocess.Popen(command, cwd=HERE.parent/"backend", stdout=subprocess.PIPE, env=dict(
        os.environ, UTILITY_SYNC_ADMIN_TOKEN=admin.token, UTILITY_SYNC_ENVIRONMENT="demo",
        UTILITY_SYNC_CENTRAL_DB=str(root/"central.db")))
    try:
        pid = int(process.stdout.readline())
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("Central startup failed")
            try:
                if admin.request("/health")["environment"] == "demo":
                    break
            except Exception:
                sleep(.1)
        else:
            raise TimeoutError("Central did not become healthy")
        yield pid
    finally:
        process.terminate()
        process.wait(timeout=15)
        process.stdout.close()


async def exercise(root, offline_seconds):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"https://127.0.0.1:{port}"
    admin = Transport(url, secrets.token_hex(32), "")
    api = CentralSyncTests()
    workers, branches = {}, {}
    with receiver(root, port, admin):
        for code in ("PF", "PWD", "GT"):
            path = root / (code + ".db")
            cookie, cash = branch_fixture(path, code)
            product = await api.branch_api(path, cookie, "POST", "/products", {
                "name":"Fixture Flour", "category":"Chakki", "unit":"kg", "barcode":"LOAD-"+code,
                "purchase_price":"70", "selling_price":"100", "stock_quantity":"22", "minimum_stock":"2"})
            branches[code] = (path, cookie, cash, product)
            await api.sale(branches[code])
            snapshot = prepare_snapshot(path)
            identity = snapshot["manifest"]["identity"]
            enrollment = admin.request("/admin/devices", identity)
            link = Transport(url, enrollment["credential"], identity["device_id"])
            admin.request(f"/admin/bootstrap/{code}/{snapshot['sha256']}", method="POST")
            submit_snapshot(path, link, snapshot)
            workers[code] = Worker(path, link, interval=2)
            workers[code].cycle()
            link.release()
    offline = perf_counter()
    for worker in workers.values():
        worker.tick()
    for _ in range(20):
        for fixture in branches.values():
            await api.sale(fixture)
    counts = {}
    for code, worker in workers.items():
        with local_db(worker.path) as db:
            counts[code] = db.execute("SELECT count(*) FROM sync_delivery WHERE status!='ACKNOWLEDGED'").fetchone()[0]
            assert db.execute("SELECT failures FROM sync_transport_state").fetchone()[0] > 0
        assert counts[code] > 0
    print("Pending events", counts, flush=True)
    # Keep the receiver down past both the writer lease and the freshness window.
    sleep(max(0, offline_seconds - (perf_counter() - offline)))
    with receiver(root, port, admin) as server_pid:
        start = perf_counter()
        print("Offline seconds", round(start-offline, 2), flush=True)
        for worker in workers.values():
            worker.start()
        try:
            with closing(sqlite3.connect(root/"central.db")) as db:
                db.row_factory = sqlite3.Row
                while perf_counter()-start < 240:
                    if all(next_group(w.path) is None for w in workers.values()):
                        rows = db.execute("SELECT report FROM central_branch_status").fetchall()
                        if len(rows)==3 and all(json.loads(r[0])["pending_events"]==0 for r in rows):
                            break
                    sleep(.2)
                else:
                    raise TimeoutError("Automatic recovery incomplete")
                print("Concurrent recovery seconds", round(perf_counter()-start, 2))
                timings = []
                for _ in range(10):
                    before = perf_counter()
                    report = build_dashboard(db, "all", "today", None, None)
                    timings.append((perf_counter()-before)*1000)
                print("Dashboard compute ms median/max", round(statistics.median(timings),2), round(max(timings),2))
                print("Summary", {k:report["summary"][k] for k in ("total_sales","gross_profit","net_profit","cash_balance","inventory_carrying")})
                assert report["coverage"]["complete"], report["coverage"]["warnings"]
                for code, worker in workers.items():
                    with local_db(worker.path) as source:
                        local = {r[0] for r in source.execute("SELECT event_id FROM sync_outbox")}
                        sales = -sum(int(r[0]) for r in source.execute("SELECT amount FROM general_ledger WHERE code='SALES'"))
                    accepted = [r[0] for r in db.execute("SELECT event_id FROM accepted_events WHERE branch=?", (code,))]
                    assert len(local)==len(accepted) and local==set(accepted)
                    check = financial_reconciliation(worker.path, database_identity(worker.path))
                    print(code, len(local), sales, check)
                    assert check["matches"] and sales==210000
                    for period in ("today","week","month"):
                        data = build_dashboard(db,code,period,None,None)
                        assert int(data["summary"]["total_sales"])==sales
                        assert len(data["branches"][0]["inventory"]["low_stock"])==1
                for period in ("today","week","month"):
                    summary = build_dashboard(db,"all",period,None,None)["summary"]
                    assert [int(summary[k]) for k in ("total_sales","gross_profit","net_profit","cash_balance","confirmed_cash_receipts","inventory_carrying")]==[630000,189000,189000,630000,630000,21000]
                check = financial_reconciliation(root/"central.db", {"database_kind":"central"})
                print("Central", check)
                assert check["matches"]
                if os.name=="nt":
                    print(subprocess.check_output(["powershell.exe","-NoProfile","-Command",
                          f"Get-Process -Id {server_pid} | Select-Object PeakWorkingSet64,WorkingSet64,CPU | ConvertTo-Json"], text=True))
                print("PASS")
        finally:
            for worker in workers.values():
                worker.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline-seconds", type=int, default=130)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Assertions required")
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        certificate(folder)
        with patch.dict(os.environ, SSL_CERT_FILE=str(folder/"tls.pem"),
                        UTILITY_BACKUP_CONTROL_DIR=str(folder/"control"), UTILITY_STORE_DB_PATH=str(folder/"unused.db")):
            os.environ.pop("CREDENTIALS_DIRECTORY", None)
            asyncio.run(exercise(folder, args.offline_seconds))
