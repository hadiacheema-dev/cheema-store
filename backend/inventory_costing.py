"""Inventory carrying values in integer milli-paisa, stored as decimal text."""

def rounded_ratio(numerator, denominator):
    return (2 * numerator + denominator) // (2 * denominator)


def costing(connection, inventory_id, quantity, recorded_price):
    row = connection.exec_driver_sql("SELECT carrying,latest_cost FROM inventory_costs WHERE inventory_id=?",
                                     (inventory_id,)).first()
    return (int(row.carrying), row.latest_cost) if row else (quantity * recorded_price, recorded_price)


def save_cost(connection, inventory_id, carrying, latest_cost):
    connection.exec_driver_sql("""INSERT INTO inventory_costs VALUES (?,?,?)
        ON CONFLICT(inventory_id) DO UPDATE SET carrying=excluded.carrying,latest_cost=excluded.latest_cost""",
        (inventory_id, str(carrying), latest_cost))


def remove_cost(connection, inventory_id, before, quantity, recorded_price):
    carrying, latest = costing(connection,inventory_id,before,recorded_price)
    removed = rounded_ratio(carrying * quantity, before)
    save_cost(connection,inventory_id,carrying-removed,latest)
    return removed


def adjust_cost(connection, inventory_id, before, change, recorded_price):
    if change < 0:
        remove_cost(connection,inventory_id,before,-change,recorded_price)
    elif change > 0:
        carrying, latest = costing(connection,inventory_id,before,recorded_price)
        added = rounded_ratio(carrying * change, before) if before else latest * change
        save_cost(connection,inventory_id,carrying+added,latest)
