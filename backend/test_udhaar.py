"""Customer ledger and fulfillment tests using isolated databases."""
import asyncio
from datetime import date, timedelta
import unittest

from accounting import pk_date
import test_finance
import test_pos


class UdhaarTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_finance.FundsTests.setUp
    request = test_finance.FundsTests.request
    add = test_finance.FundsTests.add
    product_data = test_pos.POSTests.product_data
    key = test_finance.FundsTests.key
    post = test_finance.FundsTests.post
    balance = test_finance.FundsTests.balance
    cash = test_finance.FundsTests.cash
    wallet = test_finance.FundsTests.wallet

    def profile(self, **changes):
        return {"name": "Fixture customer", "phone": "03001234567", "terms_days": 15, "credit_limit": "500", **changes}

    async def customer(self, **changes):
        return await self.post("/udhaar/customers", **self.profile(**changes))

    def checkout(self, product, customer, payments=None, **credit):
        return self.key(items=[test_pos.POSTests.line(product, "1")], payments=payments or [],
                        credit={"customer_id": customer, **credit})

    def cash_payment(self, account, amount):
        return {"method": "CASH", "account_id": account, "amount": amount, "cash_received": amount}

    async def statement(self, customer):
        status, data = await self.request("GET", f"/udhaar/customers/{customer}/statement")
        self.assertEqual(status, 200, data)
        return data

    async def reconciled(self):
        status, result = await self.request("GET", "/financial-reports/reconciliation")
        self.assertEqual(status, 200, result)
        values = {item["account"]: item["difference"] for item in result["tables"][0]["rows"]}
        self.assertEqual(values["Customer receivables"], "0")
        self.assertEqual(values["Customer deposits"], "0")

    async def test_opening_aging_and_profile_permissions(self):
        customer = await self.customer()
        duplicate = self.key(**self.profile(phone="+92 300 1234567"), reason="Normalized duplicate")
        self.assertEqual((await self.request("POST", "/udhaar/customers", duplicate))[0], 409)
        self.assertEqual((await self.request("POST", "/udhaar/customers", duplicate, cookie=self.cookies["CASHIER"]))[0], 403)
        today = date.fromisoformat(pk_date())
        date_due = (today-timedelta(days=45)).isoformat()
        route = f"/udhaar/customers/{customer}/opening"
        payload = self.key(amount="125.25", effective_date=date_due, due_date=date_due, reason="Verified fixture register")
        result = await self.request("POST", route, payload)
        self.assertEqual(result[0], 200, result)
        self.assertEqual(await self.request("POST", route, payload), result)
        self.assertEqual((await self.request("POST", route, {**payload, **self.key()}))[0], 409)
        balances = await self.balance()
        self.assertEqual((balances["CUSTOMER_RECEIVABLES"], balances["OPENING"], balances["SALES"]), (12525, -12525, 0))
        aging = (await self.request("GET", "/udhaar?overdue=true"))[1]["customers"][0]["aging"]
        self.assertEqual(aging["days_31_60"], 12525)
        entry, = (await self.statement(customer))["entries"]
        self.assertEqual(entry["invoice_reference"], f"Opening #{entry['id']}")
        self.assertEqual((await self.request("GET", f"/udhaar/customers/{customer}/statement", cookie=self.cookies["PWD"]))[0], 404)
        self.assertEqual((await self.request("GET", "/udhaar", cookie=self.cookies["CASHIER"]))[0], 403)
        self.assertEqual((await self.request("GET", f"/udhaar/customers/{customer}/statement?export=csv",
                                             cookie=self.cookies["CASHIER"]))[0], 403)
        await self.reconciled()

    async def test_full_and_partial_pos_credit_limit_override_and_concurrency(self):
        customer = await self.customer(credit_limit="100")
        product = await self.add(stock_quantity="5")
        cashier = self.cookies["CASHIER"]
        body = self.checkout(product, customer)
        results = await asyncio.gather(self.request("POST", "/pos/sales", body, cookie=cashier),
                                       self.request("POST", "/pos/sales", self.checkout(product, customer), cookie=cashier))
        self.assertCountEqual([status for status, _ in results], [200, 409])
        winner = next(result for result in results if result[0]==200)
        retry = await self.request("POST", "/pos/sales", body, cookie=cashier)
        self.assertIn(retry[0], (200,409))
        self.assertEqual(winner[1]["outstanding_amount"], "100.00")
        cash = await self.cash()
        override = self.checkout(product, customer, [self.cash_payment(cash,"25")], override_reason="Owner-approved exception")
        self.assertEqual((await self.request("POST", "/pos/sales", override, cookie=cashier))[0], 403)
        code, result = await self.request("POST", "/pos/sales", override)
        self.assertEqual(code, 200, result)
        self.assertEqual((result["confirmed_amount"],result["outstanding_amount"]),("25.00","75.00"))
        self.assertEqual(await self.request("POST", "/pos/sales", override),(code,result))
        balances = await self.balance()
        self.assertEqual((balances["CUSTOMER_RECEIVABLES"],balances["SALES"],balances["COGS"],
                          balances[f"FUNDS:{cash}"],balances["CUSTOMER_DEPOSITS"]),(17500,-20000,16000,2500,0))
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM stock_movements WHERE movement_type='SALE'").scalar_one(),2)
        await self.reconciled()

    async def test_split_pending_claim_must_be_replaced_before_credit_fulfillment(self):
        customer = await self.customer()
        product = await self.add()
        cash, wallet = await self.cash(), await self.wallet()
        payment = {"method":"JAZZCASH","account_id":wallet,"amount":"25","transaction_reference":"POS-CREDIT-1"}
        body = self.checkout(product, customer, [payment,self.cash_payment(cash,"15")])
        status, held = await self.request("POST","/pos/sales",body)
        self.assertEqual(status,200,held)
        self.assertEqual((held["approved_credit"],held["pending_amount"]),("60.00","25.00"))
        release = f"/payments/invoices/{held['id']}/release"
        self.assertEqual((await self.request("POST",release,self.key()))[0],409)
        self.assertEqual((await self.balance())["CUSTOMER_RECEIVABLES"],0)
        claim = (await self.request("GET","/payments/verification"))[1]["records"][0]["id"]
        decision = self.key(decision="REJECTED",reason="No wallet credit")
        self.assertEqual((await self.request("POST",f"/payments/{claim}/decision",decision))[0],200)
        self.assertEqual((await self.request("POST",release,self.key()))[0],409)
        replace = self.key(payments=[self.cash_payment(cash,"25")])
        self.assertEqual((await self.request("POST",f"/payments/invoices/{held['id']}/allocations",replace))[0],200)
        status, invoice = await self.request("POST",release,self.key())
        self.assertEqual(status,200,invoice)
        self.assertEqual(invoice["outstanding_amount"],"60.00")
        await self.reconciled()

    async def test_grinding_on_credit_has_no_stock_movements(self):
        customer = await self.customer(credit_limit="80")
        service = await self.add(name="Fixture Grinding", barcode="UC-GRIND", product_type="SERVICE",
                                 purchase_price="0",selling_price="50",stock_quantity="0")
        order = await self.post("/chakki/orders",product_id=service["id"],grain="Wheat",kg="2")
        endpoint = f"/chakki/orders/{order}/custody"
        await self.post(endpoint,action="PROCESSING")
        await self.post(endpoint,action="READY",output="1.95")
        body = self.key(action="COLLECTED",returned="1.95",reason="Fixture collection")
        self.assertEqual((await self.request("POST",endpoint,body))[0],409)
        authorization = f"/udhaar/grinding/{order}/authorize"
        credit = {"customer_id": customer}
        for credit_request, expected_status in ((credit, 409), ({**credit, "override_reason": "Owner"}, 422)):
            payload = self.key(credit=credit_request, ceiling="100", reason="Fixture approval")
            self.assertEqual((await self.request("POST", authorization, payload))[0], expected_status)
        await self.post(f"/udhaar/customers/{customer}", **self.profile(credit_limit="100"))
        await self.post(authorization,credit=credit,ceiling="100")
        await self.post(f"/udhaar/customers/{customer}", **self.profile(credit_limit="80"))
        self.assertEqual((await self.request("POST",endpoint,body))[0],409)
        await self.post(f"/udhaar/customers/{customer}", **self.profile(credit_limit="100"))
        self.assertEqual((await self.request("POST",endpoint,body))[0],200)
        self.assertEqual((await self.request("POST",endpoint,body))[0],200)
        account = await self.statement(customer)
        self.assertEqual((account["entries"][0]["kind"],account["balance"]),("GRINDING",10000))
        balances=await self.balance()
        self.assertEqual((balances["SERVICES"],balances["INVENTORY"]),(-10000,0))
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM stock_movements").scalar_one(),0)
        await self.reconciled()

    async def test_repayment_allocation_pending_deposits_refund_and_daily_closing(self):
        customer = await self.customer()
        cash, wallet = await self.cash(), await self.wallet()
        await self.post("/closing/open",account_id=cash,day=pk_date(),verified=True,actual="0")
        first = await self.post(f"/udhaar/customers/{customer}/opening",amount="100",effective_date=pk_date(),due_date=pk_date())
        product = await self.add()
        self.assertEqual((await self.request("POST","/pos/sales",self.checkout(product,customer)))[0],200)
        second = (await self.statement(customer))["invoices"][1]["id"]
        route = f"/udhaar/customers/{customer}/repayments"
        wallet_payment = {"method":"JAZZCASH","account_id":wallet,"amount":"80","transaction_reference":"UDHAAR-RECEIPT"}
        digital = await self.post(route,payment=wallet_payment,invoice_ids=[second])
        yesterday = date.fromisoformat(pk_date()) - timedelta(days=1)
        historical_dashboard = (await self.request("GET", f"/udhaar?end={yesterday}"))[1]
        self.assertEqual(historical_dashboard["totals"]["pending"], 0)
        self.assertEqual((await self.statement(customer))["balance"],20000)
        self.assertEqual((await self.balance())[f"FUNDS:{wallet}"],0)
        duplicate = self.key(payment=wallet_payment,reason="Second use")
        self.assertEqual((await self.request("POST",route,duplicate))[0],409)
        await self.post(f"/udhaar/repayments/{digital}/decision",decision="CONFIRMED")
        account = await self.statement(customer)
        self.assertEqual([(item["id"],item["remaining"]) for item in account["invoices"]],[(first,10000),(second,2000)])
        historical = (await self.request("GET", f"/udhaar/customers/{customer}/statement?end={yesterday}"))[1]
        self.assertEqual(historical["receipts"], [])
        excess = self.key(payment=self.cash_payment(cash,"125"),allow_deposit=True,reason="Approved customer deposit")
        self.assertEqual((await self.request("POST",route,excess,cookie=self.cookies["CASHIER"]))[0],403)
        self.assertEqual((await self.request("POST",route,{**excess,"allow_deposit":False}))[0],409)
        self.assertEqual((await self.request("POST",route,excess))[0],200)
        account=await self.statement(customer)
        self.assertEqual((account["balance"],account["deposits"]),(0,500))
        refund_entry=next(item for item in account["entries"] if item["kind"]=="REPAYMENT" and item["invoice_id"]==first)
        self.assertEqual(refund_entry["invoice_reference"], f"Opening #{first}")
        await self.post(f"/udhaar/entries/{refund_entry['id']}/refund",amount="20")
        await self.post(f"/udhaar/invoices/{first}/adjust",amount="10",kind="CORRECTION")
        await self.post(f"/udhaar/invoices/{first}/adjust",amount="10",kind="WRITE_OFF")
        balances=await self.balance()
        self.assertEqual((balances["CUSTOMER_RECEIVABLES"],balances["BAD_DEBT"],balances["SALES"],balances[f"FUNDS:{cash}"]),
                         (0,1000,-10000,10500))
        closing=(await self.request("GET","/closing"))[1]["branches"][0]["registers"][0]["session"]
        self.assertEqual((closing["expected"],closing["movements"]["groups"]["customer_receipts"],
                          closing["movements"]["groups"]["customer_refunds"]),("10500","12500","-2000"))
        await self.reconciled()

    async def test_atomic_rollback_preserves_inventory_and_receivables(self):
        customer = await self.customer()
        product = await self.add()
        payload = self.checkout(product,customer)
        with self.engine.begin() as db:
            db.exec_driver_sql("""CREATE TRIGGER fixture_udhaar_fail BEFORE INSERT ON journal_entries
                WHEN NEW.reference_type='SALE_RELEASE' BEGIN SELECT raise(ABORT,'fixture'); END""")
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.request("POST","/pos/sales",payload))[0],503)
        with self.engine.begin() as db:
            for name in ("sales","credit_entries","credit_authorizations","fulfillment_costs"):
                self.assertEqual(db.exec_driver_sql(f"SELECT count(*) FROM {name}").scalar_one(),0)
            db.exec_driver_sql("DROP TRIGGER fixture_udhaar_fail")
        self.assertEqual((await self.request("POST","/pos/sales",payload))[0],200)
        await self.reconciled()

    async def test_legacy_opening_assignment_and_explicit_manager_grants(self):
        from accounting import post
        customer = await self.customer()
        manager = self.cookies["CASHIER"]
        with self.engine.begin() as db:
            db.exec_driver_sql("""UPDATE employees SET role='BRANCH_MANAGER',grants='[]'
                WHERE username='fixture.cashier'""")
            post(db,1,"OWNER_OPENING","CUSTOMER_RECEIVABLES","Fixture posted opening",None,
                 [("CUSTOMER_RECEIVABLES",5000),("OPENING",-5000)],pk_date())
        self.assertEqual((await self.request("GET","/udhaar?consolidated=true",cookie=manager))[0],403)
        with self.engine.begin() as db:
            db.exec_driver_sql("""UPDATE employees SET grants='["credit_manage"]' WHERE username='fixture.cashier'""")
        route = f"/udhaar/customers/{customer}/opening"
        payload = self.key(amount="50",effective_date=pk_date(),due_date=pk_date(),reason="Verified assignment")
        self.assertEqual((await self.request("POST",route,payload,cookie=manager))[0],403)
        self.assertEqual((await self.request("POST",route,payload))[0],409)
        self.assertEqual((await self.request("POST",route,{**payload,"already_booked":True}))[0],200)
        status, view = await self.request("GET","/udhaar?consolidated=true",cookie=manager)
        self.assertEqual(status,200,view)
        self.assertEqual(len(view["branches"]),1)
        self.assertEqual(view["totals"]["receivable"],5000)
        self.assertEqual((await self.balance())["CUSTOMER_RECEIVABLES"],5000)
        await self.reconciled()
