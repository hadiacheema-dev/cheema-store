"""Branch receiving accounts and manual payment settlement."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
from typing import Literal
from uuid import UUID, uuid5

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from api_errors import ApiError
from accounting import account as ledger_account, funds_payment
from auth import activity, authorize, permissions
from migrate import to_integer

Method = Literal["CASH", "JAZZCASH", "EASYPAISA", "BANK_TRANSFER"]
METHODS = ("CASH", "JAZZCASH", "EASYPAISA", "BANK_TRANSFER")
CONFIRMED = {"RECEIVED", "VERIFIED"}


class Allocation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Method
    account_id: int = Field(gt=0)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    cash_received: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    transaction_reference: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=300)

    @field_validator("transaction_reference", "notes", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() or None if isinstance(value, str) else value


class PaymentBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    payments: list[Allocation] = Field(min_length=1, max_length=20)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    decision: Literal["VERIFIED", "REJECTED"]
    confirmed: bool = False
    reason: str | None = Field(default=None, max_length=200)

    @field_validator("reason", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() or None if isinstance(value, str) else value


class AccountInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    method: Method
    identifier_last4: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{4}$")

    @field_validator("name", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value


class AccountStatus(BaseModel):
    active: bool


class Release(BaseModel):
    operation_id: UUID


def money(paisa):
    return format(Decimal(paisa).scaleb(-2), ".2f")


def pk_today():
    return datetime.now(timezone(timedelta(hours=5))).date()


def payment_rows(connection, sale_id):
    return connection.exec_driver_sql("""SELECT p.*, coalesce(d.status,p.status) effective_status,
        (SELECT coalesce(sum(f.amount),0) FROM finance_status f WHERE f.customer_payment=p.id AND f.status='CONFIRMED') refunded,
        d.employee_id verifier_id,d.decided_at,d.source,d.reason decision_reason
        FROM sale_payments p LEFT JOIN payment_decisions d ON d.payment_id=p.id
        WHERE p.sale_id=? ORDER BY p.id""", (sale_id,)).mappings().all()


def payment_state(rows, total):
    confirmed = sum(row["amount"]-row["refunded"] for row in rows if row["effective_status"] in CONFIRMED)
    pending = sum(row["amount"] for row in rows if row["effective_status"] == "PENDING_VERIFICATION")
    outstanding = max(0, total - confirmed)
    state = "PAID" if outstanding == 0 else "PENDING_VERIFICATION" if pending else "PARTIALLY_PAID" if confirmed else "UNPAID"
    return confirmed, pending, outstanding, state


def account_view(row):
    return {"id": row["id"], "name": row["name"], "method": row["method"], "active": bool(row["active"]),
            "masked_identifier": f"•••• {row['identifier_last4']}" if row["identifier_last4"] else None}


def public_payment(row):
    return {"method": row["method"], "amount": money(row["amount"]), "status": row["effective_status"], "refunded": money(row["refunded"]),
            "account_hint": f"•••• {row['account_hint']}" if row["account_hint"] else None,
            "cash_received": money(row["cash_received"]) if row["cash_received"] is not None else None,
            "change_returned": money(row["change_returned"]) if row["change_returned"] is not None else None}


def is_held(connection, sale_id):
    return bool(connection.exec_driver_sql("""SELECT 1 FROM sale_holds h
        LEFT JOIN sale_releases r ON r.sale_id=h.sale_id WHERE h.sale_id=? AND r.sale_id IS NULL""", (sale_id,)).first())


def legacy_cash(connection, branch_id, total, received):
    if received is None or received <= 0:
        raise ApiError(422, "Payment required", "payment_required", "Enter cash received or add payment allocations.")
    account_id = connection.exec_driver_sql("""SELECT id FROM receiving_accounts
        WHERE branch_id=? AND method='CASH' AND active=1 ORDER BY id LIMIT 1""", (branch_id,)).scalar()
    if account_id is None:
        raise ApiError(409, "No cash register", "account_unavailable", "An owner must configure this branch’s cash register.")
    return [Allocation(method="CASH", account_id=account_id, amount=Decimal(total).scaleb(-2), cash_received=received)]


def allocation_fingerprint(items):
    return [dict(
        method=item.method, account_id=item.account_id, amount=format(item.amount, ".2f"),
        cash_received=format(item.cash_received, ".2f") if item.cash_received is not None else None,
        transaction_reference=item.transaction_reference, notes=item.notes
    ) for item in items]


def validate_allocations(connection, branch_id, allocations, ceiling, exact):
    values = []
    references = set()
    for item in allocations:
        account = connection.exec_driver_sql("""SELECT * FROM receiving_accounts
            WHERE id=? AND branch_id=? AND method=? AND active=1""",
            (item.account_id, branch_id, item.method)).mappings().first()
        if account is None:
            raise ApiError(422, "Invalid receiving account", "invalid_account", "Select an active account for this method and branch.")
        amount = to_integer(item.amount, 2)
        received = None
        key = None
        if item.method == "CASH":
            if item.cash_received is None or item.cash_received < item.amount or item.transaction_reference:
                raise ApiError(422, "Invalid cash allocation", "cash_short", "Cash tendered must cover the cash allocation.")
            received = to_integer(item.cash_received, 2)
        else:
            if not item.transaction_reference or item.cash_received is not None:
                raise ApiError(422, "Reference required", "reference_required", "Enter a digital transaction reference and leave cash tendered blank.")
            key = " ".join(item.transaction_reference.casefold().split())
            scoped = (item.method, item.account_id, key)
            if scoped in references or connection.exec_driver_sql(
                "SELECT 1 FROM sale_payments WHERE method=? AND account_id=? AND reference_key=?", scoped
            ).first():
                raise ApiError(409, "Duplicate transaction reference", "duplicate_reference", "This reference was already recorded for this receiving account.")
            if connection.exec_driver_sql("""SELECT 1 FROM finance_references
                WHERE account_id=? AND direction='IN' AND reference_key=?""",(item.account_id,key)).first():
                raise ApiError(409,"Duplicate transaction reference","duplicate_reference","This reference was already recorded for this account.")
            if connection.exec_driver_sql("SELECT 1 FROM credit_receipts WHERE account_id=? AND reference_key=?",
                                          (item.account_id,key)).first():
                raise ApiError(409,"Duplicate transaction reference","duplicate_reference","This reference belongs to an Udhaar receipt.")
            references.add(scoped)
        values.append((item, account, amount, received, key))
    total = sum(value[2] for value in values)
    if total > ceiling or (exact and total != ceiling):
        raise ApiError(422, "Incorrect allocations", "allocation_total", "Payment allocations must match the invoice total at checkout and cannot exceed the remaining amount.")
    return values


def write_allocations(connection, sale_id, branch_id, actor_id, operation_id, values):
    for index, (item, account, amount, received, key) in enumerate(values):
        payment_id = connection.exec_driver_sql("""INSERT INTO sale_payments
            (sale_id,branch_id,method,status,amount,cash_received,change_returned,account_id,account_name,
             account_hint,transaction_reference,reference_key,notes,employee_id,operation_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            sale_id, branch_id, item.method, "RECEIVED" if item.method == "CASH" else "PENDING_VERIFICATION",
            amount, received, received-amount if received is not None else None,
            item.account_id, account["name"], account["identifier_last4"], item.transaction_reference, key,
            item.notes, actor_id, str(uuid5(operation_id, f"payment:{index}")),
        )).lastrowid
        if item.method == "CASH":
            funds_payment(connection,branch_id,"CUSTOMER_PAYMENT",payment_id,amount,item.account_id,actor_id)


