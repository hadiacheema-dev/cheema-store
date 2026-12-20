"""Apply the explicitly approved one-unit demonstration packages."""

# product ID, barcode, former unit, new selling unit, purchase paisa,
# selling paisa, stock thousandths, minimum stock thousandths
APPROVED_PACKAGES = (
    (11, "1011", "litre", "bottle", 50000, 55000, 50000, 10000),
    (12, "1012", "kg", "packet", 48000, 53000, 40000, 10000),
    (18, "1018", "litre", "packet", 20000, 23000, 4000, 10000),
)
MEASUREMENT_TRIGGER = "keep_assigned_product_measurement_v3"


def migrate_version_4(connection, apply_demo_packs: bool):
    barcodes = tuple(pack[1] for pack in APPROVED_PACKAGES)
    matches = connection.exec_driver_sql(
        "SELECT COUNT(*) FROM products WHERE barcode IN (?, ?, ?)", barcodes
    ).scalar_one()
    if matches or apply_demo_packs:
        if not apply_demo_packs:
            raise ValueError("Explicitly confirm the approved demonstration packaging before migrating")
        apply_approved_packages(connection)
    connection.exec_driver_sql("PRAGMA user_version = 4")


def apply_approved_packages(connection):
    for product_id, barcode, old_unit, _, *inventory_values in APPROVED_PACKAGES:
        rows = connection.exec_driver_sql(
            """SELECT p.id, p.unit, p.product_type, p.pack_size, p.pack_unit,
                      b.branch_code, i.purchase_price, i.selling_price,
                      i.stock_quantity, i.minimum_stock
               FROM products p
               LEFT JOIN branch_inventory i ON i.product_id = p.id
               LEFT JOIN branches b ON b.id = i.branch_id
               WHERE p.barcode = ?""",
            (barcode,),
        ).all()
        expected = (product_id, old_unit, "WEIGHT_OR_VOLUME", None, None, "PF", *inventory_values)
        if rows != [expected]:
            raise ValueError(f"Barcode {barcode} no longer matches the approved PF demonstration values")

    # The surrounding write transaction keeps the guard active for other clients.
    guard = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?",
        (MEASUREMENT_TRIGGER,),
    ).scalar_one()
    connection.exec_driver_sql(f"DROP TRIGGER {MEASUREMENT_TRIGGER}")
    for product_id, barcode, old_unit, new_unit, *_ in APPROVED_PACKAGES:
        connection.exec_driver_sql(
            """UPDATE products SET product_type = 'PACKAGED', unit = ?,
                      pack_size = 1000, pack_unit = ?
               WHERE id = ? AND barcode = ?""",
            (new_unit, old_unit, product_id, barcode),
        )
    connection.exec_driver_sql(guard)
    if connection.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Foreign key check failed")
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise ValueError("Migrated database failed its integrity check")
