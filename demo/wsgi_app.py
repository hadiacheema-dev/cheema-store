"""The public demo website for PythonAnywhere, which calls a Python function for each visit (WSGI).

The whole WSGI file on PythonAnywhere is:

    import sys
    sys.path.insert(0, "/home/YOUR-USERNAME/cheema-store/demo")
    from wsgi_app import application

Nothing runs between visits there, so the first visit after the reset time starts the fresh records.
"""
import asyncio
import os
import sys
import threading
import time
from http import HTTPStatus
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sample import next_reset, unpack

DATA = Path(os.environ.get("DEMO_DATA") or HERE / "data" / "online")
DATA.mkdir(parents=True, exist_ok=True)
STORE, UNTIL = DATA / "store.db", DATA / "fresh-until.txt"
LARGEST = 100 * 1024 * 1024
BODY_LIMIT = 16 * 1024
os.environ.update({"UTILITY_STORE_DB_PATH": str(STORE), "UTILITY_BACKUP_CONTROL_DIR": str(DATA / "control"),
                   "UTILITY_BACKUP_DIRECTORY": str(DATA / "backups"), "UTILITY_SYNC_URL": "", "UTILITY_SYNC_DEVICE_TOKEN": "",
                   "UTILITY_STORE_WEB_ORIGINS": "", "DEMO_HOSTS": "*", "DEMO_PUBLIC": "1", "DEMO_SCREENS": str(HERE / "screens")})

from online_app import application as site
from database import engine

one_at_a_time = threading.Lock()
loop = None


def refresh():
    """Start fresh sample records when today's are used up."""
    try:
        fresh = time.time() < float(UNTIL.read_text()) and 0 < STORE.stat().st_size < LARGEST
    except (OSError, ValueError):
        fresh = False
    if not fresh:
        engine.dispose()
        unpack(STORE)
        UNTIL.write_text(str(next_reset()))


def headers(environ):
    for name, value in environ.items():
        if name.startswith("HTTP_"):
            yield name[5:].replace("_", "-").lower().encode("latin-1"), value.encode("latin-1")
    for name in ("CONTENT_TYPE", "CONTENT_LENGTH"):
        if environ.get(name):
            yield name.replace("_", "-").lower().encode(), environ[name].encode("latin-1")


def application(environ, start_response):
    global loop
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    if not 0 <= length <= BODY_LIMIT:
        start_response("413 Request Entity Too Large", [("Content-Type", "text/plain")])
        return [b"Too large."]
    body = environ["wsgi.input"].read(length) if length else b""
    path = environ.get("PATH_INFO") or "/"
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": environ["REQUEST_METHOD"], "scheme": "https", "root_path": "",
        "path": path.encode("latin-1").decode("utf-8", "replace"), "raw_path": path.encode("latin-1"),
        "query_string": environ.get("QUERY_STRING", "").encode("latin-1"), "headers": list(headers(environ)),
        "client": (environ.get("HTTP_X_REAL_IP") or environ.get("REMOTE_ADDR") or "unknown", 0),
        "server": (environ.get("SERVER_NAME", "localhost"), int(environ.get("SERVER_PORT") or 443)),
    }
    answer, waiting = {"status": 500, "headers": [], "body": []}, [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        if waiting:
            return waiting.pop()
        await asyncio.Event().wait()   # the visitor stays until the answer is complete

    async def send(message):
        if message["type"] == "http.response.start":
            answer.update(status=message["status"], headers=message["headers"])
        elif message["type"] == "http.response.body":
            answer["body"].append(bytes(message.get("body", b"")))

    with one_at_a_time:
        refresh()
        if loop is None:
            loop = asyncio.new_event_loop()
        loop.run_until_complete(site(scope, receive, send))
    start_response(f"{answer['status']} {HTTPStatus(answer['status']).phrase}",
                   [(name.decode("latin-1"), value.decode("latin-1")) for name, value in answer["headers"]])
    return answer["body"]
