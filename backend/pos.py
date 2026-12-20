"""Cash-only POS, exact totals, and immutable customer-safe receipts."""
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import re
from os import environ
from uuid import UUID

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from api_errors import ApiError
from auth import activity, authorize
from measurements import MAX_PRICE, ProductType, calculate_line_amount, canonical_unit
from models import BranchInventory
from migrate import to_integer
from inventory_costing import remove_cost
from accounting import carrying_paisa, sale_revenue
from payments import (Allocation, allocation_fingerprint, is_held, legacy_cash, payment_rows, payment_state,
                      public_payment, register_payment_routes, validate_allocations, write_allocations)
from udhaar import CreditRequest, authorize_credit, record_fulfillment


class OrderLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    unit: str = Field(min_length=1, max_length=24)
    expected_price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OrderLine] = Field(min_length=1, max_length=100)


class Checkout(Order):
    operation_id: UUID
    payment_method: str | None = Field(default=None, max_length=20)
    cash_received: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    payments: list[Allocation] | None = Field(default=None, max_length=20)
    credit: CreditRequest | None = None


def money(paisa):
    return format(Decimal(paisa).scaleb(-2), ".2f")


def calculated_bill(db, branch_id, lines, require_expected=False):
    ids = [line.product_id for line in lines]
    if len(ids) != len(set(ids)):
        raise ApiError(422, "Duplicate items", "invalid_items", "Combine quantities for each item before checkout.")
    inventories = {row.product_id: row for row in db.scalars(select(BranchInventory).where(
        BranchInventory.branch_id == branch_id, BranchInventory.archived_at.is_(None),
        BranchInventory.product_id.in_(ids),
    ).options(joinedload(BranchInventory.product)))}
    entries = []
    total = 0
    for line in lines:
        inventory = inventories.get(line.product_id)
        if inventory is None:
            raise ApiError(404, "Item unavailable", "not_found", "An item is no longer available at this branch.")
        product = inventory.product
        if require_expected and line.expected_price != inventory.selling_price:
            raise ApiError(409, "Price changed", "price_changed", f"Review the current price for {product.name} before confirming.")
        try:
            unit = canonical_unit(line.unit)
            quantity, subtotal = calculate_line_amount(inventory.selling_price, line.quantity, unit, product.unit)
        except ValueError as error:
            raise ApiError(422, "Invalid quantity", "invalid_quantity", f"{product.name}: {error}.") from error
        if product.product_type != ProductType.SERVICE:
            if quantity != quantity.quantize(Decimal("0.001")):
                raise ApiError(422, "Stock precision", "invalid_quantity", f"Enter {product.name} in whole grams or millilitres, or whole packages.")
            if quantity > inventory.stock_quantity:
                raise ApiError(409, "Insufficient stock", "insufficient_stock", f"There is not enough {product.name} in stock.")
        subtotal_paisa = int(subtotal.scaleb(2))
        total += subtotal_paisa
        entries.append((inventory, quantity, subtotal_paisa))
    if not 0 < total <= to_integer(MAX_PRICE, 2):
        raise ApiError(422, "Invalid total", "invalid_total", "The bill total must be positive and within the supported range.")
    return entries, total


def quote_view(entries, total):
    return {
        "items": [{"product_id": item.product_id, "name": item.product.name,
                   "quantity": str(quantity), "unit": item.product.unit,
                   "selling_price": money(to_integer(item.selling_price, 2)), "line_total": money(subtotal)}
                  for item, quantity, subtotal in entries],
        "total": money(total),
    }


