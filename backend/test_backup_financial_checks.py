"""Backup reconciliation must evaluate both invoice and funds subledgers."""
from contextlib import closing
from pathlib import Path
import sqlite3
import unittest

from accounting import post
from backup_manager import (BackupError, BackupManager, _stage_backup,
                            database_identity, financial_reconciliation, validate_backup)
import test_finance as fixtures
from test_products import TEST_PASSWORD


class BackupFinancialChecks(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.FundsTests.setUp
    request = fixtures.FundsTests.request
    add = fixtures.FundsTests.add
    cash = fixtures.FundsTests.cash
    wallet = fixtures.FundsTests.wallet
    post = fixtures.FundsTests.post
    key = fixtures.FundsTests.key
    line = staticmethod(fixtures.FundsTests.line)
    product_data = fixtures.FundsTests.product_data

    def check(self, expected=True, path=None):
        path = Path(path or self.engine.url.database)
        result = financial_reconciliation(path, database_identity(path))
        self.assertEqual(result["matches"], expected, result)
        self.assertEqual((result["branches_checked"], result["financial_checks"]), (3,33))
        return result

    async def invoice(self, product, cash_amount="0"):
        cash, wallet = await self.cash(), await self.wallet(name="Invoice wallet "+self.key()["operation_id"][:8])
        payments = [{"method":"JAZZCASH","account_id":wallet,"amount":str(100-int(cash_amount)),
                     "transaction_reference":self.key()["operation_id"]}]
        if int(cash_amount):
            payments.append({"method":"CASH","account_id":cash,"amount":cash_amount,"cash_received":cash_amount})
        status,sale = await self.request("POST","/pos/sales",self.key(items=[self.line(product,"1")],payments=payments))
        self.assertEqual(status,200,sale)
        return sale

    async def held_and_clearing(self):
        product = await self.add()
        cash, wallet = await self.cash(), await self.wallet()
        await self.post("/funds/equity/CAPITAL",account_id=cash,amount="500")
        await self.post("/funds/transfers",source_account=cash,destination_account=wallet,amount="60",reference="CHECK-CLEARING")
        sale = await self.invoice(product,"40")
        return product,sale

    def manager(self):
        path = Path(self.engine.url.database)
        manager = BackupManager(path,control_root=path.parent/"checker-control",
                                primary_directory=path.parent/"checker-backups")
        key = manager.setup_encryption(username="fixture.pf",password=TEST_PASSWORD)
        manager.confirm_recovery_key(key["recovery_key"])
        return manager

    async def test_pending_verified_held_and_released_invoices(self):
        product = await self.add()
        self.check()
        sale = await self.invoice(product)
        self.assertEqual((sale["pending_amount"],sale["confirmed_amount"]),("100.00","0.00"))
        self.check()
        payment = (await self.request("GET","/payments/verification"))[1]["records"][0]["id"]
        status,held = await self.request("POST",f"/payments/{payment}/decision",self.key(decision="VERIFIED",confirmed=True))
        self.assertEqual(status,200,held)
        self.assertEqual((held["status"],held["confirmed_amount"]),("HELD","100.00"))
        self.check()
        self.assertEqual((await self.request("POST",f"/payments/invoices/{sale['id']}/release",self.key()))[0],200)
        self.check()

    async def test_deposit_pending_payment_and_unsettled_funds_survive_restore(self):
        _,sale = await self.held_and_clearing()
        self.assertEqual((sale["confirmed_amount"],sale["pending_amount"]),("40.00","60.00"))
        before = self.check()
        manager = self.manager()
        backup = manager.create_backup()
        self.assertTrue(backup["financial_reconciliation"]["matches"])
        self.assertEqual(manager.rehearse_restore(backup["backup_id"])["status"],"SUCCESS")
        manifest = validate_backup(backup["path"],control_root=manager.control_root)
        restored = Path(self.engine.url.database).parent/"restored-checker.db"
        _stage_backup(backup["path"],restored,manifest,control_root=manager.control_root)
        self.assertEqual(self.check(path=restored),before)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sale_payments WHERE status='PENDING_VERIFICATION'").fetchone()[0],1)
            totals = dict(db.execute("SELECT code,sum(cast(amount as integer)) FROM general_ledger GROUP BY code"))
            self.assertEqual((totals["CUSTOMER_DEPOSITS"],totals["FUNDS_CLEARING"]),(-4000,6000))

    async def test_genuine_deposit_mismatch_blocks_backup(self):
        await self.held_and_clearing()
        self.check()
        with self.engine.begin() as db:
            post(db,1,"CHECKER_TEST","wrong-deposit","Synthetic balanced inconsistency",None,
                 [("CUSTOMER_DEPOSITS",-2500),("OPENING",2500)])
        self.check(False)
        with self.assertRaisesRegex(BackupError,"FINANCIAL_RECONCILIATION_FAILED"):
            self.manager().create_backup()

    async def test_genuine_funds_mismatch_blocks_backup(self):
        await self.held_and_clearing()
        self.check()
        with self.engine.begin() as db:
            post(db,1,"CHECKER_TEST","wrong-clearing","Synthetic balanced inconsistency",None,
                 [("FUNDS_CLEARING",500),("OPENING",-500)])
        self.check(False)
        with self.assertRaisesRegex(BackupError,"FINANCIAL_RECONCILIATION_FAILED"):
            self.manager().create_backup()
