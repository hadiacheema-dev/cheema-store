from datetime import date
from unittest.mock import patch
from uuid import uuid4
import asyncio
import unittest

from sqlalchemy.exc import IntegrityError

from database import DEMO_APPLICATION_ID
import test_products as fixtures


class PricingTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ProductValidationTests.setUp
    request = fixtures.ProductValidationTests.request

    async def create(self, **changes):
        status, data = await self.request("POST", "/products", {**self.product, **changes})
        self.assertEqual(status, 200)
        return data

    def enable_demo(self):
        with self.engine.begin() as db:
            db.exec_driver_sql(f"PRAGMA application_id = {DEMO_APPLICATION_ID}")
        return patch.dict("os.environ", {"UTILITY_STORE_ALLOW_PRICE_CHANGES": "1"})

    @staticmethod
    def change(product, cost="105", price="130"):
        return {
            "product_id": product["id"], "previous_purchase_price": product["purchase_price"],
            "previous_selling_price": product["selling_price"], "purchase_price": cost, "selling_price": price,
        }

    @staticmethod
    def batch(*changes):
        return {"operation_id": str(uuid4()), "reason": "  Test revised cost  ", "changes": list(changes)}

    async def test_individual_update_is_demo_only_idempotent_and_append_only(self):
        product = await self.create(stock_quantity="5.125")
        other_path = f"/products/{product['id']}"
        batch = self.batch(self.change(product))
        with patch.dict("os.environ", {"TEST_EMPLOYEE": "CASHIER"}):
            self.assertEqual((await self.request("POST", "/pricing/updates", batch))[0], 403)
        self.assertEqual((await self.request("PUT", other_path, {
            **self.product, "stock_quantity": "5.125", "purchase_price": "105", "selling_price": "130",
        }))[1]["error"]["code"], "price_update_required")
        with self.enable_demo():
            first, repeat = await asyncio.gather(
                self.request("POST", "/pricing/updates", batch), self.request("POST", "/pricing/updates", batch)
            )
            self.assertEqual(first, repeat)
            self.assertEqual(first[0], 200)
            movement = first[1][0]
            self.assertEqual((movement["previous_purchase_price"], movement["new_purchase_price"], movement["new_selling_price"]),
                             ("100.01", "105.00", "130.00"))
            self.assertEqual(movement["reason"], "Test revised cost")
            self.assertIsNotNone(movement["employee_id"])
            self.assertTrue(movement["created_at"].endswith("Z"))
            self.assertEqual((await self.request("POST", "/pricing/updates", {**batch, "reason": "Other"}))[0], 409)
        scope = (await self.request("GET", "/pricing"))[1]["products"][0]
        self.assertEqual((scope["gross_profit_per_unit"], scope["gross_margin_percent"]), ("25.00", "19.23"))
        self.assertEqual((await self.request("GET", other_path))[1]["stock_quantity"], "5.125")
        self.assertEqual(len((await self.request("GET", other_path + "/stock-movements"))[1]["movements"]), 1)
        self.assertEqual(len((await self.request("GET", f"/pricing/{product['id']}/history"))[1]["prices"]), 1)
        for sql in ("UPDATE branch_inventory SET selling_price=13500", "DELETE FROM price_history", "UPDATE price_history SET reason='changed'"):
            with self.engine.begin() as db, self.assertRaises(IntegrityError):
                db.exec_driver_sql(sql)

    async def test_bulk_failure_rolls_back_then_retry_writes_both(self):
        a = await self.create()
        b = await self.create(name="Test Tea", barcode="B-001")
        batch = self.batch(self.change(a), self.change(b))
        with self.enable_demo():
            invalid = self.batch(self.change(a), self.change(b, "130", "130"))
            self.assertEqual((await self.request("POST", "/pricing/updates", invalid))[0], 422)
            with self.engine.begin() as db:
                db.exec_driver_sql(f"""CREATE TRIGGER test_price_failure BEFORE INSERT ON price_history
                    WHEN NEW.product_id={b['id']} BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END""")
            with self.assertLogs("uvicorn.error"):
                result = await self.request("POST", "/pricing/updates", batch)
            self.assertEqual(result[0], 503)
            with self.engine.begin() as db:
                self.assertEqual(db.exec_driver_sql("SELECT COUNT(*) FROM price_operations").scalar_one(), 0)
                self.assertEqual(db.exec_driver_sql("SELECT COUNT(*) FROM price_history").scalar_one(), 0)
                self.assertEqual(db.exec_driver_sql("SELECT DISTINCT selling_price FROM branch_inventory").scalars().all(), [10002])
                db.exec_driver_sql("DROP TRIGGER test_price_failure")
            status, changes = await self.request("POST", "/pricing/updates", batch)
            self.assertEqual(status, 200)
            self.assertEqual(len({row["operation_id"] for row in changes}), 2)
            replay = {**batch, "changes": list(reversed(batch["changes"]))}
            self.assertEqual(await self.request("POST", "/pricing/updates", replay), (status, changes))

    async def test_service_charge_and_branch_isolation(self):
        product = await self.create(
            product_type="SERVICE", unit="kg", purchase_price=0, selling_price="20", barcode=None,
        )
        batch = self.batch(self.change(product, "0", "25"))
        del batch["changes"][0]["purchase_price"]
        with self.enable_demo():
            self.assertEqual((await self.request("POST", "/pricing/updates", self.batch(self.change(product, "1", "25"))))[0], 422)
            with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
                self.assertEqual((await self.request("POST", "/pricing/updates", batch))[0], 404)
                self.assertEqual((await self.request("GET", "/pricing?branch_id=1"))[0], 403)
                self.assertEqual((await self.request("POST", f"/inventory/{product['id']}", {
                    "product_type": "SERVICE", "selling_price": "30",
                }))[0], 200)
            self.assertEqual((await self.request("POST", "/pricing/updates", batch))[0], 200)
        pricing = (await self.request("GET", "/pricing"))[1]["products"][0]
        self.assertIsNone(pricing["gross_profit_per_unit"])
        self.assertIsNone(pricing["gross_margin_percent"])
        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            self.assertEqual((await self.request("GET", "/pricing"))[1]["products"][0]["selling_price"], "30.00")
            self.assertEqual((await self.request("GET", f"/pricing/{product['id']}/history"))[1]["prices"], [])

    async def test_reference_status_district_and_maximum_are_separate_from_business_prices(self):
        product = await self.create()
        reference = {
            "product_id": product["id"], "district": "Islamabad",
            "price_type": "GOVERNMENT_NOTIFIED_RETAIL", "amount": "0.10", "reference_unit": "gram",
            "source_url": "https://example.test/test-notice", "effective_date": "2026-01-01",
            "valid_until": "2026-01-31", "verified": True, "is_maximum": True,
        }
        with self.enable_demo(), patch("pricing.today_in_pakistan", return_value=date(2026, 1, 15)):
            self.assertEqual((await self.request("POST", "/pricing/references", {**reference, "reference_unit": "ml"}))[0], 422)
            self.assertEqual((await self.request("POST", "/pricing/references", {**reference, "source_url": "file:///notice"}))[0], 422)
            self.assertEqual((await self.request("POST", "/pricing/references", {**reference, "verified": False}))[0], 422)
            status, maximum = await self.request("POST", "/pricing/references", reference)
            self.assertEqual(status, 200)
            self.assertTrue(maximum["maximum_exceeded"])
            for kind, district, until in (
                ("PBS_SURVEY_AVERAGE", "Islamabad", "2026-01-05"),
                ("WHOLESALE_MARKET", "Rawalpindi", "2026-01-31"),
            ):
                self.assertEqual((await self.request("POST", "/pricing/references", {
                    **reference, "price_type": kind, "district": district, "valid_until": until, "is_maximum": False,
                }))[0], 200)
            islamabad = (await self.request("GET", "/pricing?district=Islamabad"))[1]["products"][0]
            statuses = {row["price_type"]: (row["status"], row["maximum_exceeded"]) for row in islamabad["references"]}
            self.assertEqual(statuses, {"GOVERNMENT_NOTIFIED_RETAIL": ("current", True), "PBS_SURVEY_AVERAGE": ("outdated", False)})
            rawalpindi = (await self.request("GET", "/pricing?district=Rawalpindi"))[1]["products"][0]
            self.assertEqual([row["price_type"] for row in rawalpindi["references"]], ["WHOLESALE_MARKET"])
            self.assertEqual(islamabad["selling_price"], "100.02")
            self.assertEqual((await self.request("GET", "/pricing"))[1]["products"][0]["references"], [])
        with patch("pricing.today_in_pakistan", return_value=date(2026, 2, 1)):
            rows = (await self.request("GET", "/pricing?district=Islamabad"))[1]["products"][0]["references"]
            self.assertTrue(all(row["status"] == "outdated" and not row["maximum_exceeded"] for row in rows))