def summary(connection, row):
    payments = payment_rows(connection, row["id"])
    confirmed,pending,outstanding,state = payment_state(payments,row["total"])
    methods = list(dict.fromkeys(payment["method"] for payment in payments))
    held = is_held(connection,row["id"])
    refunded = sum(payment["refunded"] for payment in payments)
    if not held and refunded:
        outstanding = 0
        state = "REFUNDED" if not confirmed else "PARTIALLY_REFUNDED"
    credit = connection.exec_driver_sql("""SELECT i.customer_id,i.amount,i.due_date,i.amount+
        coalesce((SELECT sum(e.amount) FROM credit_entries e WHERE e.invoice_id=i.id),0) balance
        FROM credit_entries i WHERE i.sale_id=?""", (row["id"],)).mappings().first()
    if credit:
        outstanding = credit["balance"]
        state = "ON_CREDIT" if outstanding else "SETTLED"
    approved = connection.exec_driver_sql("SELECT ceiling FROM credit_authorizations WHERE sale_id=?",
                                          (row["id"],)).scalar() if held else None
    return {
        "id": row["id"], "invoice_number": row["invoice_number"], "branch_name": row["branch_name"],
        "receipt_barcode": f"CS-{row['branch_id']}-{row['id']}",
        "receipt_contact": environ.get("UTILITY_STORE_RECEIPT_CONTACT", ""),
        "cashier_name": row["cashier_name"], "created_at": row["created_at"].replace(" ", "T") + "Z",
        "status": "HELD" if held else row["status"], "total": money(row["total"]),
        "payment_method": methods[0] if len(methods)==1 else "UDHAAR" if credit and not methods else "SPLIT",
        "payment_status": "RECEIVED" if methods == ["CASH"] and state=="PAID" else state,
        "invoice_payment_status": state, "confirmed_amount":money(confirmed), "pending_amount":money(pending),
        "refunded_amount":money(refunded), "outstanding_amount":money(outstanding), "unallocated_amount":money(max(0,outstanding-pending)),
        "cash_received":money(sum(payment["cash_received"] or 0 for payment in payments)),
        "change_returned":money(sum(payment["change_returned"] or 0 for payment in payments)),
        "payments":[public_payment(payment) for payment in payments],
        **({"credit_amount":money(credit["amount"]), "credit_due_date":credit["due_date"],
            "credit_customer_id":credit["customer_id"]} if credit else {}),
        **({"approved_credit":money(approved), "credit_release_ready":not pending and outstanding <= approved}
           if approved else {}),
    }


def receipt(connection, row):
    items = connection.exec_driver_sql("""SELECT product_name,name_urdu,barcode,unit,
        quantity_micro,selling_price,line_total FROM sale_items WHERE sale_id=? ORDER BY id""",
        (row["id"],)).mappings()
    return {**summary(connection, row), "items": [
        {"name": item["product_name"], "name_urdu": item["name_urdu"], "barcode": item["barcode"],
         "unit": item["unit"], "quantity": format(Decimal(item["quantity_micro"]).scaleb(-6).normalize(), "f"),
         "selling_price": money(item["selling_price"]), "line_total": money(item["line_total"])}
        for item in items
    ]}


def checkout_hash(order):
    rows = [[row.product_id, format(row.quantity.normalize(),"f"), row.unit.strip().lower(),
             format(row.expected_price, ".2f") if row.expected_price is not None else None]
            for row in sorted(order.items, key=lambda item: item.product_id)]
    if order.payments is None:
        payload = [rows, order.payment_method, format(order.cash_received, ".2f") if order.cash_received is not None else None]
    else:
        payload = [rows, order.payment_method, str(order.cash_received), allocation_fingerprint(order.payments)]
    if order.credit:
        payload.append(order.credit.model_dump())
    return sha256(json.dumps(payload).encode()).hexdigest()


