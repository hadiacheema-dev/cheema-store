"""Windows loopback application serving the compiled user interface."""
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles


class DesktopNavigation:
    """Send browser document requests to the SPA, preserving same-path API calls."""
    pages = frozenset("/" + name for name in (
        "inventory pricing closing payroll employees payments sales purchases chakki customers "
        "suppliers expenses funds financial-reports reports synchronization branch-transfers "
        "backup-recovery hardware business-setup"
    ).split())

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"] in self.pages:
            headers = dict(scope["headers"])
            if headers.get(b"sec-fetch-mode") == b"navigate" and b"text/html" in headers.get(b"accept", b""):
                scope = dict(scope, path="/", raw_path=b"/")
        await self.app(scope, receive, send)


class ApplicationFiles(StaticFiles):
    async def get_response(self, path, scope):
        try:
            response = await super().get_response(path, scope)
        except HTTPException as error:
            accepts_html = any(key == b"accept" and b"text/html" in value
                               for key, value in scope["headers"])
            if error.status_code != 404 or not accepts_html or Path(path).suffix:
                raise
            response = await super().get_response("index.html", scope)
        if not path.startswith("assets/"):
            response.headers["Cache-Control"] = "no-cache"
        return response


def application(frontend):
    from main import app
    app.state.desktop_index = frontend / "index.html"
    app.add_middleware(DesktopNavigation)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    app.mount("/", ApplicationFiles(directory=frontend, html=True), name="frontend")
    return app
