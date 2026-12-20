"""Funds workflows on isolated SQLite databases."""
import asyncio
import unittest

from sqlalchemy.exc import IntegrityError

import test_accounting_opening


class FundsTests(unittest.IsolatedAsyncioTestCase):
    fixture = test_accounting_opening.OpeningAccountingTests
    setUp = fixture.setUp
    request = fixture.request
    add = fixture.add
    line = staticmethod(fixture.line)
    product_data = fixture.product_data
    key = fixture.key
    create_draft = fixture.create_draft
    balance = fixture.balance

    async def post(self,path,**values):
        status,result = await self.request("POST",path,self.key(reason="Verified test fixture",**values))
        self.assertEqual(status,200,result)
        return result["id"]

    async def wallet(self,name="Fixture wallet"):
        status,data = await self.request("POST","/payments/accounts",{"name":name,"method":"JAZZCASH"})
        self.assertEqual(status,200,data)
        return data["id"]

    async def cash(self):
        return (await self.request("GET","/payments/accounts"))[1][0]["id"]

    async def decision(self,event,status="CONFIRMED",**data):
        return await self.post(f"/funds/events/{event}/decision",status=status,checked=True,**data)

    async def test_transfers_clearing_capital_withdrawal_reversal_and_rollback(self):
        cash = await self.cash()
        wallet = await self.wallet()
        await self.post("/funds/equity/CAPITAL",account_id=cash,amount="250")
        params = self.key(source_account=cash,destination_account=wallet,amount="100",reference="MOVE-1",reason="Float")
        with self.engine.begin() as db:
            db.exec_driver_sql("""CREATE TRIGGER fail_dispatch BEFORE INSERT ON journal_entries
                WHEN NEW.reference_type='TRANSFER_DISPATCH' BEGIN SELECT raise(ABORT,'fixture'); END""")
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.request("POST","/funds/transfers",params))[0],503)
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM finance_references").scalar_one(),0)
            db.exec_driver_sql("DROP TRIGGER fail_dispatch")
        results = await asyncio.gather(*[self.request("POST","/funds/transfers",params) for _ in range(2)])
        self.assertEqual(results[0],results[1])
        self.assertEqual(results[0][0],200,results)
        event = results[0][1]["id"]
        b = await self.balance()
        self.assertEqual((b[f"FUNDS:{cash}"],b[f"FUNDS:{wallet}"],b["FUNDS_CLEARING"]),(15000,0,10000))
        await self.decision(event)
        b = await self.balance()
        self.assertEqual((b[f"FUNDS:{wallet}"],b["FUNDS_CLEARING"]),(10000,0))
        url = f"/funds/events/{event}/reverse"
        data = self.key(status="CONFIRMED",checked=True,reference="RECOVER-1",reason="Verified return")
        first = await self.request("POST",url,data)
        self.assertEqual(first[0],200,first)
        self.assertEqual(await self.request("POST",url,data),first)
        self.assertEqual((await self.request("POST",url,self.key(status="CONFIRMED",checked=True,reference="RECOVER-2",reason="Duplicate")))[0],409)
        await self.post("/funds/equity/WITHDRAWAL",account_id=cash,amount="30")
        await self.post("/funds/balance-checks",account_id=cash,amount="212")
        dashboard = (await self.request("GET","/funds"))[1]
        a = next(item for item in dashboard["accounts"] if item["id"]==cash)
        self.assertEqual((a["ledger_balance"],a["verified_balance"]["amount"]),("22000","21200"))
        pnl = (await self.request("GET","/accounting/profit-loss"))[1]
        self.assertEqual((pnl["revenue"],pnl["expenses"]),("0","0"))
        self.assertEqual((await self.request("GET","/funds",cookie=self.cookies["CASHIER"]))[0],403)
        self.assertEqual((await self.request("GET","/funds",headers=[(b"x-branch-id",b"2")]))[0],403)

    async def test_refund_blocks_held_release_and_never_restocks(self):
        product = await self.add()
        wallet = await self.wallet()
        status,sale = await self.request("POST","/pos/sales",self.key(items=[self.line(product,"1")],payments=[
            dict(account_id=wallet,method="JAZZCASH",amount="100",transaction_reference="SALE-200")]))
        self.assertEqual(status,200,sale)
        payment = (await self.request("GET","/payments/verification"))[1]["records"][0]["id"]
        self.assertEqual((await self.request("POST",f"/payments/{payment}/decision",self.key(decision="VERIFIED",confirmed=True)))[0],200)
        refund = await self.post("/funds/customer-refunds",payment_id=payment,amount="70")
        self.assertEqual((await self.request("POST","/funds/customer-refunds",self.key(payment_id=payment,amount="31",reason="Excess")))[0],409)
        path = f"/payments/invoices/{sale['id']}/release"
        self.assertEqual((await self.request("POST",path,self.key()))[1]["error"]["code"],"refund_in_progress")
        self.assertEqual((await self.balance())["CUSTOMER_DEPOSITS"],-10000)
        await self.decision(refund,"PENDING_VERIFICATION",reference="REFUND-200")
        await self.decision(refund)
        self.assertEqual((await self.balance())["CUSTOMER_DEPOSITS"],-3000)
        self.assertEqual((await self.request("POST",path,self.key()))[0],409)
        self.assertEqual((await self.request("GET",f"/pos/sales/{sale['id']}"))[1]["refunded_amount"],"70.00")
        self.assertEqual((await self.request("GET",f"/products/{product['id']}"))[1]["stock_quantity"],"5.000")
        rejected = await self.post("/funds/customer-refunds",payment_id=payment,amount="30")
        await self.decision(rejected,"REJECTED")
        self.assertEqual((await self.balance())["CUSTOMER_DEPOSITS"],-3000)
        self.assertFalse((await self.request("GET","/payments/release-queue"))[1]["records"])

    async def test_inventory_withdrawal_and_confirmed_supplier_refund_or_credit(self):
        item = await self.add()
        cash = await self.cash()
        await self.post("/funds/equity/CAPITAL",account_id=cash,amount="500")
        status,draft = await self.create_draft(item)
        self.assertEqual(status,200,draft)
        url = f"/purchases/drafts/{draft['id']}/receive"
        status,purchase = await self.request("POST",url,self.key(payment={"method":"CASH","account_id":cash,"amount":"245"}))
        self.assertEqual(status,200,purchase)
        path = f"/purchases/{purchase['id']}"
        receipt = (await self.request("GET",path))[1]
        self.assertEqual((await self.request("POST",path+"/returns",self.key(item_id=receipt["lines"][0]["id"],quantity="1",
            unit="kg",reason="Supplier accepted return")))[0],200)
        supplier = receipt["supplier_id"]
        status,draft = await self.request("POST","/purchases/drafts",self.key(supplier_id=supplier,invoice="OTHER",
            purchase_date="2026-12-07",lines=[{"product_id":item["id"],"quantity":"1","unit":"kg","unit_cost":"120"}]))
        self.assertEqual(status,200,draft)
        status,target = await self.request("POST",f"/purchases/drafts/{draft['id']}/receive",self.key())
        self.assertEqual(status,200,target)
        applied = await self.post("/funds/supplier-credits",source_purchase=purchase["id"],destination_purchase=target["id"],amount="50")
        await self.post(f"/funds/events/{applied}/reverse",status="CONFIRMED",checked=True)
        self.assertEqual((await self.balance())["SUPPLIER_CREDIT"],12250)
        await self.post("/funds/supplier-credits",source_purchase=purchase["id"],destination_purchase=target["id"],amount="50")
        refund = await self.post("/funds/supplier-refunds",source_purchase=purchase["id"],destination_account=cash,amount="72.50")
        self.assertEqual((await self.balance())["SUPPLIER_CREDIT"],7250)
        await self.decision(refund)
        b = await self.balance()
        self.assertEqual((b["SUPPLIER_CREDIT"],b["SUPPLIER_PAYABLE"]),(0,-7000))
        self.assertEqual((await self.request("GET",path))[1]["refund_due"],"0.00")
        await self.post("/funds/inventory-withdrawals",product_id=item["id"],quantity="1",unit="kg")
        stock = (await self.request("GET",f"/products/{item['id']}"))[1]
        self.assertEqual(stock["stock_quantity"],"6.000")
        ledger = await self.balance()
        self.assertGreater(ledger["OWNER_WITHDRAWALS"],0)
        with self.engine.begin() as conn:
            with self.assertRaises(IntegrityError):
                conn.exec_driver_sql("DELETE FROM finance_events")

    async def test_fulfilled_refund_race_and_no_inventory_return(self):
        product = await self.add()
        cash = await self.cash()
        order = test_accounting_opening.test_purchases.PurchaseTests.order(self.line(product,"1"),cash="100")
        status,sale = await self.request("POST","/pos/sales",order)
        self.assertEqual(status,200,sale)
        sources = (await self.request("GET","/funds/refund-sources"))[1]
        payment = sources[0]["id"]
        start = [self.request("POST","/funds/customer-refunds",self.key(payment_id=payment,amount="100",reason="Requested refund"))
                 for _ in range(2)]
        results = await asyncio.gather(*start)
        self.assertCountEqual([r[0] for r in results],[200,409])
        refund = next(r[1]["id"] for r in results if r[0]==200)
        await self.decision(refund,"PENDING_VERIFICATION")
        confirm = [self.request("POST",f"/funds/events/{refund}/decision",self.key(status="CONFIRMED",checked=True,reason="Cash payout verified"))
                   for _ in range(2)]
        results = await asyncio.gather(*confirm)
        self.assertCountEqual([r[0] for r in results],[200,409])
        b = await self.balance()
        self.assertEqual((b[f"FUNDS:{cash}"],b["SALES_REFUNDS"],b["COGS"]),(0,10000,8000))
        receipt = (await self.request("GET",f"/pos/sales/{sale['id']}"))[1]
        self.assertEqual((receipt["invoice_payment_status"],receipt["outstanding_amount"]),("REFUNDED","0.00"))
        self.assertEqual((await self.request("GET",f"/products/{product['id']}"))[1]["stock_quantity"],"4.000")
