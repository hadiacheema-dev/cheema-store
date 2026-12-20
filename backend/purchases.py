"""Branch-scoped purchases and supplier settlements."""
from datetime import date
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import Depends
from pydantic import BaseModel, Field, StringConstraints
from typing import Annotated

from api_errors import ApiError
from accounting import carrying_paisa, funds_payment, post
from auth import activity, authorize, account_branches, permissions
from inventory_costing import costing, remove_cost, rounded_ratio, save_cost
from measurements import convert_quantity
from payments import Method, money

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Amount = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
Quantity = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=3)]


class Operation(BaseModel):
    operation_id: UUID


class Supplier(BaseModel):
    name: Name
    contact: str = Field(default="", max_length=160)
    phone: str = Field(default="", max_length=60)
    address: str = Field(default="", max_length=300)
    notes: str = Field(default="", max_length=500)
    active: bool = True
    branch_ids: list[int] = Field(min_length=1)


class Line(BaseModel):
    product_id: int
    quantity: Quantity
    unit: Name
    unit_cost: Amount = Field(gt=0)


class Payment(BaseModel):
    account_id: int
    method: Method
    amount: Amount = Field(gt=0)
    reference: str = Field(default="", max_length=100)


class Draft(Operation):
    supplier_id: int
    purchase_date: date
    invoice: Name
    lines: list[Line] = Field(min_length=1, max_length=100)
    discount: Amount = Decimal(0)
    freight: Amount = Decimal(0)
    notes: str = Field(default="", max_length=500)


class ReceivedLine(BaseModel):
    product_id: int
    quantity: Quantity
    unit: Name


class Receipt(Operation):
    lines: list[ReceivedLine] | None = Field(default=None, min_length=1, max_length=100)
    payment: Payment | None = None


class Settlement(Operation, Payment):
    pass


class Decision(Operation):
    decision: Literal["VERIFIED","REJECTED"]
    reason: Name


class Return(Operation):
    item_id: int
    quantity: Quantity
    unit: Name
    reason: Name


class Adjustment(Operation):
    kind: Literal["OPENING","CORRECTION"]
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    reason: Name


def invalid(message, status=422):
    raise ApiError(status,"Purchase request failed","purchase_error",message)


def row(db, sql, args=()):
    return db.exec_driver_sql(sql,args).mappings().first()


def get(db, sql, args=()):
    result = row(db, sql, args)
    if result is None:
        invalid("This record is unavailable at the active branch.",404)
    return result


def scalar(db, sql, args=()):
    return db.exec_driver_sql(sql,args).scalar()


def cents(value):
    return int(value.scaleb(2))


def quantity_scaled(value, source, unit):
    try:
        converted = convert_quantity(value,source,unit,unit).scaleb(3)
        if converted != int(converted) or converted < 1:
            raise ValueError("Use whole grams, millilitres or packages as applicable")
        return int(converted)
    except ValueError as error:
        invalid(f"Invalid quantity or unit. Use a quantity compatible with {unit}. ({error})")


def scope_supplier(db, branch, supplier):
    return get(db,"""SELECT s.* FROM suppliers s JOIN supplier_branches a ON a.supplier_id=s.id
        WHERE a.branch_id=? AND s.id=?""",(branch,supplier))


def stock(db, branch, product):
    result = get(db,"""SELECT i.*,p.name,p.unit FROM branch_inventory i JOIN products p ON p.id=i.product_id
        WHERE i.branch_id=? AND p.id=? AND p.product_type!='SERVICE' AND i.archived_at IS NULL""",(branch,product))
    return result


def perform(session, branch, actor, kind, body, target, write):
    db = session.connection()
    key = str(body.operation_id)
    fingerprint = sha256((str(target)+":"+body.model_dump_json()).encode()).hexdigest()
    old = row(db,"SELECT * FROM purchase_operations WHERE operation_id=?",(key,))
    if old:
        if (old["branch_id"],old["actor_id"],old["kind"],old["fingerprint"]) != (branch,actor,kind,fingerprint):
            invalid("This operation ID was already used for another action.",409)
        return {"id":old["result_id"]}
    result = write(db,key)
    activity(session,kind,result,branch,operation=key)
    db.exec_driver_sql("INSERT INTO purchase_operations VALUES (?,?,?,?,?,?)",(key,branch,actor,kind,fingerprint,result))
    session.commit()
    return {"id":result}


