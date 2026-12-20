"""Branch customer accounts, invoice credit and repayment posting."""
import csv
from datetime import date, timedelta
from decimal import Decimal
import io
import json
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from accounting import pk_date, post
from api_errors import ApiError
from auth import account_branches, activity, authorize, permissions
from payments import Allocation, money, payment_rows, payment_state, validate_allocations
from purchases import perform, row

Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
PositiveMoney = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
NonnegativeMoney = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    reason: Reason


class Profile(Operation):
    name: Reason
    phone: Annotated[str, StringConstraints(strip_whitespace=True, min_length=7, max_length=35)]
    address: str = Field(default="", max_length=300)
    notes: str = Field(default="", max_length=500)
    credit_limit: NonnegativeMoney
    terms_days: int = Field(ge=0, le=365)
    status: Literal["ACTIVE", "CREDIT_BLOCKED", "ARCHIVED"] = "ACTIVE"


class CreditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: int = Field(gt=0)
    override_reason: Reason | None = None


class GrindingCredit(Operation):
    credit: CreditRequest
    ceiling: PositiveMoney


class Opening(Operation):
    amount: PositiveMoney
    effective_date: date
    due_date: date
    already_booked: bool = False


class Repayment(Operation):
    payment: Allocation
    invoice_ids: list[int] = Field(default_factory=list, max_length=100)
    allow_deposit: bool = False


class Verify(Operation):
    decision: Literal["CONFIRMED", "REJECTED"]


class Adjustment(Operation):
    kind: Literal["CREDIT_NOTE", "CORRECTION", "WRITE_OFF"]
    amount: PositiveMoney


class Refund(Operation):
    amount: PositiveMoney
    transfer_reference: Reason | None = None


def refused(message, status=409):
    raise ApiError(status, "Customer credit request refused", "udhaar_error", message)


def paisa(value):
    return int(value.scaleb(2))


def phone_key(phone):
    if not re.fullmatch(r"\+?[\d\s().-]+", phone, flags=re.ASCII):
        refused("Enter a valid contact number.", 422)
    digits = re.sub(r"[^0-9]", "", phone)
    if digits.startswith("0092"):
        digits = digits[2:]
    if len(digits) == 12 and digits.startswith("92"):
        digits = "0" + digits[2:]
    if not 7 <= len(digits) <= 15:
        refused("Enter a valid contact number.", 422)
    return digits


def customer_at(db, branch, customer):
    profile = row(db, "SELECT * FROM credit_customers WHERE id=? AND branch_id=?", (customer, branch))
    if profile is None:
        refused("Customer is unavailable at this branch.", 404)
    return profile


def outstanding(db, customer):
    return db.exec_driver_sql("SELECT coalesce(sum(amount),0) FROM credit_entries WHERE customer_id=?",
                              (customer,)).scalar_one()


def assert_credit(db, branch, customer, amount, override):
    profile = customer_at(db, branch, customer)
    if profile["status"] != "ACTIVE":
        refused("This customer is blocked or archived.")
    if not override and (not profile["credit_limit"] or outstanding(db, customer) + amount > profile["credit_limit"]):
        refused("This sale exceeds the customer's available credit.")
    return profile


def authorize_credit(db, branch, sale, credit, amount, actor):
    if amount <= 0:
        refused("Enter a positive amount to charge to Udhaar.", 422)
    if credit.override_reason and "credit_manage" not in permissions(actor):
        refused("An authorized credit manager must approve an override.", 403)
    assert_credit(db, branch, credit.customer_id, amount, credit.override_reason)
    if row(db, "SELECT 1 FROM credit_authorizations WHERE sale_id=?", (sale,)):
        refused("This invoice already has a credit authorization.")
    db.exec_driver_sql("""INSERT INTO credit_authorizations
        (sale_id,branch_id,customer_id,ceiling,override_reason,actor_id) VALUES (?,?,?,?,?,?)""",
        (sale, branch, credit.customer_id, amount, credit.override_reason, actor["id"]))


