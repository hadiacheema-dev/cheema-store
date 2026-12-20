"""PF synthetic training only. Inherits the temporary database fixture."""
from datetime import date, timedelta
import unittest
import test_finance
from accounting import pk_date


class PoliceFoundationPilot(unittest.IsolatedAsyncioTestCase):
    fixture = test_finance.FundsTests
    setUp = fixture.setUp
    request = fixture.request
    key = fixture.key
    cash = fixture.cash
    post = fixture.post
    add = fixture.add
    product_data = fixture.product_data
    line = staticmethod(fixture.line)

    async def write(self, path, **values):
        status, result = await self.request("POST", path, self.key(**values))
        self.assertEqual(status, 200, result)
        return result

    async def check_books(self):
        status, report = await self.request("GET", "/financial-reports/reconciliation")
        self.assertEqual(status, 200, report)
        rows = report["tables"][0]["rows"]
        self.assertTrue(rows)
        self.assertEqual([r for r in rows if r["difference"] != "0"], [])
        self.assertEqual(report["tables"][1]["rows"], [])
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT entry_id FROM journal_lines GROUP BY entry_id HAVING sum(amount)<>0").all(), [])
            self.assertEqual(db.exec_driver_sql("PRAGMA foreign_key_check").all(), [])
            self.assertEqual(db.exec_driver_sql("PRAGMA integrity_check").scalar_one(), "ok")
            print("PF synthetic checks", len(rows), "journals", db.exec_driver_sql("SELECT count(*) FROM journal_entries").scalar_one())

    async def test_two_day_counter(self):
        today = pk_date()
        yesterday = str(date.fromisoformat(today) - timedelta(days=1))
        cash = await self.cash()
        await self.write("/accounting/opening-balances", account_code=f"FUNDS:{cash}", amount="500",
                         effective_date=yesterday, reason="TRAINING verified PF float")
        first = await self.post("/closing/open", account_id=cash, day=yesterday, verified=True, actual="500")
        await self.post(f"/closing/{first}/counts", actual="500")
        for state in ("UNDER_REVIEW", "APPROVED"):
            await self.post(f"/closing/{first}/review", state=state)
        await self.check_books()
        second = await self.post("/closing/open", account_id=cash, day=today, verified=True)
        drawer = (await self.request("GET", "/closing"))[1]["branches"][0]["registers"][0]
        self.assertEqual(drawer["session"]["opening"], 50000)
        loose = await self.add(name="TRAINING grain", barcode="000011")
        pack = await self.add(name="TRAINING packet", barcode="000012", unit="packet", product_type="PACKAGED")
        status, scan = await self.request("GET", "/inventory/barcode?barcode=000012", cookie=self.cookies["CASHIER"])
        self.assertEqual((status, scan["id"]), (200, pack["id"]))
        sale = await self.write("/pos/sales", items=[self.line(loose, "250", "gram"), self.line(pack, "2")],
                                payment_method="CASH", cash_received="300")
        self.assertEqual((sale["total"], sale["change_returned"]), ("225.00", "75.00"))
        customer = await self.post("/udhaar/customers", name="TRAINING buyer", phone="03000000011", terms_days=7, credit_limit="500")
        bill = await self.write("/pos/sales", items=[self.line(loose, "1")], payments=[], credit={"customer_id": customer})
        self.assertEqual(bill["total"], "100.00")
        status, ledger = await self.request("GET", f"/udhaar/customers/{customer}/statement")
        self.assertEqual(status, 200, ledger)
        invoice, = ledger["invoices"]
        await self.post(f"/udhaar/customers/{customer}/repayments", invoice_ids=[invoice["id"]],
                        payment=dict(method="CASH", account_id=cash, amount="40", cash_received="40"))
        status, supplier = await self.request("POST", "/suppliers", {"name": "TRAINING mill", "branch_ids": [1]})
        self.assertEqual(status, 200, supplier)
        draft = await self.write("/purchases/drafts", supplier_id=supplier["id"], invoice="TRAINING-1",
                                 purchase_date=today, discount="0", freight="0",
                                 lines=[dict(product_id=loose["id"], quantity="2", unit="kg", unit_cost="80")])
        await self.write(f"/purchases/drafts/{draft['id']}/receive", payment=dict(method="CASH", account_id=cash, amount="45"))
        await self.write("/expenses", category_id=1, account_id=cash, amount="10", description="TRAINING worker meal", state="PAID_CASH")
        await self.post(f"/closing/{second}/counts", actual="709", difference_reason="Fixture missing coin")
        for state in ("UNDER_REVIEW", "APPROVED"):
            await self.post(f"/closing/{second}/review", state=state)
        view = (await self.request("GET", "/closing"))[1]["branches"][0]["registers"][0]["session"]
        self.assertEqual((view["expected"], view["counts"][0]["actual"]), ("71000", 70900))
        await self.post(f"/closing/{second}/resolve", classification="POST_VARIANCE", evidence="Synthetic recount and receipt review")
        await self.check_books()