def quote(db, branch, body):
    if len({line.product_id for line in body.lines}) != len(body.lines):
        invalid("Combine repeated products into one purchase line.")
    lines = []
    for line in body.lines:
        item = stock(db,branch,line.product_id)
        quantity = quantity_scaled(line.quantity,line.unit,item["unit"])
        price = cents(line.unit_cost)
        subtotal = rounded_ratio(price * quantity,1000)
        if not subtotal or subtotal > 999999999999:
            invalid("Each purchase line must have a positive total within the supported range.")
        lines.append((item,quantity,price,subtotal))
    subtotal = sum(line[3] for line in lines)
    discount, freight = cents(body.discount), cents(body.freight)
    total = subtotal - discount + freight
    if discount > subtotal or not 0 < total <= 999999999999:
        invalid("Check the discount and purchase total.")
    cumulative = allocated = 0
    priced = []
    for item, quantity, price, amount in lines:
        cumulative += amount
        next_allocated = rounded_ratio(total*cumulative,subtotal)
        priced.append((item,quantity,price,amount,next_allocated-allocated))
        allocated = next_allocated
    return priced,subtotal,total


def received_totals(db, draft_id):
    return dict(db.exec_driver_sql("""SELECT i.product_id,sum(i.quantity) FROM purchase_items i
        JOIN purchases p ON p.id=i.purchase_id LEFT JOIN partial_purchase_receipts r ON r.purchase_id=p.id
        WHERE p.draft_id=? OR r.original_draft_id=? GROUP BY i.product_id""",(draft_id,draft_id)).all())


def receipt_lines(db, branch, draft_id, draft, supplied):
    planned, _, _ = quote(db,branch,draft)
    previous = received_totals(db,draft_id)
    selected = {line.product_id:line for line in supplied or []}
    allowed = {item["product_id"] for item,*_ in planned}
    if supplied and (len(selected)!=len(supplied) or selected.keys()-allowed):
        invalid("Receive each ordered product at most once.")
    lines = []
    for item, ordered, price, subtotal, acquisition in planned:
        product = item["product_id"]
        before = previous.get(product,0)
        if supplied is None:
            quantity = ordered-before
        elif product in selected:
            part = selected[product]
            quantity = quantity_scaled(part.quantity,part.unit,item["unit"])
        else:
            continue
        after = before+quantity
        if after>ordered:
            invalid("Received quantity exceeds the remaining order.",409)
        if quantity:
            def share(amount):
                return rounded_ratio(amount*after,ordered)-rounded_ratio(amount*before,ordered)
            lines.append((item,quantity,price,share(subtotal),share(acquisition)))
    if not lines:
        invalid("All ordered goods have already been received.",409)
    if not sum(line[4] for line in lines):
        invalid("Receive enough items to make a positive receipt total.")
    return lines,planned,previous