def open_entries(db, branch, customer, *, as_of=None):
    day = as_of or pk_date()
    return db.exec_driver_sql("""SELECT i.*, i.amount+coalesce((SELECT sum(e.amount)
        FROM credit_entries e WHERE e.invoice_id=i.id AND e.business_date<=?),0) remaining
        FROM credit_entries i WHERE i.branch_id=? AND i.customer_id=? AND i.invoice_id IS NULL
        AND i.business_date<=? ORDER BY i.business_date,i.id""", (day, branch, customer, day)).mappings().all()


def add_entry(db, branch, customer, actor, key, kind, amount, reason, *, day=None, due=None,
              sale=None, invoice=None, receipt=None, original=None, reference=None, booked=False):
    return db.exec_driver_sql("""INSERT INTO credit_entries
        (branch_id,customer_id,actor_id,operation_id,kind,amount,reason,business_date,due_date,
         sale_id,invoice_id,receipt_id,original_id,reference,booked_opening) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (branch, customer, actor, str(key), kind, amount, reason, day or pk_date(), due,
         sale, invoice, receipt, original, reference, int(booked))).lastrowid


def approved_remainder(db, sale):
    _, pending, due, _ = payment_state(payment_rows(db, sale["id"]), sale["total"])
    authorization = row(db, "SELECT * FROM credit_authorizations WHERE sale_id=?", (sale["id"],))
    if pending or (due and (authorization is None or due > authorization["ceiling"])):
        refused("Confirm or replace pending or rejected payments before fulfillment. The unpaid amount must be covered by approved credit.")
    return due, authorization


def record_fulfillment(db, sale, actor):
    due, authorization = approved_remainder(db, sale)
    if not due:
        return 0
    customer = authorization["customer_id"]
    branch = sale["branch_id"]
    grinding = row(db, "SELECT 1 FROM grinding_orders WHERE sale_id=?", (sale["id"],))
    override = None if grinding else authorization["override_reason"]
    profile = assert_credit(db, branch, customer, due, override)
    day = pk_date()
    deadline = (date.fromisoformat(day) + timedelta(days=profile["terms_days"])).isoformat()
    add_entry(db, branch, customer, actor, sale["operation_id"], "GRINDING" if grinding else "SALE",
              due, override or "Approved customer credit", day=day,
              due=deadline, sale=sale["id"], reference=sale["invoice_number"])
    return due


def aging_bucket(deadline, day):
    overdue = (day - date.fromisoformat(deadline)).days
    if overdue <= 0:
        return "not_due"
    if overdue <= 30:
        return "days_1_30"
    if overdue <= 60:
        return "days_31_60"
    if overdue <= 90:
        return "days_61_90"
    return "over_90"


def plan_repayment(db, branch, customer, amount, invoice_ids, allow_deposit):
    invoices = open_entries(db, branch, customer)
    if invoice_ids:
        eligible = {item["id"]: item for item in invoices}
        if len(set(invoice_ids)) != len(invoice_ids) or any(id not in eligible for id in invoice_ids):
            refused("Select distinct invoices belonging to this customer.", 422)
        invoices = [eligible[id] for id in invoice_ids]
    allocations = []
    for invoice in invoices:
        applying = min(amount, invoice["remaining"])
        if applying:
            allocations.append((invoice, applying))
            amount -= applying
    if amount and not allow_deposit:
        refused("Repayment exceeds the outstanding amount on the selected invoices.")
    return allocations, amount


def settle_receipt(db, receipt, actor, key, reason):
    branch, customer = receipt["branch_id"], receipt["customer_id"]
    allocations, excess = plan_repayment(db, branch, customer, receipt["amount"],
                                        json.loads(receipt["invoice_ids"]), receipt["allow_deposit"])
    db.exec_driver_sql("""INSERT INTO credit_receipt_decisions(receipt_id,actor_id,reason,decision,deposit)
        VALUES (?,?,?,'CONFIRMED',?)""", (receipt["id"], actor, reason, excess))
    for invoice, amount in allocations:
        add_entry(db, branch, customer, actor, key, "REPAYMENT", -amount, reason, invoice=invoice["id"],
                  receipt=receipt["id"], reference=invoice["reference"])
    post(db, branch, "UDHAAR_RECEIPT", receipt["id"], reason, actor,
         [(f"FUNDS:{receipt['account_id']}", receipt["amount"]),
          ("CUSTOMER_RECEIVABLES", excess - receipt["amount"]), ("CUSTOMER_DEPOSITS", -excess)])


def register_udhaar(app, branch_scope, require_schema):
    def operator(db, grant):
        actor = authorize(db, "browse")
        if not permissions(actor).intersection(grant):
            refused("You do not have access to this customer credit action.", 403)
        return actor

    def run(db, branch, actor, action, body, target, write):
        def audited(conn, key):
            id = write(conn, key)
            activity(db, "UDHAAR_REASON", id, branch, after={"reason": body.reason, "action": action},
                     operation=key + ":reason")
            return id
        return perform(db, branch, actor["id"], "UDHAAR_" + action, body, target, audited)

    @app.get("/udhaar/options")
    def options(for_repayment: bool = False, branch=Depends(branch_scope), db=Depends(require_schema)):
        operator(db, {"pos", "credit_manage"})
        return [dict(item) for item in db.connection().exec_driver_sql("""SELECT id,name,phone,status FROM credit_customers
            WHERE branch_id=? AND (? OR status='ACTIVE') ORDER BY name,id""", (branch.id, for_repayment)).mappings()]

    @app.get("/udhaar")
    def dashboard(customer: int | None = None, start: date | None = None, end: date | None = None,
                  overdue: bool | None = None, consolidated: bool = False,
                  branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db, "credit_manage")
        conn = db.connection()
        today = date.fromisoformat(pk_date())
        as_of = min(end or today, today)
        if start and start > as_of:
            refused("Select an ordered reporting date range.", 422)
        choices = account_branches(conn, actor["id"]) if consolidated else [{"id": branch.id, "name": branch.name}]
        reports = [branch_view(conn, choice, customer, start, as_of, today, overdue) for choice in choices]
        if not consolidated:
            return reports[0]
        totals = {key: sum(report["totals"][key] for report in reports) for key in reports[0]["totals"]}
        return {"branch": "Assigned branches", "as_of": as_of, "totals": totals,
                "customers": [], "pending": [],
                "branches": [{"name": report["branch"], **report["totals"]} for report in reports]}

    def branch_view(conn, branch, customer, start, as_of, today, overdue):
        branch_id = branch["id"]
        profiles = []
        month = today.replace(day=1)
        totals = {"receivable": 0, "credit_today": 0, "credit_month": 0, "collections_today": 0,
                  "collections_month": 0, "credit_period": 0, "collections_period": 0,
                  "outstanding_customers": 0, "overdue": 0, "over_limit": 0, "pending": 0}
        for profile in conn.exec_driver_sql("""SELECT * FROM credit_customers WHERE branch_id=?
            AND (? IS NULL OR id=?) ORDER BY name,id""", (branch_id, customer, customer)).mappings():
            invoices = open_entries(conn, branch_id, profile["id"], as_of=as_of.isoformat())
            balances = {key: 0 for key in ("not_due", "days_1_30", "days_31_60", "days_61_90", "over_90")}
            for item in invoices:
                balances[aging_bucket(item["due_date"], as_of)] += item["remaining"]
            balance = sum(balances.values())
            late = balance - balances["not_due"]
            if overdue is not None and overdue != bool(late):
                continue
            over_limit = balance > profile["credit_limit"]
            profiles.append({**profile, "balance": balance, "aging": balances, "overdue": late,
                             "over_limit": over_limit,
                             "near_limit": bool(profile["credit_limit"] and balance * 5 >= profile["credit_limit"] * 4)})
            totals["receivable"] += balance
            totals["outstanding_customers"] += bool(balance)
            totals["overdue"] += late
            totals["over_limit"] += over_limit
            for kind, amount, day in conn.exec_driver_sql("""SELECT kind,amount,business_date FROM credit_entries
                WHERE customer_id=? AND kind IN ('SALE','GRINDING','REPAYMENT','REFUND')""", (profile["id"],)):
                key = "credit" if kind in {"SALE", "GRINDING"} else "collections"
                value = amount if key == "credit" else -amount
                if day == today.isoformat():
                    totals[key + "_today"] += value
                if month.isoformat() <= day <= today.isoformat():
                    totals[key + "_month"] += value
                if (not start or day >= start.isoformat()) and day <= as_of.isoformat():
                    totals[key + "_period"] += value
        visible = {profile["id"] for profile in profiles}
        pending = [dict(item) for item in conn.exec_driver_sql("""SELECT r.* FROM credit_receipts r
            LEFT JOIN credit_receipt_decisions d ON d.receipt_id=r.id
            WHERE r.branch_id=? AND r.method!='CASH' AND d.receipt_id IS NULL
            AND date(r.created_at,'+5 hours') BETWEEN ? AND ? ORDER BY r.id DESC""",
            (branch_id, (start or date.min).isoformat(), as_of.isoformat())).mappings()
            if item["customer_id"] in visible]
        totals["pending"] = len(pending)
        return {"branch": branch["name"], "as_of": as_of, "customers": profiles, "totals": totals, "pending": pending}

    @app.post("/udhaar/customers")
    @app.post("/udhaar/customers/{id}")
    def profile(body: Profile, id: int | None = None, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db, "credit_manage")

        def write(conn, key):
            before = customer_at(conn, branch.id, id) if id is not None else None
            normalized = phone_key(body.phone)
            duplicate = row(conn, "SELECT id FROM credit_customers WHERE branch_id=? AND phone_key=?",
                            (branch.id, normalized))
            if duplicate and duplicate["id"] != id:
                refused("A customer with this contact number already exists at this branch.")
            values = (body.name, body.phone, normalized, body.address.strip(), body.notes.strip(),
                      paisa(body.credit_limit), body.terms_days, body.status, actor["id"])
            if before is None:
                return conn.exec_driver_sql("""INSERT INTO credit_customers
                    (name,phone,phone_key,address,notes,credit_limit,terms_days,status,actor_id,branch_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""", (*values, branch.id)).lastrowid
            conn.exec_driver_sql("""UPDATE credit_customers SET name=?,phone=?,phone_key=?,address=?,
                notes=?,credit_limit=?,terms_days=?,status=?,actor_id=? WHERE id=? AND branch_id=?""",
                (*values, id, branch.id))
            activity(db, "UDHAAR_PROFILE_CHANGE", id, branch.id, before=dict(before),
                     after=body.model_dump(exclude={"operation_id"}), operation=key + ":profile")
            return id

        return run(db, branch.id, actor, "PROFILE", body, id, write)

    @app.post("/udhaar/customers/{id}/opening")
    def opening(id: int, body: Opening, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db, "credit_manage")
        if actor["role"] != "OWNER":
            refused("Only an owner can enter a verified opening balance.", 403)

        def write(conn, key):
            customer_at(conn, branch.id, id)
            day = body.effective_date.isoformat()
            amount = paisa(body.amount)
            if day > pk_date():
                refused("Use today or an earlier business date.", 422)
            if row(conn, "SELECT 1 FROM credit_entries WHERE customer_id=? AND kind='OPENING'", (id,)):
                refused("This account already has an opening balance.")
            legacy = conn.exec_driver_sql("""SELECT coalesce(sum(amount),0) FROM general_ledger
                WHERE branch_id=? AND code='CUSTOMER_RECEIVABLES' AND reference_type='OWNER_OPENING'
                AND business_date<=?""", (branch.id, day)).scalar_one()
            assigned = conn.exec_driver_sql("""SELECT coalesce(sum(amount),0) FROM credit_entries
                WHERE branch_id=? AND booked_opening=1""", (branch.id,)).scalar_one()
            if body.already_booked and amount > legacy - assigned:
                refused("This exceeds the unassigned receivable already booked through this date.")
            if not body.already_booked and legacy > assigned:
                refused("Assign the existing general-ledger opening before posting additional receivables.")
            entry = add_entry(conn, branch.id, id, actor["id"], key, "OPENING", amount, body.reason,
                              day=day, due=body.due_date.isoformat(), booked=body.already_booked)
            if not body.already_booked:
                post(conn, branch.id, "UDHAAR_OPENING", entry, body.reason, actor["id"],
                     [("CUSTOMER_RECEIVABLES", amount), ("OPENING", -amount)], day)
            return entry

        return run(db, branch.id, actor, "OPENING", body, id, write)

    @app.post("/udhaar/grinding/{id}/authorize")
    def grinding(id: int, body: GrindingCredit, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = operator(db, {"pos", "credit_manage"})
        if body.credit.override_reason:
            refused("Grinding collection requires sufficient available credit.", 422)

        def write(conn, key):
            sale = row(conn, """SELECT s.* FROM grinding_orders g JOIN sales s ON s.id=g.sale_id
                WHERE g.id=? AND g.branch_id=? AND NOT EXISTS(SELECT 1 FROM grinding_events e
                    WHERE e.order_id=g.id AND e.action IN ('COLLECTED','CANCELLED'))""", (id, branch.id))
            if not sale:
                refused("This custody order is unavailable or closed.", 404)
            _, pending, due, _ = payment_state(payment_rows(conn, sale["id"]), sale["total"])
            if paisa(body.ceiling) > due - pending:
                refused("Credit cannot include pending or confirmed payments.", 422)
            authorize_credit(conn, branch.id, sale["id"], body.credit, paisa(body.ceiling), actor)
            return id

        return run(db, branch.id, actor, "GRINDING_AUTH", body, id, write)

    @app.post("/udhaar/customers/{id}/repayments")
    def repay(id: int, body: Repayment, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = operator(db, {"pos", "credit_manage"})
        if body.allow_deposit and "credit_manage" not in permissions(actor):
            refused("Excess payments require approval by a credit manager.", 403)

        def write(conn, key):
            customer_at(conn, branch.id, id)
            amount = paisa(body.payment.amount)
            (_, account, _, _, reference), = validate_allocations(conn, branch.id, [body.payment], amount, exact=True)
            plan_repayment(conn, branch.id, id, amount, body.invoice_ids, body.allow_deposit)
            receipt_id = conn.exec_driver_sql("""INSERT INTO credit_receipts
                (branch_id,customer_id,actor_id,account_id,method,amount,reference,reference_key,invoice_ids,allow_deposit,reason)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (branch.id, id, actor["id"], account["id"], body.payment.method,
                amount, body.payment.transaction_reference, reference, json.dumps(body.invoice_ids),
                int(body.allow_deposit), body.reason)).lastrowid
            if body.payment.method == "CASH":
                receipt = row(conn, "SELECT * FROM credit_receipts WHERE id=?", (receipt_id,))
                settle_receipt(conn, receipt, actor["id"], key, body.reason)
            return receipt_id

        return run(db, branch.id, actor, "RECEIPT", body, id, write)

    @app.post("/udhaar/repayments/{id}/decision")
    def verify(id: int, body: Verify, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db, "credit_manage")
        authorize(db, "verify_payments")

        def write(conn, key):
            receipt = row(conn, "SELECT * FROM credit_receipts WHERE id=? AND branch_id=?", (id, branch.id))
            if not receipt or receipt["method"] == "CASH":
                refused("Only a pending branch digital receipt can be reviewed.", 404)
            if row(conn, "SELECT 1 FROM credit_receipt_decisions WHERE receipt_id=?", (id,)):
                refused("This repayment already has a decision.")
            if actor["role"] != "OWNER" and actor["id"] == receipt["actor_id"]:
                refused("Another authorized employee must verify this payment.", 403)
            if body.decision == "CONFIRMED":
                settle_receipt(conn, receipt, actor["id"], key, body.reason)
            else:
                conn.exec_driver_sql("""INSERT INTO credit_receipt_decisions(receipt_id,actor_id,reason,decision,deposit)
                    VALUES (?,?,?,'REJECTED',0)""", (id, actor["id"], body.reason))
            return id

        return run(db, branch.id, actor, "VERIFY", body, id, write)

    @app.post("/udhaar/invoices/{id}/adjust")
    def adjust(id: int, body: Adjustment, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db, "credit_manage")
        if actor["role"] != "OWNER":
            refused("Only an owner can approve a credit adjustment or write-off.", 403)

        def write(conn, key):
            invoice = row(conn, "SELECT * FROM credit_entries WHERE id=? AND branch_id=? AND invoice_id IS NULL",
                          (id, branch.id))
            if not invoice:
                refused("This credit invoice is unavailable.", 404)
            amount = paisa(body.amount)
            plan_repayment(conn, branch.id, invoice["customer_id"], amount, [id], False)
            entry = add_entry(conn, branch.id, invoice["customer_id"], actor["id"], key, body.kind, -amount,
                              body.reason, invoice=id, original=id, reference=invoice["reference"])
            offset = "SALES_REFUNDS" if body.kind == "CREDIT_NOTE" else "BAD_DEBT" if body.kind == "WRITE_OFF" else "CREDIT_VARIANCE"
            if body.kind == "CREDIT_NOTE" and invoice["kind"] == "OPENING":
                refused("Use an opening correction for a handwritten balance.", 422)
            post(conn, branch.id, "UDHAAR_ADJUST", entry, body.reason, actor["id"],
                 [("CUSTOMER_RECEIVABLES", -amount), (offset, amount)])
            return entry

        return run(db, branch.id, actor, "ADJUST", body, id, write)

    @app.post("/udhaar/entries/{id}/refund")
    def refund(id: int, body: Refund, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db, "credit_manage")
        if actor["role"] != "OWNER":
            refused("Only an owner can authorize a repayment refund.", 403)

        def write(conn, key):
            original = row(conn, """SELECT e.*,r.account_id,r.method FROM credit_entries e JOIN credit_receipts r
                ON r.id=e.receipt_id WHERE e.id=? AND e.branch_id=? AND e.kind='REPAYMENT'""", (id, branch.id))
            if not original:
                refused("Select an original confirmed repayment allocation.", 404)
            amount = paisa(body.amount)
            prior = conn.exec_driver_sql("SELECT coalesce(sum(amount),0) FROM credit_entries WHERE original_id=? AND kind='REFUND'",
                                        (id,)).scalar_one()
            if amount > -original["amount"] - prior:
                refused("Refund exceeds the remaining amount of this repayment.")
            from finance import ensure_funds
            ensure_funds(conn, branch.id, original["account_id"], amount)
            reference = None
            if original["method"] != "CASH":
                if not body.transfer_reference:
                    refused("Enter the confirmed outgoing transfer reference.", 422)
                evidence = " ".join(body.transfer_reference.casefold().split())
                account = original["account_id"]
                for table in ("finance_references", "expense_payment_references", "supplier_payments"):
                    direction = " AND direction='OUT'" if table == "finance_references" else ""
                    if row(conn, f"SELECT 1 FROM {table} WHERE account_id=? AND reference_key=?{direction}", (account, evidence)):
                        refused("This outgoing reference is already in use.")
                if row(conn, "SELECT 1 FROM payroll_disbursements WHERE account_id=? AND reference=?", (account, evidence)):
                    refused("This outgoing reference is already in use.")
                reference = f"{account}:{evidence}"
                if row(conn, "SELECT 1 FROM credit_entries WHERE kind='REFUND' AND reference=?", (reference,)):
                    refused("This outgoing reference is already in use.")
            entry = add_entry(conn, branch.id, original["customer_id"], actor["id"], key, "REFUND", amount,
                              body.reason, invoice=original["invoice_id"], receipt=original["receipt_id"],
                              original=id, reference=reference)
            post(conn, branch.id, "UDHAAR_REFUND", entry, body.reason, actor["id"],
                 [("CUSTOMER_RECEIVABLES", amount), (f"FUNDS:{original['account_id']}", -amount)])
            return entry

        return run(db, branch.id, actor, "REFUND", body, id, write)

    @app.get("/udhaar/customers/{id}/statement")
    def statement(id: int, start: date | None = None, end: date | None = None, export: Literal["csv"] | None = None,
                  branch=Depends(branch_scope), db=Depends(require_schema)):
        operator(db, {"credit_manage"} if export else {"pos", "credit_manage"})
        conn = db.connection()
        profile = customer_at(conn, branch.id, id)
        through = min((end or date.fromisoformat(pk_date())).isoformat(), pk_date())
        begin = (start or date.min).isoformat()
        if begin > through:
            refused("Select an ordered statement date range.", 422)
        previous = conn.exec_driver_sql("""SELECT coalesce(sum(amount),0) FROM credit_entries
            WHERE customer_id=? AND business_date<?""", (id, begin)).scalar_one()
        balance = previous
        entries = []
        for item in conn.exec_driver_sql("""SELECT e.*,coalesce(i.reference,
                CASE WHEN i.kind='OPENING' THEN 'Opening #' || i.id END,
                CASE WHEN e.kind='OPENING' THEN 'Opening #' || e.id END,e.reference) invoice_reference
            FROM credit_entries e LEFT JOIN credit_entries i ON i.id=e.invoice_id
            WHERE e.customer_id=? AND e.business_date BETWEEN ? AND ? ORDER BY e.business_date,e.id""",
            (id, begin, through)).mappings():
            balance += item["amount"]
            entries.append({**item, "balance": balance})
        invoices = open_entries(conn, branch.id, id, as_of=through)
        deposits = conn.exec_driver_sql("""SELECT coalesce(sum(d.deposit),0)
            FROM credit_receipts r JOIN credit_receipt_decisions d ON d.receipt_id=r.id
            WHERE r.customer_id=? AND d.decision='CONFIRMED' AND date(d.created_at,'+5 hours')<=?""",
            (id, through)).scalar_one()
        receipts = [dict(item) for item in conn.exec_driver_sql("""SELECT r.id,r.method,r.amount,r.reference,r.created_at,
            coalesce(d.decision,'PENDING_VERIFICATION') status,coalesce(d.deposit,0) deposit
            FROM credit_receipts r LEFT JOIN credit_receipt_decisions d ON d.receipt_id=r.id
                AND date(d.created_at,'+5 hours')<=?
            WHERE r.customer_id=? AND date(r.created_at,'+5 hours')<=?
            ORDER BY r.id DESC""", (through, id, through)).mappings()]
        if export:
            stream = io.StringIO()
            writer = csv.writer(stream)
            writer.writerow(["Date", "Type", "Invoice", "Due date", "Amount PKR", "Outstanding PKR"])
            writer.writerow([begin, "Previous balance", "", "", "", money(previous)])
            for e in entries:
                writer.writerow([e["business_date"], e["kind"], e["invoice_reference"], e["due_date"],
                                 money(e["amount"]), money(e["balance"])])
            return Response("\ufeff" + stream.getvalue(), media_type="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="udhaar-{id}.csv"',
                                     "Cache-Control": "private, no-store"})
        return {"customer": {k: profile[k] for k in ("id", "name", "phone", "status")}, "branch": branch.name,
                "previous": previous, "balance": balance, "deposits": deposits, "entries": entries, "receipts": receipts,
                "invoices": [dict(item) for item in invoices if item["remaining"]], "through": through}
