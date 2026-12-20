import unittest
import test_products as fixtures


class HardwareTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ProductValidationTests.setUp
    request = fixtures.ProductValidationTests.request

    async def test_manual_drawer_opening_is_owner_authorized_and_audited(self):
        response = await self.request("POST", "/hardware/drawer-openings/manual",
                                      {"reason": "Owner cash count"}, cookie=self.cookies["PF"])
        self.assertEqual(response[0], 200, response)
        self.assertIn("did not open the drawer", response[1]["message"])
        with self.engine.begin() as connection:
            row = connection.exec_driver_sql("""SELECT action,branch_id,after_values
                FROM employee_activity WHERE action='CASH_DRAWER_MANUAL_OPEN_RECORDED'""").mappings().one()
            self.assertEqual((row["action"], row["branch_id"]), ("CASH_DRAWER_MANUAL_OPEN_RECORDED", 1))
            self.assertIn('"hardware_command_sent": false', row["after_values"])

    async def test_non_owner_and_empty_reason_cannot_record_drawer_opening(self):
        cashier = await self.request("POST", "/hardware/drawer-openings/manual",
                                     {"reason": "Cash count"}, cookie=self.cookies["CASHIER"])
        self.assertEqual(cashier[0], 403)
        invalid = await self.request("POST", "/hardware/drawer-openings/manual",
                                     {"reason": "   "}, cookie=self.cookies["PF"])
        self.assertEqual(invalid[0], 422)
        with self.engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("""SELECT COUNT(*) FROM employee_activity
                WHERE action='CASH_DRAWER_MANUAL_OPEN_RECORDED'""").scalar_one(), 0)