def release_goods(connection, sale, actor_id):
    if connection.exec_driver_sql("""SELECT 1 FROM grinding_orders g WHERE g.sale_id=?
        AND NOT EXISTS(SELECT 1 FROM grinding_events e WHERE e.order_id=g.id AND e.action='COLLECTED')""",(sale["id"],)).first():
        raise ApiError(409,"Grinding collection required","grinding_custody","Fulfill this invoice through its grinding order.")
    rows = connection.exec_driver_sql("""SELECT l.*, i.id inventory_id,i.purchase_price,i.stock_quantity,i.archived_at,p.unit current_unit
        FROM sale_items l JOIN products p ON p.id=l.product_id
        LEFT JOIN branch_inventory i ON i.product_id=l.product_id AND i.branch_id=?
        WHERE l.sale_id=? AND l.purchase_cost IS NOT NULL ORDER BY l.id""",
        (sale["branch_id"],sale["id"])).mappings().all()
    for row in rows:
        before = row["stock_quantity"]
        quantity = row["quantity_micro"] // 1000
        if (before is None or row["archived_at"] is not None or row["unit"] != row["current_unit"]
                or before < quantity or row["quantity_micro"] % 1000):
            raise ApiError(409,"Insufficient stock for release","insufficient_stock",
                           f"{row['product_name']} is unavailable in the required quantity. The invoice remains held.")
    posted_cost = 0
    for row in rows:
        before = row["stock_quantity"]
        quantity = row["quantity_micro"] // 1000
        before_cost = carrying_paisa(connection,row["inventory_id"])
        cost = remove_cost(connection,row["inventory_id"],before,quantity,row["purchase_price"])
        posted_cost += before_cost-carrying_paisa(connection,row["inventory_id"])
        connection.exec_driver_sql("INSERT INTO fulfillment_costs(item_id,quantity,carrying_cost,actor_id) VALUES (?,?,?,?)",
                                   (row["id"],quantity,str(cost),actor_id))
        connection.exec_driver_sql("""INSERT INTO stock_movements
            (product_id,branch_id,movement_type,previous_quantity,quantity_change,resulting_quantity,unit,
             reason,transaction_reference,actor_id,operation_id)
            VALUES (?,?,'SALE',?,?,?,?, 'Completed sale release',?,?,?)""",
            (row["product_id"],sale["branch_id"],before,-quantity,before-quantity,row["unit"],
             sale["invoice_number"],actor_id,f"sale:{sale['operation_id']}:{row['product_id']}"))


    credit = record_fulfillment(connection,sale,actor_id)
    sale_revenue(connection,sale,actor_id,posted_cost,credit)


