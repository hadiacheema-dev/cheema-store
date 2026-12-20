"""Purchase records and exact inventory carrying values."""

def migrate_version_12(db):
    for sql in (
        """CREATE TABLE inventory_costs (
            inventory_id INTEGER PRIMARY KEY REFERENCES branch_inventory(id),
            carrying TEXT NOT NULL CHECK(length(carrying)>0 AND carrying NOT GLOB '*[^0-9]*'),
            latest_cost INTEGER NOT NULL CHECK(latest_cost>=0)
        )""",
        """CREATE TABLE fulfillment_costs (
            item_id INTEGER PRIMARY KEY REFERENCES sale_items(id), quantity INTEGER NOT NULL CHECK(quantity>0),
            carrying_cost TEXT NOT NULL, actor_id INTEGER NOT NULL REFERENCES employees(id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE suppliers (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, contact TEXT, phone TEXT,
            address TEXT, notes TEXT, active INTEGER NOT NULL CHECK(active IN (0,1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE supplier_branches (
            supplier_id INTEGER REFERENCES suppliers(id), branch_id INTEGER REFERENCES branches(id),
            PRIMARY KEY(supplier_id,branch_id)
        ) WITHOUT ROWID""",
        """CREATE TABLE purchase_drafts (
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
            supplier_id INTEGER NOT NULL REFERENCES suppliers(id), actor_id INTEGER NOT NULL REFERENCES employees(id),
            payload TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE purchases (
            id INTEGER PRIMARY KEY, draft_id INTEGER NOT NULL UNIQUE REFERENCES purchase_drafts(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id), supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
            purchase_date TEXT NOT NULL, invoice TEXT NOT NULL COLLATE NOCASE, subtotal INTEGER NOT NULL,
            discount INTEGER NOT NULL, freight INTEGER NOT NULL, total INTEGER NOT NULL CHECK(total>0), notes TEXT,
            actor_id INTEGER NOT NULL REFERENCES employees(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(branch_id,supplier_id,invoice)
        )""",
        """CREATE TABLE purchase_items (
            id INTEGER PRIMARY KEY, purchase_id INTEGER NOT NULL REFERENCES purchases(id),
            product_id INTEGER NOT NULL REFERENCES products(id), product_name TEXT NOT NULL, unit TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK(quantity>0), base_cost INTEGER NOT NULL CHECK(base_cost>0),
            subtotal INTEGER NOT NULL, acquisition INTEGER NOT NULL CHECK(acquisition>=0), UNIQUE(purchase_id,product_id)
        )""",
        """CREATE TABLE supplier_payments (
            id INTEGER PRIMARY KEY, purchase_id INTEGER NOT NULL REFERENCES purchases(id),
            account_id INTEGER NOT NULL REFERENCES receiving_accounts(id), method TEXT NOT NULL,
            amount INTEGER NOT NULL CHECK(amount>0), reference TEXT, reference_key TEXT,
            actor_id INTEGER NOT NULL REFERENCES employees(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(account_id,reference_key)
        )""",
        """CREATE TABLE supplier_payment_decisions (
            payment_id INTEGER PRIMARY KEY REFERENCES supplier_payments(id),
            decision TEXT NOT NULL CHECK(decision IN ('VERIFIED','REJECTED')), reason TEXT NOT NULL,
            actor_id INTEGER NOT NULL REFERENCES employees(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE purchase_returns (
            id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES purchase_items(id),
            quantity INTEGER NOT NULL CHECK(quantity>0), credit INTEGER NOT NULL CHECK(credit>=0),
            carrying_cost TEXT NOT NULL, reason TEXT NOT NULL, actor_id INTEGER NOT NULL REFERENCES employees(id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE supplier_adjustments (
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
            supplier_id INTEGER NOT NULL REFERENCES suppliers(id), kind TEXT NOT NULL CHECK(kind IN ('OPENING','CORRECTION')),
            amount INTEGER NOT NULL CHECK(amount<>0), reason TEXT NOT NULL,
            actor_id INTEGER NOT NULL REFERENCES employees(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE UNIQUE INDEX supplier_opening_once ON supplier_adjustments(branch_id,supplier_id) WHERE kind='OPENING'""",
        """CREATE TABLE purchase_operations (
            operation_id TEXT PRIMARY KEY NOT NULL, branch_id INTEGER NOT NULL REFERENCES branches(id),
            actor_id INTEGER NOT NULL REFERENCES employees(id), kind TEXT NOT NULL, fingerprint TEXT NOT NULL, result_id INTEGER NOT NULL
        )""",
        """CREATE TRIGGER inventory_cost_initial AFTER INSERT ON branch_inventory
            WHEN (SELECT product_type FROM products WHERE id=NEW.product_id)!='SERVICE'
            BEGIN INSERT INTO inventory_costs(inventory_id,carrying,latest_cost)
                VALUES (NEW.id,
                    printf('%lld%06lld', (NEW.stock_quantity/1000000)*NEW.purchase_price
                        + ((NEW.stock_quantity%1000000)*NEW.purchase_price)/1000000,
                        ((NEW.stock_quantity%1000000)*NEW.purchase_price)%1000000),
                    NEW.purchase_price); END""",
        "CREATE INDEX purchases_branch ON purchases(branch_id,id)",
        "CREATE INDEX purchaser_payments_invoice ON supplier_payments(purchase_id)",
        "CREATE INDEX purchase_returns_item ON purchase_returns(item_id)"
    ):
        db.exec_driver_sql(sql)
    for row in db.exec_driver_sql("""SELECT i.id,i.stock_quantity,i.purchase_price FROM branch_inventory i
        JOIN products p ON p.id=i.product_id WHERE p.product_type!='SERVICE'""").all():
        db.exec_driver_sql("INSERT INTO inventory_costs VALUES (?,?,?)", (row.id,str(row.stock_quantity*row.purchase_price),row.purchase_price))
    for table, key in (
        ("purchase_drafts","id"), ("purchases","id"), ("purchase_items","id"), ("supplier_payments","id"),
        ("supplier_payment_decisions","payment_id"), ("purchase_returns","id"), ("supplier_adjustments","id"),
        ("fulfillment_costs","item_id"), ("purchase_operations","operation_id"),
    ):
        for action in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
                BEGIN SELECT RAISE(ABORT,'Purchase history is append-only'); END""")
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {key}=NEW.{key})
            BEGIN SELECT RAISE(ABORT,'Purchase history is append-only'); END""")
    for table, conflict in (
        ("purchases", "draft_id=NEW.draft_id OR (branch_id=NEW.branch_id AND supplier_id=NEW.supplier_id AND invoice=NEW.invoice)"),
        ("purchase_items", "purchase_id=NEW.purchase_id AND product_id=NEW.product_id"),
        ("supplier_payments", "NEW.reference_key IS NOT NULL AND account_id=NEW.account_id AND reference_key=NEW.reference_key"),
        ("supplier_adjustments", "NEW.kind='OPENING' AND kind='OPENING' AND branch_id=NEW.branch_id AND supplier_id=NEW.supplier_id"),
    ):
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_unique_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {conflict})
            BEGIN SELECT RAISE(ABORT,'Purchase history is append-only'); END""")
    if db.exec_driver_sql("PRAGMA integrity_check").all()!=[("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Purchase migration integrity check failed")
    db.exec_driver_sql("PRAGMA user_version=12")
