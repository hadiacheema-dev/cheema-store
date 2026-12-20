import base64
import unittest
from unittest.mock import patch

import backup_encryption
from expenses import Entry, checked_receipt
from main import app
from request_limits import BRANCH_BODY_LIMIT, BranchBodyLimit
from sync_protocol import MAX_BODY
from request_limits import declared_too_large


class RequestLimitTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, asgi, headers, messages):
        outputs = []
        calls = 0

        async def receive():
            nonlocal calls
            calls += 1
            return messages.pop(0) if messages else {"type": "http.disconnect"}

        async def send(message):
            outputs.append(message)

        scope = {"type": "http", "method": "POST", "path": "/expenses",
                 "raw_path": b"/expenses", "headers": headers, "root_path": "",
                 "query_string": b"", "scheme": "http", "client": ("127.0.0.1", 1)}
        await asgi(scope, receive, send)
        return outputs, calls

    async def test_branch_rejects_oversized_unauthenticated_headers_without_reading(self):
        out, reads = await self.call(app, [(b"content-length", b"8388609")], [])
        self.assertEqual(out[0]["status"], 413)
        self.assertEqual(reads, 0)

    async def test_branch_limits_streams_before_invoking_routes_and_replays_valid_body(self):
        accepted = []

        async def endpoint(scope, receive, send):
            accepted.append((await receive())["body"])
            await send({"type": "http.response.start", "status": 200, "headers": []})

        valid = [{"type": "http.request", "body": b"123", "more_body": True},
                 {"type": "http.request", "body": b"456"}]
        out, _ = await self.call(BranchBodyLimit(endpoint, 6), [], valid.copy())
        self.assertEqual(out[0]["status"], 200)
        out, _ = await self.call(BranchBodyLimit(endpoint, 5), [], valid.copy())
        self.assertEqual(out[0]["status"], 413)
        out, _ = await self.call(BranchBodyLimit(endpoint, 6), [], valid[:1])
        self.assertEqual(out, [])
        self.assertEqual(accepted, [b"123456"])

    async def test_maximum_supported_receipt_fits_branch_limit(self):
        data = b"%PDF-" + b"0" * ((4 * 1024 * 1024) - 5)
        document = Entry(operation_id="33333333-3333-4333-8333-333333333333",
                         category_id=1, account_id=1, amount="100", description="Fixture",
                         state="PAID_CASH", receipt=base64.b64encode(data).decode("ascii"))
        payload = document.model_dump_json().encode()

        async def endpoint(scope, receive, send):
            message = await receive()
            self.assertEqual(checked_receipt(Entry.model_validate_json(message["body"]).receipt)[1], data)
            await send({"type": "http.response.start", "status": 200, "headers": []})

        self.assertLess(len(payload), BRANCH_BODY_LIMIT)
        out, _ = await self.call(BranchBodyLimit(endpoint), [], [{"type":"http.request","body":payload}])
        self.assertEqual(out[0]["status"], 200)

    def test_central_transport_keeps_protocol_ceiling(self):
        self.assertFalse(declared_too_large([(b"content-length", str(MAX_BODY).encode())], MAX_BODY))
        self.assertTrue(declared_too_large([(b"content-length", str(MAX_BODY + 1).encode())], MAX_BODY))

    async def test_central_rejects_chunked_overflow_even_on_bodyless_route(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import secrets
        from central_sync import create_app
        from sync_protocol import PROTOCOL

        with TemporaryDirectory() as root:
            central = create_app(Path(root) / "test.db", "demo", secrets.token_hex(32))
            headers = [(b"x-sync-protocol", PROTOCOL.encode()), (b"host", b"localhost")]
            chunk = b"x" * (1024 * 1024)
            messages = [{"type": "http.request", "body": chunk, "more_body": True}
                        for _ in range(MAX_BODY // len(chunk) + 1)]
            out, reads = await self.call(central, headers, messages)
            self.assertEqual(out[0]["status"], 413)
            self.assertGreater(reads, 1)

    def test_linux_wrapping_authenticates_identity_and_requires_credential(self):
        secret = bytes(range(32))
        with patch.object(backup_encryption.os, "name", "posix"):
            with patch.object(backup_encryption, "read_systemd_credential", return_value=b"X" * 32):
                wrapped = backup_encryption.protect_user_key(secret, b"central-identity")
                self.assertNotIn(secret, wrapped)
                self.assertEqual(backup_encryption.unprotect_user_key(wrapped, b"central-identity"), secret)
                with self.assertRaises(backup_encryption.EncryptionError):
                    backup_encryption.unprotect_user_key(wrapped, b"other-identity")
            with patch.object(backup_encryption, "read_systemd_credential", side_effect=OSError):
                with self.assertRaises(backup_encryption.EncryptionError):
                    backup_encryption.unprotect_user_key(wrapped, b"central-identity")
