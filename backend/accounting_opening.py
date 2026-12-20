"""Owner-approved opening balances and reconciliation of historical sources."""
from datetime import date
from decimal import Decimal
import json
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from accounting import CHART, FUNDS, account, carrying_paisa, pk_date, post
from api_errors import ApiError
from auth import activity, authorize

OPENING_CODES = {"INVENTORY","SUPPLIER_PAYABLE","CUSTOMER_RECEIVABLES","OWNER_CAPITAL"}


class OpeningBalance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    account_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    amount: Decimal = Field(ge=0,max_digits=24,decimal_places=2)
    effective_date: date
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


def fail(message, status=422, code="invalid_opening"):
    raise ApiError(status,"Opening balance not recorded",code,message)


def branch_funds(db, branch):
    return db.exec_driver_sql("SELECT id,name,method FROM receiving_accounts WHERE branch_id=? ORDER BY id",(branch,)).mappings()


def booked_opening(db, branch, code, through=None):
    limit = through or date.max.isoformat()
    rows = db.exec_driver_sql("""SELECT g.amount,g.business_date,g.entry_id
        FROM general_ledger g LEFT JOIN supplier_adjustments a
          ON g.reference_type='SUPPLIER_ADJUSTMENT' AND g.reference_id=CAST(a.id AS TEXT) AND a.branch_id=g.branch_id
        WHERE g.branch_id=? AND g.code=? AND g.business_date<=?
          AND (g.reference_type='CUTOVER' OR (g.reference_type='SUPPLIER_ADJUSTMENT' AND a.kind='OPENING'))
        ORDER BY g.business_date,g.entry_id""",(branch,code,limit)).all()
    if code=="INVENTORY" and not rows:
        rows = db.exec_driver_sql("""SELECT amount,business_date,entry_id FROM general_ledger
            WHERE branch_id=? AND code='INVENTORY' AND business_date<=? AND reference_type='INVENTORY_OPENING'
            ORDER BY business_date,entry_id""",(branch,limit)).all()
    if not rows:
        return None, [], None
    sign = -1 if code=="SUPPLIER_PAYABLE" else 1
    return sign*sum(int(row.amount) for row in rows), [row.entry_id for row in rows], rows[-1].business_date


def opening_accounts(db, branch, through=None):
    accounts = {code:(CHART[code][0],None) for code in sorted(OPENING_CODES)}
    for funds in branch_funds(db,branch):
        accounts[f"FUNDS:{funds['id']}"] = (funds["name"],funds["method"])
    status = {}
    for code,(name,method) in accounts.items():
        prior = db.exec_driver_sql("""SELECT amount,effective_date,reason,status,journal_id,actor_id
            FROM owner_opening_balances WHERE branch_id=? AND account_code=? AND effective_date<=?""",
            (branch,code,through or date.max.isoformat())).mappings().first()
        estimate, references, estimate_date = booked_opening(db,branch,code,through)
        first_date = db.exec_driver_sql("SELECT min(business_date) FROM general_ledger WHERE branch_id=? AND code=?",
                                       (branch,code)).scalar_one()
        status[code] = {"code":code,"name":name,"method":method,"first_activity":first_date,
                        "estimate":str(estimate) if estimate is not None else None,"estimate_journals":references,"estimate_date":estimate_date,
                        "status":prior["status"] if prior else "ESTIMATED" if estimate is not None else "UNVERIFIED",
                        "approval":dict(prior) if prior else None}
    return list(status.values())


