"""Production and customer custody workflows on isolated databases."""
import asyncio
import unittest

from accounting import post
import test_finance
import test_pos


class ChakkiTests(unittest.IsolatedAsyncioTestCase):
    setUp=test_finance.FundsTests.setUp
    request=test_finance.FundsTests.request
    add=test_finance.FundsTests.add
    product_data=test_pos.POSTests.product_data
    key=test_finance.FundsTests.key
    cash=test_finance.FundsTests.cash
    wallet=test_finance.FundsTests.wallet
    post=test_finance.FundsTests.post
    balance=test_finance.FundsTests.balance

    async def test_weighted_batch_allocation_reversal_and_branch(self):
        raw=await self.add()
        raw2=await self.add(name="Second raw",barcode="RAW2")
        flour=await self.add(name="Flour",barcode="FLOUR",stock_quantity="1")
        bran=await self.add(name="Bran",barcode="BRAN",stock_quantity="0")
        recipe=await self.post("/chakki/recipes",name="Two materials",inputs=[raw["id"],raw2["id"]],
                               outputs=[flour["id"],bran["id"]],byproducts=[bran["id"]],
                               minimum_yield=50,maximum_yield=95,tolerance="0.5",method="WEIGHT")
        batch=await self.post("/chakki/batches",recipe_id=recipe)
        endpoint=f"/chakki/batches/{batch}"
        weights=[{"product_id":item["id"],"kg":"1"} for item in (raw,raw2)]
        payload=self.key(inputs=weights,reason="Fixture weigh")
        result=await asyncio.gather(*[self.request("POST",endpoint+"/start",payload) for _ in range(2)])
        self.assertEqual(result,[(200,{"id":batch})]*2)
        self.assertEqual((await self.balance())["CHAKKI_WIP"],16000)
        self.assertEqual((await self.request("GET","/chakki",cookie=self.cookies["PWD"]))[1]["batches"],[])
        with self.engine.begin() as conn:
            post(conn,1,"EXPENSE_CASH","99","Electricity fixture",None,[("EXP_ELECTRICITY",2000),("OPENING",-2000)])
            journal=conn.exec_driver_sql("SELECT id FROM journal_entries WHERE reference_type='EXPENSE_CASH'").scalar_one()
        output=[{"product_id":flour["id"],"kg":"1.5"},{"product_id":bran["id"],"kg":"0.25"}]
        cost=[{"journal_id":journal,"account":"EXP_ELECTRICITY","amount":"20"}]
        bad=self.key(outputs=output,reason="Missing loss")
        self.assertEqual((await self.request("POST",endpoint+"/complete",bad))[0],422)
        await self.post(endpoint+"/measure",outputs=output,normal_loss="0.25")
        await self.post(endpoint+"/complete",outputs=output,normal_loss="0.25",costs=cost,costs_complete=True)
        balances=await self.balance()
        self.assertEqual((balances["CHAKKI_WIP"],balances["EXP_ELECTRICITY"],balances["INVENTORY"]),(0,0,90000))
        status, dashboard = await self.request("GET", "/owner-dashboard?period=today")
        self.assertEqual(status, 200, dashboard)
        self.assertEqual((dashboard["summary"]["production_output_cost"], dashboard["summary"]["net_profit"]), ("18000", "0"))
        with self.engine.begin() as conn:
            stock, price, carrying=conn.exec_driver_sql("""SELECT i.stock_quantity,i.selling_price,c.carrying
                FROM branch_inventory i JOIN inventory_costs c ON c.inventory_id=i.id
                WHERE i.product_id=? AND i.branch_id=1""",(flour["id"],)).one()
            self.assertEqual((stock,price,int(carrying)),(2500,10000,23429000))
            conn.exec_driver_sql("UPDATE employees SET role='CHAKKI_WORKER' WHERE username='fixture.cashier'")
        worker=self.cookies["CASHIER"]
        status, dashboard=await self.request("GET","/chakki",cookie=worker)
        self.assertEqual(status,200)
        self.assertNotIn("paisa",dashboard["batches"][0]["start"][0])
        self.assertNotIn("cost",dashboard["batches"][0]["complete"])
        self.assertEqual((await self.request("GET","/chakki?export=csv",cookie=worker))[0],403)
        correction=self.key(reason="Unauthorized test correction")
        self.assertEqual((await self.request("POST",endpoint+"/correct",correction,cookie=worker))[0],403)
        report=(await self.request("GET","/financial-reports/reconciliation"))[1]
        self.assertTrue(all(item["difference"]=="0" for item in report["tables"][0]["rows"]))
        await self.post(endpoint+"/correct")
        balances=await self.balance()
        self.assertEqual((balances["CHAKKI_WIP"],balances["EXP_ELECTRICITY"],balances["INVENTORY"]),(0,2000,88000))
        status, dashboard = await self.request("GET", "/owner-dashboard?period=today")
        self.assertEqual(status, 200, dashboard)
        self.assertEqual((dashboard["summary"]["production_output_cost"], dashboard["summary"]["net_profit"]), ("0", "-2000"))

    async def test_custody_split_payment_deposits_and_collection(self):
        service=await self.add(name="Grind",barcode="SERVICE-GRIND",product_type="SERVICE",
                               purchase_price="0",selling_price="50",stock_quantity="0")
        cash=await self.cash()
        wallet=await self.wallet()
        order=await self.post("/chakki/orders",product_id=service["id"],grain="Wheat",kg="2")
        endpoint=f"/chakki/orders/{order}"
        order_data=(await self.request("GET","/chakki"))[1]["orders"][0]
        await self.post(endpoint+"/payments",payments=[
            {"account_id":cash,"method":"CASH","amount":"25","cash_received":"25"},
            {"account_id":wallet,"method":"JAZZCASH","amount":"75","transaction_reference":"GRIND-FIXTURE"},
        ])
        self.assertEqual((await self.balance())["CUSTOMER_DEPOSITS"],-2500)
        await self.post(endpoint+"/custody",action="PROCESSING")
        await self.post(endpoint+"/custody",action="READY",output="1.95")
        self.assertFalse((await self.request("GET","/chakki"))[1]["orders"][0]["costs_complete"])
        with self.engine.begin() as conn:
            post(conn,1,"EXPENSE_CASH","99","Grinding electricity fixture",None,
                 [("EXP_ELECTRICITY",2000),("OPENING",-2000)])
            journal=conn.exec_driver_sql("SELECT id FROM journal_entries WHERE reference_type='EXPENSE_CASH'").scalar_one()
        cost={"journal_id":journal,"account":"EXP_ELECTRICITY","amount":"20"}
        await self.post(endpoint+"/costs",costs=[cost],costs_complete=True)
        duplicate=self.key(reason="Attempt to allocate the same expense again",costs=[cost])
        self.assertEqual((await self.request("POST",endpoint+"/costs",duplicate))[0],409)
        self.assertTrue((await self.request("GET","/chakki"))[1]["orders"][0]["costs_complete"])
        payment=(await self.request("GET","/payments/verification"))[1]["records"][0]["id"]
        self.assertEqual((await self.request("POST",f"/payments/{payment}/decision",self.key(decision="VERIFIED",confirmed=True)))[0],200)
        self.assertEqual((await self.request("POST",f"/payments/invoices/{order_data['sale_id']}/release",self.key()))[0],409)
        self.assertEqual((await self.balance())["SERVICES"],0)
        await self.post(endpoint+"/custody",action="COLLECTED",returned="1.95")
        result=await self.balance()
        self.assertEqual((result["SERVICES"],result["CUSTOMER_DEPOSITS"],result["INVENTORY"]),(-10000,0,0))
        self.assertEqual((result["EXP_ELECTRICITY"],result["GRINDING_DIRECT"]),(0,2000))
        with self.engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT count(*) FROM stock_movements").scalar_one(),0)

    async def test_concurrent_sale_and_atomic_production_rollback(self):
        raw=await self.add(stock_quantity="1")
        output=await self.add(name="Second product",barcode="OUTPUT",stock_quantity="0")
        recipe=await self.post("/chakki/recipes",name="Single",inputs=[raw["id"]],outputs=[output["id"]],
                               minimum_yield=1,maximum_yield=100,tolerance="1",method="WEIGHT")
        batch=await self.post("/chakki/batches",recipe_id=recipe)
        url=f"/chakki/batches/{batch}/start"
        body=self.key(inputs=[{"product_id":raw["id"],"kg":"1"}],reason="Fixture batch")
        with self.engine.begin() as db:
            db.exec_driver_sql("""CREATE TRIGGER fixture_chakki_failure BEFORE INSERT ON journal_entries
                WHEN NEW.reference_type='CHAKKI_START' BEGIN SELECT raise(ABORT,'fixture'); END""")
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.request("POST",url,body))[0],503)
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM chakki_batch_events").scalar_one(),0)
            self.assertEqual(db.exec_driver_sql("SELECT stock_quantity FROM branch_inventory WHERE product_id=?",(raw["id"],)).scalar_one(),1000)
            db.exec_driver_sql("DROP TRIGGER fixture_chakki_failure")
        sale=test_pos.POSTests.order(test_pos.POSTests.line(raw,"1"),cash="100")
        a,b=await asyncio.gather(self.request("POST",url,body),self.request("POST","/pos/sales",sale))
        self.assertCountEqual([a[0],b[0]],[200,409])

