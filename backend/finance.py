"""Branch funds operations. References record evidence checked outside the application."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from accounting import account_balances, carrying_paisa, post
from api_errors import ApiError
from auth import authorize
from inventory_costing import remove_cost
from purchases import balances, cents, invoice, movement, perform, quantity_scaled, row, stock

Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Reference = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Amount = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    reason: Reason


class FundsAmount(Operation):
    amount: Amount
    reference: Reference = ""


class Transfer(FundsAmount):
    source_account: int = Field(gt=0)
    destination_account: int = Field(gt=0)


class Equity(FundsAmount):
    account_id: int = Field(gt=0)


class InventoryWithdrawal(Operation):
    product_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0,max_digits=12,decimal_places=3)
    unit: str = Field(min_length=1,max_length=30)


class CustomerRefund(FundsAmount):
    payment_id: int = Field(gt=0)


class SupplierRefund(FundsAmount):
    source_purchase: int = Field(gt=0)
    destination_account: int = Field(gt=0)


class SupplierCredit(Operation):
    amount: Amount
    source_purchase: int = Field(gt=0)
    destination_purchase: int = Field(gt=0)


class Decision(Operation):
    status: Literal["PENDING_VERIFICATION","CONFIRMED","REJECTED"]
    reference: Reference = ""
    checked: bool = False


class BalanceCheck(Operation):
    amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    account_id: int = Field(gt=0)
    reference: Reference = ""


def fail(message, status=422, code="finance_invalid"):
    raise ApiError(status,"Funds operation refused",code,message)


def funds(db, branch, account_id, *, active=True):
    item = row(db,"SELECT * FROM receiving_accounts WHERE id=? AND branch_id=? AND (active=1 OR ?)",
               (account_id,branch,not active))
    if not item:
        fail("Choose an available funds account in this branch.",404)
    return item


def funds_code(account_id):
    return f"FUNDS:{account_id}"


def ensure_funds(db, branch, account_id, amount):
    available = sum(int(r[0]) for r in db.exec_driver_sql(
        "SELECT amount FROM general_ledger WHERE branch_id=? AND code=?",(branch,funds_code(account_id))))
    if available < amount:
        fail("The recorded ledger balance is too low. Reconcile the opening or current funds first.",409,"insufficient_funds")


def create_event(db, branch, actor, kind, amount, reason, status, **values):
    columns = ("source_account","destination_account","customer_payment","source_purchase",
               "destination_purchase","original_event","stock_movement","reference")
    return db.exec_driver_sql("""INSERT INTO finance_events
        (branch_id,actor_id,kind,amount,reason,initial_status,source_account,destination_account,customer_payment,
         source_purchase,destination_purchase,original_event,stock_movement,reference)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (branch,actor,kind,amount,reason,status,*(values.get(column) for column in columns))).lastrowid


def evidence(db, branch, event_id, reference, direction, account_id):
    if not reference:
        return
    key = " ".join(reference.casefold().split())
    # Incoming and outgoing registries have different meanings. Keep one reference per account and direction.
    if row(db,"SELECT event_id FROM finance_references WHERE branch_id=? AND account_id=? AND direction=? AND reference_key=?",
           (branch,account_id,direction,key)):
        fail("This transaction reference was already recorded for this account and direction.",409,"duplicate_reference")
    if direction=="OUT" and row(db,"SELECT expense_id FROM expense_payment_references WHERE account_id=? AND reference_key=?",(account_id,key)):
        fail("This reference belongs to an expense payment.",409,"duplicate_reference")
    if direction=="OUT" and row(db,"SELECT id FROM payroll_disbursements WHERE account_id=? AND reference=?",(account_id,key)):
        fail("This reference belongs to a payroll payment.",409,"duplicate_reference")
    table = "sale_payments" if direction=="IN" else "supplier_payments"
    if row(db,f"SELECT id FROM {table} WHERE account_id=? AND reference_key=?",(account_id,key)):
        fail("This reference belongs to an existing customer or supplier payment.",409,"duplicate_reference")
    if direction=="IN" and row(db,"SELECT 1 FROM credit_receipts WHERE account_id=? AND reference_key=?",(account_id,key)):
        fail("This reference belongs to an Udhaar receipt.",409,"duplicate_reference")
    if direction=="OUT" and row(db,"SELECT 1 FROM credit_entries WHERE kind='REFUND' AND reference=?",(f"{account_id}:{key}",)):
        fail("This reference belongs to an Udhaar refund.",409,"duplicate_reference")
    db.exec_driver_sql("INSERT INTO finance_references VALUES (?,?,?,?,?)",(branch,account_id,direction,key,event_id))