def put_opening(session, branch, actor, body):
    db = session.connection()
    key = str(body.operation_id)
    code = body.account_code
    amount = int(body.amount.scaleb(2))
    effective = body.effective_date.isoformat()
    prior = db.exec_driver_sql("SELECT * FROM owner_opening_balances WHERE operation_id=?",(key,)).mappings().first()
    expected = (branch,actor,code,str(amount),effective,body.reason)
    if prior:
        previous = tuple(prior[field] for field in ("branch_id","actor_id","account_code","amount","effective_date","reason"))
        if previous==expected:
            return {"id":prior["id"],"status":prior["status"],"journal_id":prior["journal_id"]}
        fail("This operation ID already belongs to another opening balance.",409,"operation_conflict")
    if code=="CUSTOMER_RECEIVABLES" and amount:
        fail("Enter verified opening receivables against individual customers in Udhaar.")
    options = {row["code"]:row for row in opening_accounts(db,branch)}
    selected = options.get(code)
    if selected is None:
        fail("Select an eligible account in this branch.",404)
    if selected["approval"]:
        fail("This account already has an approved opening balance.",409,"duplicate_opening")
    if effective>pk_date():
        fail("Use today or an earlier Pakistan business date.")
    estimate, _, original_date = booked_opening(db,branch,code)
    journal = None
    if estimate is not None:
        if effective!=original_date:
            fail(f"Use the date of the existing opening amount ({original_date}).")
        if amount!=estimate:
            fail("The amount differs from the booked opening. Reconcile it with the source records before approval.",409,"opening_difference")
        status = "VERIFIED_EXISTING"
    else:
        if selected["first_activity"] and effective>selected["first_activity"]:
            fail("The opening date must be on or before the first posted day for this account.")
        if code=="INVENTORY" and amount:
            fail("Inventory openings require supporting product quantities and costs. Verify the recorded stock opening.")
        sign = -1 if code in {"SUPPLIER_PAYABLE","OWNER_CAPITAL"} else 1
        journal = post(db,branch,"OWNER_OPENING",code,body.reason,actor,
                       [(code,sign*amount),("OPENING",-sign*amount)],effective)
        status = "RECORDED" if amount else "VERIFIED_ZERO"
    account_id = account(db,branch,code)
    result = db.exec_driver_sql("""INSERT INTO owner_opening_balances
        (branch_id,account_id,account_code,effective_date,amount,reason,status,journal_id,actor_id,operation_id)
        VALUES (?,?,?,?,?,?,?,?,?,?)""",(branch,account_id,code,effective,str(amount),body.reason,status,journal,actor,key)).lastrowid
    activity(session,"ACCOUNT_OPENING_APPROVED",result,branch,
             after={"account":code,"amount_paisa":str(amount),"effective_date":effective,"status":status,"reason":body.reason},operation=key)
    session.commit()
    return {"id":result,"status":status,"journal_id":journal}


