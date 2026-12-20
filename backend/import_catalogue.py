"""Preview a UTF-8 catalogue CSV or atomically activate verified rows at one branch."""
import argparse
from collections import Counter
from contextlib import closing
import csv
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from getpass import getpass
import json
from pathlib import Path
import re
import sqlite3
from unicodedata import normalize

from pydantic import ValidationError
from pydantic_core import PydanticCustomError

from api_errors import validation_issue
from auth import DUMMY_HASH, verify_password
from database import DEMO_APPLICATION_ID, SCHEMA_VERSION
from measurements import ProductType, canonical_unit
from migrate import to_integer
from schemas import ProductCreate, check_pack_configuration

CSV_FIELDS = (
    "name", "name_urdu", "category", "product_type", "brand", "unit", "pack_size", "pack_unit",
    "barcode", "purchase_price", "selling_price", "opening_stock", "minimum_stock",
    "verification_status", "existing_product_id", "review_existing_id",
)
MONEY_AND_STOCK = ("purchase_price", "selling_price", "opening_stock", "minimum_stock")
PRODUCT_TYPES = {kind.value for kind in ProductType}
PACK_CONFIGURATION_ERRORS = {"pack_size_required", "pack_unit_required", "pack_not_allowed"}


@dataclass
class CatalogueRow:
    line: int
    values: dict[str, str]
    errors: list[str] = field(default_factory=list)
    overlaps: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    verify_optional: list[str] = field(default_factory=list)
    product: ProductCreate | None = None
    existing_id: int | None = None
    review_id: int | None = None

    @property
    def status(self):
        if self.errors:
            return "invalid"
        if self.values["verification_status"] != "VERIFIED":
            return "pending"
        if self.missing or self.overlaps or self.product is None:
            return "blocked"
        return "ready"


@dataclass
class ImportResult:
    outcome: str
    rows: list[CatalogueRow]
    count: int = 0


def read_rows(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        if not reader.fieldnames or sorted(reader.fieldnames) != sorted(CSV_FIELDS):
            raise ValueError("CSV columns must match catalogue_template.csv.")
        rows = []
        for entry in reader:
            values = {key: (entry.get(key) or "").strip() for key in CSV_FIELDS}
            row = CatalogueRow(reader.line_num, values)
            if None in entry or any(entry[key] is None for key in CSV_FIELDS):
                row.errors.append("Column count does not match the CSV header.")
            rows.append(row)
    if not rows:
        raise ValueError("The catalogue contains no rows.")
    return rows


def normalize_name(value):
    return " ".join(normalize("NFKC", value or "").casefold().split())


def optional_id(row, key):
    value = row.values[key]
    if not value:
        return None
    if not re.fullmatch(r"[0-9]{1,18}", value) or int(value) <= 0:
        row.errors.append(f"{key}: enter a positive product ID.")
        return None
    return int(value)


def validate_row(row):
    values = row.values
    barcode = values["barcode"]
    if barcode and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/\-]{0,79}", barcode)
                    or re.fullmatch(r"\d+(?:\.\d+)?[Ee][+-]?\d+|\d+\.0+", barcode)):
        row.errors.append("barcode: check the sticker and use plain text, not a formula or spreadsheet number.")
    service = values["product_type"] == ProductType.SERVICE
    if values["product_type"] not in PRODUCT_TYPES:
        row.errors.append("product_type: choose WEIGHT_OR_VOLUME, PACKAGED or SERVICE.")
    if values["verification_status"] not in {"PENDING", "VERIFIED"}:
        row.errors.append("verification_status: use PENDING or VERIFIED.")
    if not values["name_urdu"] and not values["existing_product_id"]:
        row.missing.append("name_urdu")
    required = ("selling_price",) if service else MONEY_AND_STOCK
    row.missing.extend(key for key in required if not values[key])
    if not values["barcode"]:
        row.verify_optional.append("barcode if assigned or printed on the product")
    if values["product_type"] == ProductType.PACKAGED and not values["pack_size"]:
        row.verify_optional.append("pack_size and pack_unit from the actual package")
    row.existing_id = optional_id(row, "existing_product_id")
    row.review_id = optional_id(row, "review_existing_id")
    try:
        check_pack_configuration(values["pack_size"] or None, values["pack_unit"] or None, values["product_type"])
    except PydanticCustomError as error:
        details = validation_issue({"type": error.type, "loc": ()})
        row.errors.append(f"{details['field']}: {details['message']}")

    data = {key: values[key] or None for key in (
        "name_urdu", "brand", "barcode", "pack_size", "pack_unit"
    )}
    data.update({key: values[key] for key in ("name", "category", "unit", "product_type")})
    for key in MONEY_AND_STOCK:
        if values[key]:
            data["stock_quantity" if key == "opening_stock" else key] = values[key]
    try:
        row.product = ProductCreate.model_validate(data)
    except ValidationError as error:
        for issue in error.errors():
            details = validation_issue({**issue, "loc": ("body", *issue["loc"])})
            name = details["field"]
            if issue["type"] in PACK_CONFIGURATION_ERRORS | {"default_factory_not_called"}:
                continue
            if (name == "selling_price" and not values["selling_price"]) or (
                name == "purchase_price" and not values["purchase_price"]
            ):
                continue
            if name == "stock_quantity":
                name = "opening_stock"
            row.errors.append(f"{name or 'row'}: {details['message']}")


