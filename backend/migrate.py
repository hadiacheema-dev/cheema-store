"""Upgrade an existing store database to a supported schema version."""
import argparse
from decimal import Decimal
from pathlib import Path
import sqlite3

from database import DEMO_APPLICATION_ID, INITIAL_BRANCH_CODE, LIVE_DB_PATH, make_engine
from migration_v8 import migrate_version_8
from migration_v9 import migrate_version_9
from migration_v10 import migrate_version_10
from migration_v19 import migrate_version_19
from migration_v20 import migrate_version_20
from migration_v21 import migrate_version_21
from migration_v22 import migrate_version_22
from migration_v23 import migrate_version_23
from migration_v18 import migrate_version_18
from migration_v17 import migrate_version_17
from migration_v16 import migrate_version_16
from migration_v15 import migrate_version_15
from migration_v14 import migrate_version_14
from migration_v13 import migrate_version_13
from migration_v12 import migrate_version_12
from migration_v11 import migrate_version_11
from migration_v3 import migrate_version_3
from migration_v4 import migrate_version_4
from migration_v6 import migrate_version_6
from schemas import InventoryWrite
from backup_manager import BackupError, create_migration_backup

VERSION = 23
BRANCHES = (
    (INITIAL_BRANCH_CODE, "Police Foundation"),
    ("PWD", "PWD"),
    ("GT", "Ghori Town"),
)
CATALOGUE_FIELDS = ("id", "name", "category", "barcode", "unit")
INVENTORY_FIELDS = ("purchase_price", "selling_price", "stock_quantity", "minimum_stock")
SCALES = (2, 2, 3, 3)
VERSION_1_DDL = (
    """CREATE TABLE branches (
        id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, branch_code VARCHAR NOT NULL UNIQUE,
        address VARCHAR, is_active BOOLEAN NOT NULL, created_at DATETIME NOT NULL
    )""",
    """CREATE TABLE products (
        id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, category VARCHAR NOT NULL,
        barcode VARCHAR UNIQUE, unit VARCHAR NOT NULL
    )""",
    """CREATE TABLE branch_inventory (
        id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
        product_id INTEGER NOT NULL REFERENCES products(id),
        purchase_price INTEGER NOT NULL, selling_price INTEGER NOT NULL,
        stock_quantity INTEGER NOT NULL, minimum_stock INTEGER NOT NULL,
        created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
        UNIQUE (branch_id, product_id)
    )""",
    "CREATE INDEX ix_branch_inventory_product_id ON branch_inventory(product_id)",
)


def backup_live_database(path: Path, step: str):
    try:
        return create_migration_backup(path, step)
    except BackupError as error:
        raise ValueError("Pre-migration backup failed verification") from error


def to_integer(value, scale):
    scaled = Decimal(str(value)).scaleb(scale)
    if not scaled.is_finite() or scaled != scaled.to_integral_value() or not 0 <= scaled <= 999_999_999_999:
        raise ValueError(f"Cannot represent {value!r} at {scale} decimal places")
    return int(scaled)


