"""Start the demo: python demo/start.py   (press Ctrl+C to stop)"""
import os, shutil, subprocess, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA, API, SCREEN = ROOT / "demo" / "data", 8002, 5175
if not (ROOT / "frontend" / "node_modules").is_dir():
    sys.exit("First run:  cd frontend  then  npm install")
if not (DATA / "store.db").is_file():
    print("Building the demo store. This takes a few minutes.")
    subprocess.run([sys.executable, str(ROOT / "demo" / "build_demo.py")], check=True)
env = {**os.environ, "UTILITY_STORE_DB_PATH": str(DATA / "store.db"), "UTILITY_BACKUP_CONTROL_DIR": str(DATA / "control"),
       "UTILITY_BACKUP_DIRECTORY": str(DATA / "backups"), "UTILITY_SYNC_URL": "", "UTILITY_SYNC_DEVICE_TOKEN": "",
       "UTILITY_STORE_WEB_ORIGINS": f"http://127.0.0.1:{SCREEN}", "VITE_STORE_API_URL": f"http://127.0.0.1:{API}"}
running = [subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(API), "--no-access-log"],
                            cwd=ROOT / "backend", env=env)]
try:
    for _ in range(120):
        if running[0].poll() is not None:
            sys.exit("The server could not start. Is port 8002 already in use?")
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{API}/system/mode", timeout=2).read()
            break
        except OSError:
            time.sleep(.5)
    running.append(subprocess.Popen([shutil.which("node"), "node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", str(SCREEN), "--strictPort"],
                                    cwd=ROOT / "frontend", env=env))
    print(f"\nOpen http://127.0.0.1:{SCREEN}\n" + (DATA / "passwords.txt").read_text(encoding="utf-8"), flush=True)
    while all(process.poll() is None for process in running):
        time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    for process in running:
        process.terminate()