def pack_details(values):
    try:
        size = Decimal(values["pack_size"]) if values["pack_size"] else None
        if size is not None and not size.is_finite():
            size = None
    except InvalidOperation:
        size = None
    try:
        unit = canonical_unit(values["pack_unit"]) if values["pack_unit"] else ""
    except ValueError:
        unit = values["pack_unit"]
    if size is not None and unit in {"gram", "ml"}:
        try:
            size = size.scaleb(-3)
        except InvalidOperation:
            size = None
        unit = {"gram": "kg", "ml": "litre"}[unit]
    return size, unit


def identity(values):
    try:
        unit = canonical_unit(values["unit"])
    except ValueError:
        unit = values["unit"]
    return (
        normalize_name(values["name"]), values["product_type"], unit,
        normalize_name(values["brand"]), *pack_details(values),
    )


def candidate_matches(new, existing):
    return (
        new[:3] == existing[:3]
        and (not new[3] or not existing[3] or new[3] == existing[3])
        and (new[4] is None or existing[4] is None or new[4:] == existing[4:])
    )


def check_overlaps(db, branch_id, rows):
    products = {p["id"]: p for p in db.execute("SELECT * FROM products")}
    barcodes = {p["barcode"]: p["id"] for p in products.values() if p["barcode"] is not None}
    assigned = {row[0] for row in db.execute(
        "SELECT product_id FROM branch_inventory WHERE branch_id = ?", (branch_id,)
    )}
    catalogue = {
        product_id: identity({
            **dict(product),
            "pack_size": str(Decimal(product["pack_size"]).scaleb(-3)) if product["pack_size"] is not None else "",
        })
        for product_id, product in products.items()
    }
    identities = Counter(identity(row.values) for row in rows if row.values["name"])
    csv_barcodes = Counter(row.values["barcode"] for row in rows if row.values["barcode"])
    explicit_ids = Counter(row.existing_id for row in rows if row.existing_id is not None)
    for row in rows:
        values = row.values
        name_identity = identity(values)
        barcode = values["barcode"]
        if identities[name_identity] > 1 or (row.existing_id and explicit_ids[row.existing_id] > 1):
            row.errors.append("Duplicate product in this CSV.")
        if barcode and csv_barcodes[barcode] > 1:
            row.errors.append("Duplicate barcode in this CSV.")
        if barcode in barcodes and barcodes[barcode] != row.existing_id:
            row.errors.append(f"Barcode already belongs to catalogue ID {barcodes[barcode]}.")
        if row.review_id is not None:
            existing = products.get(row.review_id)
            label = f" ({existing['name']})" if existing else ""
            row.overlaps.append(f"Review possible overlap with ID {row.review_id}{label}.")
        if row.existing_id is None:
            for product_id, existing in catalogue.items():
                if product_id != row.review_id and candidate_matches(name_identity, existing):
                    row.overlaps.append(f"Existing catalogue match: ID {product_id} ({products[product_id]['name']}).")
            continue
        existing = products.get(row.existing_id)
        if existing is None:
            row.errors.append("existing_product_id: product does not exist.")
            continue
        if row.existing_id in assigned:
            row.errors.append("This product already has inventory at the selected branch, including archived inventory.")
        if row.product is None:
            continue
        for key in ("name", "category", "product_type", "unit", "name_urdu", "brand", "barcode", "pack_size", "pack_unit"):
            if not values[key]:
                continue
            supplied = getattr(row.product, key)
            stored = existing[key]
            if key == "pack_size" and stored is not None:
                stored = Decimal(stored).scaleb(-3)
            if supplied != stored:
                row.errors.append(f"{key}: does not match existing product ID {row.existing_id}. Catalogue records cannot be overwritten.")