def movement(db, item, delta, kind, reason, reference, actor, key):
    before = item["stock_quantity"]
    if not 0 <= before+delta <= 999999999999:
        invalid("This movement would take stock outside its supported range.")
    db.exec_driver_sql("""INSERT INTO stock_movements
        (product_id,branch_id,movement_type,previous_quantity,quantity_change,resulting_quantity,unit,
        reason,transaction_reference,actor_id,operation_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (item["product_id"],item["branch_id"],kind,before,delta,before+delta,item["unit"],reason,reference,actor,key))


def invoice(db, branch, purchase):
    return get(db,"""SELECT p.*,s.name supplier,e.full_name employee,b.name branch,
        coalesce(json_extract(d.payload,'$.invoice'),p.invoice) supplier_invoice, r.final receipt_final FROM purchases p
        LEFT JOIN partial_purchase_receipts r ON r.purchase_id=p.id
        LEFT JOIN purchase_drafts d ON d.id=r.original_draft_id
        JOIN suppliers s ON s.id=p.supplier_id JOIN employees e ON e.id=p.actor_id JOIN branches b ON b.id=p.branch_id
        WHERE p.branch_id=? AND p.id=?""",(branch,purchase))


def balances(db, purchase, *, with_credits=True):
    credit = scalar(db,"""SELECT coalesce(sum(r.credit),0) FROM purchase_returns r
        JOIN purchase_items i ON i.id=r.item_id WHERE i.purchase_id=?""",(purchase["id"],))
    paid,pending = db.exec_driver_sql("""SELECT
        coalesce(sum(CASE WHEN p.method='CASH' OR d.decision='VERIFIED' THEN p.amount ELSE 0 END),0),
        coalesce(sum(CASE WHEN p.method!='CASH' AND d.decision IS NULL THEN p.amount ELSE 0 END),0)
        FROM supplier_payments p LEFT JOIN supplier_payment_decisions d ON d.payment_id=p.id WHERE p.purchase_id=?""",
        (purchase["id"],)).one()
    used = applied = 0
    if with_credits:
        used = scalar(db,"""SELECT coalesce(sum(amount),0) FROM finance_status WHERE source_purchase=?
            AND kind IN ('SUPPLIER_REFUND','SUPPLIER_CREDIT') AND status='CONFIRMED'
            AND NOT EXISTS(SELECT 1 FROM finance_events r WHERE r.original_event=finance_status.id)""",(purchase["id"],))
        applied = scalar(db,"""SELECT coalesce(sum(amount),0) FROM finance_status WHERE destination_purchase=?
            AND kind='SUPPLIER_CREDIT' AND status='CONFIRMED'
            AND NOT EXISTS(SELECT 1 FROM finance_events r WHERE r.original_event=finance_status.id)""",(purchase["id"],))
    return credit,paid,pending,purchase["total"]-credit-paid+used-applied


def record_payment(db, purchase, payment, actor):
    account = row(db,"SELECT id FROM receiving_accounts WHERE id=? AND branch_id=? AND method=? AND active=1",
                  (payment.account_id,purchase["branch_id"],payment.method))
    if account is None:
        invalid("Select an active funds account for this branch and method.")
    reference = payment.reference.strip()
    if (payment.method == "CASH") == bool(reference):
        invalid("Digital supplier payments require a reference. Leave it empty for cash.")
    key = " ".join(reference.casefold().split()) or None
    if key and (row(db,"SELECT id FROM payroll_disbursements WHERE account_id=? AND reference=?",(payment.account_id,key))
                or row(db,"SELECT id FROM supplier_payments WHERE account_id=? AND reference_key=?",(payment.account_id,key))
                or row(db,"SELECT event_id FROM finance_references WHERE account_id=? AND direction='OUT' AND reference_key=?",
                       (payment.account_id,key))
                or row(db,"SELECT expense_id FROM expense_payment_references WHERE account_id=? AND reference_key=?",
                       (payment.account_id,key))
                or row(db,"SELECT id FROM credit_entries WHERE kind='REFUND' AND reference=?",
                       (f"{payment.account_id}:{key}",))):
        invalid("This outgoing reference has already been recorded for this account.",409)
    _,_,pending,outstanding = balances(db,purchase)
    amount = cents(payment.amount)
    if amount > outstanding-pending:
        invalid("Payment exceeds the outstanding amount available for settlement.")
    payment_id = db.exec_driver_sql("""INSERT INTO supplier_payments
        (purchase_id,account_id,method,amount,reference,reference_key,actor_id) VALUES (?,?,?,?,?,?,?)""",
        (purchase["id"],payment.account_id,payment.method,amount,reference or None,key,actor)).lastrowid
    if payment.method=="CASH":
        funds_payment(db,purchase["branch_id"],"SUPPLIER_PAYMENT",payment_id,amount,payment.account_id,actor)
    return payment_id


def view(db, purchase):
    credit,paid,pending,outstanding = balances(db,purchase)
    return {**purchase, "invoice":purchase["supplier_invoice"], "total":money(purchase["total"]), "discount":money(purchase["discount"]),
            "freight":money(purchase["freight"]), "subtotal":money(purchase["subtotal"]),
            "credit":money(credit),"paid":money(paid),"pending":money(pending),
            "outstanding":money(max(0,outstanding)), "refund_due":money(max(0,-outstanding)), "status":"PARTIAL RECEIPT" if purchase["receipt_final"]==0 else "RECEIVED"}


def connection_entries(db, branch, supplier):
    rows = db.exec_driver_sql("""SELECT p.id purchase_id,'PAYMENT' kind,t.created_at AS created_at,t.amount AS amount,
        coalesce(d.decision,CASE WHEN t.method='CASH' THEN 'CONFIRMED' ELSE 'PENDING' END) status,
        e.full_name employee,t.method description FROM supplier_payments t JOIN purchases p ON p.id=t.purchase_id
        JOIN employees e ON e.id=t.actor_id LEFT JOIN supplier_payment_decisions d ON d.payment_id=t.id
        WHERE p.branch_id=? AND p.supplier_id=?
        UNION ALL SELECT p.id,'RETURN',r.created_at,r.credit,'CREDIT_RECORDED',e.full_name,r.reason
        FROM purchase_returns r JOIN purchase_items i ON i.id=r.item_id JOIN purchases p ON p.id=i.purchase_id
        JOIN employees e ON e.id=r.actor_id WHERE p.branch_id=? AND p.supplier_id=?
        ORDER BY created_at DESC,purchase_id DESC""",(branch,supplier,branch,supplier)).mappings()
    entries = [{**entry,"amount":money(entry["amount"])} for entry in rows]
    settlements = db.exec_driver_sql("""SELECT f.source_purchase purchase_id,f.kind,f.created_at,f.amount,f.status,
        e.full_name employee,f.reason description FROM finance_status f JOIN purchases p ON p.id=f.source_purchase
        JOIN employees e ON e.id=f.actor_id WHERE f.branch_id=? AND p.supplier_id=?
        AND f.kind IN ('SUPPLIER_CREDIT','SUPPLIER_REFUND','REVERSAL')""",(branch,supplier)).mappings()
    entries.extend({**entry,"amount":money(entry["amount"])} for entry in settlements)
    return sorted(entries,key=lambda entry:entry["created_at"],reverse=True)


def register_purchase_routes(app, inventory_branch, require_schema):
    def reader(db):
        actor = authorize(db,"browse")
        if not permissions(actor).intersection({"suppliers","purchase_entry","goods_receipt","supplier_payments","purchase_returns"}):
            invalid("Purchase access requires a manager grant.",403)
        return actor

    def supplier_view(db, branch, supplier):
        purchases = [view(db,invoice(db,branch,r.id)) for r in db.exec_driver_sql(
            "SELECT id FROM purchases WHERE branch_id=? AND supplier_id=? ORDER BY id DESC",(branch,supplier["id"]))]
        adjustments = [dict(r) for r in db.exec_driver_sql("""SELECT * FROM supplier_adjustments
            WHERE branch_id=? AND supplier_id=? ORDER BY id DESC""",(branch,supplier["id"])).mappings()]
        total = sum(cents(Decimal(p["total"])) for p in purchases)
        paid = sum(cents(Decimal(p["paid"])) for p in purchases)
        credits = sum(cents(Decimal(p["credit"])) for p in purchases)
        balance = sum(cents(Decimal(p["outstanding"]))-cents(Decimal(p["refund_due"])) for p in purchases)
        balance += sum(a["amount"] for a in adjustments)
        for adjustment in adjustments:
            adjustment["amount"] = money(adjustment["amount"])
        entries = connection_entries(db, branch, supplier["id"])
        return {**supplier,"total":money(total),"paid":money(paid),"credits":money(credits),
                "outstanding":money(max(0,balance)),"refund_due":money(max(0,-balance)),
                "purchases":purchases,"adjustments":adjustments,"entries":entries}

    @app.get("/suppliers")
    def suppliers(branch=Depends(inventory_branch), db=Depends(require_schema)):
        reader(db)
        return [dict(r) for r in db.connection().exec_driver_sql("""SELECT s.* FROM suppliers s
            JOIN supplier_branches a ON a.supplier_id=s.id WHERE a.branch_id=? ORDER BY s.name""",(branch.id,)).mappings()]

    @app.get("/suppliers/{supplier_id}")
    def supplier_detail(supplier_id:int, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = reader(db)
        connection = db.connection()
        result = supplier_view(connection,branch.id,scope_supplier(connection,branch.id,supplier_id))
        if actor["role"] == "OWNER":
            result["branch_ids"] = [r[0] for r in connection.exec_driver_sql(
                "SELECT branch_id FROM supplier_branches WHERE supplier_id=?",(supplier_id,))]
        return result

    @app.post("/suppliers")
    @app.put("/suppliers/{supplier_id}")
    def save_supplier(body:Supplier, supplier_id:int|None=None, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db,"suppliers")
        connection = db.connection()
        selected = set(body.branch_ids)
        if branch.id not in selected or selected - {r["id"] for r in account_branches(connection,actor["id"])}:
            invalid("Choose authorized branches including the active branch.")
        existing = row(connection,"SELECT id FROM suppliers WHERE name=?",(body.name,))
        if existing and existing["id"] != supplier_id:
            invalid("A supplier already uses this name.",409)
        values = (body.name,body.contact.strip(),body.phone.strip(),body.address.strip(),body.notes.strip(),int(body.active))
        if supplier_id is None:
            supplier_id = connection.exec_driver_sql("""INSERT INTO suppliers(name,contact,phone,address,notes,active)
                VALUES (?,?,?,?,?,?)""",values).lastrowid
        else:
            scope_supplier(connection,branch.id,supplier_id)
            keep = {r[0] for r in connection.exec_driver_sql("""SELECT branch_id FROM purchase_drafts WHERE supplier_id=?
                UNION SELECT branch_id FROM supplier_adjustments WHERE supplier_id=?""",(supplier_id,supplier_id))}
            if keep-selected:
                invalid("Keep branches with purchase or supplier balance history.")
            connection.exec_driver_sql("UPDATE suppliers SET name=?,contact=?,phone=?,address=?,notes=?,active=? WHERE id=?",(*values,supplier_id))
            connection.exec_driver_sql("DELETE FROM supplier_branches WHERE supplier_id=?",(supplier_id,))
        for branch_id in selected:
            connection.exec_driver_sql("INSERT INTO supplier_branches VALUES (?,?)",(supplier_id,branch_id))
        activity(db,"SUPPLIER_SAVED",supplier_id,branch.id)
        db.commit()
        return {"id":supplier_id}

    @app.post("/suppliers/{supplier_id}/adjustments")
    def adjustment(supplier_id:int, body:Adjustment, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db,"suppliers")
        def write(connection,key):
            scope_supplier(connection,branch.id,supplier_id)
            amount = cents(body.amount)
            if not amount or (body.kind == "OPENING" and amount < 0):
                invalid("Enter a nonzero correction or a positive opening payable.")
            if body.kind == "OPENING" and row(connection,"""SELECT id FROM owner_opening_balances
                WHERE branch_id=? AND account_code='SUPPLIER_PAYABLE'""",(branch.id,)):
                invalid("Supplier opening balances already have an approved branch total. Use documented corrections if needed.",409)
            if body.kind == "OPENING" and row(connection,"SELECT id FROM supplier_adjustments WHERE branch_id=? AND supplier_id=? AND kind='OPENING'",(branch.id,supplier_id)):
                invalid("An opening payable has already been recorded.",409)
            adjustment_id = connection.exec_driver_sql("""INSERT INTO supplier_adjustments
                (branch_id,supplier_id,kind,amount,reason,actor_id) VALUES (?,?,?,?,?,?)""",
                (branch.id,supplier_id,body.kind,amount,body.reason,actor["id"])).lastrowid
            post(connection,branch.id,"SUPPLIER_ADJUSTMENT",adjustment_id,body.reason,actor["id"],
                 [("OPENING" if body.kind=="OPENING" else "SUPPLIER_VARIANCE",amount),("SUPPLIER_PAYABLE",-amount)])
            return adjustment_id
        return perform(db,branch.id,actor["id"],"SUPPLIER_BALANCE_ADJUSTED",body,supplier_id,write)

    @app.get("/purchases/funds-accounts")
    def funds(branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db,"supplier_payments")
        return [dict(r) for r in db.connection().exec_driver_sql("""SELECT id,name,method FROM receiving_accounts
            WHERE branch_id=? AND active=1 ORDER BY name""",(branch.id,)).mappings()]

    @app.post("/purchases/quote")
    def preview(body:Draft, branch=Depends(inventory_branch), db=Depends(require_schema)):
        reader(db)
        lines,subtotal,total = quote(db.connection(),branch.id,body)
        return {"subtotal":money(subtotal),"total":money(total),"lines":[{"subtotal":money(v[3]),"acquisition":money(v[4])} for v in lines]}

    @app.post("/purchases/drafts")
    def draft(body:Draft, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db,"purchase_entry")
        def write(connection,key):
            if not scope_supplier(connection,branch.id,body.supplier_id)["active"]:
                invalid("Choose an active supplier.")
            quote(connection,branch.id,body)
            return connection.exec_driver_sql("INSERT INTO purchase_drafts(branch_id,supplier_id,actor_id,payload) VALUES (?,?,?,?)",
                (branch.id,body.supplier_id,actor["id"],body.model_dump_json())).lastrowid
        return perform(db,branch.id,actor["id"],"PURCHASE_DRAFT_CREATED",body,None,write)

    @app.get("/purchases/drafts")
    def drafts(branch=Depends(inventory_branch), db=Depends(require_schema)):
        reader(db)
        connection = db.connection()
        result = []
        for draft_row in connection.exec_driver_sql("""SELECT id,payload FROM purchase_drafts d
            WHERE d.branch_id=? AND NOT EXISTS (SELECT 1 FROM purchases p WHERE p.draft_id=d.id)
            AND NOT EXISTS (SELECT 1 FROM partial_purchase_receipts r WHERE r.original_draft_id=d.id AND r.final=1)
            ORDER BY id DESC LIMIT 100""",(branch.id,)):
            data = Draft.model_validate_json(draft_row.payload)
            received = received_totals(connection,draft_row.id)
            result.append({"id":draft_row.id,**data.model_dump(mode="json"),"received":received})
        return result

    @app.post("/purchases/drafts/{draft_id}/receive")
    def receive(draft_id:int, body:Receipt, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db,"goods_receipt")
        if body.payment:
            authorize(db,"supplier_payments")
        def write(connection,key):
            draft_row = get(connection,"SELECT payload FROM purchase_drafts WHERE id=? AND branch_id=?",(draft_id,branch.id))
            data = Draft.model_validate_json(draft_row["payload"])
            if not scope_supplier(connection,branch.id,data.supplier_id)["active"]:
                invalid("This supplier is inactive.")
            if data.invoice.casefold().startswith("@receipt:"):
                invalid("This invoice prefix is reserved.")
            if row(connection,"""SELECT p.id FROM purchases p LEFT JOIN partial_purchase_receipts r ON r.purchase_id=p.id
                LEFT JOIN purchase_drafts d ON d.id=r.original_draft_id
                WHERE p.branch_id=? AND p.supplier_id=? AND coalesce(json_extract(d.payload,'$.invoice'),p.invoice)=? COLLATE NOCASE
                AND coalesce(r.original_draft_id,p.draft_id)<>?""",(branch.id,data.supplier_id,data.invoice,draft_id)):
                invalid("This supplier invoice belongs to another draft.",409)
            lines,planned,previous = receipt_lines(connection,branch.id,draft_id,data,body.lines)
            full = {i["product_id"]:qty for i,qty,*_ in planned}
            for item,qty,*_ in lines:
                product = item["product_id"]
                previous[product] = previous.get(product,0)+qty
            final = previous==full
            partial = body.lines is not None or bool(received_totals(connection,draft_id))
            receipt_draft = draft_id
            reference = data.invoice
            if partial:
                receipt_draft = connection.exec_driver_sql("""INSERT INTO purchase_drafts(branch_id,supplier_id,actor_id,payload)
                    VALUES (?,?,?,?)""",(branch.id,data.supplier_id,actor["id"],data.model_dump_json())).lastrowid
                reference = f"@receipt:{receipt_draft}"
            subtotal = sum(line[3] for line in lines)
            total = sum(line[4] for line in lines)
            difference = total-subtotal
            purchase = connection.exec_driver_sql("""INSERT INTO purchases
                (draft_id,branch_id,supplier_id,purchase_date,invoice,subtotal,discount,freight,total,notes,actor_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",(receipt_draft,branch.id,data.supplier_id,data.purchase_date.isoformat(),
                reference,subtotal,max(0,-difference) if partial else cents(data.discount),
                max(0,difference) if partial else cents(data.freight),total,data.notes,actor["id"])).lastrowid
            if partial:
                connection.exec_driver_sql("INSERT INTO partial_purchase_receipts VALUES (?,?,?)",(purchase,draft_id,int(final)))
            for item, qty, price, line_total, acquisition in lines:
                connection.exec_driver_sql("""INSERT INTO purchase_items
                    (purchase_id,product_id,product_name,unit,quantity,base_cost,subtotal,acquisition) VALUES (?,?,?,?,?,?,?,?)""",
                    (purchase,item["product_id"],item["name"],item["unit"],qty,price,line_total,acquisition))
                carrying,_ = costing(connection,item["id"],item["stock_quantity"],item["purchase_price"])
                movement(connection,item,qty,"PURCHASE","Supplier goods receipt",f"PUR-{purchase}",actor["id"],f"{key}:{item['product_id']}")
                save_cost(connection,item["id"],carrying+acquisition*1000,price)
            post(connection,branch.id,"PURCHASE_RECEIPT",purchase,"Goods receipt",actor["id"],
                 [("INVENTORY",total),("SUPPLIER_PAYABLE",-total)])
            if body.payment:
                record_payment(connection,invoice(connection,branch.id,purchase),body.payment,actor["id"])
            return purchase
        return perform(db,branch.id,actor["id"],"PURCHASE_RECEIVED",body,draft_id,write)

    @app.get("/purchases")
    def history(search:str="", supplier_id:int|None=None, start:date|None=None, end:date|None=None,
                before_id:int=9223372036854775807, branch=Depends(inventory_branch), db=Depends(require_schema)):
        reader(db)
        connection = db.connection()
        rows = connection.exec_driver_sql("""SELECT p.id FROM purchases p JOIN suppliers s ON s.id=p.supplier_id
            WHERE p.branch_id=? AND p.id<? AND (? IS NULL OR p.supplier_id=?) AND p.purchase_date BETWEEN ? AND ?
            AND (instr(lower(coalesce((SELECT json_extract(d.payload,'$.invoice') FROM partial_purchase_receipts r
                JOIN purchase_drafts d ON d.id=r.original_draft_id WHERE r.purchase_id=p.id),p.invoice)),lower(?))>0 OR instr(lower(s.name),lower(?))>0 OR instr('PUR-'||p.id,upper(?))>0 OR ?='')
            ORDER BY p.id DESC LIMIT 51""",(branch.id,before_id,supplier_id,supplier_id,str(start or date.min),
            str(end or date.max),search,search,search,search)).all()
        return {"records":[view(connection,invoice(connection,branch.id,r.id)) for r in rows[:50]],
                "next_before_id":rows[49].id if len(rows)>50 else None}

    @app.get("/purchases/{purchase_id}")
    def detail(purchase_id:int, branch=Depends(inventory_branch), db=Depends(require_schema)):
        reader(db)
        connection = db.connection()
        purchase = view(connection,invoice(connection,branch.id,purchase_id))
        lines = []
        for entry in connection.exec_driver_sql("SELECT * FROM purchase_items WHERE purchase_id=? ORDER BY id",(purchase_id,)).mappings():
            current = row(connection,"SELECT * FROM branch_inventory WHERE branch_id=? AND product_id=?",(branch.id,entry["product_id"]))
            carrying, latest = costing(connection,current["id"],current["stock_quantity"],current["purchase_price"])
            on_hand = current["stock_quantity"]
            lines.append({**entry,"base_cost":money(entry["base_cost"]),"subtotal":money(entry["subtotal"]),
                          "acquisition":money(entry["acquisition"]),"latest_cost":money(latest),
                          "average_cost":money(rounded_ratio(carrying,on_hand)) if on_hand else None,
                          "selling_below_cost":bool(on_hand and current["selling_price"]*on_hand<carrying)})
        payments = [{**r,"amount":money(r["amount"])} for r in connection.exec_driver_sql("""SELECT p.*,a.name account_name,
            coalesce(d.decision,CASE WHEN p.method='CASH' THEN 'CONFIRMED' ELSE 'PENDING' END) status,
            d.reason decision_reason,d.actor_id decision_actor_id,d.created_at decided_at FROM supplier_payments p
            JOIN receiving_accounts a ON a.id=p.account_id LEFT JOIN supplier_payment_decisions d ON d.payment_id=p.id
            WHERE p.purchase_id=? ORDER BY p.id""",(purchase_id,)).mappings()]
        returns = [{**r,"credit":money(r["credit"]),
                    "cost_variance":str(Decimal(r["credit"]*1000-int(r["carrying_cost"])).scaleb(-5))} for r in connection.exec_driver_sql("""SELECT r.* FROM purchase_returns r
            JOIN purchase_items i ON i.id=r.item_id WHERE i.purchase_id=? ORDER BY r.id""",(purchase_id,)).mappings()]
        return {**purchase,"lines":lines,"payments":payments,"returns":returns}

    @app.post("/purchases/{purchase_id}/payments")
    def settlement(purchase_id:int, body:Settlement, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db,"supplier_payments")
        return perform(db,branch.id,actor["id"],"SUPPLIER_PAYMENT_RECORDED",body,purchase_id,
            lambda connection,key: record_payment(connection,invoice(connection,branch.id,purchase_id),body,actor["id"]))

    @app.post("/purchases/{purchase_id}/payments/{payment_id}/decision")
    def decide(purchase_id:int, payment_id:int, body:Decision, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db,"supplier_payments")
        def write(connection,key):
            invoice(connection,branch.id,purchase_id)
            payment = get(connection,"SELECT * FROM supplier_payments WHERE id=? AND purchase_id=?",(payment_id,purchase_id))
            if payment["method"]=="CASH" or row(connection,"SELECT payment_id FROM supplier_payment_decisions WHERE payment_id=?",(payment_id,)):
                invalid("This payment is no longer pending.",409)
            if payment["actor_id"]==actor["id"] and actor["role"]!="OWNER":
                invalid("Ask another authorized member of staff to verify this payment.",403)
            connection.exec_driver_sql("INSERT INTO supplier_payment_decisions(payment_id,decision,reason,actor_id) VALUES (?,?,?,?)",
                                       (payment_id,body.decision,body.reason,actor["id"]))
            if body.decision=="VERIFIED":
                funds_payment(connection,branch.id,"SUPPLIER_PAYMENT",payment_id,payment["amount"],payment["account_id"],actor["id"])
            return payment_id
        return perform(db,branch.id,actor["id"],"SUPPLIER_PAYMENT_DECIDED",body,(purchase_id,payment_id),write)

    @app.post("/purchases/{purchase_id}/returns")
    def return_goods(purchase_id:int, body:Return, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db,"purchase_returns")
        def write(connection,key):
            purchase = invoice(connection,branch.id,purchase_id)
            line = get(connection,"SELECT * FROM purchase_items WHERE id=? AND purchase_id=?",(body.item_id,purchase_id))
            item = stock(connection,branch.id,line["product_id"])
            if item["unit"] != line["unit"]:
                invalid("The current stock unit differs from the original purchase.")
            qty = quantity_scaled(body.quantity,body.unit,line["unit"])
            returned, credited = connection.exec_driver_sql("""SELECT coalesce(sum(quantity),0),coalesce(sum(credit),0)
                FROM purchase_returns WHERE item_id=?""",(line["id"],)).one()
            if qty+returned>line["quantity"] or qty>item["stock_quantity"]:
                invalid("Return cannot exceed eligible or available stock.")
            credit = rounded_ratio(line["acquisition"]*(qty+returned),line["quantity"])-credited
            _,_,pending,outstanding = balances(connection,purchase)
            if pending and credit>max(0,outstanding-pending):
                invalid("Resolve pending supplier payments before issuing this return.")
            before_cost = carrying_paisa(connection,item["id"])
            removed = remove_cost(connection,item["id"],item["stock_quantity"],qty,item["purchase_price"])
            movement(connection,item,-qty,"PURCHASE_RETURN",body.reason,f"PUR-{purchase_id}",actor["id"],key)
            return_id = connection.exec_driver_sql("""INSERT INTO purchase_returns
                (item_id,quantity,credit,carrying_cost,reason,actor_id) VALUES (?,?,?,?,?,?)""",
                (line["id"],qty,credit,str(removed),body.reason,actor["id"])).lastrowid
            removed_paisa = before_cost-carrying_paisa(connection,item["id"])
            payable_reduction = min(credit,max(0,outstanding))
            post(connection,branch.id,"PURCHASE_RETURN",return_id,body.reason,actor["id"],
                 [("SUPPLIER_PAYABLE",payable_reduction),("SUPPLIER_CREDIT",credit-payable_reduction),
                  ("INVENTORY",-removed_paisa),("INVENTORY_VARIANCE",removed_paisa-credit)])
            return return_id
        return perform(db,branch.id,actor["id"],"PURCHASE_RETURNED",body,purchase_id,write)
