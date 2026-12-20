"""Version 6: permanent branch stock ledger and reversible branch archiving."""

def migrate_version_6(connection):
    connection.exec_driver_sql("ALTER TABLE branch_inventory ADD COLUMN archived_at DATETIME")
    connection.exec_driver_sql("""CREATE TABLE stock_movements (
        id INTEGER PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id),
        branch_id INTEGER NOT NULL REFERENCES branches(id),
        movement_type TEXT NOT NULL CHECK (movement_type IN (
            'OPENING_STOCK','PURCHASE','SALE','SALE_RETURN','PURCHASE_RETURN',
            'STOCK_ADJUSTMENT','DAMAGED_STOCK','EXPIRED_STOCK','TRANSFER_IN',
            'TRANSFER_OUT','PRODUCTION_INPUT','PRODUCTION_OUTPUT')),
        previous_quantity INTEGER NOT NULL CHECK (typeof(previous_quantity) = 'integer' AND previous_quantity BETWEEN 0 AND 999999999999),
        quantity_change INTEGER NOT NULL CHECK (typeof(quantity_change) = 'integer' AND quantity_change BETWEEN -999999999999 AND 999999999999),
        resulting_quantity INTEGER NOT NULL CHECK (typeof(resulting_quantity) = 'integer' AND resulting_quantity BETWEEN 0 AND 999999999999),
        unit TEXT NOT NULL,
        reason TEXT NOT NULL CHECK (length(trim(reason, char(9,10,11,12,13,32))) BETWEEN 1 AND 200),
        notes TEXT,
        transaction_reference TEXT,
        actor_id INTEGER,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        operation_id TEXT NOT NULL UNIQUE CHECK (length(trim(operation_id)) > 0),
        FOREIGN KEY (branch_id, product_id) REFERENCES branch_inventory(branch_id, product_id),
        CHECK (resulting_quantity = previous_quantity + quantity_change),
        CHECK ((movement_type = 'OPENING_STOCK' AND previous_quantity = 0) OR
               (movement_type != 'OPENING_STOCK' AND quantity_change != 0))
    )""")
    connection.exec_driver_sql("CREATE INDEX ix_stock_movements_branch_product ON stock_movements (branch_id, product_id, id)")
    connection.exec_driver_sql("""CREATE UNIQUE INDEX ix_stock_movements_opening ON stock_movements(branch_id, product_id)
        WHERE movement_type = 'OPENING_STOCK'""")
    connection.exec_driver_sql("""INSERT INTO stock_movements
        (product_id, branch_id, movement_type, previous_quantity, quantity_change,
         resulting_quantity, unit, reason, operation_id)
        SELECT p.id, i.branch_id, 'OPENING_STOCK', 0, i.stock_quantity, i.stock_quantity, p.unit,
               'Migration opening balance (Step 7.10)', 'opening:' || i.branch_id || ':' || p.id
        FROM branch_inventory i JOIN products p ON p.id=i.product_id WHERE p.product_type != 'SERVICE'""")

    for operation in ("UPDATE", "DELETE"):
        connection.exec_driver_sql(f"""CREATE TRIGGER stock_movements_no_{operation.lower()}
            BEFORE {operation} ON stock_movements BEGIN
            SELECT RAISE(ABORT, 'Stock movement history is append-only');
        END""")
    connection.exec_driver_sql("""CREATE TRIGGER stock_movement_validate BEFORE INSERT ON stock_movements
        WHEN EXISTS (SELECT 1 FROM stock_movements WHERE id=NEW.id OR operation_id=NEW.operation_id)
          OR NOT EXISTS (
            SELECT 1 FROM branch_inventory i JOIN products p ON p.id=i.product_id
            WHERE i.branch_id=NEW.branch_id AND i.product_id=NEW.product_id
              AND i.archived_at IS NULL AND p.product_type != 'SERVICE' AND p.unit=NEW.unit
              AND (p.product_type != 'PACKAGED' OR
                   (NEW.previous_quantity % 1000 = 0 AND NEW.resulting_quantity % 1000 = 0))
              AND ((NEW.movement_type != 'OPENING_STOCK' AND i.stock_quantity=NEW.previous_quantity)
                   OR (NEW.movement_type = 'OPENING_STOCK' AND i.stock_quantity=NEW.resulting_quantity
                       AND NOT EXISTS (SELECT 1 FROM stock_movements s
                                       WHERE s.branch_id=i.branch_id AND s.product_id=i.product_id)))
          )
        BEGIN SELECT RAISE(ABORT, 'Invalid stock movement'); END""")
    connection.exec_driver_sql("""CREATE TRIGGER stock_quantity_requires_movement
        BEFORE UPDATE OF stock_quantity ON branch_inventory
        WHEN NEW.stock_quantity != OLD.stock_quantity AND NOT EXISTS (
            SELECT 1 FROM stock_movements s
            WHERE s.id=(SELECT MAX(id) FROM stock_movements WHERE branch_id=OLD.branch_id AND product_id=OLD.product_id)
              AND s.movement_type != 'OPENING_STOCK'
              AND s.previous_quantity=OLD.stock_quantity AND s.resulting_quantity=NEW.stock_quantity
        )
        BEGIN SELECT RAISE(ABORT, 'Stock changes require a movement'); END""")
    connection.exec_driver_sql("""CREATE TRIGGER stock_movement_apply AFTER INSERT ON stock_movements
        WHEN NEW.movement_type != 'OPENING_STOCK'
        BEGIN UPDATE branch_inventory SET stock_quantity=NEW.resulting_quantity, updated_at=CURRENT_TIMESTAMP
              WHERE branch_id=NEW.branch_id AND product_id=NEW.product_id; END""")
    connection.exec_driver_sql("""CREATE TRIGGER branch_inventory_log_opening AFTER INSERT ON branch_inventory
        WHEN (SELECT product_type FROM products WHERE id=NEW.product_id) != 'SERVICE'
        BEGIN INSERT INTO stock_movements
            (product_id, branch_id, movement_type, previous_quantity, quantity_change, resulting_quantity, unit, reason, operation_id)
            SELECT id, NEW.branch_id, 'OPENING_STOCK', 0, NEW.stock_quantity, NEW.stock_quantity, unit,
                   'Opening stock on branch setup', 'opening:' || NEW.branch_id || ':' || NEW.product_id
            FROM products WHERE id=NEW.product_id;
        END""")
    connection.exec_driver_sql("""CREATE TRIGGER branch_inventory_no_delete BEFORE DELETE ON branch_inventory
        BEGIN SELECT RAISE(ABORT, 'Archive branch inventory instead'); END""")
    connection.exec_driver_sql("""CREATE TRIGGER branch_inventory_no_replace BEFORE INSERT ON branch_inventory
        WHEN EXISTS (SELECT 1 FROM branch_inventory WHERE id=NEW.id OR (branch_id=NEW.branch_id AND product_id=NEW.product_id))
        BEGIN SELECT RAISE(ABORT, 'Branch inventory already exists'); END""")
    connection.exec_driver_sql("""CREATE TRIGGER archive_requires_zero_stock BEFORE UPDATE OF archived_at ON branch_inventory
        WHEN NEW.archived_at IS NOT NULL AND NEW.stock_quantity != 0
        BEGIN SELECT RAISE(ABORT, 'Archive requires zero stock'); END""")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Foreign key check failed")
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise ValueError("Migrated database failed its integrity check")
    connection.exec_driver_sql("PRAGMA user_version = 6")