def migrate_version_1(connection, wheat_selling_price):
    connection.exec_driver_sql("ALTER TABLE products RENAME TO products_legacy")
    for statement in VERSION_1_DDL:
        connection.exec_driver_sql(statement)

    branch_ids = {}
    for code, name in BRANCHES:
        result = connection.exec_driver_sql(
            "INSERT INTO branches (branch_code, name, is_active, created_at) "
            "VALUES (?, ?, 1, CURRENT_TIMESTAMP)", (code, name)
        )
        branch_ids[code] = result.lastrowid
    branch_id = branch_ids[INITIAL_BRANCH_CODE]

    catalogue_columns = ", ".join(CATALOGUE_FIELDS)
    inventory_columns = ", ".join(INVENTORY_FIELDS)
    rows = connection.exec_driver_sql(
        "SELECT * FROM products_legacy ORDER BY id"
    ).mappings().all()
    catalogue = [tuple(row[field] for field in CATALOGUE_FIELDS) for row in rows]
    inventory = [
        (branch_id, row["id"], *(
            to_integer(row[field], scale) for field, scale in zip(INVENTORY_FIELDS, SCALES)
        ))
        for row in rows
    ]
    if rows:
        connection.exec_driver_sql(
            f"INSERT INTO products ({catalogue_columns}) VALUES (?, ?, ?, ?, ?)", catalogue
        )
        connection.exec_driver_sql(
            f"INSERT INTO branch_inventory (branch_id, product_id, {inventory_columns}, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)", inventory
        )
    actual_catalogue = connection.exec_driver_sql(
        f"SELECT {catalogue_columns} FROM products ORDER BY id"
    ).all()
    actual_inventory = connection.exec_driver_sql(
        f"SELECT branch_id, product_id, {inventory_columns} FROM branch_inventory ORDER BY product_id"
    ).all()
    if actual_catalogue != catalogue or actual_inventory != inventory:
        raise ValueError("Migrated rows differ from the source")

    if wheat_selling_price is not None:
        wheat = next((row for row in rows if row["id"] == 1), None)
        if (
            wheat is None or wheat["name"] != "Wheat" or wheat["barcode"] != "1001"
            or wheat["unit"] != "gram" or wheat["selling_price"] != 0
        ):
            raise ValueError("The Wheat record does not match the approved correction")
        correction = InventoryWrite(
            purchase_price=Decimal(str(wheat["purchase_price"])),
            selling_price=wheat_selling_price,
        )
        corrected_price = to_integer(correction.selling_price, 2)
        result = connection.exec_driver_sql(
            "UPDATE branch_inventory SET selling_price = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE branch_id = ? AND product_id = 1",
            (corrected_price, branch_id),
        )
        if result.rowcount != 1:
            raise ValueError("Expected to correct exactly one Wheat inventory record")

    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Foreign key check failed")
    connection.exec_driver_sql("DROP TABLE products_legacy")
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise ValueError("Migrated database failed its integrity check")
    connection.exec_driver_sql("PRAGMA user_version = 1")


def correct_demonstration_wheat(connection):
    rows = connection.exec_driver_sql(
        """SELECT b.branch_code, p.name, p.barcode, p.unit, i.purchase_price,
                  i.selling_price, i.stock_quantity, i.minimum_stock, i.id
           FROM products p JOIN branch_inventory i ON i.product_id = p.id
           JOIN branches b ON b.id = i.branch_id WHERE p.id = 1"""
    ).all()
    if len(rows) != 1 or tuple(rows[0][:-1]) != (
        "PF", "Wheat", "1001", "gram", 9000, 32000, 500000, 50000
    ):
        raise ValueError("Wheat no longer matches the approved demonstration correction")
    connection.exec_driver_sql("UPDATE products SET unit = 'kg' WHERE id = 1")
    connection.exec_driver_sql(
        """UPDATE branch_inventory
           SET purchase_price = 15000, selling_price = 16500, updated_at = CURRENT_TIMESTAMP
           WHERE id = ?""", (rows[0][-1],)
    )