def activate_row(db, branch_id, row, employee_id):
    product = row.product
    product_id = row.existing_id
    if product_id is None:
        product_id = db.execute("""INSERT INTO products
            (name, name_urdu, category, product_type, brand, unit, pack_size, pack_unit, barcode)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
            product.name, product.name_urdu, product.category, product.product_type.value,
            product.brand, product.unit, to_integer(product.pack_size, 3) if product.pack_size is not None else None,
            product.pack_unit, product.barcode,
        )).lastrowid
    # The branch_inventory insert uses the existing opening-stock ledger trigger.
    inventory = db.execute("""INSERT INTO branch_inventory
        (branch_id, product_id, purchase_price, selling_price, stock_quantity, minimum_stock, created_at, updated_at, opened_by)
        VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?)""", (
        branch_id, product_id, to_integer(product.purchase_price, 2), to_integer(product.selling_price, 2),
        to_integer(product.stock_quantity, 3), to_integer(product.minimum_stock, 3), employee_id,
    )).lastrowid
    from accounting import post
    from inventory_costing import rounded_ratio
    cost = rounded_ratio(to_integer(product.stock_quantity,3)*to_integer(product.purchase_price,2),1000)
    post(db,branch_id,"INVENTORY_OPENING",inventory,"Catalogue opening stock",employee_id,
         [("INVENTORY",cost),("OPENING",-cost)])


def catalogue_digest(rows):
    return sha256("\n".join(sorted(json.dumps(
        row.values, ensure_ascii=False, sort_keys=True
    ) for row in rows)).encode("utf-8")).hexdigest()


def verified_snapshot(database):
    from backup_manager import BackupError, BackupManager, recovery_required
    if recovery_required(database):
        raise ValueError("Recovery must be completed first.")
    try:
        snapshot = BackupManager(database).create_backup()
    except (BackupError, OSError, sqlite3.Error):
        raise ValueError("Verified encrypted backup required. Check Backup and Recovery.") from None
    if not snapshot["encrypted"] or not snapshot["financial_reconciliation"]["matches"]:
        raise ValueError("Backup reconciliation is required.")
    return snapshot["backup_id"]


def write_catalogue(db, branch_id, employee_id, rows, digest, backup_id):
    for row in rows:
        try:
            activate_row(db, branch_id, row, employee_id)
        except sqlite3.Error:
            row.errors.append("Database refused this row. The entire import was rolled back.")
            raise
    db.execute("INSERT INTO catalogue_imports (branch_id, content_hash, product_count) VALUES (?, ?, ?)",
               (branch_id, digest, len(rows)))
    db.execute("""INSERT INTO employee_activity (employee_id,branch_id,action,record,after_values,operation_id)
        VALUES (?,?,'CATALOGUE_IMPORTED',?,?,?)""", (
        employee_id, branch_id, "catalogue", json.dumps({"row_count": len(rows), "backup_id":backup_id}), digest,
    ))


def import_catalogue(csv_path: Path, database: Path, branch_code: str, *, apply=False, credentials=None, bootstrap_demo=False):
    rows = read_rows(csv_path)
    digest = catalogue_digest(rows)
    for row in rows:
        validate_row(row)

    mode = "rw" if apply else "ro"
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=" + mode, uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise ValueError("Use the current database version. Run migrate.py first if needed.")
        branch = db.execute(
            """SELECT id FROM branches WHERE branch_code=? AND is_active=1
               AND EXISTS (SELECT 1 FROM sync_installation WHERE singleton=1 AND (branch_id IS NULL OR branch_id=branches.id))""",
            (branch_code.strip().upper(),)
        ).fetchone()
        if branch is None:
            raise ValueError("Select one active branch code.")
        branch_id = branch["id"]
        employee_id = None
        if bootstrap_demo:
            if db.execute("PRAGMA application_id").fetchone()[0] != DEMO_APPLICATION_ID or db.execute("SELECT COUNT(*) FROM employees").fetchone()[0]:
                raise ValueError("Bootstrap import is restricted to an empty marked training database.")
        else:
            username, password = credentials or ("", "")
            employee = db.execute("""SELECT e.id,e.password_hash FROM employees e
                JOIN employee_branches eb ON e.id=eb.employee_id
                WHERE e.username=? AND eb.branch_id=? AND e.active=1 AND e.role='OWNER' AND e.must_change_password=0""",
                (username.strip().lower(), branch_id)).fetchone()
            valid = verify_password(employee["password_hash"] if employee else DUMMY_HASH, password)
            if not employee or not valid:
                raise ValueError("An active owner assigned to this branch must authorize catalogue import.")
            employee_id = employee["id"]
        receipt = db.execute("""SELECT product_count FROM catalogue_imports
            WHERE branch_id=? AND content_hash=?""", (branch_id, digest)).fetchone()
        if receipt is not None and not any(row.errors for row in rows):
            return ImportResult("already_applied", rows, receipt["product_count"])
        check_overlaps(db, branch_id, rows)
        if not apply:
            return ImportResult("preview", rows)
        if any(row.status != "ready" for row in rows):
            return ImportResult("rejected", rows)
        from uuid import uuid4
        backup_id = None if bootstrap_demo else verified_snapshot(database)
        db.execute("INSERT INTO sync_capture_context VALUES (1,?)", (uuid4().hex,))
        try:
            write_catalogue(db, branch_id, employee_id, rows, digest, backup_id)
        except sqlite3.Error:
            db.rollback()
            return ImportResult("rejected", rows)
        db.execute("DELETE FROM sync_capture_context")
        return ImportResult("applied", rows, len(rows))


def print_report(result, report_path):
    columns = ("line", "name", "name_urdu", "category", "product_type", "unit", "status",
               "missing_for_activation", "optional_verification", "overlaps", "errors")
    report = []
    for row in result.rows:
        status = result.outcome if result.outcome in {"applied", "already_applied"} else row.status
        report.append({
            "line": row.line, **{key: row.values[key] for key in columns[1:6]}, "status": status,
            "missing_for_activation": "; ".join(row.missing), "optional_verification": "; ".join(row.verify_optional),
            "overlaps": "; ".join(row.overlaps), "errors": "; ".join(row.errors),
        })
    counts = Counter(row["status"] for row in report)
    print(f"{result.outcome}: " + ", ".join(f"{count} {status}" for status, count in sorted(counts.items())))
    for row in report:
        issues = " | ".join(row[key] for key in ("missing_for_activation", "overlaps", "errors") if row[key])
        if issues:
            # ASCII-safe output for Windows consoles. The report file preserves both names.
            text = f"Line {row['line']}, {row['name']} ({row['status']}): {issues}"
            print(text.encode("ascii", errors="backslashreplace").decode("ascii"))
    if report_path is not None:
        with report_path.open("x", encoding="utf-8-sig", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=columns)
            writer.writeheader()
            from branding import spreadsheet_cell
            writer.writerows({k: spreadsheet_cell(str(v)) for k,v in line.items()} for line in report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--username", required=True, help="Owner username")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview", "--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true")
    parser.add_argument("--report", type=Path, help="Write a new UTF-8 CSV validation report")
    args = parser.parse_args()
    if args.report and args.apply:
        parser.error("--report is for preview and dry-run output")
    if args.report and args.report.exists():
        parser.exit(2, "Catalogue import: choose a new report filename.\n")
    try:
        result = import_catalogue(args.csv, args.database, args.branch, apply=args.apply,
                                  credentials=(args.username, getpass("Owner password: ")))
        print_report(result, args.report)
    except (OSError, UnicodeError, csv.Error, sqlite3.Error, ValueError) as error:
        message = str(error) if isinstance(error, ValueError) else "Could not read the input, open the database, or write the report."
        parser.exit(2, f"Catalogue import: {message}\n")
    return 1 if result.outcome == "rejected" or any(row.errors for row in result.rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
