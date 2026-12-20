import csv
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from backup_manager import BackupManager

from import_catalogue import CSV_FIELDS, import_catalogue
from test_products import TEST_PASSWORD, prepare_browser_fixture


class CatalogueImportTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.database = self.directory / "catalogue.db"
        prepare_browser_fixture(self.database)
        settings = patch.dict("os.environ", {"UTILITY_BACKUP_CONTROL_DIR":str(self.directory/"control"),
                                              "UTILITY_BACKUP_DIRECTORY":str(self.directory/"backups")})
        settings.start()
        self.addCleanup(settings.stop)
        manager = BackupManager(self.database)
        manager.confirm_recovery_key(manager.setup_encryption(username="test.owner", password=TEST_PASSWORD)["recovery_key"])
        self.sheet = self.directory / "import.csv"
        self.product = {
            "name": "Fictional Test Spice", "name_urdu": "آزمائشی مصالحہ", "category": "Spices",
            "product_type": "WEIGHT_OR_VOLUME", "unit": "kg", "barcode": "00000310",
            "purchase_price": "10.30", "selling_price": "12.35", "opening_stock": "1.125",
            "minimum_stock": "0", "verification_status": "VERIFIED",
        }

    def write(self, *rows):
        with self.sheet.open("w", encoding="utf-8-sig", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(rows)

    def query(self, sql, values=()):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute(sql, values).fetchall()

    def import_rows(self, *, apply=False, branch="PF"):
        return import_catalogue(self.sheet, self.database, branch, apply=apply, credentials=("test.owner", TEST_PASSWORD))

    def test_valid_import_preserves_urdu_barcode_exact_values_and_openings(self):
        package = {
            **self.product, "name": "Fictional Test Packet", "product_type": "PACKAGED",
            "unit": "packet", "pack_size": "50", "pack_unit": "gram", "brand": "Fictional",
            "barcode": "00000002", "opening_stock": "2",
        }
        service = {
            "name": "Fictional Test Grinding", "name_urdu": "آزمائشی پسائی", "category": "Chakki",
            "product_type": "SERVICE", "unit": "kg", "selling_price": "2.30", "verification_status": "VERIFIED",
        }
        self.write(self.product, package, service)
        self.assertEqual([r.status for r in self.import_rows().rows], ["ready"] * 3)
        self.assertEqual(self.query("SELECT COUNT(*) FROM products"), [(4,)])
        self.assertEqual(self.import_rows(apply=True).outcome, "applied")
        self.assertEqual(self.query("SELECT name_urdu, barcode FROM products WHERE name=?", (self.product["name"],)),
                         [("آزمائشی مصالحہ", "00000310")])
        self.assertEqual(self.query("SELECT brand,pack_size,pack_unit FROM products WHERE barcode='00000002'"),
                         [("Fictional", 50000, "gram")])
        self.assertEqual(self.query("""SELECT p.id,i.branch_id,i.purchase_price,i.selling_price,i.stock_quantity
            FROM products p JOIN branch_inventory i ON i.product_id=p.id WHERE p.name LIKE 'Fictional%' ORDER BY p.id"""), [
            (5, 1, 1030, 1235, 1125), (6, 1, 1030, 1235, 2000), (7, 1, 0, 230, 0),
        ])
        self.assertEqual(self.query("""SELECT product_id,movement_type,quantity_change
            FROM stock_movements WHERE product_id >= 5 ORDER BY product_id"""), [
            (5, "OPENING_STOCK", 1125), (6, "OPENING_STOCK", 2000),
        ])
        self.write(service, package, self.product)
        self.assertEqual(self.import_rows(apply=True).outcome, "already_applied")
        self.assertEqual(self.query("SELECT COUNT(*) FROM catalogue_imports"), [(1,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM stock_movements WHERE product_id >= 5"), [(2,)])

    def test_pending_and_incomplete_rows_block_atomic_apply(self):
        self.write(self.product, {
            **self.product, "name": "Pending test", "barcode": "", "verification_status": "PENDING",
            "selling_price": "", "purchase_price": "", "opening_stock": "", "minimum_stock": "",
        }, {
            **self.product, "name": "Incomplete test", "barcode": "", "purchase_price": "",
        })
        result = self.import_rows(apply=True)
        self.assertEqual(result.outcome, "rejected")
        self.assertEqual([r.status for r in result.rows], ["ready", "pending", "blocked"])
        self.assertIn("purchase_price", result.rows[2].missing)
        self.assertEqual(self.query("SELECT COUNT(*) FROM products"), [(4,)])

    def test_conflicting_and_invalid_rows_have_line_numbers(self):
        self.write(
            {**self.product, "barcode": "0000700"},
            {**self.product, "name": "  FICTIONAL   TEST SPICE ", "barcode": "0000710"},
            {**self.product, "name": "Invalid pack", "product_type": "PACKAGED",
             "unit": "packet", "pack_size": "50", "pack_unit": "", "opening_stock": "1.5", "barcode": "0000710"},
            {**self.product, "name": "Invalid type", "product_type": "UNKNOWN", "unit": "other", "barcode": ""},
            {**self.product, "name": "Pending packet", "product_type": "PACKAGED", "unit": "packet",
             "pack_size": "50", "pack_unit": "", "selling_price": "", "verification_status": "PENDING", "barcode": ""},
        )
        result = self.import_rows()
        self.assertEqual([r.line for r in result.rows], [2, 3, 4, 5, 6])
        self.assertTrue(all(r.status == "invalid" for r in result.rows))
        self.assertIn("Barcode already belongs", " ".join(result.rows[0].errors))
        self.assertIn("Duplicate product", " ".join(result.rows[1].errors))
        self.assertIn("Duplicate barcode", " ".join(result.rows[2].errors))
        self.assertIn("opening_stock", " ".join(result.rows[2].errors))
        self.assertIn("pack_unit", " ".join(result.rows[4].errors))

    def test_explicit_link_activates_only_selected_branch_without_overwriting_catalogue(self):
        row = {
            **self.product, "name": "Test Flour", "name_urdu": "", "category": "Chakki",
            "barcode": "0000700", "existing_product_id": "1",
        }
        self.write(row)
        self.assertEqual(self.import_rows(apply=True).outcome, "rejected")
        self.assertEqual(self.import_rows(apply=True, branch="PWD").outcome, "applied")
        self.assertEqual(self.query("SELECT branch_id,purchase_price FROM branch_inventory WHERE product_id=1 ORDER BY branch_id"),
                         [(1, 10000), (2, 1030)])
        self.assertEqual(self.query("SELECT name,name_urdu,barcode FROM products WHERE id=1"), [("Test Flour", None, "0000700")])
        self.assertEqual(self.query("SELECT COUNT(*) FROM products"), [(4,)])
        self.write({**row, "name": "Rename attempt"})
        result = self.import_rows(apply=True, branch="PWD")
        self.assertIn("cannot be overwritten", " ".join(result.rows[0].errors))

    def test_database_error_rolls_back_products_inventory_movements_and_receipt(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("""CREATE TRIGGER reject_second_import BEFORE INSERT ON branch_inventory
                WHEN NEW.product_id = 6 BEGIN SELECT RAISE(ABORT, 'Test write failure'); END""")
        self.write(self.product, {**self.product, "name": "Fictional Test Other", "barcode": "00000311"})
        result = self.import_rows(apply=True)
        self.assertEqual(result.outcome, "rejected")
        self.assertIn("rolled back", " ".join(result.rows[1].errors))
        for table, count in (("products", 4), ("branch_inventory", 4), ("stock_movements", 4), ("catalogue_imports", 0)):
            self.assertEqual(self.query(f"SELECT COUNT(*) FROM {table}"), [(count,)])


if __name__ == "__main__":
    unittest.main()