def migrate_version_2(connection, correct_wheat):
    if correct_wheat:
        correct_demonstration_wheat(connection)

    # SQLite permits cross-column checks on an added column and checks existing rows.
    connection.exec_driver_sql("""ALTER TABLE products ADD COLUMN product_type
        VARCHAR NOT NULL DEFAULT 'stock' CHECK (
            length(trim(name, char(9,10,11,12,13,32))) > 0 AND
            length(trim(category, char(9,10,11,12,13,32))) > 0 AND
            (barcode IS NULL OR length(trim(barcode, char(9,10,11,12,13,32))) > 0) AND
            ((product_type = 'service' AND unit = 'service') OR
             (product_type = 'stock' AND unit IN
                ('kg','gram','litre','ml','piece','dozen','packet','bag','bottle')))
        )""")

    connection.exec_driver_sql("ALTER TABLE branch_inventory RENAME TO branch_inventory_v1")
    fixed_point_checks = ",\n".join(
        f"CHECK (typeof({field}) = 'integer' AND {field} BETWEEN 0 AND 999999999999)"
        for field in INVENTORY_FIELDS
    )
    connection.exec_driver_sql(f"""CREATE TABLE branch_inventory (
        id INTEGER PRIMARY KEY,
        branch_id INTEGER NOT NULL REFERENCES branches(id),
        product_id INTEGER NOT NULL REFERENCES products(id),
        purchase_price INTEGER NOT NULL, selling_price INTEGER NOT NULL,
        stock_quantity INTEGER NOT NULL, minimum_stock INTEGER NOT NULL,
        created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
        UNIQUE (branch_id, product_id),
        CHECK (selling_price > purchase_price),
        {fixed_point_checks}
    )""")
    for operation in ("INSERT", "UPDATE"):
        connection.exec_driver_sql(f"""CREATE TRIGGER validate_inventory_{operation.lower()}
            BEFORE {operation} ON branch_inventory
            WHEN (
                SELECT CASE product_type
                    WHEN 'stock' THEN NEW.purchase_price = 0
                    WHEN 'service' THEN NEW.purchase_price != 0
                        OR NEW.stock_quantity != 0 OR NEW.minimum_stock != 0
                END FROM products WHERE id = NEW.product_id
            )
            BEGIN
                SELECT RAISE(ABORT, 'Inventory values do not match the product type');
            END
        """)
    connection.exec_driver_sql("""CREATE TRIGGER keep_assigned_product_measurement
        BEFORE UPDATE OF unit, product_type ON products
        WHEN (NEW.unit != OLD.unit OR NEW.product_type != OLD.product_type)
          AND EXISTS (SELECT 1 FROM branch_inventory WHERE product_id = OLD.id)
        BEGIN
            SELECT RAISE(ABORT, 'Assigned product unit and type cannot be changed');
        END
    """)
    columns = "id, branch_id, product_id, purchase_price, selling_price, stock_quantity, minimum_stock, created_at, updated_at"
    connection.exec_driver_sql(f"""INSERT INTO branch_inventory ({columns})
        SELECT {columns} FROM branch_inventory_v1""")
    connection.exec_driver_sql("DROP TABLE branch_inventory_v1")
    connection.exec_driver_sql(
        "CREATE INDEX ix_branch_inventory_product_id ON branch_inventory(product_id)"
    )
    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Foreign key check failed")
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise ValueError("Migrated database failed its integrity check")
    connection.exec_driver_sql("PRAGMA user_version = 2")


def migrate_version_5(connection):
    connection.exec_driver_sql("""ALTER TABLE products ADD COLUMN name_urdu VARCHAR
        CHECK (name_urdu IS NULL OR length(trim(name_urdu, char(9,10,11,12,13,32))) BETWEEN 1 AND 150)""")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Foreign key check failed")
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise ValueError("Migrated database failed its integrity check")
    connection.exec_driver_sql("PRAGMA user_version = 5")


def migrate_version_7(connection):
    connection.exec_driver_sql("""ALTER TABLE products ADD COLUMN brand VARCHAR
        CHECK (brand IS NULL OR length(trim(brand, char(9,10,11,12,13,32))) BETWEEN 1 AND 120)""")
    connection.exec_driver_sql("""CREATE TABLE catalogue_imports (
        branch_id INTEGER NOT NULL REFERENCES branches(id),
        content_hash TEXT NOT NULL CHECK (length(content_hash) = 64),
        product_count INTEGER NOT NULL CHECK (product_count > 0),
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (branch_id, content_hash)
    )""")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Foreign key check failed")
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise ValueError("Migrated database failed its integrity check")
    connection.exec_driver_sql("PRAGMA user_version = 7")


