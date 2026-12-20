"""Append-only POS snapshots and payment records."""
def migrate_version_10(db):
    for ddl in (
        """CREATE TABLE sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_number TEXT NOT NULL UNIQUE,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            employee_id INTEGER NOT NULL REFERENCES employees(id), branch_name TEXT NOT NULL, cashier_name TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            status TEXT NOT NULL CHECK(status='COMPLETED'),
            total INTEGER NOT NULL CHECK(typeof(total)='integer' AND total>=0),
            operation_id TEXT NOT NULL UNIQUE, payload_hash TEXT NOT NULL
        )""",
        "CREATE INDEX ix_sales_branch ON sales(branch_id,id)",
        """CREATE TABLE sale_items (
            id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id), product_id INTEGER NOT NULL REFERENCES products(id),
            product_name TEXT NOT NULL, name_urdu TEXT, barcode TEXT, unit TEXT NOT NULL,
            quantity_micro INTEGER NOT NULL CHECK(typeof(quantity_micro)='integer' AND quantity_micro>0),
            selling_price INTEGER NOT NULL CHECK(typeof(selling_price)='integer' AND selling_price>0),
            purchase_cost INTEGER CHECK(purchase_cost IS NULL OR (typeof(purchase_cost)='integer' AND purchase_cost>0)),
            line_total INTEGER NOT NULL CHECK(typeof(line_total)='integer' AND line_total>=0),
            UNIQUE(sale_id,product_id)
        )""",
        """CREATE TABLE sale_payments (
            id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id),
            method TEXT NOT NULL CHECK(method IN ('CASH','JAZZCASH','EASYPAISA','BANK_TRANSFER','UDHAAR')),
            status TEXT NOT NULL CHECK(status IN ('RECEIVED','PENDING','FAILED')),
            amount INTEGER NOT NULL CHECK(typeof(amount)='integer' AND amount>=0),
            cash_received INTEGER, change_returned INTEGER, verification_reference TEXT,
            CHECK(method!='CASH' OR (cash_received IS NOT NULL AND change_returned IS NOT NULL
                AND typeof(cash_received)='integer' AND typeof(change_returned)='integer'
                AND cash_received>=amount AND change_returned=cash_received-amount)),
            CHECK(method='CASH' OR status!='RECEIVED' OR verification_reference IS NOT NULL)
        )""",
        "CREATE INDEX ix_sale_payments_sale ON sale_payments(sale_id)",
    ):
        db.exec_driver_sql(ddl)
    for table in ("sales","sale_items","sale_payments"):
        for verb in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table}
                BEGIN SELECT RAISE(ABORT,'Completed sale records are append-only'); END""")
        predicates = {
            "sales": "id=NEW.id OR invoice_number=NEW.invoice_number OR operation_id=NEW.operation_id",
            "sale_items": "id=NEW.id OR (sale_id=NEW.sale_id AND product_id=NEW.product_id)",
            "sale_payments": "id=NEW.id",
        }
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM {table} WHERE {predicates[table]})
            BEGIN SELECT RAISE(ABORT,'Completed sale records cannot be replaced'); END""")
    if db.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("POS migration integrity check failed")
    db.exec_driver_sql("PRAGMA user_version = 10")
