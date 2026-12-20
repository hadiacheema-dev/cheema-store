"""Run the public demo website and give it fresh sample records every day.

Settings: PORT (default 10000) and the website's address, from DEMO_URL or the one Render provides.
"""
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sample import PAKISTAN, unpack

PORT = os.environ.get("PORT", "10000")
name = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
ADDRESS = (os.environ.get("DEMO_URL") or os.environ.get("RENDER_EXTERNAL_URL") or (f"https://{name}" if name else f"http://127.0.0.1:{PORT}")).rstrip("/")
DATA = Path(os.environ.get("DEMO_DATA") or tempfile.mkdtemp(prefix="store-demo-"))
LARGEST = 150 * 1024 * 1024
store = DATA / "store.db"
settings = {**os.environ, "UTILITY_STORE_DB_PATH": str(store), "UTILITY_BACKUP_CONTROL_DIR": str(DATA / "control"),
            "UTILITY_BACKUP_DIRECTORY": str(DATA / "backups"), "UTILITY_SYNC_URL": "", "UTILITY_SYNC_DEVICE_TOKEN": "",
            # The host's own front door adds the visitor's address and says whether the connection was secure.
            "FORWARDED_ALLOW_IPS": "*" if ADDRESS.startswith("https") else "127.0.0.1",
            "UTILITY_STORE_WEB_ORIGINS": ADDRESS, "DEMO_HOSTS": f"{urlsplit(ADDRESS).hostname},127.0.0.1,localhost"}


def next_reset():
    """Just after the time of the sample's last sale, so its last day can count as today."""
    now = datetime.now(PAKISTAN)
    at = now.replace(hour=14, minute=10, second=0, microsecond=0)
    return (at if at > now else at + timedelta(days=1)).timestamp()


def stop(*_):
    raise SystemExit


signal.signal(signal.SIGTERM, stop)
server = None
try:
    while True:
        if server:
            server.terminate()
            server.wait(30)
        print("Sample trading up to", unpack(store), flush=True)
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "online_app:application", "--app-dir", str(HERE), "--host", "0.0.0.0" if ADDRESS.startswith("https") else "127.0.0.1",
                                   "--port", PORT, "--proxy-headers",
                                   "--no-access-log", "--no-server-header"], env=settings)
        until = next_reset()
        while time.time() < until and server.poll() is None and store.stat().st_size < LARGEST:
            time.sleep(5)
        if server.poll() is not None:
            time.sleep(5)
except KeyboardInterrupt:
    pass
finally:
    if server and server.poll() is None:
        server.terminate()
