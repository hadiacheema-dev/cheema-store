import json
import unittest
from time import time
from unittest.mock import patch

from sqlalchemy.exc import IntegrityError
from auth import digest
import test_products as fixtures


class EmployeeAuthTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ProductValidationTests.setUp
    request = fixtures.ProductValidationTests.request

    async def login(self, username, password=fixtures.TEST_PASSWORD):
        status, body = await self.request("POST", "/auth/login", {"username": username, "password": password}, cookie="")
        cookie = self.response_headers.get(b"set-cookie", b"").decode().split(";")[0]
        return status, body, cookie

    async def test_portal_role_matrix_and_no_rejected_session(self):
        for role in ("OWNER","BRANCH_MANAGER","CASHIER","CHAKKI_WORKER"):
            with self.engine.begin() as db:
                db.exec_driver_sql("UPDATE employees SET role=? WHERE username='fixture.cashier'",(role,))
            portal="owner" if role=="OWNER" else "staff"
            other="staff" if portal=="owner" else "owner"
            data={"username":"fixture.cashier","password":fixtures.TEST_PASSWORD,"portal":portal}
            status,body=await self.request("POST",f"/auth/{other}/login",data,cookie="")
            self.assertEqual(status,403,body)
            self.assertNotIn("id",body)
            self.assertNotIn(b"set-cookie",self.response_headers)
            self.assertEqual((await self.request("GET","/auth/me",cookie=""))[0],401)
            status,body=await self.request("POST",f"/auth/{portal}/login",data,cookie="")
            self.assertEqual(status,200,body)
            self.assertEqual(body["role"],role)
            token=self.response_headers[b"set-cookie"].decode().split(";")[0]
            self.assertEqual((await self.request("GET","/auth/me",cookie=token))[0],200)
            self.assertEqual((await self.request("POST","/auth/logout",cookie=token))[0],200)
            self.assertEqual((await self.request("GET","/auth/me",cookie=token))[0],401)

    async def test_portal_rate_limit_shared_and_origin_protected(self):
        for portal in ("owner","staff","owner","staff","owner"):
            self.assertEqual((await self.request("POST",f"/auth/{portal}/login",{
                "username":"fixture.cashier","password":"incorrect"},cookie=""))[0],401)
        self.assertEqual((await self.request("POST","/auth/staff/login",{
            "username":"fixture.cashier","password":fixtures.TEST_PASSWORD},cookie=""))[0],429)
        self.assertEqual((await self.request("POST","/auth/owner/login",{
            "username":"fixture.pf","password":fixtures.TEST_PASSWORD},cookie="",
            headers=[(b"origin",b"https://untrusted.test")]))[0],403)

    async def test_login_hash_expire_and_logout_offline(self):
        with self.engine.connect() as db:
            self.assertTrue(db.exec_driver_sql("SELECT password_hash FROM employees LIMIT 1").scalar().startswith("$argon2id$"))
        self.assertEqual((await self.request("GET", "/products", cookie=""))[0], 401)
        status, body, token = await self.login("fixture.pf")
        self.assertEqual(status, 200)
        self.assertEqual(body["role"], "OWNER")
        self.assertNotIn("password_hash", body)
        header = self.response_headers[b"set-cookie"]
        self.assertIn(b"HttpOnly", header)
        self.assertIn(b"SameSite=strict", header)
        self.assertEqual((await self.request("GET", "/auth/me", cookie=token))[0], 200)
        with self.engine.begin() as db:
            db.exec_driver_sql("UPDATE employee_sessions SET expires_at=? WHERE token_hash=?", (int(time()) - 1, digest(token.split("=", 1)[1])))
        self.assertEqual((await self.request("GET", "/auth/me", cookie=token))[0], 401)
        _, _, token = await self.login("fixture.pf")
        self.assertEqual((await self.request("POST", "/auth/logout", cookie=token))[0], 200)
        self.assertEqual((await self.request("GET", "/auth/me", cookie=token))[0], 401)

    async def test_rate_limit_and_cross_origin_rejection(self):
        for _ in range(5):
            self.assertEqual((await self.login("fixture.pf", "incorrect"))[0], 401)
        self.assertEqual((await self.login("fixture.pf"))[0], 429)
        result = await self.request("POST", "/auth/login", {"username": "fixture.pf", "password": fixtures.TEST_PASSWORD},
                                    headers=[(b"origin", b"https://untrusted.test")])
        self.assertEqual(result[0], 403)

    async def test_cashier_permissions_and_branch_boundaries(self):
        status, product = await self.request("POST", "/products", self.product)
        self.assertEqual(status, 200)
        cookie = self.cookies["CASHIER"]
        self.assertEqual((await self.request("GET", "/pricing", cookie=cookie))[0], 403)
        self.assertEqual((await self.request("GET", "/employees", cookie=cookie))[0], 403)
        self.assertEqual((await self.request("GET", "/products?archived=true", cookie=cookie))[0], 403)
        self.assertEqual((await self.request("POST", "/products", self.product, cookie=cookie))[0], 403)
        for url in ("/products", "/products/1", "/inventory/barcode?barcode=001002"):
            status, body = await self.request("GET", url, cookie=cookie)
            self.assertEqual(status, 200)
            self.assertNotIn("purchase_price", json.dumps(body))
            self.assertNotIn("gross_profit", json.dumps(body))
        self.assertEqual((await self.request("GET", "/products?branch_id=2", cookie=cookie))[0], 403)
        self.assertEqual((await self.request("GET", "/products", cookie=cookie, headers=[(b"x-branch-id", b"2")]))[0], 403)
        history = await self.request("GET", f"/products/{product['id']}/stock-movements")
        self.assertIsNotNone(history[1]["movements"][0]["actor_id"])

    async def test_reset_forces_password_change_and_deactivation_revokes(self):
        data = {"full_name": "Demo Manager Test", "username": "manager.test", "role": "BRANCH_MANAGER",
                "branch_ids": [1], "grants": ["inventory"], "password": fixtures.TEST_PASSWORD}
        status, employee = await self.request("POST", "/employees", data)
        self.assertEqual(status, 200)
        path = f"/employees/{employee['id']}"
        _, _, token = await self.login(data["username"])
        self.assertEqual((await self.request("GET", "/products", cookie=token))[0], 403)
        self.assertEqual((await self.request("POST", "/auth/password", {
            "current_password": fixtures.TEST_PASSWORD, "password": "NewPasswordOnlyFixture-9!"
        }, cookie=token))[0], 200)
        self.assertEqual((await self.request("GET", "/auth/me", cookie=token))[0], 401)
        _, _, token = await self.login(data["username"], "NewPasswordOnlyFixture-9!")
        self.assertEqual((await self.request("GET", "/products", cookie=token))[0], 200)
        self.assertEqual((await self.request("GET", "/pricing", cookie=token))[0], 403)
        profile = {key: value for key, value in data.items() if key != "password"}
        self.assertEqual((await self.request("PUT", path, {**profile, "grants": ["prices"]}))[0], 200)
        self.assertEqual((await self.request("GET", "/auth/me", cookie=token))[0], 401)
        _, _, token = await self.login(data["username"], "NewPasswordOnlyFixture-9!")
        # Cost prices and profit stay with the owner, whatever the account record lists.
        self.assertEqual((await self.request("GET", "/pricing", cookie=token))[0], 403)
        self.assertNotIn("prices", (await self.request("GET", "/auth/me", cookie=token))[1]["permissions"])
        self.assertNotIn("purchase_price", json.dumps((await self.request("GET", "/products", cookie=token))[1]))
        self.assertEqual((await self.request("POST", path + "/reset-password", {"password": fixtures.TEST_PASSWORD}))[0], 200)
        self.assertEqual((await self.request("GET", "/auth/me", cookie=token))[0], 401)
        _, _, token = await self.login(data["username"])
        del data["password"]
        self.assertEqual((await self.request("PUT", path, {**data, "active": False}))[0], 200)
        self.assertEqual((await self.request("GET", "/auth/me", cookie=token))[0], 401)
        self.assertEqual((await self.login(data["username"]))[0], 401)

    async def test_last_owner_and_append_only_audit(self):
        with self.engine.begin() as db:
            db.exec_driver_sql("UPDATE employees SET active=0 WHERE username IN ('fixture.pwd','fixture.gt')")
        response = await self.request("PUT", "/employees/1", {
            "username": "fixture.pf", "full_name": "PF", "role": "OWNER", "active": False, "branch_ids": [1],
        })
        self.assertEqual(response[0], 409)
        await self.login("fixture.pf", "incorrect")
        status, body = await self.request("GET", "/employees/activity")
        self.assertEqual(status, 200)
        self.assertIn("LOGIN_FAILED", json.dumps(body))
        self.assertNotIn("incorrect", json.dumps(body))
        with self.engine.begin() as db, self.assertRaises(IntegrityError):
            db.exec_driver_sql("DELETE FROM employee_activity")
