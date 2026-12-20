import asyncio
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
import test_products as fixtures


class POSTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ProductValidationTests.setUp
    request = fixtures.ProductValidationTests.request

    async def test_receipt_barcode_lookup_is_read_only_and_branch_scoped(self):
        product=await self.add()
        status,sale=await self.request('POST','/pos/sales',self.order(self.line(product,'1')),cookie=self.cookies['CASHIER'])
        self.assertEqual(status,200,sale)
        token=sale['receipt_barcode']
        self.assertEqual(token,f"CS-1-{sale['id']}")
        tables=('sales','stock_movements','journal_entries','credit_entries','employee_activity')
        def counts():
            with self.engine.connect() as connection:
                return {table:connection.exec_driver_sql('SELECT count(*) FROM '+table).scalar_one() for table in tables}
        before=counts()
        for _ in range(3):
            self.assertEqual(await self.request('GET','/pos/receipts/'+token,cookie=self.cookies['CASHIER']),(200,sale))
        self.assertEqual(counts(),before)
        self.assertEqual((await self.request('GET','/pos/receipts/'+token,cookie=''))[0],401)
        self.assertEqual((await self.request('GET',f"/pos/receipts/CS-2-{sale['id']}",cookie=self.cookies['CASHIER']))[0],404)
        self.assertEqual((await self.request('GET','/pos/receipts/'+token,cookie=self.cookies['CASHIER'],headers=[(b'x-branch-id',b'2')]))[0],403)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("UPDATE employees SET role='CHAKKI_WORKER' WHERE username='fixture.cashier'")
        self.assertEqual((await self.request('GET','/pos/receipts/'+token,cookie=self.cookies['CASHIER']))[0],403)

    @property
    def product_data(self):
        return {**self.product, "stock_quantity": "5", "purchase_price": "80", "selling_price": "100"}

    @staticmethod
    def line(product, qty, unit=None):
        return {"product_id": product["id"], "quantity": qty, "unit": unit or product["unit"],
                "expected_price": product["selling_price"]}

    @staticmethod
    def order(*items, cash="1000"):
        return {"operation_id": str(uuid4()), "payment_method": "CASH", "cash_received": cash, "items": items}

    async def test_mixed_bill_exact_cash_and_customer_safe_history(self):
        loose = await self.add()
        package = await self.add(name="Test packet", barcode="PAY-PACK", unit="packet", product_type="PACKAGED", selling_price="125")
        service = await self.add(name="Test grinding", barcode=None, product_type="SERVICE", purchase_price="0", selling_price="20", stock_quantity="0")
        order = self.order(self.line(loose, "250", "gram"), self.line(package, "2"), self.line(service, "1.5"), cash="500")
        status, sale = await self.request("POST", "/pos/sales", order, cookie=self.cookies["CASHIER"])
        self.assertEqual(status, 200, sale)
        self.assertEqual((sale["total"],sale["change_returned"],sale["payment_status"]), ("305.00","195.00","RECEIVED"))
        self.assertNotIn("purchase", json.dumps(sale))
        self.assertEqual([item["quantity"] for item in sale["items"]], ["0.25","2","1.5"])
        self.assertEqual(await self.request("GET", f"/pos/sales/{sale['id']}"), (200,sale))
        date = datetime.now(timezone(timedelta(hours=5))).date()
        history = await self.request("GET", f"/pos/sales?invoice={sale['invoice_number']}&day={date}")
        self.assertEqual(history[1]["sales"][0]["id"], sale["id"])
        self.assertEqual((await self.request("GET", f"/products/{loose['id']}"))[1]["stock_quantity"], "4.750")
        self.assertEqual((await self.request("GET", f"/products/{package['id']}"))[1]["stock_quantity"], "3.000")
        self.assertEqual((await self.request("GET", f"/products/{service['id']}"))[1]["stock_quantity"], "0.000")
        with self.engine.begin() as connection:
            self.assertEqual(connection.exec_driver_sql("SELECT purchase_cost FROM sale_items ORDER BY id").scalars().all(), [8000,8000,None])
            self.assertEqual(connection.exec_driver_sql("SELECT COUNT(*) FROM stock_movements WHERE movement_type='SALE' AND actor_id IS NOT NULL").scalar_one(), 2)
            self.assertEqual(connection.exec_driver_sql("SELECT COUNT(*) FROM employee_activity WHERE action='SALE_COMPLETED'").scalar_one(), 1)
            with self.assertRaises(IntegrityError):
                connection.exec_driver_sql("DELETE FROM sales")
        update = {"operation_id": str(uuid4()), "reason": "Changed price", "changes": [{
            "product_id": loose["id"], "previous_purchase_price":"80", "previous_selling_price":"100",
            "purchase_price":"90", "selling_price":"150",
        }]}
        self.assertEqual((await self.request("POST", "/pricing/updates", update))[0], 200)
        self.assertEqual(await self.request("GET", f"/pos/sales/{sale['id']}"), (200,sale))
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT purchase_cost FROM sale_items ORDER BY id LIMIT 1").scalar_one(), 8000)

    async def add(self, **values):
        status, row = await self.request("POST", "/products", {**self.product_data, **values})
        self.assertEqual(status, 200, row)
        return row

    async def test_idempotent_checkout_recovery_insufficient_stock_and_race(self):
        product = await self.add(stock_quantity="1")
        order = self.order(self.line(product, "1"))
        duplicate, original = await asyncio.gather(*[self.request("POST", "/pos/sales", order) for _ in range(2)])
        self.assertEqual(duplicate, original)
        self.assertEqual(original[0], 200, original)
        self.assertEqual(await self.request("GET", "/pos/operations/" + order["operation_id"]), original)
        self.assertEqual((await self.request("POST", "/pos/sales", {**order,"cash_received":"2000"}))[0],409)
        fresh = self.order(self.line(product, "1"))
        self.assertEqual((await self.request("POST", "/pos/sales", fresh))[1]["error"]["code"], "insufficient_stock")
        other = await self.add(name="Race item", barcode="RACE", stock_quantity="1")
        a, b = await asyncio.gather(*[self.request("POST", "/pos/sales", self.order(self.line(other,"1"))) for _ in range(2)])
        self.assertCountEqual([a[0],b[0]],[200,409])

    async def test_invalid_bill_and_atomic_rollback(self):
        product = await self.add(unit="packet", product_type="PACKAGED")
        for payload, status in (
            (self.order(self.line(product,"0")),422),(self.order(self.line(product,"1.5")),422),
            (self.order(self.line(product,"1"),cash="99.99"),422),
            ({**self.order(self.line(product,"1")), "payment_method":"JAZZCASH"},422),
            (self.order({**self.line(product,"1"),"expected_price":"90"}),409),
        ):
            self.assertEqual((await self.request("POST","/pos/sales",payload))[0],status)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("""CREATE TRIGGER fail_payment BEFORE INSERT ON sale_payments
                BEGIN SELECT RAISE(ABORT,'fixture payment failure'); END""")
        order = self.order(self.line(product,"1"))
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.request("POST","/pos/sales",order))[0],503)
        with self.engine.begin() as connection:
            for table in ("sales","sale_items","sale_payments"):
                self.assertEqual(connection.exec_driver_sql(f"SELECT COUNT(*) FROM {table}").scalar_one(),0)
            self.assertEqual(connection.exec_driver_sql("SELECT stock_quantity FROM branch_inventory").scalar_one(),5000)
            self.assertEqual(connection.exec_driver_sql("SELECT COUNT(*) FROM stock_movements").scalar_one(),1)
            connection.exec_driver_sql("DROP TRIGGER fail_payment")
        self.assertEqual((await self.request("POST","/pos/sales",order))[0],200)

    async def test_branch_scope_worker_manager_and_archive(self):
        product = await self.add(stock_quantity="0")
        path = f"/products/{product['id']}"
        self.assertEqual((await self.request("DELETE",path))[0],200)
        order = self.order(self.line(product,"1"))
        self.assertEqual((await self.request("POST","/pos/sales",order))[0],404)
        merch = await self.add(name="Available test",barcode="POS-200")
        status, sale = await self.request("POST","/pos/sales",self.order(self.line(merch,"1")))
        self.assertEqual(status,200)
        with patch.dict("os.environ",{"UTILITY_STORE_BRANCH_CODE":"PWD"}):
            self.assertEqual((await self.request("GET",f"/pos/sales/{sale['id']}"))[0],404)
            self.assertEqual((await self.request("POST","/pos/sales",self.order(self.line(merch,"1"))))[0],404)
        self.assertEqual([row["id"] for row in (await self.request("GET","/pos/sales"))[1]["sales"]],[sale["id"]])
        self.assertEqual((await self.request("GET","/pos/sales",cookie=self.cookies["CASHIER"]))[1]["sales"],[])
        self.assertEqual((await self.request("GET","/pos/receipts/"+sale["receipt_barcode"],cookie=self.cookies["CASHIER"]))[0],200)
        with self.engine.begin() as db:
            db.exec_driver_sql("UPDATE employees SET role='CHAKKI_WORKER' WHERE username='fixture.cashier'")
        self.assertEqual((await self.request("GET","/pos/sales",cookie=self.cookies["CASHIER"]))[0],403)
        with self.engine.begin() as db:
            db.exec_driver_sql("UPDATE employees SET role='BRANCH_MANAGER',grants='[\"pos\"]' WHERE username='fixture.cashier'")
        self.assertEqual((await self.request("GET","/pos/sales",cookie=self.cookies["CASHIER"]))[0],200)
