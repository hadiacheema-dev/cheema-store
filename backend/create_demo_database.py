"""Build a separate SQLite database for manual testing with fictional data."""
import argparse
from collections import Counter
from contextlib import closing
import csv
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from database import DEMO_APPLICATION_ID
from import_catalogue import CSV_FIELDS, import_catalogue, read_rows
from measurements import ProductType
from migrate import VERSION_1_DDL, upgrade

BACKEND = Path(__file__).resolve().parent
# Suggested, fictional selling rates in PKR, in template order within each category.
SELLING_RATES = {
    "Chakki and Flour": (165, 170, 185, 350, 210, 340, 260, 195, 220, 85),
    "Rice": (350, 410, 205),
    "Pulses": (350, 380, 410, 590, 390, 320, 390),
    "Whole Spices": (1250, 580, 1550, 4200, 2800, 5500, 2300, 14500, 7800, 1400, 1250, 1650, 950, 540, 2100, 4500, 3800),
    "Ground Spices": (1350, 830, 680, 1850, 3200, 2400, 1150, 2500, 1450, 1600),
    "Packaged Masala": (160, 170, 145, 165, 160, 175, 180, 165, 170, 155, 160, 170),
    "Oil and Ghee": (590, 2890, 550, 2700, 590, 520, 530, 2250),
    "Dry Fruits": (3100, 2600, 4000, 5000, 1150),
    "Tea": (1900, 2400),
    "Other Products": (175, 280, 270, 90, 570, 640, 580, 620),
    "Chakki Services": (20, 25, 75, 35),
}
OUT_OF_STOCK = {"Black Chana", "Shan Nihari Masala", "Sunflower Oil 5L", "Green Chilli Achar"}
LOW_STOCK = {"Fine Atta", "Small Elaichi", "Dalda Cooking Oil 5L", "Pistachios"}


def prepare_sheet(path):
    rows = read_rows(BACKEND / "catalogue_template.csv")
    category_counts = Counter(row.values["category"] for row in rows)
    if category_counts != Counter({name: len(rates) for name, rates in SELLING_RATES.items()}):
        raise ValueError("The training selling-rate list no longer matches the proposed catalogue.")
    positions = Counter()
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for index, row in enumerate(rows, start=1):
            item = row.values
            category = item["category"]
            selling = SELLING_RATES[category][positions[category]]
            positions[category] += 1
            data = {
                **item, "barcode": f"DEMO-{index:04d}", "verification_status": "VERIFIED",
                "selling_price": str(selling), "existing_product_id": "", "review_existing_id": "",
            }
            if item["product_type"] != ProductType.SERVICE:
                if category in {"Whole Spices", "Ground Spices", "Dry Fruits", "Tea"}:
                    opening, minimum = str(4 + index % 8), 2
                else:
                    opening, minimum = str(15 + index % 26), 5
                if item["name"] in OUT_OF_STOCK:
                    opening = "0"
                if item["name"] in LOW_STOCK:
                    opening = "1"
                data.update(
                    purchase_price=str(selling * 82 // 100),
                    opening_stock=opening,
                    minimum_stock=str(minimum),
                )
            writer.writerow(data)
    return len(rows)


def create_demo_database(destination: Path):
    destination = destination.resolve()
    if destination.exists() or destination == (BACKEND / "store.db").resolve():
        raise FileExistsError("Choose a new training filename. Existing databases are preserved.")
    with TemporaryDirectory(prefix="utility-demo-", dir=destination.parent) as directory:
        temp = Path(directory)
        staging = temp / "staging.db"
        with closing(sqlite3.connect(staging)) as db, db:
            for statement in VERSION_1_DDL:
                db.execute(statement)
            db.execute("PRAGMA user_version = 1")
            db.execute(f"PRAGMA application_id = {DEMO_APPLICATION_ID}")
            db.executemany("""INSERT INTO branches (branch_code,name,is_active,created_at)
                VALUES (?,?,1,CURRENT_TIMESTAMP)""", [
                ("PF", "Police Foundation"), ("PWD", "PWD"), ("GT", "Ghori Town"),
            ])
        upgrade(staging)
        sheet = temp / "fictional_catalogue.csv"
        count = prepare_sheet(sheet)
        result = import_catalogue(sheet, staging, "PF", apply=True, bootstrap_demo=True)
        if result.outcome != "applied" or result.count != count:
            fail_lines = [str(row.line) for row in result.rows if row.status != "ready"]
            raise ValueError("Training setup failed on catalogue lines " + ", ".join(fail_lines))
        with closing(sqlite3.connect(staging)) as db, db:
            db.execute(f"PRAGMA application_id = {DEMO_APPLICATION_ID}")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Training database failed its integrity check.")
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("Training database failed its foreign-key check.")
        # Publish the completed file without replacing a database created by another process.
        destination.hardlink_to(staging)
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=BACKEND / "store_demo.db")
    args = parser.parse_args()
    try:
        count = create_demo_database(args.database)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Training database setup failed: {error}\n")
    print(f"Training database created with {count} fictional entries: {args.database.resolve()}")