def upgrade(
    path: Path, *, confirm_branch: str | None = None, wheat_selling_price: Decimal | None = None,
    correct_wheat: bool = False, apply_demo_packs: bool = False, target_version: int = VERSION,
) -> bool:
    path = path.resolve()
    if not path.is_file():
        raise ValueError("Select an existing SQLite database.")
    live = LIVE_DB_PATH.is_file() and path.samefile(LIVE_DB_PATH)
    if (
        target_version not in range(1, VERSION + 1) or (correct_wheat and target_version < 2)
        or (apply_demo_packs and target_version < 4)
    ):
        raise ValueError("Invalid target schema version")

    engine = make_engine(path)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
            if version == target_version:
                return False
            if version not in range(VERSION) or version > target_version:
                raise ValueError(f"Unsupported database schema version {version}")
            if live and version == 0 and (
                confirm_branch != INITIAL_BRANCH_CODE or wheat_selling_price is None
            ):
                raise ValueError("The live version 1 migration requires explicit branch and Wheat price confirmation")
            if live:
                if version < 4 <= target_version and not apply_demo_packs:
                    raise ValueError("Confirm the approved live demonstration packaging")
                step = {
                    1: "7_5", 2: "7_6", 3: "7_6_standardization",
                    4: "7_6_demo_packs", 5: "7_7_urdu_names", 6: "7_10_stock_movements",
                    7: "7_11_catalogue", 8: "7_12_prices", 9: "8_employees", 10: "9_pos", 11: "10_payments", 12: "11_purchases", 13: "12_accounting", 14: "12_2_opening", 15: "12_3_funds", 16: "13_expenses", 17: "14_payroll", 18: "15_closing", 19: "16_chakki",
                    20: "17_udhaar", 21: "19_1_sync", 22: "19_2_transport", 23: "19_3_transfers",
                }[target_version]
                backup = backup_live_database(path, step)
                print(f"Verified live backup: {backup}", flush=True)
            elif version < target_version and target_version >= 8 and connection.exec_driver_sql("PRAGMA application_id").scalar_one() == DEMO_APPLICATION_ID:
                backup = backup_live_database(path, {8: "7_12_demo_prices", 9: "8_demo_employees", 10: "9_demo_pos", 11: "10_demo_payments", 12: "11_demo_purchases", 13: "12_demo_accounting", 14: "12_2_demo_opening", 15: "12_3_demo_funds", 16: "13_demo_expenses", 17: "14_demo_payroll", 18: "15_demo_closing", 19: "16_demo_chakki", 20: "17_demo_udhaar", 21: "19_1_demo_sync", 22: "19_2_demo_transport", 23: "19_3_demo_transfers"}[target_version])
                print(f"Verified training backup: {backup}", flush=True)
            elif version == 20 and target_version == 21:
                backup = backup_live_database(path, "19_1_sync_copy")
                print(f"Verified pre-migration backup: {backup}", flush=True)
            elif version == 21 and target_version == 22:
                backup = backup_live_database(path, "19_2_transport_copy")
                print(f"Verified pre-migration backup: {backup}", flush=True)
            elif version == 22 and target_version == 23:
                backup = backup_live_database(path, "19_3_transfers_copy")
                print(f"Verified pre-migration backup: {backup}", flush=True)
            if version == 0:
                migrate_version_1(connection, wheat_selling_price)
            if version < 2 <= target_version:
                migrate_version_2(connection, correct_wheat)
            if version < 3 <= target_version:
                migrate_version_3(connection)
            if version < 4 <= target_version:
                migrate_version_4(connection, apply_demo_packs)
            if version < 5 <= target_version:
                migrate_version_5(connection)
            if version < 6 <= target_version:
                migrate_version_6(connection)
            if version < 7 <= target_version:
                migrate_version_7(connection)
            if version < 8 <= target_version:
                migrate_version_8(connection)
            if version < 9 <= target_version:
                migrate_version_9(connection)
            if version < 10 <= target_version:
                migrate_version_10(connection)
            if version < 11 <= target_version:
                migrate_version_11(connection)
            if version < 12 <= target_version:
                migrate_version_12(connection)
            if version < 13 <= target_version:
                migrate_version_13(connection)
            if version < 14 <= target_version:
                migrate_version_14(connection)
            if version < 15 <= target_version:
                migrate_version_15(connection)
            if version < 16 <= target_version:
                migrate_version_16(connection)
            if version < 17 <= target_version:
                migrate_version_17(connection)
            if version < 18 <= target_version:
                migrate_version_18(connection)
            if version < 19 <= target_version:
                migrate_version_19(connection)
            if version < 20 <= target_version:
                migrate_version_20(connection)
            if version < 21 <= target_version:
                migrate_version_21(connection)
            if version < 22 <= target_version:
                migrate_version_22(connection)
            if version < 23 <= target_version:
                migrate_version_23(connection)
            return True
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--confirm-branch", choices=[INITIAL_BRANCH_CODE])
    parser.add_argument("--wheat-selling-price", type=Decimal)
    parser.add_argument("--correct-demonstration-wheat", action="store_true")
    parser.add_argument("--apply-approved-demo-packs", action="store_true")
    args = parser.parse_args()
    changed = upgrade(
        args.database, confirm_branch=args.confirm_branch, wheat_selling_price=args.wheat_selling_price,
        correct_wheat=args.correct_demonstration_wheat,
        apply_demo_packs=args.apply_approved_demo_packs,
    )
    print(f"Migrated to version {VERSION}" if changed else f"Already at version {VERSION}")

