"""Final accounting report verification, including branch and export permission."""
from datetime import date, timedelta
import unittest

import test_finance
from accounting import pk_date, post
from financial_reports import build_report, csv_report, period_range


class FinancialReportTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_finance.FundsTests.setUp
    request = test_finance.FundsTests.request
    add = test_finance.FundsTests.add
    cash = test_finance.FundsTests.cash
    post = test_finance.FundsTests.post
    wallet = test_finance.FundsTests.wallet
    decision = test_finance.FundsTests.decision
    key = test_finance.FundsTests.key
    line = staticmethod(test_finance.FundsTests.line)
    product_data = test_finance.FundsTests.product_data

    async def report(self, path="overview", filters=""):
        status,body = await self.request("GET",f"/financial-reports/{path}{filters}")
        self.assertEqual(status,200,body)
        return body

    async def test_recognition_refunds_transfers_and_period_cutoffs(self):
        product = await self.add()
        cash = await self.cash()
        wallet = await self.wallet()
        await self.post("/funds/equity/CAPITAL",account_id=cash,amount="500")
        transfer = await self.post("/funds/transfers",source_account=cash,destination_account=wallet,amount="60",reference="REPORT-1")
        status,sale = await self.request("POST","/pos/sales",self.key(items=[self.line(product,"1")],payments=[
            {"account_id":wallet,"method":"JAZZCASH","amount":"100","transaction_reference":"REPORT-SALE"}
        ]))
        self.assertEqual(status,200,sale)
        pending = (await self.report())["summary"]
        self.assertEqual(tuple(pending[k] for k in ("confirmed_receipts","recognized_revenue","pending_digital","outstanding_payments","funds_in_transit")),
                         ("0","0","10000","10000","6000"))
        payment = (await self.request("GET","/payments/verification"))[1]["records"][0]["id"]
        self.assertEqual((await self.request("POST",f"/payments/{payment}/decision",self.key(decision="VERIFIED",confirmed=True)))[0],200)
        held = (await self.report("customer-deposits"))["tables"][0]["rows"]
        self.assertEqual((held[0]["confirmed"],held[0]["outstanding"]),("10000","0"))
        self.assertEqual((await self.request("POST",f"/payments/invoices/{sale['id']}/release",self.key()))[0],200)
        refund = await self.post("/funds/customer-refunds",payment_id=payment,amount="25")
        self.assertEqual((await self.report())["summary"]["pending_refunds"],"2500")
        await self.decision(refund,"PENDING_VERIFICATION",reference="REPORT-REFUND")
        await self.decision(refund)
        await self.decision(transfer)
        await self.post(f"/funds/events/{transfer}/reverse",status="CONFIRMED",checked=True,reference="REPORT-REVERSE")
        summary = (await self.report("profit-loss","?period=daily"))["summary"]
        self.assertEqual(tuple(summary[k] for k in ("net_sales","cogs","net_profit","operating_expenses","outstanding_payments")),
                         ("7500","8000","-500","0","0"))
        review = await self.report("reconciliation")
        self.assertTrue(all(r["difference"]=="0" for r in review["tables"][0]["rows"]))
        self.assertEqual(review["tables"][1]["rows"],[])
        yesterday = date.fromisoformat(pk_date())-timedelta(days=1)
        earlier = await self.report("profit-loss",f"?period=daily&end={yesterday}")
        self.assertEqual(earlier["summary"]["net_sales"],"0")
        for name in ("trial-balance","balance-sheet","ledger","funds-movement","inventory","supplier-payables","outstanding-payments"):
            self.assertTrue((await self.report(name))["tables"])

    async def test_branch_scope_export_and_wave_of_migration_differences(self):
        with self.engine.begin() as db:
            post(db,2,"TEST","1","Other branch",None,[("INVENTORY",123),("OPENING",-123)])
            post(db,1,"TEST","1","=Dangerous fixture",None,[("INVENTORY",100),("OPENING",-100)])
        one = await self.report("reconciliation","?consolidated=true")
        self.assertEqual([r["id"] for r in one["branches"]],[1])
        self.assertEqual(next(r["difference"] for r in one["tables"][0]["rows"] if r["account"]=="Inventory carrying value"),"-100")
        self.assertEqual((await self.request("GET","/financial-reports/ledger?branch_id=2"))[0],403)
        self.assertEqual((await self.request("GET","/financial-reports/ledger?export=csv",cookie=self.cookies["CASHIER"]))[0],403)
        with self.engine.begin() as db:
            db.exec_driver_sql("""UPDATE employees SET role='BRANCH_MANAGER',grants='["financial_reports"]'
                WHERE username='fixture.cashier'""")
            db.exec_driver_sql("""INSERT INTO employee_branches SELECT id,2 FROM employees
                WHERE username='fixture.cashier'""")
        self.assertEqual((await self.request("GET","/financial-reports/balance-sheet?consolidated=true",cookie=self.cookies["CASHIER"]))[0],403)
        self.assertEqual((await self.request("GET","/owner-dashboard",cookie=self.cookies["CASHIER"]))[0],403)
        self.assertEqual((await self.request("GET","/accounting/opening-balances",cookie=self.cookies["CASHIER"]))[0],403)
        with self.engine.begin() as db:
            db.exec_driver_sql("UPDATE employees SET role='OWNER',grants='[]' WHERE username='fixture.cashier'")
        status,report = await self.request("GET","/financial-reports/balance-sheet?consolidated=true",cookie=self.cookies["CASHIER"])
        self.assertEqual(status,200,report)
        self.assertEqual(([r["id"] for r in report["branches"]],report["summary"]["asset"]),([1,2],"223"))
        with self.engine.connect() as db:
            actual = build_report(db,[{"id":1,"name":"Police Foundation"}],"ledger","0001-01-01",pk_date(),pk_date(),False)
            response = csv_report(actual)
            self.assertIn("'=Dangerous fixture",response.body.decode("utf-8-sig"))
            self.assertIn("1.00",response.body.decode("utf-8-sig"))

    def test_calendar_presets(self):
        end = date(2026,7,15)
        self.assertEqual(period_range("daily",None,end)[:2],("2026-07-15","2026-07-15"))
        self.assertEqual(period_range("weekly",None,end)[:2],("2026-07-13","2026-07-15"))
        self.assertEqual(period_range("monthly",None,end)[:2],("2026-07-01","2026-07-15"))
        self.assertEqual(period_range("yearly",None,end)[:2],("2026-01-01","2026-07-15"))