def customer_payment(db, branch, payment_id):
    result = row(db,"""SELECT p.*,s.invoice_number,coalesce(d.status,p.status) effective_status,
        EXISTS(SELECT 1 FROM sale_holds h LEFT JOIN sale_releases r ON r.sale_id=h.sale_id
               WHERE h.sale_id=p.sale_id AND r.sale_id IS NULL) held
        FROM sale_payments p JOIN sales s ON s.id=p.sale_id
        LEFT JOIN payment_decisions d ON d.payment_id=p.id WHERE p.id=? AND p.branch_id=?""",(payment_id,branch))
    if not result:
        fail("This payment is unavailable at the active branch.",404)
    return result


def refund_reserved(db, payment_id):
    return db.exec_driver_sql("""SELECT coalesce(sum(amount),0) FROM finance_status
        WHERE customer_payment=? AND status IN ('REQUESTED','PENDING_VERIFICATION','CONFIRMED')""",(payment_id,)).scalar_one()


def supplier_available(db, purchase):
    pending = db.exec_driver_sql("""SELECT coalesce(sum(amount),0) FROM finance_status WHERE source_purchase=?
        AND kind='SUPPLIER_REFUND' AND status IN ('REQUESTED','PENDING_VERIFICATION')""",(purchase["id"],)).scalar_one()
    return max(0,-balances(db,purchase)[3]-pending)


def event_at(db, branch, event_id):
    event = row(db,"SELECT * FROM finance_status WHERE branch_id=? AND id=?",(branch,event_id))
    if not event:
        fail("This financial record is unavailable at the active branch.",404)
    return event


def settle(db, branch, actor, event, reason):
    kind, amount = event["kind"],event["amount"]
    source, destination = event["source_account"],event["destination_account"]
    if kind=="TRANSFER":
        entries = [(funds_code(destination),amount),("FUNDS_CLEARING",-amount)]
    elif kind=="CAPITAL":
        entries = [(funds_code(destination),amount),("OWNER_CAPITAL",-amount)]
    elif kind=="WITHDRAWAL":
        ensure_funds(db,branch,source,amount)
        entries = [("OWNER_WITHDRAWALS",amount),(funds_code(source),-amount)]
    elif kind=="CUSTOMER_REFUND":
        payment = customer_payment(db,branch,event["customer_payment"])
        if payment["effective_status"] not in {"VERIFIED","RECEIVED"} or refund_reserved(db,payment["id"])>payment["amount"]:
            fail("The payment cannot support this refund.",409)
        ensure_funds(db,branch,source,amount)
        entries = [("CUSTOMER_DEPOSITS" if payment["held"] else "SALES_REFUNDS",amount),(funds_code(source),-amount)]
    elif kind=="SUPPLIER_REFUND":
        purchase = invoice(db,branch,event["source_purchase"])
        if balances(db,purchase)[3]+amount>0:
            fail("The original supplier credit is no longer available.",409)
        entries = [(funds_code(destination),amount),("SUPPLIER_CREDIT",-amount)]
    else:
        raise ValueError("Unrecognized settlement")
    post(db,branch,"FINANCE_"+kind,event["id"],reason,actor,entries)


