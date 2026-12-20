"""Bound branch HTTP requests before framework parsing or database access."""
from api_errors import error_response

BRANCH_BODY_LIMIT = 8 * 1024 * 1024


def declared_too_large(headers, maximum):
    for name, value in headers:
        if name.lower() == b"content-length" and value.isdigit():
            digits = value.lstrip(b"0")
            limit = str(maximum).encode("ascii")
            if len(digits) > len(limit) or (len(digits) == len(limit) and digits > limit):
                return True
    return False


class RequestBodyLimit:
    def __init__(self, app, maximum=BRANCH_BODY_LIMIT):
        self.app = app
        self.maximum = maximum

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if declared_too_large(scope["headers"], self.maximum):
            return await self.reject(scope, receive, send)

        buffer = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(chunk) + len(buffer) > self.maximum:
                return await self.reject(scope, receive, send)
            buffer.extend(chunk)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": bytes(buffer), "more_body": False}

        await self.app(scope, replay, send)

    @staticmethod
    async def reject(scope, receive, send):
        from fastapi.responses import JSONResponse
        await JSONResponse({"detail": "REQUEST_TOO_LARGE"}, status_code=413)(scope, receive, send)


class BranchBodyLimit(RequestBodyLimit):
    @staticmethod
    async def reject(scope, receive, send):
        response = error_response(413, "Request too large", "request_too_large",
                                  "The request exceeds the branch upload limit.")
        await response(scope, receive, send)
