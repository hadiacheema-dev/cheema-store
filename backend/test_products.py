import json
import asyncio
from time import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from auth import HASHER, digest
from backup_manager import BackupError, BackupManager

import database
from main import app
from measurements import calculate_line_amount
from migrate import VERSION_1_DDL, upgrade
from models import BranchInventory, Product

TEST_PASSWORD = "IsolatedFixtureOnly-8!"
TEST_HASH = HASHER.hash(TEST_PASSWORD)


def upgrade_test_database(path, **options):
    path = Path(path)
    control_root = path.parent / (path.stem + "-backup-control")
    with patch.dict("os.environ", {
            "UTILITY_BACKUP_CONTROL_DIR": str(control_root),
            "UTILITY_BACKUP_DIRECTORY": str(control_root / "backups")}):
        if path.is_file() and path.stat().st_size:
            try:
                manager = BackupManager(path, control_root=control_root)
                if not manager.encryption_status()["ready"]:
                    phrase = f"INITIALIZE BACKUP ENCRYPTION FOR {manager.identity['database_identity']}"
                    try:
                        initialized = manager.bootstrap_encryption(phrase)
                    except BackupError as error:
                        if error.code != "OWNER_REAUTHENTICATION_REQUIRED":
                            raise
                        with closing(sqlite3.connect(path)) as connection:
                            owner = connection.execute("""SELECT username FROM employees
                                WHERE role='OWNER' AND active=1 ORDER BY id LIMIT 1""").fetchone()
                        if owner is None:
                            raise
                        initialized = manager.setup_encryption(
                            username=owner[0], password=TEST_PASSWORD)
                    manager.confirm_recovery_key(initialized["recovery_key"])
            except BackupError as error:
                if error.code not in {"DATABASE_IDENTITY_UNAVAILABLE", "DATABASE_UNAVAILABLE"}:
                    raise
        return upgrade(path, **options)


def prepare_browser_fixture(path: Path):
    path.touch(exist_ok=False)
    with closing(sqlite3.connect(path)) as connection, connection:
        for statement in VERSION_1_DDL:
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 1")
        connection.execute(f"PRAGMA application_id = {database.DEMO_APPLICATION_ID}")
        connection.execute("""INSERT INTO branches VALUES
            (1, 'Inventory Validation Test Branch', 'PF', NULL, 1, CURRENT_TIMESTAMP)""")
        connection.execute("INSERT INTO products VALUES (1, 'Test Flour', 'Chakki', '0000700', 'kg')")
        connection.execute("""INSERT INTO branch_inventory VALUES
            (1, 1, 1, 10000, 12000, 0, 5000, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""")
        connection.execute("""INSERT INTO branches VALUES
            (2, 'Inventory Private Test Branch', 'PWD', NULL, 1, CURRENT_TIMESTAMP)""")
        connection.executemany("INSERT INTO products VALUES (?, ?, 'Grocery', ?, ?)", [
            (2, "Wheat", "1001", "kg"),
            (3, "Test Retail Pack", "012345678905", "packet"),
            (4, "Private Fixture", "BRANCH-ONLY", "packet"),
        ])
        connection.executemany("""INSERT INTO branch_inventory VALUES
            (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""", [
            (2, 1, 2, 15000, 16500, 500000, 50000),
            (3, 1, 3, 10000, 12000, 2000, 5000),
            (4, 2, 4, 15000, 19000, 53000, 5000),
        ])
    upgrade_test_database(path)
    with closing(sqlite3.connect(path)) as connection, connection:
        employee = connection.execute("""INSERT INTO employees
            (username,full_name,password_hash,role,active) VALUES ('test.owner','Test Owner',?,'OWNER',1)""",
            (TEST_HASH,)).lastrowid
        connection.execute("INSERT INTO employee_branches SELECT ?,id FROM branches", (employee,))
        connection.execute("""INSERT INTO receiving_accounts(branch_id,name,method)
            SELECT id,'Test Cash Register','CASH' FROM branches""")
        connection.execute("INSERT INTO receiving_accounts(branch_id,name,method) VALUES (1,'Test JazzCash','JAZZCASH')")


class ProductValidationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        backup_control = patch.dict(
            "os.environ",
            {"UTILITY_BACKUP_CONTROL_DIR": str(Path(temp.name) / "backup-control")},
        )
        backup_control.start()
        self.addCleanup(backup_control.stop)
        path = Path(temp.name) / "test.db"
        connection = sqlite3.connect(path)
        try:
            connection.execute("""CREATE TABLE products (
                id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, category VARCHAR NOT NULL,
                barcode VARCHAR UNIQUE, unit VARCHAR NOT NULL, purchase_price NUMERIC NOT NULL,
                selling_price NUMERIC NOT NULL, stock_quantity NUMERIC, minimum_stock NUMERIC
            )""")
        finally:
            connection.close()
        upgrade_test_database(path)
        engine = database.make_engine(path)
        self.addCleanup(engine.dispose)

        def get_test_db():
            with database.SessionLocal(bind=engine) as session:
                yield session

        self.app = app
        self.engine = engine
        self.cookies = {}
        with engine.begin() as connection:
            connection.exec_driver_sql("""INSERT INTO receiving_accounts(branch_id,name,method)
                SELECT id,'Test Cash Register','CASH' FROM branches""")
            for code, role, branch_id in (("PF", "OWNER", 1), ("PWD", "OWNER", 2), ("GT", "OWNER", 3), ("CASHIER", "CASHIER", 1)):
                employee_id = connection.exec_driver_sql("""INSERT INTO employees
                    (username,full_name,password_hash,role,active) VALUES (?,?,?,?,1)""",
                    ("fixture." + code.lower(), code, TEST_HASH, role)).lastrowid
                connection.exec_driver_sql("INSERT INTO employee_branches VALUES (?,?)", (employee_id, branch_id))
                token = "fixture-session-" + code
                connection.exec_driver_sql("INSERT INTO employee_sessions VALUES (?,?,?)", (digest(token), employee_id, int(time()) + 3600))
                self.cookies[code] = f"cheema_session_{digest(str(path))[:14]}={token}"
        override_patch = patch.dict(app.dependency_overrides, {database.get_db: get_test_db})
        override_patch.start()
        self.addCleanup(override_patch.stop)
        self.product = {
            "name": " Atta ",
            "category": " Chakki ",
            "unit": " kg ",
            "barcode": " 001002 ",
            "purchase_price": 100.01,
            "selling_price": 100.02,
            "stock_quantity": 0,
        }

    async def request(self, method, path, data=None, cookie=None, headers=()):
        # Send an ASGI request without adding an HTTP client dependency.
        messages = []

        async def receive():
            return {"type": "http.request", "body": json.dumps(data).encode()}

        async def send(message):
            messages.append(message)

        path, _, query = path.partition("?")
        from os import environ
        if cookie is None:
            code = environ.get("TEST_EMPLOYEE", environ.get("UTILITY_STORE_BRANCH_CODE", "PF"))
            cookie = getattr(self, "cookies", {}).get(code, "")
        await self.app(
            {
                "type": "http",
                "method": method,
                "path": path,
                "headers": [(b"content-type", b"application/json"), (b"cookie", cookie.encode()), *headers],
                "query_string": query.encode(),
                "client": ("127.0.0.1", 1234),
            },
            receive,
            send,
        )
        body = b"".join(m["body"] for m in messages if m["type"] == "http.response.body")
        self.response_headers = dict(messages[0]["headers"])
        if self.response_headers.get(b"content-type", b"").startswith(b"text/csv"):
            return messages[0]["status"], body.decode("utf-8")
        return messages[0]["status"], json.loads(body)

    async def test_valid_create_update_and_reads(self):
        status, created = await self.request("POST", "/products", self.product)
        self.assertEqual(status, 200)
        self.assertEqual(created, {
            "id": created["id"],
            "name": "Atta",
            "name_urdu": None,
            "brand": None,
            "category": "Chakki",
            "unit": "kg",
            "product_type": "WEIGHT_OR_VOLUME",
            "pack_size": None,
            "pack_unit": None,
            "barcode": "001002",
            "purchase_price": "100.01",
            "selling_price": "100.02",
            "stock_quantity": "0.000",
            "minimum_stock": "5.000",
            "gross_profit_per_unit": "0.01",
            "archived_at": None,
        })
        path = f"/products/{created['id']}"
        status, updated = await self.request(
            "PUT", path, {**self.product, "barcode": " \t ", "name": " Fine Atta "}
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated, {**created, "barcode": None, "name": "Fine Atta"})

        status, second = await self.request(
            "POST", "/products", {**self.product, "barcode": ""}
        )
        self.assertEqual(status, 200)
        self.assertIsNone(second["barcode"])
        self.assertEqual(await self.request("GET", path), (200, updated))
        for endpoint in ("/products", "/inventory/low-stock"):
            status, items = await self.request("GET", endpoint)
            self.assertEqual(status, 200)
            self.assertCountEqual(items, [updated, second])

    async def test_inventory_branch_and_optional_urdu_name(self):
        self.assertEqual((await self.request("GET", "/inventory/branch"))[1]["branch_code"], "PF")
        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            self.assertEqual((await self.request("GET", "/inventory/branch"))[1]["branch_code"], "PWD")

        status, created = await self.request("POST", "/products", {
            **self.product, "name_urdu": "  آٹا  ",
        })
        self.assertEqual(status, 200)
        self.assertEqual(created["name_urdu"], "آٹا")
        self.assertEqual(created["gross_profit_per_unit"], "0.01")
        path = f"/products/{created['id']}"
        status, updated = await self.request("PUT", path, self.product)
        self.assertEqual(status, 200)
        self.assertEqual(updated["name_urdu"], "آٹا")
        self.assertEqual(updated["barcode"], "001002")
        status, cleared = await self.request("PUT", path, {**self.product, "name_urdu": " "})
        self.assertEqual(status, 200)
        self.assertIsNone(cleared["name_urdu"])

    async def test_invalid_create_and_update_do_not_write(self):
        status, created = await self.request("POST", "/products", self.product)
        self.assertEqual(status, 200)
        path = f"/products/{created['id']}"
        cases = [
            ("purchase_price", 0, "positive_required"), ("purchase_price", -1, "non_negative"),
            ("selling_price", 0, "positive_required"), ("selling_price", -1, "positive_required"),
            ("selling_price", "100.01", "price_order"), ("selling_price", "100.00", "price_order"),
            ("selling_price", "100.021", "decimal_precision"), ("selling_price", "NaN", "invalid_number"),
            ("stock_quantity", "-0.001", "non_negative"), ("minimum_stock", -1, "non_negative"),
            ("name", " \t ", "required"), ("category", " \n ", "required"), ("unit", " ", "invalid_unit"),
        ]
        for method, endpoint in (("POST", "/products"), ("PUT", path)):
            for field, value, code in cases:
                with self.subTest(method=method, field=field, value=value):
                    status, body = await self.request(
                        method, endpoint, {**self.product, field: value}
                    )
                    self.assertEqual(status, 422)
                    self.assertIn(["body", field], [error["loc"] for error in body["detail"]])
                    self.assertIn((field, code), [
                        (issue["field"], issue["code"]) for issue in body["error"]["fields"]
                    ])
        self.assertEqual(await self.request("GET", "/products"), (200, [created]))

    async def test_duplicate_barcode_is_rejected_after_trimming(self):
        status, created = await self.request("POST", "/products", self.product)
        self.assertEqual(status, 200)
        duplicate = await self.request("POST", "/products", self.product)
        self.assertEqual(duplicate[0], 409)
        self.assertEqual(duplicate[1]["detail"], "Barcode already exists")
        self.assertEqual(duplicate[1]["error"]["fields"], [{
            "field": "barcode", "code": "duplicate_barcode",
            "message": "This barcode is already assigned to another product.",
        }])
        status, second = await self.request(
            "POST", "/products", {**self.product, "barcode": "0002"}
        )
        self.assertEqual(status, 200)
        path = f"/products/{second['id']}"
        self.assertEqual(
            await self.request("PUT", path, self.product),
            duplicate,
        )
        self.assertEqual(await self.request("GET", path), (200, second))
        self.assertEqual(created["barcode"], "001002")

    async def test_barcode_lookup_is_exact_indexed_and_read_only(self):
        barcodes = ("1001", "0001001", "012345678905", "5901234123457", "A+45/7")
        for barcode in barcodes:
            status, created = await self.request("POST", "/products", {**self.product, "barcode": barcode})
            self.assertEqual(status, 200)
            status, found = await self.request("GET", "/inventory/barcode?" + urlencode({"barcode": barcode}))
            self.assertEqual(status, 200)
            self.assertEqual(found["id"], created["id"])
            self.assertEqual(found["barcode"], barcode)
            self.assertEqual((found["selling_price"], found["unit"], found["stock_quantity"]), ("100.02", "kg", "0.000"))
            self.assertNotIn("purchase_price", found)

        for partial in ("100", "a+45/7", "12345678905"):
            status, missing = await self.request("GET", "/inventory/barcode?" + urlencode({"barcode": partial}))
            self.assertEqual(status, 404)
            self.assertEqual(missing["error"]["code"], "barcode_not_found")

        status, blank = await self.request("GET", "/inventory/barcode?barcode=%20%20")
        self.assertEqual(status, 422)
        self.assertEqual(blank["error"]["fields"][0]["field"], "barcode")
        status, products = await self.request("GET", "/products")
        self.assertEqual(status, 200)
        self.assertCountEqual([p["barcode"] for p in products], barcodes)
        self.assertTrue(all(p["stock_quantity"] == "0.000" for p in products))
        with self.engine.connect() as connection:
            plan = connection.exec_driver_sql("EXPLAIN QUERY PLAN SELECT id FROM products WHERE barcode = ?", ("1001",))
            self.assertIn("USING COVERING INDEX", plan.fetchone()[3])

    async def test_barcode_lookup_respects_active_branch(self):
        status, product = await self.request("POST", "/products", {**self.product, "barcode": "PF-ONLY"})
        self.assertEqual(status, 200)
        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            status, missing = await self.request("GET", "/inventory/barcode?barcode=PF-ONLY")
            self.assertEqual(status, 404)
            self.assertEqual(missing["error"]["code"], "barcode_unavailable_at_branch")
            self.assertNotIn(product["name"], json.dumps(missing))
            status, _ = await self.request("POST", f"/inventory/{product['id']}", {
                "purchase_price": "160", "selling_price": "190.00", "stock_quantity": "3",
            })
            self.assertEqual(status, 200)
            status, found = await self.request("GET", "/inventory/barcode?barcode=PF-ONLY")
            self.assertEqual(status, 200)
            self.assertEqual((found["selling_price"], found["stock_quantity"]), ("190.00", "3.000"))
            self.assertEqual((await self.request("GET", "/inventory/barcode?barcode=PF-ONLY&branch_id=1"))[0], 403)
        status, found = await self.request("GET", "/inventory/barcode?barcode=PF-ONLY")
        self.assertEqual(status, 200)
        self.assertEqual((found["selling_price"], found["stock_quantity"]), ("100.02", "0.000"))

    async def test_validation_errors_are_safe_and_point_to_specific_fields(self):
        status, body = await self.request("POST", "/products", {
            **self.product, "name": "  ", "selling_price": "private-request-value",
        })
        self.assertEqual(status, 422)
        self.assertNotIn("private-request-value", json.dumps(body))
        self.assertIn({
            "field": "name", "code": "required", "message": "Please enter the product name.",
        }, body["error"]["fields"])
        self.assertTrue(all("input" not in error and "ctx" not in error for error in body["detail"]))

        packaged = {**self.product, "product_type": "PACKAGED", "unit": "packet"}
        for change, expected in (
            ({"stock_quantity": "1.5"}, ("stock_quantity", "whole_quantity")),
            ({"pack_size": "2"}, ("pack_unit", "required")),
            ({"pack_unit": "gram"}, ("pack_size", "required")),
            ({"pack_size": "0", "pack_unit": "gram"}, ("pack_size", "positive_required")),
        ):
            status, body = await self.request("POST", "/products", {**packaged, **change})
            self.assertEqual(status, 422)
            self.assertIn(expected, [(e["field"], e["code"]) for e in body["error"]["fields"]])

        status, body = await self.request("POST", "/products", {
            "product_type": "SERVICE", "name": "Grinding", "unit": "kg",
            "category": "Chakki", "selling_price": "0",
        })
        self.assertEqual(status, 422)
        self.assertEqual([(e["field"], e["code"]) for e in body["error"]["fields"]], [
            ("selling_price", "positive_required")
        ])
        self.assertEqual((await self.request("GET", "/products/999"))[1]["error"]["code"], "not_found")

    async def test_database_failure_rolls_back_and_retry_succeeds(self):
        failure = OperationalError("private SQL", {"value": "private parameter"}, RuntimeError("private error"))
        with (
            patch.dict(app.dependency_overrides, clear=True),
            patch.object(database, "SessionLocal", sessionmaker(bind=self.engine, autoflush=False)),
        ):
            with patch.object(Session, "commit", side_effect=failure), self.assertLogs("uvicorn.error") as logs:
                status, body = await self.request("POST", "/products", self.product)
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["code"], "database_unavailable")
            reference = body["error"]["reference"]
            self.assertIn(reference, logs.output[0])
            for private in ("private SQL", "private parameter", "private error", self.product["barcode"]):
                self.assertNotIn(private, json.dumps(body))
                self.assertNotIn(private, logs.output[0])
            self.assertEqual(await self.request("GET", "/products"), (200, []))
            status, created = await self.request("POST", "/products", self.product)
            self.assertEqual(status, 200)
            self.assertEqual(await self.request("GET", "/products"), (200, [created]))

    async def test_database_rejects_zero_price_stock(self):
        with database.SessionLocal(bind=self.engine) as session:
            session.add(BranchInventory(
                branch_id=1, purchase_price=0, selling_price=0, stock_quantity=0, minimum_stock=0,
                product=Product(name="Wheat", category="Chakki", unit="kg", barcode=" 001002 "),
            ))
            with self.assertRaises(IntegrityError):
                session.commit()
        self.assertEqual(await self.request("GET", "/products"), (200, []))

    async def test_service_rules_and_low_stock(self):
        data = {
            "name": "Grinding", "category": "Chakki", "unit": "kg",
            "product_type": "SERVICE", "selling_price": "20.00",
        }
        status, service = await self.request("POST", "/products", data)
        self.assertEqual(status, 200)
        self.assertEqual(service["product_type"], "SERVICE")
        self.assertEqual(service["purchase_price"], "0.00")
        self.assertIsNone(service["gross_profit_per_unit"])
        self.assertEqual(service["stock_quantity"], "0.000")
        self.assertEqual(service["minimum_stock"], "0.000")
        self.assertEqual(await self.request("GET", "/inventory/low-stock"), (200, []))
        path = f"/products/{service['id']}"
        self.assertEqual(await self.request("GET", f"{path}/price-quote?quantity=10&unit=kg"), (
            200, {"quantity": "10.000", "unit": "kg", "unit_price": "20.00", "amount": "200.00", "currency": "PKR"}
        ))
        self.assertEqual(await self.request("GET", path), (200, service))
        self.assertEqual((await self.request(
            "PUT", path, {**data, "selling_price": "27.75"}
        ))[0], 409)
        for field, value in (
            ("unit", "litre"), ("product_type", "other"), ("purchase_price", 1),
            ("selling_price", 0), ("stock_quantity", 1), ("minimum_stock", 1),
        ):
            with self.subTest(field=field):
                self.assertEqual((await self.request("POST", "/products", {**data, field: value}))[0], 422)
                self.assertEqual((await self.request("PUT", path, {**data, field: value}))[0], 422)
        self.assertEqual((await self.request("GET", f"{path}/convert?from_unit=service&quantity=1"))[0], 422)
        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            self.assertEqual((await self.request(
                "POST", f"/inventory/{service['id']}", {"purchase_price": 1, "selling_price": 2}
            ))[0], 422)
            self.assertEqual((await self.request("POST", f"/inventory/{service['id']}", data))[0], 200)

    async def test_exact_measurement_conversions(self):
        for number, (base, source, value, result) in enumerate((
            ("kg", "g", "1250", "1.250"),
            ("litre", "ml", "1025", "1.025"),
            ("piece", "piece", "2", "2.000"),
        )):
            status, product = await self.request(
                "POST", "/products", {**self.product, "barcode": str(number), "unit": base}
            )
            self.assertEqual(status, 200)
            path = f"/products/{product['id']}/convert"
            self.assertEqual(await self.request(
                "GET", f"{path}?from_unit={source}&quantity={value}"
            ), (200, {"quantity": result, "unit": base}))
        path = "/products/1/convert"
        status, body = await self.request("GET", f"{path}?from_unit=kg&to_unit=litre&quantity=1")
        self.assertEqual(status, 422)
        self.assertEqual(body["error"]["fields"][0]["field"], "to_unit")
        self.assertEqual(body["error"]["fields"][0]["code"], "incompatible_units")
        for query in (
            "from_unit=ml&quantity=1", "from_unit=kg&to_unit=litre&quantity=1",
            "from_unit=kg&quantity=-1",
            "from_unit=kg&quantity=0.0001", "from_unit=kg&quantity=NaN",
            "from_unit=kg&to_unit=gram&quantity=1000000", "from_unit=unknown&quantity=1",
        ):
            with self.subTest(query=query):
                self.assertEqual((await self.request("GET", f"{path}?{query}"))[0], 422)
        self.assertEqual(await self.request(
            "GET", f"{path}?from_unit=kg&to_unit=gram&quantity=0.125"
        ), (200, {"quantity": "125.000", "unit": "gram"}))
        self.assertEqual((await self.request(
            "PUT", "/products/1", {**self.product, "unit": "litre"}
        ))[0], 409)
        self.assertEqual(await self.request(
            "GET", "/products/2/convert?from_unit=litre&to_unit=ml&quantity=0.5"
        ), (200, {"quantity": "500.000", "unit": "ml"}))

    async def test_sqlite_constraints_on_direct_writes(self):
        status, product = await self.request("POST", "/products", self.product)
        self.assertEqual(status, 200)
        status, service = await self.request("POST", "/products", {
            **self.product, "barcode": "svc", "product_type": "SERVICE",
            "unit": "kg", "purchase_price": 0,
        })
        self.assertEqual(status, 200)
        status, packaged = await self.request("POST", "/products", {
            **self.product, "barcode": "pkg", "product_type": "PACKAGED", "unit": "packet",
        })
        self.assertEqual(status, 200)
        for statement in (
            "UPDATE products SET unit = 'bad' WHERE id = 1",
            "UPDATE products SET unit = 'gram' WHERE id = 1",
            "UPDATE products SET product_type = 'other' WHERE id = 1",
            "UPDATE products SET name = char(9) WHERE id = 1",
            "UPDATE branch_inventory SET purchase_price = 0 WHERE product_id = 1",
            "UPDATE branch_inventory SET selling_price = purchase_price WHERE product_id = 1",
            "UPDATE branch_inventory SET stock_quantity = -1 WHERE product_id = 1",
            "UPDATE branch_inventory SET minimum_stock = 1.125 WHERE product_id = 1",
            "UPDATE branch_inventory SET purchase_price = 1 WHERE product_id = 2",
            "UPDATE branch_inventory SET minimum_stock = 1 WHERE product_id = 2",
            "UPDATE branch_inventory SET stock_quantity = 500 WHERE product_id = 3",
            "UPDATE products SET pack_size = 1000 WHERE id = 3",
            "UPDATE products SET pack_size = 1000, pack_unit = 'gram' WHERE id = 1",
            "UPDATE branch_inventory SET branch_id = 99 WHERE product_id = 1",
        ):
            with self.subTest(statement=statement), self.engine.connect() as connection:
                with self.assertRaises(IntegrityError):
                    connection.exec_driver_sql(statement)
        self.assertEqual(await self.request("GET", "/products/1"), (200, product))
        self.assertEqual(await self.request("GET", "/products/2"), (200, service))
        self.assertEqual(await self.request("GET", "/products/3"), (200, packaged))

    async def test_packaged_quotes_and_distinct_catalogue_entries(self):
        status, loose = await self.request("POST", "/products", {
            **self.product, "selling_price": "800.00"
        })
        self.assertEqual(status, 200)
        packaged = {
            **self.product, "barcode": "000031", "unit": "packet", "product_type": "PACKAGED",
            "pack_size": "50", "pack_unit": "g", "stock_quantity": "3", "selling_price": 160,
        }
        status, pack = await self.request("POST", "/products", packaged)
        self.assertEqual(status, 200)
        self.assertNotEqual(loose["id"], pack["id"])
        self.assertEqual((pack["pack_size"], pack["pack_unit"], pack["barcode"]), ("50.000", "gram", "000031"))
        path = f"/products/{pack['id']}"
        status, quote = await self.request("GET", f"{path}/price-quote?quantity=3&unit=packet")
        self.assertEqual(status, 200)
        self.assertEqual(quote["amount"], "480.00")
        for query in ("quantity=1.5", "quantity=-1", "quantity=0", "quantity=50&unit=gram"):
            self.assertEqual((await self.request("GET", f"{path}/price-quote?{query}"))[0], 422)
        for field, value in (("stock_quantity", "1.5"), ("minimum_stock", "1.5"), ("pack_unit", None)):
            self.assertEqual((await self.request("POST", "/products", {**packaged, field: value}))[0], 422)
        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            self.assertEqual((await self.request("GET", f"{path}/price-quote?quantity=3"))[0], 404)
        self.assertEqual(await self.request("GET", path), (200, pack))


    async def test_branch_scope_and_shared_catalogue(self):
        status, branches = await self.request("GET", "/branches")
        self.assertEqual(status, 200)
        self.assertEqual([branch["branch_code"] for branch in branches], ["PF"])
        self.assertEqual((await self.request("GET", "/branches/2"))[0], 404)
        self.assertEqual((await self.request("GET", "/branches/99"))[0], 404)

        status, created = await self.request("POST", "/products", self.product)
        self.assertEqual(status, 200)
        product_id = created["id"]
        path = f"/products/{product_id}"
        data = {"purchase_price": 200, "selling_price": 210, "stock_quantity": 1.125}
        for method, endpoint in (
            ("GET", "/products"), ("GET", "/inventory/low-stock"),
            ("GET", f"{path}/price-quote?quantity=1"),
            ("GET", path), ("PUT", path), ("DELETE", path),
            ("POST", f"/inventory/{product_id}"),
        ):
            separator = "&" if "?" in endpoint else "?"
            self.assertEqual((await self.request(method, f"{endpoint}{separator}branch_id=2", self.product))[0], 403)

        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            self.assertEqual(await self.request("GET", "/products"), (200, []))
            status, pwd_product = await self.request("POST", f"/inventory/{product_id}?branch_id=2", data)
            self.assertEqual(status, 200)
            self.assertEqual(pwd_product["stock_quantity"], "1.125")
            self.assertEqual((await self.request(
                "PUT", path, {**self.product, **data, "name": "Shared name change"}
            ))[0], 409)

        self.assertEqual(await self.request("GET", path), (200, created))
        with patch.dict("os.environ", {"UTILITY_STORE_ALLOW_STOCK_CHANGES": "1"}):
            self.assertEqual((await self.request("DELETE", path))[0], 200)
        self.assertEqual((await self.request("GET", path))[0], 404)
        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            self.assertEqual(await self.request("GET", path), (200, pwd_product))

    async def test_stock_adjustments_are_atomic_and_repeat_safe(self):
        status, product = await self.request("POST", "/products", {
            **self.product, "unit": "packet", "product_type": "PACKAGED", "stock_quantity": "2",
        })
        self.assertEqual(status, 200)
        path = f"/products/{product['id']}"
        history = path + "/stock-movements"
        adjustment = path + "/stock-adjustments"
        opening = (await self.request("GET", history))[1]["movements"][0]
        self.assertEqual((opening["movement_type"], opening["previous_quantity"], opening["resulting_quantity"]),
                         ("OPENING_STOCK", "0.000", "2.000"))
        self.assertTrue(opening["created_at"].endswith("Z"))
        self.assertEqual((await self.request("PUT", path, {
            **self.product, "unit": "packet", "product_type": "PACKAGED", "stock_quantity": "3",
        }))[1]["error"]["code"], "stock_adjustment_required")
        payload = {
            "direction": "increase", "quantity": "3", "unit": "packet", "expected_stock": "2",
            "reason": "Count correction", "notes": "Shelf count", "operation_id": str(uuid4()),
        }
        with patch.dict("os.environ", {"TEST_EMPLOYEE": "CASHIER"}):
            self.assertEqual((await self.request("POST", adjustment, payload))[0], 403)
        with patch.dict("os.environ", {"UTILITY_STORE_ALLOW_STOCK_CHANGES": "1"}):
            for changes, code in (
                ({"quantity": "0"}, "validation_failed"), ({"reason": " "}, "validation_failed"),
                ({"direction": "decrease", "quantity": "3"}, "quantity_out_of_range"),
                ({"quantity": "1.5"}, "whole_quantity"), ({"unit": "kg"}, "invalid_unit"),
                ({"expected_stock": "1"}, "stock_changed"),
            ):
                result = await self.request("POST", adjustment, {**payload, **changes})
                self.assertEqual(result[1]["error"]["code"], code)
            first, second = await asyncio.gather(
                self.request("POST", adjustment, payload), self.request("POST", adjustment, payload)
            )
            self.assertEqual(first, second)
            self.assertEqual(first[0], 200)
            self.assertEqual(first[1]["product"]["stock_quantity"], "5.000")
            self.assertEqual(first[1]["movement"]["quantity_change"], "3.000")
            self.assertIsNotNone(first[1]["movement"]["actor_id"])
            result = await self.request("POST", adjustment, {**payload, "reason": "Different"})
            self.assertEqual(result[1]["error"]["code"], "operation_conflict")
        self.assertEqual(len((await self.request("GET", history))[1]["movements"]), 2)
        with patch.dict("os.environ", {"UTILITY_STORE_BRANCH_CODE": "PWD"}):
            self.assertEqual((await self.request("GET", history))[0], 404)
        for sql in (
            "UPDATE branch_inventory SET stock_quantity=9000",
            "DELETE FROM branch_inventory",
            "UPDATE stock_movements SET reason='Changed'",
            "DELETE FROM stock_movements",
        ):
            with self.engine.connect() as connection, self.assertRaises(IntegrityError):
                connection.exec_driver_sql(sql)

    async def test_archive_requires_zero_and_keeps_history_and_barcode(self):
        status, product = await self.request("POST", "/products", {**self.product, "stock_quantity": "2.25"})
        self.assertEqual(status, 200)
        path = f"/products/{product['id']}"
        with patch.dict("os.environ", {"UTILITY_STORE_ALLOW_STOCK_CHANGES": "1"}):
            self.assertEqual((await self.request("DELETE", path))[0], 409)
            status, changed = await self.request("POST", path + "/stock-adjustments", {
                "direction": "decrease", "quantity": "2.25", "unit": "kg", "expected_stock": "2.25",
                "reason": "Count correction", "operation_id": str(uuid4()),
            })
            self.assertEqual(status, 200)
            self.assertEqual(changed["movement"]["quantity_change"], "-2.250")
            self.assertEqual((await self.request("DELETE", path))[0], 200)
            self.assertEqual((await self.request("GET", path))[0], 404)
            self.assertEqual((await self.request("GET", "/inventory/barcode?barcode=001002"))[0], 404)
            self.assertEqual((await self.request("POST", "/products", self.product))[0], 409)
            archived = (await self.request("GET", "/products?archived=true"))[1]
            self.assertEqual(archived[0]["id"], product["id"])
            self.assertIsNotNone(archived[0]["archived_at"])
            self.assertEqual(len((await self.request("GET", path + "/stock-movements"))[1]["movements"]), 2)
            status, restored = await self.request("POST", path + "/restore")
            self.assertEqual(status, 200)
            self.assertEqual((restored["barcode"], restored["stock_quantity"]), ("001002", "0.000"))
            self.assertIsNone(restored["archived_at"])


