"""Version 3 SQLite migration for product types, pack sizes and reference prices."""


def migrate_version_3(connection):
    unsupported = connection.exec_driver_sql("""SELECT id, unit, product_type FROM products
        WHERE product_type != 'stock'
           OR unit NOT IN ('kg', 'litre', 'packet', 'bottle', 'piece')""").all()
    if unsupported:
        raise ValueError(f"Confirm selling units before migrating these products: {unsupported}")

    connection.exec_driver_sql("ALTER TABLE branch_inventory RENAME TO branch_inventory_v2")
    connection.exec_driver_sql("ALTER TABLE products RENAME TO products_v2")
    connection.exec_driver_sql("""CREATE TABLE products (
        id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, category VARCHAR NOT NULL,
        barcode VARCHAR UNIQUE, unit VARCHAR NOT NULL, product_type VARCHAR NOT NULL,
        pack_size INTEGER, pack_unit VARCHAR,
        CHECK (length(trim(name, char(9,10,11,12,13,32))) > 0),
        CHECK (length(trim(category, char(9,10,11,12,13,32))) > 0),
        CHECK (barcode IS NULL OR length(trim(barcode, char(9,10,11,12,13,32))) > 0),
        CHECK ((product_type = 'WEIGHT_OR_VOLUME' AND unit IN ('kg', 'litre'))
            OR (product_type = 'PACKAGED' AND unit IN ('packet', 'bottle', 'piece'))
            OR (product_type = 'SERVICE' AND unit = 'kg')),
        CHECK ((pack_size IS NULL AND pack_unit IS NULL)
            OR (product_type = 'PACKAGED' AND typeof(pack_size) = 'integer'
                AND pack_size BETWEEN 1 AND 999999999999
                AND pack_unit IS NOT NULL AND pack_unit IN ('kg', 'gram', 'litre', 'ml')))
    )""")
    connection.exec_driver_sql("""INSERT INTO products (id, name, category, barcode, unit, product_type)
        SELECT id, name, category, barcode, unit,
            CASE WHEN unit IN ('packet', 'bottle', 'piece') THEN 'PACKAGED'
                 ELSE 'WEIGHT_OR_VOLUME' END
        FROM products_v2""")

    connection.exec_driver_sql("""CREATE TABLE branch_inventory (
        id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
        product_id INTEGER NOT NULL REFERENCES products(id),
        purchase_price INTEGER NOT NULL, selling_price INTEGER NOT NULL,
        stock_quantity INTEGER NOT NULL, minimum_stock INTEGER NOT NULL,
        created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
        UNIQUE (branch_id, product_id),
        CHECK (typeof(purchase_price) = 'integer' AND purchase_price BETWEEN 0 AND 999999999999),
        CHECK (typeof(selling_price) = 'integer' AND selling_price BETWEEN 1 AND 999999999999),
        CHECK (typeof(stock_quantity) = 'integer' AND stock_quantity BETWEEN 0 AND 999999999999),
        CHECK (typeof(minimum_stock) = 'integer' AND minimum_stock BETWEEN 0 AND 999999999999),
        CHECK (selling_price > purchase_price)
    )""")
    for operation in ("INSERT", "UPDATE"):
        connection.exec_driver_sql(f"""CREATE TRIGGER inventory_v3_{operation.lower()}
            BEFORE {operation} ON branch_inventory
            WHEN (
                SELECT CASE product_type
                    WHEN 'SERVICE' THEN NEW.purchase_price != 0
                        OR NEW.stock_quantity != 0 OR NEW.minimum_stock != 0
                    WHEN 'PACKAGED' THEN NEW.purchase_price = 0
                        OR NEW.stock_quantity % 1000 != 0 OR NEW.minimum_stock % 1000 != 0
                    ELSE NEW.purchase_price = 0
                END FROM products WHERE id = NEW.product_id
            )
            BEGIN
                SELECT RAISE(ABORT, 'Inventory values do not match the product type');
            END""")
    connection.exec_driver_sql("""CREATE TRIGGER keep_assigned_product_measurement_v3
        BEFORE UPDATE OF unit, product_type ON products
        WHEN (NEW.unit != OLD.unit OR NEW.product_type != OLD.product_type)
          AND EXISTS (SELECT 1 FROM branch_inventory WHERE product_id = OLD.id)
        BEGIN
            SELECT RAISE(ABORT, 'Assigned product unit and type cannot be changed');
        END""")
    columns = "id, branch_id, product_id, purchase_price, selling_price, stock_quantity, minimum_stock, created_at, updated_at"
    connection.exec_driver_sql(f"""INSERT INTO branch_inventory ({columns})
        SELECT {columns} FROM branch_inventory_v2""")
    connection.exec_driver_sql("DROP TABLE branch_inventory_v2")
    connection.exec_driver_sql("DROP TABLE products_v2")
    connection.exec_driver_sql("CREATE INDEX ix_branch_inventory_product_id ON branch_inventory(product_id)")
    connection.exec_driver_sql("""CREATE TABLE price_references (
        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
        amount INTEGER NOT NULL CHECK (typeof(amount) = 'integer' AND amount BETWEEN 1 AND 999999999999),
        reference_unit VARCHAR NOT NULL CHECK (reference_unit IN ('kg','gram','litre','ml','packet','bottle','piece')),
        source_url VARCHAR NOT NULL CHECK (source_url LIKE 'https://_%' OR source_url LIKE 'http://_%'),
        effective_date DATE NOT NULL CHECK (effective_date IS date(effective_date)),
        district VARCHAR NOT NULL CHECK (length(trim(district)) > 0),
        price_type VARCHAR NOT NULL CHECK (price_type IN (
            'GOVERNMENT_NOTIFIED_RETAIL', 'PBS_SURVEY_AVERAGE', 'WHOLESALE_MARKET', 'RETAIL_MARKET'
        ))
    )""")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Foreign key check failed")
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise ValueError("Migrated database failed its integrity check")
    connection.exec_driver_sql("PRAGMA user_version = 3")
