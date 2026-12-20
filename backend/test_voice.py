import unittest
from uuid import uuid4

import test_products as fixtures


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ProductValidationTests.setUp
    request = fixtures.ProductValidationTests.request

    async def cookie(self, username):
        status, body = await self.request("POST", "/auth/login", {"username": username, "password": fixtures.TEST_PASSWORD}, cookie="")
        self.assertEqual(status, 200, body)
        return self.response_headers[b"set-cookie"].decode().split(";")[0]

    async def test_staff_can_only_send_and_owner_can_read_and_finish(self):
        staff = await self.cookie("fixture.cashier")
        owner = await self.cookie("fixture.pf")
        body = {"operation_id": str(uuid4()), "message": "پرنٹر خراب ہے"}
        self.assertEqual((await self.request("POST", "/voice/messages", body, cookie=""))[0], 401)
        for _ in range(2):      # a repeated tap is stored once
            self.assertEqual((await self.request("POST", "/voice/messages", body, cookie=staff))[0], 201)
        self.assertEqual((await self.request("GET", "/voice/messages", cookie=staff))[0], 403)
        status, rows = await self.request("GET", "/voice/messages", cookie=owner)
        self.assertEqual((status, [r["message"] for r in rows]), (200, [body["message"]]))
        path = f"/voice/messages/{rows[0]['id']}/done"
        self.assertEqual((await self.request("POST", path, cookie=staff))[0], 403)
        for _ in range(2):
            self.assertEqual((await self.request("POST", path, cookie=owner))[0], 200)
        self.assertEqual((await self.request("GET", "/voice/messages", cookie=owner))[1], [])
        self.assertEqual((await self.request("POST", "/voice/messages/999999/done", cookie=owner))[0], 404)

    async def test_messages_are_bounded(self):
        staff = await self.cookie("fixture.cashier")
        for text in ("", "x" * 301):
            self.assertEqual((await self.request("POST", "/voice/messages", {"operation_id": str(uuid4()), "message": text}, cookie=staff))[0], 422)
        for n in range(20):
            self.assertEqual((await self.request("POST", "/voice/messages", {"operation_id": str(uuid4()), "message": f"note {n}"}, cookie=staff))[0], 201)
        self.assertEqual((await self.request("POST", "/voice/messages", {"operation_id": str(uuid4()), "message": "one more"}, cookie=staff))[0], 429)


if __name__ == "__main__":
    unittest.main()
