"""The public demo website: the normal app, plus one-press sign-in and limits on what visitors can do."""
import importlib.util
import os
import sys
import time
from collections import defaultdict, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi import Depends, Request, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from api_errors import ApiError, error_response
from auth import account, audit, establish_session, public_employee
from main import app, require_schema

spec = importlib.util.spec_from_file_location("store_pages", ROOT / "windows" / "production.py")
pages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pages)

PUBLIC = os.environ.get("DEMO_PUBLIC") == "1"   # served by a web host over https
BODY_LIMIT = 16 * 1024                       # enough for any form, too small for files
PER_MINUTE = {"GET": 240, "WRITE": 60}       # for each visitor
EVERYONE = 1500                              # for all visitors together
# Accounts, passwords, backups and files are not for visitors.
CLOSED = ("/auth/login", "/auth/owner/login", "/auth/staff/login", "/auth/password", "/employees", "/owner/backups", "/setup",
          "/synchronization", "/closing/statements", "/closing/registers", "/payments/accounts", "/expenses/policies")
HIDDEN = ("/docs", "/redoc", "/openapi.json")
HEADERS = {
    "Strict-Transport-Security": "max-age=31536000", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY", "X-Robots-Tag": "noindex", "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                               "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'",
}


def under(path, places):
    return any(path == place or path.startswith(place + "/") for place in places)


class VisitorLimits:
    def __init__(self, inner):
        self.inner, self.seen, self.all = inner, defaultdict(deque), deque()

    def busy(self, who, kind):
        now = time.monotonic()
        for times, most in ((self.seen[who, kind], PER_MINUTE[kind]), (self.all, EVERYONE)):
            while times and times[0] < now - 60:
                times.popleft()
            if len(times) >= most:
                return True
            times.append(now)
        if len(self.seen) > 5000:
            self.seen = defaultdict(deque, {key: times for key, times in self.seen.items() if times and times[-1] > now - 60})
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)

        async def safe(message):
            if message["type"] == "http.response.start":
                names = {name.lower().encode() for name in HEADERS}
                message = {**message, "headers": [item for item in message["headers"] if item[0].lower() not in names]
                           + [(name.lower().encode(), value.encode()) for name, value in HEADERS.items()]}
            await send(message)

        if PUBLIC:
            # Web hosts turn http visitors to https, but some then pass the request on as plain http.
            # Sign-in cookies are marked secure, so a browser never sends them over plain http.
            scope = {**scope, "scheme": "https"}
        # Browsers say when a request comes from this site's own pages, and a page cannot fake it.
        # Older ones name the same address twice. Any other website is still refused.
        sent = dict(scope["headers"])
        same = sent.get(b"sec-fetch-site")
        if same == b"same-origin" or (same is None and sent.get(b"origin") == scope["scheme"].encode() + b"://" + sent.get(b"host", b"")):
            scope = {**scope, "headers": [item for item in scope["headers"] if item[0] != b"origin"]}

        path, writing = scope["path"].rstrip("/"), scope["method"] not in ("GET", "HEAD", "OPTIONS")
        refusal = None
        if under(path, HIDDEN):
            refusal = error_response(404, "Not found", "not_found", "Not found.")
        elif (writing and under(path, CLOSED)) or (under(path, ("/owner/backups",))):
            refusal = error_response(403, "Closed in the demo", "demo_closed", "This is switched off in the online demo.")
        elif not path.startswith("/assets/") and self.busy((scope.get("client") or ("",))[0], "WRITE" if writing else "GET"):
            refusal = error_response(429, "Busy", "demo_busy", "The demo is busy. Please wait a minute and try again.")
        await (refusal or self.inner)(scope, receive, safe)


@app.get("/demo/info")
def info():
    return {"online_demo": True}


@app.post("/demo/login/{who}")
def try_as(who: str, request: Request, response: Response, db=Depends(require_schema)):
    name = {"owner": "demo.owner", "staff": "demo.cashier"}.get(who)
    if name is None:
        raise ApiError(404, "Not found", "not_found", "Not found.")
    connection = db.connection()
    number = connection.exec_driver_sql("SELECT id FROM employees WHERE username=? AND active=1", (name,)).scalar_one()
    establish_session(db, number, request, response)
    audit(connection, number, "LOGIN_SUCCESS")
    result = public_employee(connection, account(connection, number))
    db.commit()
    return result


def website(frontend, hosts):
    from request_limits import RequestBodyLimit
    app.state.desktop_index = frontend / "index.html"
    app.add_middleware(pages.DesktopNavigation)
    app.add_middleware(RequestBodyLimit, maximum=BODY_LIMIT)
    app.add_middleware(VisitorLimits)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.mount("/", pages.ApplicationFiles(directory=frontend, html=True), name="frontend")
    return app


application = website(Path(os.environ.get("DEMO_SCREENS") or ROOT / "frontend" / "dist"), os.environ["DEMO_HOSTS"].split(","))
