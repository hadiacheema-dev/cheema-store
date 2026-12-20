"""Expense recognition and settlement regression tests."""
import asyncio
import unittest

import test_finance
from accounting import pk_date


class ExpenseTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_finance.FundsTests.setUp
    request = test_finance.FundsTests.request
    key = test_finance.FundsTests.key
    cash = test_finance.FundsTests.cash
    wallet = test_finance.FundsTests.wallet
    balance = test_finance.FundsTests.balance

    async def input(self, **kwargs):
        base = dict(category_id=1,account_id=await self.cash(),amount="10.25",description="Fixture meal",state="PAID_CASH")
        return self.key(**{**base,**kwargs})

    async def decision(self, expense, action, **kwargs):
        return await self.request("POST",f"/expenses/{expense}/decisions",
                                  self.key(action=action,reason="Checked fixture",**kwargs))

    async def cashier(self):
        with self.engine.begin() as db:
            return db.exec_driver_sql("UPDATE employees SET grants='[\"expense_entry\"]' WHERE username='fixture.cashier' RETURNING id").scalar_one()

    async def test_cash_rejected_recovery_and_idempotent_concurrency(self):
        await self.cashier()
        account = await self.cash()
        body = await self.input()
        results = await asyncio.gather(*[self.request("POST","/expenses",body,cookie=self.cookies["CASHIER"]) for _ in range(2)])
        self.assertEqual(results[0],results[1])
        self.assertEqual(results[0][0],200,results)
        expense = results[0][1]["id"]
        b = await self.balance()
        self.assertEqual((b[f"FUNDS:{account}"],b["EXPENSE_REVIEW"],b["EXP_MEALS"]),(-1025,1025,0))
        self.assertEqual((await self.decision(expense,"REJECT"))[0],200)
        self.assertEqual((await self.balance())[f"FUNDS:{account}"],-1025)
        self.assertEqual((await self.decision(expense,"RECOVER",checked=True))[0],200)
        self.assertEqual((await self.decision(expense,"RECOVER",checked=True))[0],409)
        self.assertEqual((await self.balance())["EXPENSE_REVIEW"],0)

    async def test_approved_unpaid_digital_settlement_and_correction(self):
        digital = await self.wallet()
        status,record = await self.request("POST","/expenses",await self.input(state="UNPAID",account_id=digital))
        self.assertEqual(status,200,record)
        expense = record["id"]
        b = await self.balance()
        self.assertEqual((b["EXP_MEALS"],b["EXPENSE_PAYABLE"],b[f"FUNDS:{digital}"]),(1025,-1025,0))
        self.assertEqual((await self.decision(expense,"SUBMIT_PAYMENT",reference="OUT-EXP-1"))[0],200)
        self.assertEqual((await self.balance())[f"FUNDS:{digital}"],0)
        self.assertEqual((await self.decision(expense,"CONFIRM_PAYMENT",checked=True))[0],200)
        b = await self.balance()
        self.assertEqual((b["EXP_MEALS"],b["EXPENSE_PAYABLE"],b[f"FUNDS:{digital}"]),(1025,0,-1025))
        report = (await self.request("GET","/financial-reports/profit-loss"))[1]
        self.assertEqual(report["summary"]["operating_expenses"],"1025")
        self.assertEqual((await self.decision(expense,"CORRECT"))[0],200)
        self.assertEqual((await self.decision(expense,"CORRECT"))[0],409)
        b = await self.balance()
        self.assertEqual((b["EXP_MEALS"],b["EXPENSE_REVIEW"],b[f"FUNDS:{digital}"]),(0,1025,-1025))

    async def test_permissions_receipts_capital_review_and_atomic_failure(self):
        actor = await self.cashier()
        self.assertEqual((await self.request("PUT",f"/expenses/policies/{actor}",{"require_receipt":True}))[0],200)
        cookie = self.cookies["CASHIER"]
        self.assertEqual((await self.request("POST","/expenses",await self.input(),cookie=cookie))[0],422)
        self.assertEqual((await self.request("POST","/expenses",await self.input(receipt="aGVsbG8="),cookie=cookie))[0],422)
        body = await self.input(description="Machine purchase",receipt="JVBERi0xLjQKJSVFT0Y=")
        status,record = await self.request("POST","/expenses",body,cookie=cookie)
        self.assertEqual(status,200,record)
        expense = record["id"]
        self.assertEqual((await self.decision(expense,"APPROVE"))[0],422)
        self.assertEqual((await self.decision(expense,"APPROVE",classification="CAPITAL"))[0],200)
        self.assertEqual((await self.balance())["CAPITAL_ASSETS"],1025)
        self.assertEqual((await self.request("GET",f"/expenses/{expense}/receipt",cookie=self.cookies["PWD"]))[0],404)
        self.assertEqual((await self.request("GET","/expenses?export=csv",cookie=cookie))[0],403)
        with self.engine.begin() as db:
            db.exec_driver_sql("""CREATE TRIGGER fixture_expense_failure BEFORE INSERT ON journal_entries
                WHEN NEW.reference_type='EXPENSE_CASH' BEGIN SELECT raise(ABORT,'test'); END""")
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.request("POST","/expenses",await self.input()))[0],503)
        rows = (await self.request("GET","/expenses?start="+pk_date()))[1]["records"]
        self.assertEqual(len(rows),1)
        self.assertTrue(rows[0]["receipt_available"])
