"""Synthetic owner review and migration boundary checks."""
import csv
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from accounting import pk_date
from backup_manager import BackupManager, database_identity, financial_reconciliation
from onboarding import FIELDS
import test_products


class SetupTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_products.ProductValidationTests.setUp
    request = test_products.ProductValidationTests.request

    def sheet(self, section, *rows):
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=FIELDS[section])
        writer.writeheader()
        for row in rows:
            writer.writerow({"branch":"PF", **row})
        return {"section":section,"text":stream.getvalue(),"branch":"PF","action":"preview"}

    def sample_product(self, **values):
        return dict({"name":"Synthetic flour","name_urdu":"آزمائشی آٹا","category":"Flour","unit":"kg",
                     "barcode":"00001234","product_type":"WEIGHT_OR_VOLUME","purchase_price":"70",
                     "selling_price":"90","opening_stock":"2","minimum_stock":"1","verification_status":"VERIFIED"},**values)

    async def review(self, data, code=200, who="PF"):
        status, result = await self.request("POST","/setup/review",data,cookie=self.cookies[who])
        self.assertEqual(status,code,result)
        return result

    async def verify(self,data):
        preview = await self.review(data)
        self.assertTrue(preview["valid"],preview)
        body = dict(data,digest=preview["digest"],confirmed=True,verified_on=pk_date(),reference="Fixture slip")
        await self.review(dict(body,action="verify"))
        return dict(body,action="approve")

    async def test_mapping_backup_required_receipt_retry_and_branch(self):
        data = self.sheet("catalogue",self.sample_product())
        data["text"] = data["text"].replace("barcode","Sticker number")
        self.assertIn("Sticker number",(await self.review(dict(data,action="headers")))["headers"])
        data["mapping"] = {"barcode":"Sticker number"}
        await self.review(data,403,"CASHIER")
        await self.review(data,403,"PWD")
        body = await self.verify(data)
        await self.review(dict(body,reference="changed"),409)
        await self.review(body,409)
        path = Path(self.engine.url.database)
        with patch.dict("os.environ",{"UTILITY_BACKUP_DIRECTORY":str(path.parent/"snapshots")}):
            manager = BackupManager(path)
            manager.confirm_recovery_key(manager.setup_encryption(username="fixture.pf",password=test_products.TEST_PASSWORD)["recovery_key"])
            result = await self.review(body)
            self.assertEqual(result["outcome"],"applied")
            self.assertTrue(result["backup_id"])
            self.assertEqual((await self.review(body))["outcome"],"already_applied")
            self.assertEqual(len(list((path.parent/"snapshots").glob("*.enc"))),1)
            self.assertTrue(financial_reconciliation(path,database_identity(path))["matches"])
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT barcode FROM products").scalar(),"00001234")
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM catalogue_imports").scalar(),1)
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM employee_activity WHERE action='CATALOGUE_IMPORTED'").scalar(),1)
            self.assertEqual(db.exec_driver_sql("SELECT sum(amount) FROM general_ledger WHERE code='INVENTORY'").scalar(),14000)
        conflict = self.sheet("catalogue",self.sample_product(selling_price="91"))
        self.assertFalse((await self.review(conflict))["valid"])
        self.assertEqual((await self.request("GET","/setup/state"))[1]["progress"]["catalogue"]["status"],"approved")
        self.assertEqual((await self.request("GET","/setup/state",cookie=self.cookies["GT"]))[1]["progress"],{})

    async def test_reject_bad_inputs(self):
        sheet = self.sheet("catalogue",self.sample_product())
        for text in ("", "bad,bad\n1,2", "a,b\n1", "PK\x03\x04"):
            await self.review(dict(sheet,text=text),422)
        for changes in (dict(barcode="=1+1"),dict(barcode="1.4E+10"),dict(branch="GT"),
                        dict(selling_price=""),dict(unit="box"),dict(opening_stock="-1")):
            data = self.sheet("catalogue",self.sample_product(**changes))
            self.assertFalse((await self.review(data))["valid"])
        rows = (await self.review(self.sheet("catalogue",self.sample_product(),self.sample_product())))["rows"]
        self.assertTrue(all("Duplicate barcode" in str(item["errors"]) for item in rows))

    async def test_unknown_zero_and_nonposting_balance_approval(self):
        line = dict(account_type="CASH",account_or_party_ref="Drawer",amount="",verified_on=pk_date(),reference="Count slip")
        self.assertFalse((await self.review(self.sheet("balances",line)))["valid"])
        line["amount"]="0"
        other = dict(line,account_type="OUTSTANDING_SALARIES",account_or_party_ref="Worker A",amount="225")
        data = self.sheet("balances",line,other)
        body = await self.verify(data)
        result = await self.review(body)
        self.assertEqual(result["proposal"]["opening_debit"],"225")
        self.assertNotIn("Worker A",json.dumps((await self.request("GET","/setup/state"))[1]))
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM journal_entries").scalar(),0)
        self.assertEqual((await self.request("GET","/setup/state",cookie=self.cookies["CASHIER"]))[0],403)

    async def test_permissions_and_customer_grinding_separation(self):
        employee = dict(name="Fixture",employee_ref="test",role="CASHIER",permissions="payroll",salary_type="DAILY",
                        salary_amount="100",attendance_required="YES",start_date=pk_date(),verified_on=pk_date(),
                        reference="Test",outstanding_salary="0",employee_advance="0")
        self.assertFalse((await self.review(self.sheet("employees",employee)))["valid"])
        employee["permissions"]="own_payslips"
        self.assertTrue((await self.review(self.sheet("employees",employee)))["valid"])
        job = dict(policy_ref="Grinding",activity="CUSTOMER_GRINDING",grinding_rate_per_kg="1",
                   costing_policy="Fixture",verified_on=pk_date(),reference="Test")
        self.assertTrue((await self.review(self.sheet("chakki",job)))["valid"])
        self.assertFalse((await self.review(self.sheet("chakki",dict(job,wheat_input_kg="10"))))["valid"])

    async def test_physical_count_and_yield_reconciliation(self):
        counted = dict(product_ref="Fixture",unit="kg",counted_quantity="1.5",purchase_price="20",
                       minimum_stock="0",carrying_value="30",verified_on=pk_date(),reference="Slip")
        self.assertTrue((await self.review(self.sheet("inventory",counted)))["valid"])
        self.assertFalse((await self.review(self.sheet("inventory",dict(counted,carrying_value="31"))))["valid"])
        recipe = dict(policy_ref="Batch",activity="PRODUCTION",wheat_input_kg="10",wheat_cost_per_kg="1",
                      flour_product="Fixture",flour_kg="8",chokar_kg="1",other_kg="0",normal_loss_kg="1",
                      abnormal_loss_kg="0",electricity_cost="1",labor_cost="1",packaging_cost="1",
                      costing_policy="Fixture",verified_on=pk_date(),reference="Slip")
        self.assertTrue((await self.review(self.sheet("chakki",recipe)))["valid"])
        self.assertFalse((await self.review(self.sheet("chakki",dict(recipe,flour_kg="9"))))["valid"])

    async def test_worksheet_review_is_branch_scoped_and_reopenable(self):
        for party in ("customer","supplier"):
            data = dict(name="Fixture",outstanding_balance="0",payment_terms="Due on receipt",
                        verified_on=pk_date(),reference="Note")
            data[party+"_ref"]="Test"
            if party=="customer":
                data["credit_limit"]="0"
            body = await self.verify(self.sheet(party+"s",data))
            await self.review(body)
            await self.review(dict(body,action="reopen"))
            await self.review(body,409)
        state = (await self.request("GET","/setup/state"))[1]
        self.assertEqual(state["progress"]["customers"]["status"],"incomplete")