def migration_snapshot(db, branch):
    value_rows = db.exec_driver_sql("""SELECT i.id FROM branch_inventory i JOIN inventory_costs c ON c.inventory_id=i.id
        WHERE i.branch_id=?""",(branch,)).all()
    carrying = sum(carrying_paisa(db,row.id) for row in value_rows)
    inventory_ledger = sum(int(row[0]) for row in db.exec_driver_sql(
        "SELECT amount FROM general_ledger WHERE branch_id=? AND code='INVENTORY'",(branch,)))
    journal = db.exec_driver_sql("SELECT reference_type,reference_id,entry_id FROM general_ledger WHERE branch_id=? GROUP BY entry_id",
                                 (branch,)).all()
    linked = {(row.reference_type,row.reference_id):row.entry_id for row in journal}
    counts, review, posted_sources = {}, [], []
    queries = (
        ("SALE_RELEASE", """SELECT s.id,cast(s.id as text) ref,
            CASE WHEN h.sale_id IS NOT NULL AND r.sale_id IS NULL THEN 'HELD' ELSE 'EXPECTED' END status
            FROM sales s LEFT JOIN sale_holds h ON h.sale_id=s.id LEFT JOIN sale_releases r ON r.sale_id=s.id WHERE s.branch_id=?"""),
        ("CUSTOMER_PAYMENT", """SELECT p.id,cast(p.id as text) ref,CASE WHEN coalesce(d.status,p.status) IN ('VERIFIED','RECEIVED')
            THEN 'EXPECTED' ELSE coalesce(d.status,p.status) END status FROM sale_payments p
            LEFT JOIN payment_decisions d ON d.payment_id=p.id WHERE p.branch_id=?"""),
        ("PURCHASE_RECEIPT", "SELECT id,cast(id as text) ref,'EXPECTED' status FROM purchases WHERE branch_id=?"),
        ("SUPPLIER_PAYMENT", """SELECT p.id,cast(p.id as text) ref,
            CASE WHEN p.method='CASH' OR d.decision='VERIFIED' THEN 'EXPECTED' ELSE coalesce(d.decision,'PENDING') END status
            FROM supplier_payments p JOIN purchases s ON s.id=p.purchase_id
            LEFT JOIN supplier_payment_decisions d ON d.payment_id=p.id WHERE s.branch_id=?"""),
        ("PURCHASE_RETURN", """SELECT r.id,cast(r.id as text) ref,'EXPECTED' status FROM purchase_returns r
            JOIN purchase_items i ON i.id=r.item_id JOIN purchases p ON p.id=i.purchase_id WHERE p.branch_id=?"""),
        ("STOCK_ADJUSTMENT", """SELECT id,cast(id as text) ref,'EXPECTED' status FROM stock_movements
            WHERE branch_id=? AND movement_type='STOCK_ADJUSTMENT'"""),
        ("SUPPLIER_ADJUSTMENT", "SELECT id,cast(id as text) ref,'EXPECTED' status FROM supplier_adjustments WHERE branch_id=?"),
    )
    for kind, sql in queries:
        tally = counts[kind] = {"preserved":0,"posted":0,"review":0,"excluded":0}
        for record in db.exec_driver_sql(sql,(branch,)):
            tally["preserved"] += 1
            if (kind,record.ref) in linked:
                tally["posted"] += 1
                posted_sources.append({"type":kind,"id":record.id,"journal_id":linked[(kind,record.ref)]})
            elif record.status=="EXPECTED":
                tally["review"] += 1
                review.append({"type":kind,"id":record.id,
                               "reason":"No individual journal. Review historical or zero-value source before any posting."})
            else:
                tally["excluded"] += 1
                if record.status in {"HELD","PENDING","PENDING_VERIFICATION"}:
                    review.append({"type":kind,"id":record.id,"reason":f"{record.status}. Review in the source module."})
    openings = [dict(row) for row in db.exec_driver_sql("""SELECT code,amount,business_date,entry_id FROM general_ledger
        WHERE branch_id=? AND reference_type='CUTOVER' ORDER BY line""",(branch,)).mappings()]
    movement_counts = dict(db.exec_driver_sql("""SELECT movement_type,count(*) FROM stock_movements
        WHERE branch_id=? GROUP BY movement_type""",(branch,)).all())
    from purchases import balances
    supplier_payable = refunds = 0
    for purchase in db.exec_driver_sql("SELECT * FROM purchases WHERE branch_id=?",(branch,)).mappings():
        outstanding = balances(db,purchase,with_credits=False)[3]
        supplier_payable += max(0,outstanding)
        refunds += max(0,-outstanding)
    supplier_payable += sum(amount for amount, in db.exec_driver_sql(
        "SELECT amount FROM supplier_adjustments WHERE branch_id=?",(branch,)))
    deposits = sum(amount for amount, in db.exec_driver_sql("""SELECT p.amount FROM sale_payments p
        JOIN sale_holds h ON h.sale_id=p.sale_id LEFT JOIN sale_releases r ON r.sale_id=h.sale_id
        LEFT JOIN payment_decisions d ON d.payment_id=p.id
        WHERE p.branch_id=? AND r.sale_id IS NULL AND coalesce(d.status,p.status) IN ('VERIFIED','RECEIVED')""",(branch,)))
    comparisons = []
    for code, operational in (("INVENTORY",carrying),("SUPPLIER_PAYABLE",-supplier_payable),
                              ("SUPPLIER_CREDIT",refunds),("CUSTOMER_DEPOSITS",-deposits)):
        posted = sum(int(amount) for amount, in db.exec_driver_sql(
            "SELECT amount FROM general_ledger WHERE branch_id=? AND code=?",(branch,code)))
        comparisons.append({"account":code,"operational":str(operational),"ledger":str(posted),
                            "difference":str(operational-posted)})
    return {"inventory_carrying":str(carrying),"inventory_ledger":str(inventory_ledger),
            "inventory_difference":str(carrying-inventory_ledger),"inventory_rows":len(value_rows),
            "preserved_stock_movements":movement_counts,"source_counts":counts,"review":review,
            "cutover_journal":openings,"existing_journals":len(journal),"new_transaction_journals":0,
            "posted_sources":posted_sources,"comparisons":comparisons}


def register_opening_routes(app, branch_scope, require_schema):
    @app.get("/accounting/opening-balances")
    def openings(branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"accounting")
        return {"branch":branch.name,"today":pk_date(),"accounts":opening_accounts(db.connection(),branch.id)}

    @app.post("/accounting/opening-balances")
    def approve(body:OpeningBalance, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db,"accounting")
        return put_opening(db,branch.id,actor["id"],body)

    @app.get("/accounting/reconciliation")
    def reconciliation(branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"accounting")
        connection = db.connection()
        report = connection.exec_driver_sql(
            "SELECT captured_at,report FROM accounting_migration_reconciliation WHERE branch_id=?",(branch.id,)).first()
        opening = opening_accounts(connection,branch.id)
        configured = {account["method"] for account in opening}
        return {"branch":branch.name,"captured_at":report.captured_at if report else None,
                "migration":json.loads(report.report) if report else None,"opening_accounts":opening,
                "funds_methods_without_accounts":[method for method in FUNDS if method not in configured]}