def register_pos_routes(app, inventory_branch, require_schema):
    @app.post("/pos/quote")
    def quote(order: Order, branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db, "pos")
        return quote_view(*calculated_bill(db, branch.id, order.items))

    @app.post("/pos/sales")
    def complete_sale(order: Checkout, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db, "pos")
        connection = db.connection()
        operation = str(order.operation_id)
        fingerprint = checkout_hash(order)
        prior = connection.exec_driver_sql("SELECT * FROM sales WHERE operation_id=?", (operation,)).mappings().first()
        if prior is not None:
            if prior["branch_id"] != branch.id or prior["employee_id"] != actor["id"] or prior["payload_hash"] != fingerprint:
                raise ApiError(409, "Operation conflict", "operation_conflict", "This operation identifier belongs to another sale.")
            return receipt(connection, prior)
        if order.payments is None and order.payment_method != "CASH" and not order.credit:
            raise ApiError(422, "Payment unavailable", "unsupported_payment", "Use payment allocations for digital or split payments.")
        if (order.payments is not None or order.credit) and (order.payment_method is not None or order.cash_received is not None):
            raise ApiError(422,"Conflicting payment fields","allocation_total","Use either allocations or the cash checkout fields.")
        entries, total = calculated_bill(db, branch.id, order.items, require_expected=True)
        if total <= 0:
            raise ApiError(422, "Zero invoice total", "allocation_total", "Increase the quantity so the invoice totals at least one paisa.")
        allocations = (order.payments or []) if order.credit else (
            order.payments if order.payments is not None else legacy_cash(connection,branch.id,total,order.cash_received))
        values = validate_allocations(connection,branch.id,allocations,total,exact=not order.credit)
        invoice = f"{branch.branch_code}-{order.operation_id.hex.upper()}"
        sale_id = connection.exec_driver_sql("""INSERT INTO sales
            (invoice_number,branch_id,employee_id,branch_name,cashier_name,status,total,operation_id,payload_hash)
            VALUES (?,?,?,?,?,'COMPLETED',?,?,?)""",
            (invoice,branch.id,actor["id"],branch.name,actor["full_name"],total,operation,fingerprint)).lastrowid
        if order.credit:
            authorize_credit(connection,branch.id,sale_id,order.credit,total-sum(item[2] for item in values),actor)
        for inventory, quantity, subtotal in entries:
            p = inventory.product
            service = p.product_type == ProductType.SERVICE
            connection.exec_driver_sql("""INSERT INTO sale_items
                (sale_id,product_id,product_name,name_urdu,barcode,unit,quantity_micro,selling_price,purchase_cost,line_total)
                VALUES (?,?,?,?,?,?,?,?,?,?)""", (sale_id,p.id,p.name,p.name_urdu,p.barcode,p.unit,
                int(quantity.scaleb(6)),to_integer(inventory.selling_price,2),
                None if service else to_integer(inventory.purchase_price,2),subtotal))
        write_allocations(connection,sale_id,branch.id,actor["id"],order.operation_id,values)
        row = connection.exec_driver_sql("SELECT * FROM sales WHERE id=?", (sale_id,)).mappings().one()
        held = any(item.method != "CASH" for item in allocations)
        if held:
            connection.exec_driver_sql("INSERT INTO sale_holds VALUES (?)", (sale_id,))
        else:
            release_goods(connection,row,actor["id"])
        activity(db, "INVOICE_HELD" if held else "SALE_COMPLETED", invoice, branch.id,
                 after={"total": money(total),"goods_held":held}, operation=operation)
        result = receipt(connection, row)
        db.commit()
        return result

    @app.get("/pos/operations/{operation_id}")
    def recover(operation_id: UUID, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db, "pos")
        connection = db.connection()
        row = connection.exec_driver_sql("SELECT * FROM sales WHERE operation_id=? AND branch_id=? AND employee_id=?",
                                          (str(operation_id),branch.id,actor["id"])).mappings().first()
        if row is None:
            raise ApiError(404, "Sale not recorded", "sale_not_recorded", "No completed sale is recorded for this operation yet.")
        return receipt(connection, row)

    @app.get("/pos/receipts/{barcode}")
    def receipt_lookup(barcode: str, branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db, "pos")
        match = re.fullmatch(r"CS-([1-9][0-9]*)-([1-9][0-9]*)", barcode)
        if not match or len(barcode) > 45 or match[1] != str(branch.id):
            raise ApiError(404, "Receipt not found", "not_found", "Receipt not found at this branch. / اس برانچ میں رسید نہیں ملی۔")
        connection = db.connection()
        row = connection.exec_driver_sql("SELECT * FROM sales WHERE id=? AND branch_id=?",
                                          (match[2], branch.id)).mappings().first()
        if row is None:
            raise ApiError(404, "Receipt not found", "not_found", "Receipt not found at this branch. / اس برانچ میں رسید نہیں ملی۔")
        return receipt(connection, row)

    @app.get("/pos/sales/{sale_id}")
    def reprint(sale_id: int, branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db, "pos")
        connection = db.connection()
        row = connection.exec_driver_sql("SELECT * FROM sales WHERE id=? AND branch_id=?",
                                          (sale_id,branch.id)).mappings().first()
        if row is None:
            raise ApiError(404, "Sale not found", "not_found", "This sale is unavailable at the current branch.")
        return receipt(connection, row)

    @app.get("/pos/sales")
    def sales(invoice: str = Query(default="", max_length=100), day: date | None = None,
              before_id: int | None = Query(default=None, gt=0), branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db, "pos")
        # Cashiers see their own bills, so the shop's total sales stay with the owner.
        # Any bill at the branch can still be reprinted by scanning its receipt.
        own = actor["id"] if actor["role"] == "CASHIER" else None
        connection = db.connection()
        local_day = day.isoformat() if day is not None else None
        rows = connection.exec_driver_sql("""SELECT * FROM sales WHERE branch_id=?
            AND (?='' OR instr(upper(invoice_number),upper(?))>0)
            AND (? IS NULL OR date(created_at,'+5 hours')=?)
            AND (? IS NULL OR employee_id=?)
            AND id < ? ORDER BY id DESC LIMIT 51""",
            (branch.id, invoice.strip(), invoice.strip(), local_day, local_day, own, own, before_id or 9223372036854775807)).mappings().all()
        return {"sales": [summary(connection, row) for row in rows[:50]],
                "next_before_id": rows[49]["id"] if len(rows)>50 else None}

    register_payment_routes(app, inventory_branch, require_schema, receipt, release_goods)
