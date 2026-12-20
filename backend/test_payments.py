import asyncio
from uuid import uuid4
import unittest

import test_pos


class PaymentTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_pos.POSTests.setUp
    request = test_pos.POSTests.request
    add = test_pos.POSTests.add
    line = staticmethod(test_pos.POSTests.line)
    product_data = test_pos.POSTests.product_data

    async def account(self, method, name=None, headers=()):
        status, row = await self.request("POST", "/payments/accounts", {
            "name": name or method, "method": method, "identifier_last4": "0123"
        }, headers=headers)
        self.assertEqual(status, 200, row)
        return row["id"]

    async def invoice(self, product, *allocations, operation_id=None):
        return await self.request("POST", "/pos/sales", {
            "operation_id": operation_id or str(uuid4()), "items": [self.line(product, "1")], "payments": allocations
        }, cookie=self.cookies["CASHIER"])

    async def test_all_digital_methods_are_pending_and_idempotent(self):
        product = await self.add()
        for method in ("JAZZCASH", "EASYPAISA", "BANK_TRANSFER"):
            account = await self.account(method)
            allocation = dict(method=method, account_id=account, amount="100", transaction_reference="DEMO-001")
            operation = str(uuid4())
            status, sale = await self.invoice(product, allocation, operation_id=operation)
            self.assertEqual(status, 200, sale)
            self.assertEqual(("HELD", "PENDING_VERIFICATION", "0.00", "100.00", "100.00"),
                tuple(sale[key] for key in ("status","invoice_payment_status","confirmed_amount","pending_amount","outstanding_amount")))
            self.assertTrue(sale["payments"][0]["account_hint"].endswith("0123"))
            self.assertNotIn("DEMO-001", str(sale))
            self.assertEqual(await self.invoice(product, allocation, operation_id=operation), (200, sale))
            self.assertEqual((await self.invoice(product, {**allocation, "transaction_reference":" demo-001 "}))[0], 409)
        totals = (await self.request("GET", "/payments/summary"))[1]
        self.assertEqual((totals["confirmed_receipts"],totals["pending"],totals["outstanding"],totals["sales_revenue"]),
                         ("0.00","300.00","300.00","0.00"))
        self.assertEqual((await self.request("GET", f"/products/{product['id']}"))[1]["stock_quantity"], "5.000")

    async def test_split_rejection_replacement_verification_and_release(self):
        product = await self.add()
        cash = await self.account("CASH", "Auxiliary register")
        jazz = await self.account("JAZZCASH")
        c = dict(method="CASH", account_id=cash, amount="40", cash_received="50")
        d = dict(method="JAZZCASH", account_id=jazz, amount="60", transaction_reference="FAILED-REF")
        self.assertEqual((await self.invoice(product, {**c,"amount":"41"}, d))[0], 422)
        self.assertEqual((await self.invoice(product, c, {**d,"amount":"59.999"}))[0], 422)
        status, sale = await self.invoice(product, c, d)
        self.assertEqual(status, 200, sale)
        self.assertEqual((sale["confirmed_amount"],sale["pending_amount"],sale["change_returned"]), ("40.00","60.00","10.00"))
        settle = f"/payments/invoices/{sale['id']}"
        key = {"operation_id":str(uuid4())}
        self.assertEqual((await self.request("POST", settle + "/release", key))[0],409)
        verification = (await self.request("GET","/payments/verification"))[1]["records"][0]
        decision = f"/payments/{verification['id']}/decision"
        self.assertEqual((await self.request("POST",decision,{**key,"decision":"REJECTED"}))[0],422)
        rejected = {**key,"decision":"REJECTED","reason":"No matching receipt"}
        self.assertEqual((await self.request("POST", decision, rejected, cookie=self.cookies["CASHIER"]))[0],403)
        status, record = await self.request("POST", decision, rejected)
        self.assertEqual((status,record["invoice_payment_status"],record["outstanding_amount"]), (200,"PARTIALLY_PAID","60.00"))
        self.assertEqual(await self.request("POST", decision, rejected), (200,record))
        replacement = {"operation_id":str(uuid4()),"payments":[{**d,"transaction_reference":"REPLACEMENT"}]}
        first = await self.request("POST", settle + "/allocations", replacement)
        self.assertEqual(first[0],200,first)
        self.assertEqual(await self.request("POST", settle + "/allocations", replacement), first)
        verification = (await self.request("GET","/payments/verification"))[1]["records"][0]
        decision = f"/payments/{verification['id']}/decision"
        self.assertEqual((await self.request("POST",decision,{**key,"decision":"VERIFIED"}))[0],409)
        requests = [self.request("POST",decision,{"operation_id":str(uuid4()),"decision":"VERIFIED","confirmed":True}) for _ in range(2)]
        results = await asyncio.gather(*requests)
        self.assertCountEqual([result[0] for result in results], [200,409])
        self.assertEqual((await self.request("GET",settle))[1]["status"],"HELD")
        self.assertEqual((await self.request("GET","/payments/release-queue"))[1]["records"][0]["id"], sale["id"])
        self.assertEqual((await self.request("POST",settle+"/release",key,cookie=self.cookies["CASHIER"]))[0],403)
        released = await self.request("POST",settle+"/release",key)
        self.assertEqual((released[0],released[1]["status"],released[1]["invoice_payment_status"]), (200,"COMPLETED","PAID"))
        self.assertEqual(await self.request("POST",settle+"/release",key), released)
        self.assertEqual((await self.request("GET", f"/products/{product['id']}"))[1]["stock_quantity"], "4.000")
        totals = (await self.request("GET","/payments/summary"))[1]
        self.assertEqual((totals["confirmed_receipts"],totals["rejected"],totals["sales_revenue"]),("100.00","60.00","100.00"))

    async def test_account_permissions_branch_and_failure_rollback(self):
        from unittest.mock import patch

        product = await self.add()
        account = await self.account("EASYPAISA")
        self.assertEqual((await self.request("GET","/payments/accounts?include_inactive=true",cookie=self.cookies["CASHIER"]))[0],403)
        self.assertEqual((await self.request("POST","/payments/accounts",{"name":"Denied","method":"CASH"},cookie=self.cookies["CASHIER"]))[0],403)
        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            self.assertEqual((await self.request("PUT", f"/payments/accounts/{account}", {"active":False}))[0],404)
            other = await self.account("EASYPAISA")
        allocation = dict(method="EASYPAISA",account_id=account,amount="100",transaction_reference="ROLLBACK")
        self.assertEqual((await self.invoice(product,{**allocation,"account_id":other}))[0],422)
        with self.engine.begin() as db:
            db.exec_driver_sql("CREATE TRIGGER fail_hold BEFORE INSERT ON sale_holds BEGIN SELECT RAISE(ABORT,'fixture'); END")
        operation = str(uuid4())
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.invoice(product,allocation,operation_id=operation))[0],503)
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM sale_payments").scalar_one(),0)
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM sales").scalar_one(),0)
            db.exec_driver_sql("DROP TRIGGER fail_hold")
        self.assertEqual((await self.invoice(product,allocation,operation_id=operation))[0],200)
