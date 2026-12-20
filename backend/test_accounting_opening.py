"""Step 12.2 accounting checks on isolated branch databases."""
import asyncio
import unittest
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

import test_purchases
from accounting import pk_date


class OpeningAccountingTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_purchases.PurchaseTests.setUp
    request = test_purchases.PurchaseTests.request
    add = test_purchases.PurchaseTests.add
    line = staticmethod(test_purchases.PurchaseTests.line)
    product_data = test_purchases.PurchaseTests.product_data
    key = test_purchases.PurchaseTests.key
    create_draft = test_purchases.PurchaseTests.create_draft

    async def opening_values(self):
        status,data = await self.request("GET","/accounting/opening-balances")
        self.assertEqual(status,200,data)
        return {row["code"]:row for row in data["accounts"]}

    async def balance(self):
        status,data = await self.request("GET","/accounting/trial-balance")
        self.assertEqual(status,200,data)
        self.assertEqual(data["debit"],data["credit"])
        return {row["code"]:int(row["balance"]) for row in data["accounts"]}

    async def test_opening_attestation_retry_and_branch_boundaries(self):
        url = "/accounting/opening-balances"
        values = await self.opening_values()
        funds = next(key for key in values if key.startswith("FUNDS:"))
        self.assertEqual((values[funds]["estimate"],values[funds]["status"]),(None,"UNVERIFIED"))
        body = self.key(account_code=funds,amount="125.50",effective_date=pk_date(),reason="Verified register count")
        self.assertEqual((await self.request("POST",url,body,cookie=self.cookies["CASHIER"]))[0],403)
        self.assertEqual((await self.request("POST",url,body,headers=[(b"x-branch-id",b"2")]))[0],403)
        self.assertEqual((await self.request("POST",url,{**body,"effective_date":"2099-01-01"}))[0],422)
        self.assertEqual((await self.request("POST",url,{**body,"reason":"   "}))[0],422)
        replies = await asyncio.gather(*[self.request("POST",url,body) for _ in range(2)])
        self.assertEqual(replies[0],replies[1])
        self.assertEqual((replies[0][0],replies[0][1]["status"]),(200,"RECORDED"))
        second = await self.request("POST",url,{**body,"operation_id":str(uuid4())})
        self.assertEqual(second[0],409)
        changed = await self.request("POST",url,{**body,"amount":"130"})
        self.assertEqual(changed[0],409)
        balances = await self.balance()
        self.assertEqual((balances[funds],balances["OPENING"]),(12550,-12550))
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM owner_opening_balances").scalar_one(),1)
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM employee_activity WHERE action='ACCOUNT_OPENING_APPROVED'").scalar_one(),1)
            with self.assertRaises(IntegrityError):
                db.exec_driver_sql("UPDATE owner_opening_balances SET reason='Changed'")

    async def test_verify_inventory_and_existing_supplier_total_without_reposting(self):
        await self.add()
        url = "/accounting/opening-balances"
        inventory = (await self.opening_values())["INVENTORY"]
        self.assertEqual((inventory["estimate"],inventory["status"]),("40000","ESTIMATED"))
        payload = self.key(account_code="INVENTORY",amount="400",effective_date=inventory["estimate_date"],reason="Stocktake and cost records")
        self.assertEqual((await self.request("POST",url,{**payload,"amount":"399.99"}))[0],409)
        status, data = await self.request("POST",url,payload)
        self.assertEqual((status,data["status"],data["journal_id"]),(200,"VERIFIED_EXISTING",None))
        self.assertEqual((await self.balance())["INVENTORY"],40000)
        self.assertEqual((await self.request("POST",url,self.key(account_code="CUSTOMER_RECEIVABLES",
            amount="0",effective_date=pk_date(),reason="Verified no customer amounts outstanding")))[1]["status"],"VERIFIED_ZERO")
        status, first = await self.request("POST","/suppliers",{"name":"Verified supplier","branch_ids":[1]})
        self.assertEqual(status,200,first)
        route = f"/suppliers/{first['id']}/adjustments"
        self.assertEqual((await self.request("POST",route,self.key(kind="OPENING",amount="25",reason="Prior invoice statement")))[0],200)
        supplier = (await self.opening_values())["SUPPLIER_PAYABLE"]
        self.assertEqual(supplier["estimate"],"2500")
        self.assertEqual((await self.request("POST",url,self.key(account_code="SUPPLIER_PAYABLE",amount="25",
             effective_date=supplier["estimate_date"], reason="Matched supplier statements")))[1]["status"],"VERIFIED_EXISTING")
        self.assertEqual((await self.balance())["SUPPLIER_PAYABLE"],-2500)
        status, second = await self.request("POST","/suppliers",{"name":"Other test supplier","branch_ids":[1]})
        self.assertEqual(status,200,second)
        self.assertEqual((await self.request("POST",f"/suppliers/{second['id']}/adjustments",
            self.key(kind="OPENING",amount="25",reason="Duplicates branch approval")))[0],409)

    async def test_complete_chart_reconciliation_and_financial_integration(self):
        chart = (await self.request("GET","/accounting/accounts"))[1]
        sections = {r["code"]:r["section"] for r in chart}
        self.assertEqual((sections["CUSTOMER_RECEIVABLES"],sections["OUTSTANDING_SALARIES"],sections["OWNER_WITHDRAWALS"],
                          sections["CHAKKI_PRODUCTION_COST"],sections["EXP_TELECOM"]),
                        ("ASSET","LIABILITY","EQUITY","COST_OF_GOODS_SOLD","OPERATING_EXPENSE"))
        report = (await self.request("GET","/accounting/reconciliation"))[1]
        self.assertEqual(report["migration"]["inventory_difference"],"0")
        product = await self.add()
        status,draft = await self.create_draft(product)
        self.assertEqual(status,200,draft)
        status,purchase = await self.request("POST",f"/purchases/drafts/{draft['id']}/receive",self.key())
        self.assertEqual(status,200,purchase)
        path = f"/purchases/{purchase['id']}"
        status, wallet = await self.request("POST","/payments/accounts",{"method":"JAZZCASH","name":"Verified fixture wallet"})
        self.assertEqual(status,200,wallet)
        code = f"FUNDS:{wallet['id']}"
        out = self.key(account_id=wallet["id"],method="JAZZCASH",amount="20",reference="Out-200")
        status,payment = await self.request("POST",path+"/payments",out)
        self.assertEqual(status,200,payment)
        self.assertEqual((await self.balance())[code],0)
        self.assertEqual((await self.request("POST",f"{path}/payments/{payment['id']}/decision",
             self.key(decision="VERIFIED",reason="Matched recorded outgoing transfer")))[0],200)
        self.assertEqual((await self.balance())[code],-2000)
        status,sale = await self.request("POST","/pos/sales",self.key(items=[self.line(product,"1")],payments=[
            dict(account_id=wallet["id"],method="JAZZCASH",amount="100",transaction_reference="In-200")]))
        self.assertEqual(status,200,sale)
        balances = await self.balance()
        self.assertEqual((balances[code],balances["CUSTOMER_DEPOSITS"],balances["SALES"]),(-2000,0,0))
        verification = (await self.request("GET","/payments/verification"))[1]["records"][0]
        self.assertEqual((await self.request("POST",f"/payments/{verification['id']}/decision",
             self.key(decision="VERIFIED",confirmed=True)))[0],200)
        balances = await self.balance()
        self.assertEqual((balances[code],balances["CUSTOMER_DEPOSITS"],balances["SALES"]),(8000,-10000,0))
        self.assertEqual((await self.request("POST",f"/payments/invoices/{sale['id']}/release",self.key()))[0],200)
        balances = await self.balance()
        self.assertEqual((balances["CUSTOMER_DEPOSITS"],balances["SALES"],balances["COGS"]),(0,-10000,9214))
        item = (await self.request("GET",path))[1]["lines"][0]
        self.assertEqual((await self.request("POST",path+"/returns",self.key(item_id=item["id"],quantity="1",
             unit="kg",reason="Purchase return fixture")))[0],200)
        self.assertEqual((await self.balance())["SUPPLIER_PAYABLE"],-10250)
        self.assertEqual((await self.request("POST",f"/products/{product['id']}/stock-adjustments",
             self.key(expected_stock="5",quantity="1",unit="kg",direction="decrease",reason="Stock count correction")))[0],200)
        ledger = (await self.request("GET","/accounting/ledger"))[1]["records"]
        self.assertTrue({"PURCHASE_RECEIPT","SUPPLIER_PAYMENT","CUSTOMER_PAYMENT","SALE_RELEASE","PURCHASE_RETURN","STOCK_ADJUSTMENT"}
                        .issubset({record["reference_type"] for record in ledger}))
        self.assertTrue(all(sum(int(line["amount"]) for line in record["lines"])==0 for record in ledger))
