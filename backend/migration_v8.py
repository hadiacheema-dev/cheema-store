"""Version 8 adds an append-only price ledger without changing existing balances."""


def migrate_version_8(connection):
    connection.exec_driver_sql("""CREATE TABLE price_operations (
        operation_id TEXT PRIMARY KEY NOT NULL,
        branch_id INTEGER NOT NULL REFERENCES branches(id),
        payload_hash TEXT NOT NULL CHECK (length(payload_hash)=64),
        UNIQUE (operation_id, branch_id)
    )""")
    connection.exec_driver_sql("""CREATE TABLE price_history (
        id INTEGER PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id),
        branch_id INTEGER NOT NULL REFERENCES branches(id),
        previous_purchase_price INTEGER NOT NULL,
        new_purchase_price INTEGER NOT NULL,
        previous_selling_price INTEGER NOT NULL,
        new_selling_price INTEGER NOT NULL,
        reason TEXT NOT NULL CHECK (length(trim(reason, char(9,10,11,12,13,32))) BETWEEN 1 AND 200),
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        employee_id INTEGER,
        operation_id TEXT NOT NULL UNIQUE,
        batch_id TEXT NOT NULL,
        FOREIGN KEY (branch_id, product_id) REFERENCES branch_inventory(branch_id, product_id),
        FOREIGN KEY (batch_id, branch_id) REFERENCES price_operations(operation_id, branch_id),
        UNIQUE (batch_id, product_id),
        CHECK (typeof(previous_purchase_price)='integer' AND previous_purchase_price BETWEEN 0 AND 999999999999),
        CHECK (typeof(new_purchase_price)='integer' AND new_purchase_price BETWEEN 0 AND 999999999999),
        CHECK (typeof(previous_selling_price)='integer' AND previous_selling_price BETWEEN 1 AND 999999999999),
        CHECK (typeof(new_selling_price)='integer' AND new_selling_price BETWEEN 1 AND 999999999999),
        CHECK (new_selling_price > new_purchase_price),
        CHECK (previous_purchase_price != new_purchase_price OR previous_selling_price != new_selling_price)
    )""")
    connection.exec_driver_sql("CREATE INDEX ix_price_history_branch_product ON price_history(branch_id,product_id,id)")
    for table in ("price_history", "price_operations"):
        for action in ("UPDATE", "DELETE"):
            connection.exec_driver_sql(f"""CREATE TRIGGER {table}_no_{action.lower()}
                BEFORE {action} ON {table} BEGIN
                    SELECT RAISE(ABORT, 'Price history is append-only');
                END""")
    connection.exec_driver_sql("""CREATE TRIGGER price_operations_no_replace BEFORE INSERT ON price_operations
        WHEN EXISTS (SELECT 1 FROM price_operations WHERE operation_id=NEW.operation_id)
        BEGIN SELECT RAISE(ABORT, 'Price operation already exists'); END""")
    connection.exec_driver_sql("""CREATE TRIGGER price_history_validate BEFORE INSERT ON price_history
        WHEN EXISTS (SELECT 1 FROM price_history WHERE id=NEW.id OR operation_id=NEW.operation_id
                     OR (batch_id=NEW.batch_id AND product_id=NEW.product_id))
          OR NOT EXISTS (SELECT 1 FROM branch_inventory i JOIN products p ON p.id=i.product_id
              WHERE i.branch_id=NEW.branch_id AND i.product_id=NEW.product_id AND i.archived_at IS NULL
              AND i.purchase_price=NEW.previous_purchase_price AND i.selling_price=NEW.previous_selling_price
              AND ((p.product_type='SERVICE' AND NEW.new_purchase_price=0)
                   OR (p.product_type!='SERVICE' AND NEW.new_purchase_price>0)))
        BEGIN SELECT RAISE(ABORT, 'Invalid price history entry'); END""")
    connection.exec_driver_sql("""CREATE TRIGGER branch_prices_require_history
        BEFORE UPDATE OF purchase_price,selling_price ON branch_inventory
        WHEN (NEW.purchase_price != OLD.purchase_price OR NEW.selling_price != OLD.selling_price)
          AND NOT EXISTS (SELECT 1 FROM price_history h
              WHERE h.id=(SELECT MAX(id) FROM price_history WHERE branch_id=OLD.branch_id AND product_id=OLD.product_id)
              AND h.previous_purchase_price=OLD.purchase_price AND h.previous_selling_price=OLD.selling_price
              AND h.new_purchase_price=NEW.purchase_price AND h.new_selling_price=NEW.selling_price)
        BEGIN SELECT RAISE(ABORT, 'Price changes require a history entry'); END""")
    connection.exec_driver_sql("""CREATE TRIGGER price_history_apply AFTER INSERT ON price_history
        BEGIN UPDATE branch_inventory SET purchase_price=NEW.new_purchase_price,
              selling_price=NEW.new_selling_price, updated_at=CURRENT_TIMESTAMP
              WHERE branch_id=NEW.branch_id AND product_id=NEW.product_id; END""")
    connection.exec_driver_sql("""ALTER TABLE price_references ADD COLUMN valid_until DATE
        CHECK (valid_until IS NULL OR (valid_until IS date(valid_until) AND valid_until >= effective_date))""")
    connection.exec_driver_sql("""ALTER TABLE price_references ADD COLUMN verified INTEGER NOT NULL DEFAULT 0
        CHECK (verified IN (0,1) AND (verified=0 OR valid_until IS NOT NULL))""")
    connection.exec_driver_sql("""ALTER TABLE price_references ADD COLUMN is_maximum INTEGER NOT NULL DEFAULT 0
        CHECK (is_maximum IN (0,1) AND (is_maximum=0 OR (verified=1 AND price_type='GOVERNMENT_NOTIFIED_RETAIL')))""")
    connection.exec_driver_sql("""CREATE INDEX ix_price_references_district ON
        price_references(product_id,district,price_type,effective_date)""")
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise ValueError("Migrated database failed its integrity check")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Foreign key check failed")
    connection.exec_driver_sql("PRAGMA user_version = 8")
