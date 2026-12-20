"""Closing transactions and privacy on isolated fixtures."""
import asyncio
from datetime import date, timedelta
import unittest

from accounting import pk_date, post
import test_finance


class ClosingTests(unittest.IsolatedAsyncioTestCase):
    setUp=test_finance.FundsTests.setUp
    request=test_finance.FundsTests.request
    key=test_finance.FundsTests.key
    cash=test_finance.FundsTests.cash
    wallet=test_finance.FundsTests.wallet
    post=test_finance.FundsTests.post
    balance=test_finance.FundsTests.balance

    async def drawer(self):
        register=await self.cash()
        with self.engine.begin() as connection:
            worker=connection.exec_driver_sql("""UPDATE employees SET grants='["closing_submit"]'
                WHERE username='fixture.cashier' RETURNING id""").scalar_one()
        self.assertEqual((await self.request("PUT",f"/closing/registers/{register}/assignment",
            {"employee_id":worker,"assigned":True}))[0],200)
        return register

    async def test_blind_count_late_cash_reopen_and_post_variance(self):
        register=await self.drawer()
        cashier=self.cookies["CASHIER"]
        body=self.key(day=pk_date(),account_id=register,verified=True,reason="Verified drawer opening")
        self.assertEqual((await self.request("POST","/closing/open",body,cookie=cashier))[0],422)
        body["actual"]="100"
        status,session=await self.request("POST","/closing/open",body,cookie=cashier)
        self.assertEqual(status,200,session)
        base=f"/closing/{session['id']}"
        await self.post("/funds/equity/CAPITAL",account_id=register,amount="20")
        view=(await self.request("GET","/closing",cookie=cashier))[1]["branches"][0]["registers"][0]["session"]
        self.assertIsNone(view["expected"])
        self.assertEqual((await self.request("POST",base+"/counts",self.key(actual="119",reason="Physical count"),cookie=cashier))[0],422)
        counted=self.key(denominations={"100":1,"10":1,"5":1,"2":2},reason="Counted",difference_reason="Investigate missing coin")
        results=await asyncio.gather(*[self.request("POST",base+"/counts",counted,cookie=cashier) for _ in range(2)])
        self.assertEqual(results[0],results[1])
        self.assertEqual(results[0][0],200,results)
        await self.post("/funds/equity/CAPITAL",account_id=register,amount="1")
        await self.post(base+"/review",state="UNDER_REVIEW")
        self.assertEqual((await self.request("POST",base+"/review",self.key(state="APPROVED",reason="Checked")))[1]["error"]["code"],"late_activity")
        await self.post(base+"/review",state="REOPENED")
        reply = await self.request("POST",base+"/counts",
            self.key(actual="120",difference_reason="Investigate missing coin",reason="Recount"),cookie=cashier)
        self.assertEqual(reply[0],200,reply)
        await self.post(base+"/review",state="UNDER_REVIEW")
        await self.post(base+"/review",state="APPROVED")
        blocked=await self.request("POST","/funds/equity/CAPITAL",self.key(account_id=register,amount="1",reason="Late"))
        self.assertEqual(blocked[0],409,blocked)
        self.assertEqual((await self.balance())[f"FUNDS:{register}"],2100)
        await self.post(base+"/resolve",classification="POST_VARIANCE",evidence="Internal recount fixture")
        self.assertEqual((await self.balance())["CASH_VARIANCE_EXPENSE"],100)
        self.assertEqual((await self.request("POST",base+"/resolve",self.key(classification="POST_VARIANCE",evidence="Fixture",reason="Duplicate")))[0],409)
        view=(await self.request("GET","/closing"))[1]["branches"][0]["registers"][0]["session"]
        self.assertEqual([item["actual"] for item in view["counts"]],[12000,11900])
        self.assertEqual(view["state"],"APPROVED")
        self.assertFalse(view["late"])

    async def test_carry_digital_staleness_and_distinct_future_claims(self):
        cash=await self.cash()
        wallet=await self.wallet()
        yesterday=str(date.fromisoformat(pk_date())-timedelta(days=1))
        closed=await self.post("/closing/open",account_id=cash,day=yesterday,verified=True,actual="50")
        await self.post(f"/closing/{closed}/counts",actual="50")
        await self.post(f"/closing/{closed}/review",state="UNDER_REVIEW")
        await self.post(f"/closing/{closed}/review",state="APPROVED")
        opened=await self.post("/closing/open",account_id=cash,day=pk_date(),verified=True)
        baseline=(await self.request("GET","/closing"))[1]["branches"][0]
        self.assertEqual((baseline["registers"][0]["session"]["opening"],baseline["digital"][0]["difference"]),(5000,None))
        await self.post("/closing/statements",account_id=wallet,day=pk_date(),actual="0",reference="Fixture statement",checked=True)
        digital=(await self.request("GET","/closing"))[1]["branches"][0]["digital"][0]
        self.assertEqual((digital["status"],digital["difference"]),("MATCHED","0"))
        event=await self.post("/funds/equity/CAPITAL",account_id=wallet,amount="5",reference="WALLET-1")
        self.assertEqual((await self.request("GET","/closing"))[1]["branches"][0]["digital"][0]["expected"],"0")
        await self.post(f"/funds/events/{event}/decision",status="CONFIRMED",checked=True)
        current=(await self.request("GET","/closing"))[1]["branches"][0]["digital"][0]
        self.assertEqual((current["status"],current["difference"]),("STALE","-500"))
        self.assertEqual((await self.request("GET","/closing",cookie=self.cookies["CASHIER"]))[0],403)
        self.assertEqual((await self.request("POST",f"/closing/{opened}/counts",self.key(actual="50",reason="Other branch"),cookie=self.cookies["PWD"]))[0],404)

    async def test_cash_refund_salary_transfer_and_rollback(self):
        register=await self.cash()
        wallet=await self.wallet()
        session=await self.post("/closing/open",account_id=register,day=pk_date(),verified=True,actual="100")
        await self.post("/funds/equity/CAPITAL",account_id=register,amount="100")
        transfer=await self.post("/funds/transfers",source_account=register,destination_account=wallet,amount="20",reference="CLOSING-TRANSFER")
        with self.engine.begin() as db:
            # Isolated journal fixtures exercise the same posted-only register read path as operational writes.
            post(db,1,"PAYROLL_DISBURSEMENT","901","Fixture salary",None,[("OUTSTANDING_SALARIES",1000),(f"FUNDS:{register}",-1000)])
            post(db,1,"FINANCE_CUSTOMER_REFUND","902","Fixture refund",None,[("SALES_REFUNDS",500),(f"FUNDS:{register}",-500)])
            db.exec_driver_sql("""CREATE TRIGGER fixture_closing_failure BEFORE INSERT ON closing_events
                WHEN NEW.state='SUBMITTED' BEGIN SELECT raise(ABORT,'fixture'); END""")
        report=(await self.request("GET","/closing"))[1]["branches"][0]
        self.assertEqual((report["registers"][0]["session"]["expected"],report["financial"]["funds_in_transit"],report["financial"]["salary_payments"]),
                         ("16500","2000","1000"))
        self.assertEqual(report["registers"][0]["session"]["movements"]["groups"]["customer_refunds"],"-500")
        payload=self.key(actual="166",reason="Physical count",difference_reason="Surplus tally")
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.request("POST",f"/closing/{session}/counts",payload))[0],503)
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM closing_counts").scalar_one(),0)
            db.exec_driver_sql("DROP TRIGGER fixture_closing_failure")
        self.assertEqual((await self.request("POST",f"/closing/{session}/counts",payload))[0],200)
        summary=(await self.request("GET","/closing?consolidated=true"))[1]
        self.assertEqual(summary["totals"]["surplus"],"100")