def find_sale(connection, branch_id, sale_id):
    sale = connection.exec_driver_sql("SELECT * FROM sales WHERE id=? AND branch_id=?", (sale_id,branch_id)).mappings().first()
    if sale is None:
        raise ApiError(404, "Invoice not found", "not_found", "This invoice is unavailable at this branch.")
    return sale


def register_payment_routes(app, inventory_branch, require_schema, receipt, release_goods):
    @app.get("/payments/accounts")
    def accounts(include_inactive: bool = False, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db, "browse")
        grants = permissions(actor)
        if include_inactive:
            authorize(db, "payment_accounts")
        elif not grants.intersection({"pos", "verify_payments", "credit_manage"}):
            authorize(db, "pos")
        return [account_view(row) for row in db.connection().exec_driver_sql("""SELECT * FROM receiving_accounts
            WHERE branch_id=? AND (active=1 OR ?) ORDER BY method,name""", (branch.id,include_inactive)).mappings()]

    @app.post("/payments/accounts")
    def create_account(body: AccountInput, branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db, "payment_accounts")
        connection = db.connection()
        if connection.exec_driver_sql("SELECT 1 FROM receiving_accounts WHERE branch_id=? AND name=?", (branch.id,body.name)).first():
            raise ApiError(409, "Account name already used", "duplicate_account", "Choose a different account name for this branch.")
        account_id = connection.exec_driver_sql("""INSERT INTO receiving_accounts (branch_id,name,method,identifier_last4)
            VALUES (?,?,?,?)""", (branch.id,body.name,body.method,body.identifier_last4)).lastrowid
        ledger_account(connection,branch.id,f"FUNDS:{account_id}")
        activity(db,"RECEIVING_ACCOUNT_CREATED",account_id,branch.id,after={"method":body.method,"name":body.name})
        result = account_view(connection.exec_driver_sql("SELECT * FROM receiving_accounts WHERE id=?", (account_id,)).mappings().one())
        db.commit()
        return result

    @app.put("/payments/accounts/{account_id}")
    def update_account(account_id: int, body: AccountStatus, branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db, "payment_accounts")
        connection = db.connection()
        account = connection.exec_driver_sql("SELECT * FROM receiving_accounts WHERE id=? AND branch_id=?", (account_id,branch.id)).mappings().first()
        if account is None:
            raise ApiError(404, "Account not found", "not_found", "This account is unavailable at this branch.")
        if bool(account["active"]) != body.active:
            connection.exec_driver_sql("UPDATE receiving_accounts SET active=? WHERE id=?", (int(body.active),account_id))
            activity(db,"RECEIVING_ACCOUNT_STATUS",account_id,branch.id,after={"active":body.active})
        result = account_view(connection.exec_driver_sql("SELECT * FROM receiving_accounts WHERE id=?", (account_id,)).mappings().one())
        db.commit()
        return result

    @app.get("/payments/verification")
    def verification(status: Literal["PENDING_VERIFICATION","VERIFIED","REJECTED"] = "PENDING_VERIFICATION",
                     before_id: int | None = Query(default=None,gt=0), branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db, "verify_payments")
        rows = db.connection().exec_driver_sql("""SELECT p.id,p.sale_id,s.invoice_number,s.branch_name,p.method,p.account_name,
            p.amount,p.transaction_reference,p.recorded_at,p.notes,e.full_name recorder,coalesce(d.status,p.status) status,
            d.decided_at,d.source,d.reason,v.full_name verifier
            FROM sale_payments p JOIN sales s ON s.id=p.sale_id JOIN employees e ON e.id=p.employee_id
            LEFT JOIN payment_decisions d ON d.payment_id=p.id LEFT JOIN employees v ON v.id=d.employee_id
            WHERE p.branch_id=? AND p.method!='CASH' AND coalesce(d.status,p.status)=? AND p.id<?
            ORDER BY p.id DESC LIMIT 51""", (branch.id,status,before_id or 9223372036854775807)).mappings().all()
        return {"records":[{**row,"amount":money(row["amount"])} for row in rows[:50]],
                "next_before_id": rows[49]["id"] if len(rows)>50 else None}

    @app.post("/payments/{payment_id}/decision")
    def decide(payment_id: int, body: Decision, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db, "verify_payments")
        connection = db.connection()
        payment = connection.exec_driver_sql("SELECT * FROM sale_payments WHERE id=? AND branch_id=?", (payment_id,branch.id)).mappings().first()
        if payment is None:
            raise ApiError(404, "Payment not found", "not_found", "This payment is unavailable at this branch.")
        operation = str(body.operation_id)
        existing = connection.exec_driver_sql("SELECT * FROM payment_decisions WHERE payment_id=? OR operation_id=?", (payment_id,operation)).mappings().first()
        if existing:
            if (existing["payment_id"],existing["operation_id"],existing["employee_id"],existing["status"],existing["reason"]) == (payment_id,operation,actor["id"],body.decision,body.reason):
                return receipt(connection, find_sale(connection,branch.id,payment["sale_id"]))
            raise ApiError(409,"Already decided","decision_conflict","This payment already has a decision or the operation was used.")
        if payment["status"] != "PENDING_VERIFICATION":
            raise ApiError(409,"Payment not pending","decision_conflict","Only pending digital payments can be reviewed.")
        if actor["role"] != "OWNER" and actor["id"] == payment["employee_id"]:
            raise ApiError(403,"Independent verification required","permission_denied","Another authorized employee must review this payment.")
        if (body.decision == "REJECTED" and not body.reason) or (body.decision == "VERIFIED" and not body.confirmed):
            raise ApiError(422,"Incomplete decision","validation_failed","Confirm that you checked the account, or enter a reason for rejection.")
        connection.exec_driver_sql("""INSERT INTO payment_decisions
            (payment_id,employee_id,status,source,reason,operation_id) VALUES (?,?,?,'MANUAL',?,?)""",
            (payment_id,actor["id"],body.decision,body.reason,operation))
        if body.decision == "VERIFIED":
            funds_payment(connection,branch.id,"CUSTOMER_PAYMENT",payment_id,payment["amount"],payment["account_id"],actor["id"])
        activity(db,"PAYMENT_"+body.decision,payment_id,branch.id,after={"source":"MANUAL","reason":body.reason},operation=operation)
        result = receipt(connection, find_sale(connection,branch.id,payment["sale_id"]))
        db.commit()
        return result

    @app.post("/payments/invoices/{sale_id}/allocations")
    def record(sale_id: int, body: PaymentBatch, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db, "pos")
        connection = db.connection()
        sale = find_sale(connection,branch.id,sale_id)
        key = str(body.operation_id)
        fingerprint = sha256(json.dumps(allocation_fingerprint(body.payments),sort_keys=True).encode()).hexdigest()
        prior = connection.exec_driver_sql("SELECT * FROM payment_batches WHERE operation_id=?", (key,)).mappings().first()
        if prior:
            if (prior["sale_id"],prior["employee_id"],prior["payload_hash"]) == (sale_id,actor["id"],fingerprint):
                return receipt(connection,sale)
            raise ApiError(409,"Operation already used","operation_conflict","This operation identifier belongs to a different payment.")
        if connection.exec_driver_sql("""SELECT 1 FROM grinding_orders g JOIN grinding_events c ON c.order_id=g.id
            WHERE g.sale_id=? AND c.action='CANCELLED'""",(sale_id,)).first():
            raise ApiError(409,"Grinding order cancelled","invoice_cancelled","This grinding order no longer accepts payments.")
        if not is_held(connection,sale_id):
            raise ApiError(409,"Invoice is released","invoice_released","This invoice is already released.")
        confirmed,pending,_,_ = payment_state(payment_rows(connection,sale_id),sale["total"])
        values = validate_allocations(connection,branch.id,body.payments,sale["total"]-confirmed-pending,exact=False)
        connection.exec_driver_sql("INSERT INTO payment_batches VALUES (?,?,?,?)",(key,sale_id,actor["id"],fingerprint))
        write_allocations(connection,sale_id,branch.id,actor["id"],body.operation_id,values)
        activity(db,"PAYMENTS_RECORDED",sale_id,branch.id,operation=key)
        result = receipt(connection,sale)
        db.commit()
        return result

    @app.get("/payments/release-queue")
    def release_queue(before_id: int | None = Query(default=None, gt=0),
                      branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db, "verify_payments")
        connection = db.connection()
        rows = connection.exec_driver_sql("""SELECT s.id,s.invoice_number,s.total FROM sale_holds h
            JOIN sales s ON s.id=h.sale_id LEFT JOIN sale_releases r ON r.sale_id=s.id
            WHERE s.branch_id=? AND s.id<? AND r.sale_id IS NULL AND NOT EXISTS(SELECT 1 FROM grinding_orders g WHERE g.sale_id=s.id)
            AND s.total-coalesce((SELECT ceiling FROM credit_authorizations WHERE sale_id=s.id),0)<=(
                SELECT coalesce(sum(p.amount-(SELECT coalesce(sum(f.amount),0) FROM finance_status f
                    WHERE f.customer_payment=p.id AND f.status='CONFIRMED')),0) FROM sale_payments p
                LEFT JOIN payment_decisions d ON d.payment_id=p.id WHERE p.sale_id=s.id
                AND coalesce(d.status,p.status) IN ('RECEIVED','VERIFIED'))
            AND NOT EXISTS(SELECT 1 FROM sale_payments p LEFT JOIN payment_decisions d ON d.payment_id=p.id
                WHERE p.sale_id=s.id AND coalesce(d.status,p.status)='PENDING_VERIFICATION')
            AND NOT EXISTS(SELECT 1 FROM finance_status f JOIN sale_payments p ON p.id=f.customer_payment
                WHERE p.sale_id=s.id AND f.status IN ('REQUESTED','PENDING_VERIFICATION'))
            ORDER BY s.id DESC LIMIT 51""", (branch.id, before_id or 9223372036854775807)).mappings().all()
        return {"records": [{**row, "total": money(row["total"])} for row in rows[:50]],
                "next_before_id": rows[49]["id"] if len(rows) > 50 else None}

    @app.get("/payments/invoices/{sale_id}")
    def settlement(sale_id: int, branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db, "verify_payments")
        connection = db.connection()
        return receipt(connection, find_sale(connection, branch.id, sale_id))

    @app.post("/payments/invoices/{sale_id}/release")
    def release(sale_id: int, body: Release, branch=Depends(inventory_branch), db=Depends(require_schema)):
        actor = authorize(db, "verify_payments")
        connection = db.connection()
        sale = find_sale(connection,branch.id,sale_id)
        key = str(body.operation_id)
        prior = connection.exec_driver_sql("SELECT sale_id,employee_id FROM sale_releases WHERE operation_id=?", (key,)).first()
        if prior:
            if tuple(prior) == (sale_id,actor["id"]):
                return receipt(connection,sale)
            raise ApiError(409,"Operation already used","operation_conflict","This operation identifier belongs to another release.")
        confirmed,pending,_,_ = payment_state(payment_rows(connection,sale_id),sale["total"])
        approved = connection.exec_driver_sql("SELECT ceiling FROM credit_authorizations WHERE sale_id=?", (sale_id,)).scalar() or 0
        if not is_held(connection,sale_id) or pending or confirmed+approved < sale["total"]:
            raise ApiError(409,"Invoice cannot be released","release_not_ready","Resolve pending payments and cover the invoice with confirmed payment or approved credit.")
        if connection.exec_driver_sql("""SELECT 1 FROM finance_status f JOIN sale_payments p ON p.id=f.customer_payment
            WHERE p.sale_id=? AND f.status IN ('REQUESTED','PENDING_VERIFICATION')""",(sale_id,)).first():
            raise ApiError(409,"Conflicting refund","refund_in_progress","Resolve the refund before releasing goods.")
        release_goods(connection,sale,actor["id"])
        connection.exec_driver_sql("INSERT INTO sale_releases(sale_id,employee_id,operation_id) VALUES (?,?,?)",
                                   (sale_id,actor["id"],key))
        activity(db,"GOODS_RELEASED",sale_id,branch.id,operation=key)
        result = receipt(connection,sale)
        db.commit()
        return result

    @app.get("/payments/summary")
    def summary(day: date | None = None, branch=Depends(inventory_branch), db=Depends(require_schema)):
        authorize(db,"verify_payments")
        date_key = (day or pk_today()).isoformat()
        connection = db.connection()
        rows = connection.exec_driver_sql("""SELECT p.method,p.amount,p.recorded_at,p.status original_status,
            coalesce(d.status,p.status) status,d.decided_at FROM sale_payments p LEFT JOIN payment_decisions d ON p.id=d.payment_id
            WHERE p.branch_id=? AND (date(p.recorded_at,'+5 hours')=? OR date(d.decided_at,'+5 hours')=?)""",
            (branch.id,date_key,date_key)).mappings()
        def local_day(value):
            return (datetime.fromisoformat(value) + timedelta(hours=5)).date().isoformat() if value else None
        confirmed = dict.fromkeys(METHODS,0)
        pending = rejected = 0
        for payment in rows:
            if payment["method"] in confirmed and payment["status"] in CONFIRMED and local_day(payment["decided_at"] or payment["recorded_at"]) == date_key:
                confirmed[payment["method"]] += payment["amount"]
            if payment["status"] == "PENDING_VERIFICATION" and local_day(payment["recorded_at"]) == date_key:
                pending += payment["amount"]
            if payment["status"] == "REJECTED" and local_day(payment["decided_at"] or payment["recorded_at"]) == date_key:
                rejected += payment["amount"]
        invoices = connection.exec_driver_sql("""SELECT s.id,s.total,
              EXISTS(SELECT 1 FROM sale_holds h WHERE h.sale_id=s.id) held, r.released_at
              FROM sales s LEFT JOIN sale_releases r ON r.sale_id=s.id WHERE s.branch_id=? AND
              (date(s.created_at,'+5 hours')=? OR date(r.released_at,'+5 hours')=?)""",
              (branch.id,date_key,date_key)).mappings()
        revenue = outstanding = 0
        issued = {row[0] for row in connection.exec_driver_sql(
            "SELECT id FROM sales WHERE branch_id=? AND date(created_at,'+5 hours')=?", (branch.id,date_key))}
        for invoice in invoices:
            cancelled = connection.exec_driver_sql("""SELECT 1 FROM grinding_orders g JOIN grinding_events e ON e.order_id=g.id
                WHERE g.sale_id=? AND e.action='CANCELLED' AND date(e.created_at,'+5 hours')<=?""",(invoice["id"],date_key)).first()
            if invoice["id"] in issued and invoice["held"] and not invoice["released_at"] and not cancelled:
                outstanding += payment_state(payment_rows(connection,invoice["id"]),invoice["total"])[2]
            if (not invoice["held"] and invoice["id"] in issued) or local_day(invoice["released_at"]) == date_key:
                revenue += invoice["total"]
        refunds = connection.exec_driver_sql("""SELECT coalesce(sum(f.amount),0) FROM finance_events f
            JOIN finance_decisions d ON d.event_id=f.id AND d.status='CONFIRMED'
            WHERE f.branch_id=? AND f.kind='CUSTOMER_REFUND' AND date(d.created_at,'+5 hours')=?""",(branch.id,date_key)).scalar_one()
        return {"refunds_confirmed":money(refunds),"branch":branch.name,"day":date_key,"confirmed_by_method":{k:money(v) for k,v in confirmed.items()},
                "confirmed_receipts":money(sum(confirmed.values())),"pending":money(pending),"rejected":money(rejected),
                "outstanding":money(outstanding),"sales_revenue":money(revenue)}
