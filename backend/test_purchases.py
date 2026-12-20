import asyncio
from uuid import uuid4
import unittest
from unittest.mock import patch

import test_pos


class PurchaseTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_pos.POSTests.setUp
    request = test_pos.POSTests.request
    add = test_pos.POSTests.add
    line = staticmethod(test_pos.POSTests.line)
    order = staticmethod(test_pos.POSTests.order)
    product_data = test_pos.POSTests.product_data

    def key(self, **values):
        return {"operation_id":str(uuid4()), **values}

    async def create_draft(self, product, *, quantity="2000", unit="gram", **changes):
        status, supplier = await self.request("POST","/suppliers",{"name":"Test Grain Supplier","branch_ids":[1]})
        self.assertEqual(status,200,supplier)
        body = self.key(supplier_id=supplier["id"],invoice="INV-A",purchase_date="2026-12-05",discount="5",freight="10",
                        lines=[dict(product_id=product["id"],quantity=quantity,unit=unit,unit_cost="120")],**changes)
        return await self.request("POST","/purchases/drafts",body)

    async def test_receipt_average_return_and_pos_fulfillment(self):
        product = await self.add(selling_price="90")
        status,draft = await self.create_draft(product)
        self.assertEqual(status,200,draft)
        path = "/products/"+str(product["id"])
        self.assertEqual((await self.request("GET",path))[1]["stock_quantity"],"5.000")
        receive = f"/purchases/drafts/{draft['id']}/receive"
        payload = self.key()
        results = await asyncio.gather(*[self.request("POST",receive,payload) for _ in range(2)])
        self.assertEqual(results[0],results[1])
        status,purchase = results[0]
        self.assertEqual(status,200,purchase)
        self.assertEqual((await self.request("GET",path))[1]["stock_quantity"],"7.000")
        self.assertEqual((await self.request("GET",path))[1]["selling_price"],"90.00")
        detail = "/purchases/"+str(purchase["id"])
        data = (await self.request("GET",detail))[1]
        self.assertEqual((data["total"],data["outstanding"]),("245.00","245.00"))
        self.assertTrue(data["lines"][0]["selling_below_cost"])
        self.assertEqual(data["lines"][0]["average_cost"],"92.14")
        status,sale = await self.request("POST","/pos/sales",self.order(self.line(product,"1")))
        self.assertEqual(status,200,sale)
        ret = self.key(item_id=data["lines"][0]["id"],quantity="1",unit="kg",reason="Damaged goods")
        status,result = await self.request("POST",detail+"/returns",ret)
        self.assertEqual(status,200,result)
        self.assertEqual(await self.request("POST",detail+"/returns",ret),(200,result))
        self.assertEqual((await self.request("POST",detail+"/returns",self.key(**{k:v for k,v in ret.items() if k!="operation_id" and k!="quantity"},quantity="2")))[0],422)
        data = (await self.request("GET",detail))[1]
        self.assertEqual((data["credit"],data["outstanding"]),("122.50","122.50"))
        status, ledger = await self.request("GET", f"/suppliers/{data['supplier_id']}")
        self.assertEqual(status,200,ledger)
        self.assertEqual((ledger["entries"][0]["kind"],ledger["entries"][0]["amount"]),("RETURN","122.50"))
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT carrying_cost FROM fulfillment_costs").scalar_one(),"9214286")
            self.assertEqual(db.exec_driver_sql("SELECT carrying_cost FROM purchase_returns").scalar_one(),"9214286")
            self.assertEqual(db.exec_driver_sql("SELECT carrying FROM inventory_costs").scalar_one(),"46071428")

    async def test_supplier_permissions_and_atomic_payment_failure(self):
        product = await self.add()
        status,draft = await self.create_draft(product)
        self.assertEqual(status,200,draft)
        receive = f"/purchases/drafts/{draft['id']}/receive"
        self.assertEqual((await self.request("GET","/suppliers",cookie=self.cookies["CASHIER"]))[0],403)
        with patch.dict("os.environ",{"UTILITY_STORE_BRANCH_CODE":"PWD"}):
            self.assertEqual((await self.request("POST",receive,self.key()))[0],404)
        bad = self.key(payment={"account_id":999,"method":"CASH","amount":"10"})
        self.assertEqual((await self.request("POST",receive,bad))[0],422)
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM purchases").scalar_one(),0)
            self.assertEqual(db.exec_driver_sql("SELECT stock_quantity FROM branch_inventory").scalar_one(),5000)
        with self.engine.begin() as db:
            account = db.exec_driver_sql("SELECT id FROM receiving_accounts WHERE branch_id=1 AND method='CASH'").scalar_one()
        status,purchase = await self.request("POST",receive,self.key(payment={"account_id":account,"method":"CASH","amount":"45"}))
        self.assertEqual(status,200,purchase)
        path = f"/purchases/{purchase['id']}"
        status,detail = await self.request("GET",path)
        self.assertEqual((status,detail["paid"],detail["outstanding"]),(200,"45.00","200.00"))
        status,account = await self.request("POST","/payments/accounts",{"method":"JAZZCASH","name":"Test outgoing wallet"})
        self.assertEqual(status,200,account)
        settlement = self.key(account_id=account["id"],method="JAZZCASH",amount="200",reference="Outgoing-001")
        status,record = await self.request("POST",path+"/payments",settlement)
        self.assertEqual(status,200,record)
        detail = (await self.request("GET",path))[1]
        self.assertEqual((detail["pending"],detail["outstanding"]),("200.00","200.00"))
        decision = self.key(decision="VERIFIED",reason="Matched the outgoing transaction")
        self.assertEqual((await self.request("POST",f"{path}/payments/{record['id']}/decision",decision))[0],200)
        self.assertEqual((await self.request("GET",path))[1]["outstanding"],"0.00")

    async def test_reject_fractional_packages_and_service(self):
        product = await self.add(product_type="PACKAGED",unit="packet")
        status,_ = await self.create_draft(product,quantity="1.5",unit="packet")
        self.assertEqual(status,422)
        service = await self.add(name="Grinding",barcode=None,product_type="SERVICE",purchase_price="0",stock_quantity="0")
        supplier = (await self.request("GET","/suppliers"))[1][0]
        body = self.key(supplier_id=supplier["id"],invoice="INV-B",purchase_date="2026-12-05",
                        lines=[dict(product_id=service["id"],quantity="1",unit="kg",unit_cost="20")])
        self.assertEqual((await self.request("POST","/purchases/drafts",body))[0],404)

    async def test_held_invoice_records_cost_at_release(self):
        product = await self.add()
        status, wallet = await self.request("POST","/payments/accounts",{"method":"JAZZCASH","name":"Test incoming wallet"})
        self.assertEqual(status,200,wallet)
        status, held = await self.request("POST","/pos/sales",self.key(items=[self.line(product,"1")],payments=[
            {"account_id":wallet["id"],"method":"JAZZCASH","amount":"100","transaction_reference":"HOLD-COST"}
        ]))
        self.assertEqual(status,200,held)
        status,draft = await self.create_draft(product)
        self.assertEqual(status,200,draft)
        self.assertEqual((await self.request("POST",f"/purchases/drafts/{draft['id']}/receive",self.key()))[0],200)
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM fulfillment_costs").scalar_one(),0)
            self.assertEqual(db.exec_driver_sql("SELECT purchase_cost FROM sale_items").scalar_one(),8000)
        payment = (await self.request("GET","/payments/verification"))[1]["records"][0]
        self.assertEqual((await self.request("POST",f"/payments/{payment['id']}/decision",self.key(decision="VERIFIED",confirmed=True)))[0],200)
        status,sale = await self.request("POST",f"/payments/invoices/{held['id']}/release",self.key())
        self.assertEqual((status,sale["total"]),(200,"100.00"))
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT carrying_cost FROM fulfillment_costs").scalar_one(),"9214286")
            self.assertEqual(db.exec_driver_sql("SELECT purchase_cost FROM sale_items").scalar_one(),8000)

    async def test_partial_receipt_race_and_final_allocation(self):
        product = await self.add()
        status,draft = await self.create_draft(product)
        self.assertEqual(status,200,draft)
        url = f"/purchases/drafts/{draft['id']}/receive"
        payload = self.key(lines=[{"product_id":product["id"],"quantity":"1250","unit":"gram"}])
        first = await self.request("POST",url,payload)
        self.assertEqual(first[0],200,first)
        self.assertEqual(await self.request("POST",url,payload),first)
        self.assertEqual((await self.request("GET","/purchases/drafts"))[1][0]["received"],{str(product["id"]):1250})
        more = [self.request("POST",url,self.key(lines=[{"product_id":product["id"],"quantity":"750","unit":"gram"}])) for _ in range(2)]
        attempts = await asyncio.gather(*more)
        self.assertCountEqual([item[0] for item in attempts],[200,409])
        history = (await self.request("GET","/purchases?search=INV-A"))[1]["records"]
        self.assertEqual({r["invoice"] for r in history},{"INV-A"})
        self.assertEqual({r["total"] for r in history},{"153.13","91.87"})
        self.assertEqual((await self.request("GET","/purchases/drafts"))[1],[])
        self.assertEqual((await self.request("GET",f"/products/{product['id']}"))[1]["stock_quantity"],"7.000")
        self.assertEqual((await self.request("POST",url,self.key()))[0],409)

    async def test_accounting_trial_balance_and_immutable_posting(self):
        from sqlalchemy.exc import IntegrityError
        product = await self.add()
        status,draft = await self.create_draft(product)
        self.assertEqual(status,200,draft)
        self.assertEqual((await self.request("POST",f"/purchases/drafts/{draft['id']}/receive",self.key()))[0],200)
        status,sale = await self.request("POST","/pos/sales",self.order(self.line(product,"1"),cash="100"))
        self.assertEqual(status,200,sale)
        status,trial = await self.request("GET","/accounting/trial-balance")
        self.assertEqual(status,200,trial)
        self.assertEqual(trial["debit"],trial["credit"])
        balances = {line["code"]:int(line["balance"]) for line in trial["accounts"]}
        self.assertEqual((balances["INVENTORY"],balances["SUPPLIER_PAYABLE"],balances["CUSTOMER_DEPOSITS"]),
                         (55286,-24500,0))
        report = (await self.request("GET","/accounting/profit-loss"))[1]
        self.assertEqual((report["revenue"],report["expenses"],report["net"]),("10000","9214","786"))
        self.assertEqual((await self.request("GET","/accounting/ledger",cookie=self.cookies["CASHIER"]))[0],403)
        with patch.dict("os.environ",{"UTILITY_STORE_BRANCH_CODE":"PWD"}):
            self.assertEqual((await self.request("GET","/accounting/ledger"))[1]["records"],[])
        with self.engine.begin() as db:
            with self.assertRaises(IntegrityError):
                db.exec_driver_sql("UPDATE journal_lines SET amount=1")
            with self.assertRaises(IntegrityError):
                db.exec_driver_sql("DELETE FROM journal_postings")
            entry = db.exec_driver_sql("""INSERT INTO journal_entries
                (branch_id,reference_type,reference_id,description,business_date) VALUES(1,'TEST','1','Invalid','2026-12-05')""").lastrowid
            account = db.exec_driver_sql("SELECT id FROM ledger_accounts WHERE branch_id=1 LIMIT 1").scalar_one()
            db.exec_driver_sql("INSERT INTO journal_lines VALUES (?,?,?,?,?)",(entry,1,1,account,500))
            db.exec_driver_sql("INSERT INTO journal_lines VALUES (?,?,?,?,?)",(entry,1,2,account,-400))
            with self.assertRaises(IntegrityError):
                db.exec_driver_sql("INSERT INTO journal_postings VALUES (?)",(entry,))

    async def test_supplier_payment_grants_and_journal_failure_atomicity(self):
        product = await self.add()
        status,draft = await self.create_draft(product)
        self.assertEqual(status,200,draft)
        url = f"/purchases/drafts/{draft['id']}/receive"
        with self.engine.begin() as db:
            db.exec_driver_sql("""UPDATE employees SET role='BRANCH_MANAGER',grants='["goods_receipt"]'
                WHERE username='fixture.cashier'""")
            account_id = db.exec_driver_sql("SELECT id FROM receiving_accounts WHERE branch_id=1 AND method='CASH'").scalar_one()
            db.exec_driver_sql("""CREATE TRIGGER reject_purchase_post BEFORE INSERT ON journal_entries
                WHEN NEW.reference_type='PURCHASE_RECEIPT' BEGIN SELECT raise(ABORT,'fixture'); END""")
        paid = self.key(payment={"method":"CASH","account_id":account_id,"amount":"20"})
        self.assertEqual((await self.request("POST",url,paid,cookie=self.cookies["CASHIER"]))[0],403)
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.request("POST",url,paid))[0],503)
        with self.engine.begin() as db:
            for table in ("purchases","purchase_items","supplier_payments","purchase_operations"):
                expected = 1 if table=="purchase_operations" else 0
                self.assertEqual(db.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one(),expected)
            self.assertEqual(db.exec_driver_sql("SELECT stock_quantity FROM branch_inventory").scalar_one(),5000)
            self.assertEqual(int(db.exec_driver_sql("SELECT carrying FROM inventory_costs").scalar_one()),40000000)
            db.exec_driver_sql("DROP TRIGGER reject_purchase_post")
            db.exec_driver_sql("""UPDATE employees SET grants='["goods_receipt","supplier_payments"]'
                WHERE username='fixture.cashier'""")
        result = await self.request("POST",url,paid,cookie=self.cookies["CASHIER"])
        self.assertEqual(result[0],200,result)
        history = (await self.request("GET",f"/purchases/{result[1]['id']}"))[1]
        self.assertEqual(history["paid"],"20.00")

    async def test_large_integer_paisa_remains_exact(self):
        from accounting import post
        amount = 99999999999999999999
        with self.engine.begin() as db:
            post(db,1,"TEST_LARGE","1","Large exact values",None,[("INVENTORY",amount),("OPENING",-amount)])
        status,report = await self.request("GET","/accounting/trial-balance")
        self.assertEqual(status,200,report)
        self.assertEqual((report["debit"],report["credit"]),(str(amount),str(amount)))