def register_finance_routes(app, branch_scope, require_schema):
    def operation(session, branch, body, kind, target, write):
        actor = authorize(session,"funds_management")
        return perform(session,branch.id,actor["id"],"FINANCE_"+kind,body,target,
                       lambda conn,key: write(conn,actor["id"],key))

    @app.get("/funds")
    def overview(before_id:int=9223372036854775807, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"funds_management")
        conn = db.connection()
        by_account = account_balances(conn,branch.id,date.min.isoformat(),"9999-12-31")
        accounts = []
        for item in conn.exec_driver_sql("""SELECT r.id,r.name,r.method,r.active,a.id ledger_account,
            (SELECT o.status FROM owner_opening_balances o WHERE o.account_id=a.id) opening_status
            FROM receiving_accounts r LEFT JOIN ledger_accounts a ON a.branch_id=r.branch_id AND a.code='FUNDS:'||r.id
            WHERE r.branch_id=? ORDER BY r.name""",(branch.id,)).mappings():
            verified = row(conn,"""SELECT amount,reason,reference,created_at,actor_id FROM finance_events
                WHERE branch_id=? AND destination_account=? AND kind='BALANCE_CHECK' ORDER BY id DESC LIMIT 1""",(branch.id,item["id"]))
            accounts.append({**item,"ledger_balance":str(by_account.get(item["ledger_account"],0)),
                             "verified_balance":{**verified,"amount":str(verified["amount"])} if verified else None})
        events = conn.exec_driver_sql("""SELECT f.*,e.full_name employee FROM finance_status f JOIN employees e ON e.id=f.actor_id
            WHERE f.branch_id=? AND f.id<? ORDER BY f.id DESC LIMIT 51""",(branch.id,before_id)).mappings().all()
        history = []
        for event in events[:50]:
            decisions = conn.exec_driver_sql("""SELECT d.*,e.full_name employee FROM finance_decisions d
                JOIN employees e ON e.id=d.actor_id WHERE d.event_id=? ORDER BY d.id""",(event["id"],)).mappings()
            reversed_by = conn.exec_driver_sql("SELECT id FROM finance_events WHERE original_event=?",(event["id"],)).scalar()
            history.append({**event,"amount":str(event["amount"]),"decisions":[dict(d) for d in decisions],"reversed_by":reversed_by})
        clearing_id = conn.exec_driver_sql("SELECT id FROM ledger_accounts WHERE branch_id=? AND code='FUNDS_CLEARING'",(branch.id,)).scalar()
        return {"branch":branch.name,"accounts":accounts,"events":history,"funds_in_transit":str(by_account.get(clearing_id,0)),
                "next_before_id":events[49]["id"] if len(events)>50 else None}

    @app.get("/funds/accounts/{account_id}/history")
    def account_history(account_id:int, before_id:int=9223372036854775807, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"funds_management")
        conn = db.connection()
        funds(conn,branch.id,account_id,active=False)
        lines = conn.exec_driver_sql("""SELECT g.entry_id,g.reference_type,g.reference_id,g.business_date,g.description,g.amount,g.actor_id,
            e.created_at FROM general_ledger g JOIN journal_entries e ON e.id=g.entry_id
            WHERE g.branch_id=? AND g.code=? AND g.entry_id<? ORDER BY g.entry_id DESC LIMIT 51""",
            (branch.id,funds_code(account_id),before_id)).mappings().all()
        return {"records":[dict(line) for line in lines[:50]],"next_before_id":lines[49]["entry_id"] if len(lines)>50 else None}

    @app.get("/funds/refund-sources")
    def refund_sources(invoice_number:str="", branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"funds_management")
        conn = db.connection()
        sources = conn.exec_driver_sql("""SELECT p.id,p.amount,p.method,p.account_id,s.invoice_number FROM sale_payments p
            JOIN sales s ON s.id=p.sale_id LEFT JOIN payment_decisions d ON d.payment_id=p.id
            WHERE p.branch_id=? AND p.account_id IS NOT NULL AND coalesce(d.status,p.status) IN ('VERIFIED','RECEIVED')
            AND instr(upper(s.invoice_number),upper(?))>0 ORDER BY p.id DESC LIMIT 100""",(branch.id,invoice_number)).mappings()
        records = []
        for item in sources:
            remaining = item["amount"]-refund_reserved(conn,item["id"])
            if remaining:
                records.append({**item,"amount":str(item["amount"]),"available":str(remaining)})
        return records

    @app.post("/funds/balance-checks")
    def balance_check(body:BalanceCheck, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            funds(conn,branch.id,body.account_id,active=False)
            return create_event(conn,branch.id,actor,"BALANCE_CHECK",cents(body.amount),body.reason,"CONFIRMED",
                                destination_account=body.account_id,reference=body.reference)
        return operation(db,branch,body,"BALANCE_CHECK",None,write)

    @app.post("/funds/transfers")
    def transfer(body:Transfer, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            a = funds(conn,branch.id,body.source_account)
            b = funds(conn,branch.id,body.destination_account)
            if a["id"]==b["id"] or not body.reference:
                fail("Choose different accounts and enter a transfer reference.")
            amount = cents(body.amount)
            ensure_funds(conn,branch.id,a["id"],amount)
            event = create_event(conn,branch.id,actor,"TRANSFER",amount,body.reason,"PENDING_VERIFICATION",
                                 source_account=a["id"],destination_account=b["id"],reference=body.reference)
            evidence(conn,branch.id,event,body.reference,"OUT",a["id"])
            evidence(conn,branch.id,event,body.reference,"IN",b["id"])
            post(conn,branch.id,"TRANSFER_DISPATCH",event,body.reason,actor,
                 [("FUNDS_CLEARING",amount),(funds_code(a["id"]),-amount)])
            return event
        return operation(db,branch,body,"TRANSFER",None,write)

    @app.post("/funds/equity/{action}")
    def equity(action:Literal["CAPITAL","WITHDRAWAL"], body:Equity, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            item = funds(conn,branch.id,body.account_id)
            digital = item["method"]!="CASH"
            if digital and not body.reference:
                fail("Enter the digital transaction reference.")
            event_id = create_event(conn,branch.id,actor,action,cents(body.amount),body.reason,
                                    "PENDING_VERIFICATION" if digital else "CONFIRMED",
                                    **{"destination_account" if action=="CAPITAL" else "source_account":item["id"]},
                                    reference=body.reference)
            evidence(conn,branch.id,event_id,body.reference,"IN" if action=="CAPITAL" else "OUT",item["id"])
            if not digital:
                settle(conn,branch.id,actor,event_at(conn,branch.id,event_id),body.reason)
            return event_id
        return operation(db,branch,body,action,None,write)

    @app.post("/funds/inventory-withdrawals")
    def inventory_withdrawal(body:InventoryWithdrawal, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            item = stock(conn,branch.id,body.product_id)
            quantity = quantity_scaled(body.quantity,body.unit,item["unit"])
            before = item["stock_quantity"]
            if quantity>before:
                fail("Withdrawal exceeds available stock.",409)
            prior_cost = carrying_paisa(conn,item["id"])
            remove_cost(conn,item["id"],before,quantity,item["purchase_price"])
            amount = prior_cost-carrying_paisa(conn,item["id"])
            movement(conn,item,-quantity,"STOCK_ADJUSTMENT",body.reason,"OWNER_PERSONAL_USE",actor,key)
            movement_id = conn.exec_driver_sql("SELECT id FROM stock_movements WHERE operation_id=?",(key,)).scalar_one()
            event = create_event(conn,branch.id,actor,"INVENTORY_WITHDRAWAL",amount,body.reason,"CONFIRMED",stock_movement=movement_id)
            post(conn,branch.id,"OWNER_INVENTORY_WITHDRAWAL",event,body.reason,actor,
                 [("OWNER_WITHDRAWALS",amount),("INVENTORY",-amount)])
            return event
        return operation(db,branch,body,"INVENTORY_WITHDRAWAL",None,write)

    @app.post("/funds/customer-refunds")
    def refund(body:CustomerRefund, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            payment = customer_payment(conn,branch.id,body.payment_id)
            amount = cents(body.amount)
            if payment["effective_status"] not in {"VERIFIED","RECEIVED"} or amount+refund_reserved(conn,payment["id"])>payment["amount"]:
                fail("The confirmed payment has insufficient unreserved value for this refund.",409)
            if payment["account_id"] is None:
                fail("This legacy payment has no identifiable funds account. Resolve it through a documented review.",409)
            funds(conn,branch.id,payment["account_id"],active=False)
            return create_event(conn,branch.id,actor,"CUSTOMER_REFUND",amount,body.reason,"REQUESTED",
                                source_account=payment["account_id"],customer_payment=payment["id"],reference=body.reference)
        return operation(db,branch,body,"CUSTOMER_REFUND",None,write)

    @app.post("/funds/supplier-refunds")
    def supplier_refund(body:SupplierRefund, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            purchase = invoice(conn,branch.id,body.source_purchase)
            target = funds(conn,branch.id,body.destination_account)
            amount = cents(body.amount)
            if amount>supplier_available(conn,purchase):
                fail("This purchase has insufficient unused supplier credit.",409)
            if target["method"]!="CASH" and not body.reference:
                fail("Enter the supplier transfer reference.")
            event = create_event(conn,branch.id,actor,"SUPPLIER_REFUND",amount,body.reason,"PENDING_VERIFICATION",
                                 destination_account=target["id"],source_purchase=purchase["id"],reference=body.reference)
            evidence(conn,branch.id,event,body.reference,"IN",target["id"])
            return event
        return operation(db,branch,body,"SUPPLIER_REFUND",None,write)

    @app.post("/funds/supplier-credits")
    def supplier_credit(body:SupplierCredit, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            source = invoice(conn,branch.id,body.source_purchase)
            target = invoice(conn,branch.id,body.destination_purchase)
            if source["id"]==target["id"] or source["supplier_id"]!=target["supplier_id"]:
                fail("Choose two different purchases from the same supplier and branch.")
            amount = cents(body.amount)
            _,_,pending,due = balances(conn,target)
            if amount>supplier_available(conn,source) or amount>due-pending:
                fail("Credit exceeds available supplier credit or unpaid invoice balance.",409)
            event = create_event(conn,branch.id,actor,"SUPPLIER_CREDIT",amount,body.reason,"CONFIRMED",
                                 source_purchase=source["id"],destination_purchase=target["id"])
            post(conn,branch.id,"SUPPLIER_CREDIT_APPLIED",event,body.reason,actor,
                 [("SUPPLIER_PAYABLE",amount),("SUPPLIER_CREDIT",-amount)])
            return event
        return operation(db,branch,body,"SUPPLIER_CREDIT",None,write)

    @app.post("/funds/events/{event_id}/decision")
    def decide(event_id:int, body:Decision, branch=Depends(branch_scope), db=Depends(require_schema)):
        employee = authorize(db,"funds_management")
        def write(conn,actor,key):
            event = event_at(conn,branch.id,event_id)
            old,new = event["status"],body.status
            transitions = {"REQUESTED":{"PENDING_VERIFICATION","REJECTED"},"PENDING_VERIFICATION":{"CONFIRMED","REJECTED"}}
            if new not in transitions.get(old,set()):
                fail("This status change is unavailable.",409)
            if new=="CONFIRMED" or (new=="REJECTED" and old=="PENDING_VERIFICATION"):
                if not body.checked:
                    fail("Confirm that you checked the physical funds or provider records.")
                if employee["role"]!="OWNER" and event["actor_id"]==actor:
                    fail("Another authorized employee must verify this operation.",403)
            if new=="PENDING_VERIFICATION":
                account_id = event["source_account"]
                original_account = funds(conn,branch.id,account_id,active=False)
                ref = body.reference or event["reference"]
                if original_account["method"]!="CASH" and not ref:
                    fail("Enter the outgoing refund transaction reference.")
                evidence(conn,branch.id,event_id,ref,"OUT",account_id)
            if new=="CONFIRMED":
                settle(conn,branch.id,actor,event,body.reason)
            if new=="REJECTED" and event["kind"]=="TRANSFER":
                amount = event["amount"]
                post(conn,branch.id,"TRANSFER_RETURN",event_id,body.reason,actor,
                     [(funds_code(event["source_account"]),amount),("FUNDS_CLEARING",-amount)])
            return conn.exec_driver_sql("""INSERT INTO finance_decisions(event_id,actor_id,status,reference,reason)
                VALUES (?,?,?,?,?)""",(event_id,actor,new,body.reference or None,body.reason)).lastrowid
        return operation(db,branch,body,"DECISION",event_id,write)

    @app.post("/funds/events/{event_id}/reverse")
    def reverse(event_id:int, body:Decision, branch=Depends(branch_scope), db=Depends(require_schema)):
        employee = authorize(db,"funds_management")
        def write(conn,actor,key):
            event = event_at(conn,branch.id,event_id)
            if event["status"]!="CONFIRMED" or event["kind"] not in {"TRANSFER","CAPITAL","WITHDRAWAL","SUPPLIER_CREDIT"}:
                fail("Reverse this transaction only through its own operational workflow.",409)
            if body.status!="CONFIRMED" or not body.checked:
                fail("Confirm verified evidence for this reversal.")
            if row(conn,"SELECT id FROM finance_events WHERE original_event=?",(event_id,)):
                fail("This record already has a reversal.",409,"already_reversed")
            if employee["role"]!="OWNER" and event["actor_id"]==actor:
                fail("Another authorized employee must verify this reversal.",403)
            if event["kind"]=="SUPPLIER_CREDIT":
                target = invoice(conn,branch.id,event["destination_purchase"])
                if balances(conn,target)[3]<0:
                    fail("Resolve the receiving purchase's refund balance before reversing its applied credit.",409)
                amount = event["amount"]
                new_id = create_event(conn,branch.id,actor,"REVERSAL",amount,body.reason,"CONFIRMED",
                                      source_purchase=event["source_purchase"],destination_purchase=target["id"],
                                      original_event=event_id,reference=body.reference)
                post(conn,branch.id,"FINANCE_REVERSAL",new_id,body.reason,actor,
                     [("SUPPLIER_CREDIT",amount),("SUPPLIER_PAYABLE",-amount)])
                return new_id
            amount = event["amount"]
            source,destination = event["source_account"],event["destination_account"]
            source_item = funds(conn,branch.id,source,active=False) if source else None
            destination_item = funds(conn,branch.id,destination,active=False) if destination else None
            if any(item and item["method"]!="CASH" for item in (source_item,destination_item)) and not body.reference:
                fail("Enter the verified reversal or recovery reference.")
            if destination:
                ensure_funds(conn,branch.id,destination,amount)
            new_id = create_event(conn,branch.id,actor,"REVERSAL",amount,body.reason,"CONFIRMED",
                                  source_account=destination,destination_account=source,original_event=event_id,reference=body.reference)
            if destination:
                evidence(conn,branch.id,new_id,body.reference,"OUT",destination)
            if source:
                evidence(conn,branch.id,new_id,body.reference,"IN",source)
            lines = {
                "TRANSFER":[(funds_code(source),amount),(funds_code(destination),-amount)],
                "CAPITAL":[("OWNER_CAPITAL",amount),(funds_code(destination),-amount)],
                "WITHDRAWAL":[(funds_code(source),amount),("OWNER_WITHDRAWALS",-amount)],
            }
            post(conn,branch.id,"FINANCE_REVERSAL",new_id,body.reason,actor,lines[event["kind"]])
            return new_id
        return operation(db,branch,body,"REVERSAL",event_id,write)