class ExactLinePriceTests(unittest.TestCase):
    def test_exact_amounts_and_half_up_at_the_paisa(self):
        for price, quantity, source, selling_unit, amount in (
            ("800", "250", "gram", "kg", "200.00"),
            ("800", "50", "gram", "kg", "40.00"),
            ("200", "5", "kg", "kg", "1000.00"),
            ("600", "500", "ml", "litre", "300.00"),
            ("160", "3", "packet", "packet", "480.00"),
            ("20", "10", "kg", "kg", "200.00"),
            ("1", "5", "gram", "kg", "0.01"),
            ("8", "0.5", "gram", "kg", "0.00"),
            ("10", "0.5", "gram", "kg", "0.01"),
        ):
            with self.subTest(price=price, quantity=quantity, source=source):
                _, total = calculate_line_amount(Decimal(price), Decimal(quantity), source, selling_unit)
                self.assertEqual(str(total), amount)


class ProductMigrationTests(unittest.TestCase):
    def test_invalid_packaged_stock_rolls_back_and_correct_copy_migrates_once(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "migration.db"
            with closing(sqlite3.connect(path)) as db, db:
                for statement in VERSION_1_DDL:
                    db.execute(statement)
                db.execute("PRAGMA user_version = 1")
                db.execute("INSERT INTO branches VALUES (1, 'Police Foundation', 'PF', NULL, 1, CURRENT_TIMESTAMP)")
                db.execute("INSERT INTO products VALUES (8, 'Tea', 'Grocery', '0008', 'packet')")
                db.execute("""INSERT INTO branch_inventory VALUES
                    (4, 1, 8, 1000, 2000, 1500, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""")
            upgrade_test_database(path, target_version=2)
            with self.assertRaises(IntegrityError):
                upgrade_test_database(path)
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))
                self.assertEqual(db.execute("SELECT * FROM products").fetchall(), [
                    (8, "Tea", "Grocery", "0008", "packet", "stock")
                ])
                self.assertEqual(db.execute("SELECT stock_quantity FROM branch_inventory").fetchone(), (1500,))
                db.execute("UPDATE branch_inventory SET stock_quantity = 2000")
            self.assertTrue(upgrade_test_database(path))
            self.assertFalse(upgrade_test_database(path))
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (database.SCHEMA_VERSION,))
                self.assertEqual(db.execute("SELECT id, barcode, product_type, pack_size FROM products").fetchall(), [
                    (8, "0008", "PACKAGED", None)
                ])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                db.execute("""INSERT INTO price_references
                    (id, product_id, amount, reference_unit, source_url, effective_date, district, price_type) VALUES
                    (1, 8, 2500, 'packet', 'https://example.test/rates', '2026-12-05',
                     'Demo District', 'GOVERNMENT_NOTIFIED_RETAIL')""")
                self.assertEqual(db.execute("SELECT selling_price FROM branch_inventory").fetchone(), (2000,))
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE price_references SET price_type = 'UNKNOWN'")

    def test_approved_pack_correction_is_guarded_and_preserves_inventory(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "demo.db"
            with closing(sqlite3.connect(path)) as db, db:
                for statement in VERSION_1_DDL:
                    db.execute(statement)
                db.execute("PRAGMA user_version = 1")
                db.execute("INSERT INTO branches VALUES (1, 'Police Foundation', 'PF', NULL, 1, CURRENT_TIMESTAMP)")
                db.executemany("INSERT INTO products VALUES (?, ?, 'Grocery', ?, ?)", [
                    (11, "Cooking Oil", "1011", "litre"),
                    (12, "Ghee", "1012", "kg"),
                    (18, "Milk", "1018", "litre"),
                    (19, "Soft Drink", "1019", "bottle"),
                ])
                db.executemany("""INSERT INTO branch_inventory VALUES
                    (?, 1, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""", [
                    (11, 11, 50000, 55000, 50000, 10000),
                    (12, 12, 48000, 53000, 40000, 10000),
                    (18, 18, 20000, 23000, 5000, 10000),
                    (19, 19, 9000, 11000, 3000, 10000),
                ])
            upgrade_test_database(path, target_version=3)
            with self.assertRaisesRegex(ValueError, "Explicitly confirm"):
                upgrade_test_database(path)
            with self.assertRaisesRegex(ValueError, "1018"):
                upgrade_test_database(path, apply_demo_packs=True)
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (3,))
                self.assertEqual(db.execute("SELECT unit FROM products WHERE id = 11").fetchone(), ("litre",))
                db.execute("UPDATE branch_inventory SET stock_quantity = 4000 WHERE product_id = 18")
                inventory = db.execute("SELECT * FROM branch_inventory ORDER BY id").fetchall()
            self.assertTrue(upgrade_test_database(path, apply_demo_packs=True))
            self.assertFalse(upgrade_test_database(path, apply_demo_packs=True))
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("SELECT * FROM branch_inventory ORDER BY id").fetchall(),
                                 [(*row, None, None) for row in inventory])
                self.assertEqual(db.execute("""SELECT id, barcode, product_type, unit, pack_size, pack_unit
                    FROM products ORDER BY id""").fetchall(), [
                    (11, "1011", "PACKAGED", "bottle", 1000, "litre"),
                    (12, "1012", "PACKAGED", "packet", 1000, "kg"),
                    (18, "1018", "PACKAGED", "packet", 1000, "litre"),
                    (19, "1019", "PACKAGED", "bottle", None, None),
                ])
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE products SET unit = 'packet' WHERE id = 11")

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--browser-fixture":
        prepare_browser_fixture(Path(sys.argv[2]))
    else:
        unittest.main()
