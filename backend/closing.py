"""Pakistan business-day drawer counts and statement reconciliation."""
from datetime import date
from decimal import Decimal
import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from accounting import pk_date, post
from api_errors import ApiError
from auth import account_branches, activity, authorize, permissions
from expenses import checked_receipt
from finance import funds, funds_code
from financial_reports import build_report
from purchases import perform, row

Text = Annotated[str, StringConstraints(strip_whitespace=True,min_length=1,max_length=300)]
Money = Annotated[Decimal, Field(ge=0,max_digits=12,decimal_places=2)]
DENOMINATIONS = {str(value) for value in (1,2,5,10,20,50,75,100,500,1000,5000)}
MOVEMENTS = {
    "CUSTOMER_PAYMENT":"customer_receipts","FINANCE_SUPPLIER_REFUND":"supplier_refunds",
    "UDHAAR_RECEIPT":"customer_receipts","UDHAAR_REFUND":"customer_refunds",
    "FINANCE_CAPITAL":"owner_capital","EXPENSE_CASH":"cash_expenses",
    "SUPPLIER_PAYMENT":"supplier_payments","FINANCE_CUSTOMER_REFUND":"customer_refunds",
    "FINANCE_WITHDRAWAL":"owner_withdrawals","TRANSFER_DISPATCH":"transfers",
    "FINANCE_TRANSFER":"transfers","TRANSFER_RETURN":"transfers",
    "BRANCH_TRANSFER_DISPATCH":"transfers","BRANCH_TRANSFER_RECEIVE":"transfers","BRANCH_TRANSFER_RETURN":"transfers",
}


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    reason: Text


class Opening(Operation):
    account_id: int
    day: date
    employee_id: int | None = None
    actual: Money | None = None
    verified: bool


class Count(Operation):
    actual: Money | None = None
    denominations: dict[str,Annotated[int,Field(strict=True)]] | None = None
    difference_reason: str = Field(default="",max_length=300)
    evidence: str = Field(default="",max_length=300)


class Action(Operation):
    state: Literal["UNDER_REVIEW","APPROVED","REOPENED"]


class Resolution(Operation):
    classification: Literal["NO_POST","POST_VARIANCE"]
    evidence: Text


class Statement(Operation):
    account_id: int
    day: date
    actual: Money
    reference: Text
    checked: bool
    attachment: str | None = Field(default=None,max_length=5592408)


class Assignment(BaseModel):
    employee_id: int
    assigned: bool


def fail(message, status=422, code="closing_invalid"):
    raise ApiError(status,"Closing operation refused",code,message)


def payment_amount(value):
    return int(value.scaleb(2))


def valid_day(day):
    if str(day)>pk_date():
        fail("Select today or an earlier Pakistan business date.")
    return day.isoformat()


def authorize_closing(db):
    actor = authorize(db,"browse")
    grants = permissions(actor)
    if not grants & {"closing_submit","closing_review"}:
        authorize(db,"closing_review")
    return actor,grants


def assigned(db, account_id, employee_id):
    return bool(row(db,"SELECT 1 FROM closing_assignments WHERE account_id=? AND employee_id=?",(account_id,employee_id)))


def can_submit(conn,actor,session):
    return actor["role"]=="OWNER" or (actor["id"]==session["employee_id"] and assigned(conn,session["account_id"],actor["id"]))


def closing_at(db, branch, id):
    result = row(db,"SELECT * FROM closing_current WHERE branch_id=? AND id=?",(branch,id))
    if not result:
        fail("Closing unavailable for this branch.",404)
    return result


def previous_balance(db, account, day):
    item = row(db,"""SELECT s.day,c.actual,c.last_entry FROM closing_current s JOIN closing_events e
        ON e.id=(SELECT max(id) FROM closing_events WHERE session_id=s.id)
        JOIN closing_counts c ON c.id=e.snapshot_id
        WHERE s.account_id=? AND s.day<? AND s.state='APPROVED' ORDER BY s.day DESC LIMIT 1""",(account["id"],day))
    if item and not row(db,"""SELECT 1 FROM general_ledger WHERE branch_id=? AND code=? AND entry_id>?
        AND business_date<=? AND reference_type NOT IN ('CLOSING_VARIANCE','OWNER_OPENING','CUTOVER')""",
        (account["branch_id"],funds_code(account["id"]),item["last_entry"],day)):
        return item["actual"]
    return None


def lines(db, branch, account, day):
    return db.exec_driver_sql("""SELECT g.entry_id,g.amount,g.reference_type,g.reference_id,g.description,e.created_at
        FROM general_ledger g JOIN journal_entries e ON e.id=g.entry_id
        WHERE g.branch_id=? AND g.code=? AND g.business_date=? ORDER BY g.entry_id""",
        (branch,funds_code(account),day)).mappings()


def movement_group(db, line):
    kind = line["reference_type"]
    if kind=="PAYROLL_DISBURSEMENT":
        return "salary_advances" if row(db,"SELECT 1 FROM payroll_disbursements WHERE id=? AND run_id IS NULL",(line["reference_id"],)) else "salary_payments"
    if kind=="EXPENSE_EVENT":
        return "cash_expenses"
    return MOVEMENTS.get(kind,"other_movements")


def tally(db, session):
    result = {"in":"0","out":"0","groups":{}, "lines":[]}
    incoming = outgoing = 0
    watermark = session["anchor"]
    for item in lines(db,session["branch_id"],session["account_id"],session["day"]):
        if item["entry_id"]<=session["anchor"] or item["reference_type"] in {"CLOSING_VARIANCE","OWNER_OPENING","CUTOVER"}:
            continue
        amount = int(item["amount"])
        incoming += max(0,amount)
        outgoing += max(0,-amount)
        group = movement_group(db,item)
        result["groups"][group] = str(int(result["groups"].get(group,"0"))+amount)
        result["lines"].append(dict(item))
        watermark = max(watermark,item["entry_id"])
    result.update({"in":str(incoming),"out":str(outgoing)})
    return session["opening"]+incoming-outgoing,watermark,result


def snapshot(db,session):
    return row(db,"SELECT * FROM closing_counts WHERE session_id=? ORDER BY id DESC LIMIT 1",(session,))


def cash_count(body):
    if body.denominations is None:
        if body.actual is None:
            fail("Enter the counted cash, including an explicit zero where applicable.")
        return payment_amount(body.actual)
    if body.actual is not None or not body.denominations or body.denominations.keys()-DENOMINATIONS:
        fail("Enter an amount or use the allowed denominations.")
    if any(count<0 or count>1_000_000 for count in body.denominations.values()):
        fail("Enter whole, nonnegative denomination counts.")
    total = sum(int(face)*100*count for face,count in body.denominations.items())
    if total>999_999_999_999:
        fail("Denomination total is outside the supported range.")
    return total


def digital_values(db, account, day):
    code = funds_code(account["id"])
    opening = sum(int(amount) for amount, in db.exec_driver_sql("""SELECT amount FROM general_ledger WHERE branch_id=? AND code=?
        AND (business_date<? OR (business_date=? AND reference_type IN ('OWNER_OPENING','CUTOVER')))""",
        (account["branch_id"],code,day,day)))
    opening_known = row(db,"SELECT 1 FROM owner_opening_balances WHERE branch_id=? AND account_code=? AND effective_date<=?",
                        (account["branch_id"],code,day))
    incoming = outgoing = watermark = 0
    for item in lines(db,account["branch_id"],account["id"],day):
        value = int(item["amount"])
        watermark = max(watermark,item["entry_id"])
        if item["reference_type"] not in {"OWNER_OPENING","CUTOVER"}:
            incoming += max(0,value)
            outgoing += max(0,-value)
    statement = row(db,"""SELECT id,reference,actual,expected,last_entry,reason,actor_id,created_at,
        attachment IS NOT NULL has_attachment FROM closing_statements WHERE account_id=? AND day=? ORDER BY id DESC LIMIT 1""",
        (account["id"],day))
    expected = opening+incoming-outgoing
    stale = bool(statement and (statement["last_entry"]!=watermark or int(statement["expected"])!=expected))
    return {"account_id":account["id"],"name":account["name"],"method":account["method"],"opening":str(opening),
            "opening_verified":bool(opening_known),"incoming":str(incoming),"outgoing":str(outgoing),"expected":str(expected),
            "observation":dict(statement) if statement else None,"difference":str(statement["actual"]-expected) if statement else None,
            "status":"STALE" if stale else "UNVERIFIED" if not statement else "MATCHED" if statement["actual"]==expected else "DISCREPANCY",
            "last_entry":watermark}


def account_rows(db,branch):
    return [dict(item) for item in db.exec_driver_sql("SELECT * FROM receiving_accounts WHERE branch_id=? ORDER BY name",(branch,)).mappings()]


def session_view(db,session,reviewer):
    expected,last,movements = tally(db,session)
    counts = db.exec_driver_sql("""SELECT c.*,r.classification,r.reason resolution_reason,r.evidence resolution_evidence,r.journal_id
        FROM closing_counts c LEFT JOIN closing_resolutions r ON r.count_id=c.id WHERE c.session_id=? ORDER BY c.id DESC""",
        (session["id"],)).mappings().all()
    current = counts[0] if counts else None
    # Do not reveal expected figures while a worker can enter a blind count.
    visible = reviewer or session["state"] in {"SUBMITTED","UNDER_REVIEW","APPROVED"}
    histories = []
    for item in counts:
        if visible:
            histories.append({**item,"denominations":json.loads(item["denominations"]),"movements":json.loads(item["movements"])})
        else:
            histories.append({"id":item["id"],"actual":item["actual"],"created_at":item["created_at"]})
    book_opening = None
    if reviewer:
        book_opening = sum(int(amount) for amount, in db.exec_driver_sql("""SELECT amount FROM general_ledger
            WHERE branch_id=? AND code=? AND (business_date<? OR (business_date=? AND
                (entry_id<=? OR reference_type IN ('OWNER_OPENING','CUTOVER'))))""",
            (session["branch_id"],funds_code(session["account_id"]),session["day"],session["day"],session["anchor"])))
    return {**session,"expected":str(expected) if visible else None,"movements":movements if visible else None,
            "ledger_opening":str(book_opening) if book_opening is not None else None,
            "opening_difference":str(session["opening"]-book_opening) if book_opening is not None else None,
            "late":bool(current and (current["last_entry"]!=last or int(current["expected"])!=expected)),
            "counts":histories,"events":[dict(e) for e in db.exec_driver_sql(
                "SELECT e.*,u.full_name employee FROM closing_events e JOIN employees u ON u.id=e.actor_id WHERE session_id=? ORDER BY id",
                (session["id"],)).mappings()]}


def report_for(db,branch,day):
    report = build_report(db,[branch],"overview",day,day,pk_date(),False)["summary"]
    salary = supplier = owner = 0
    for item in db.exec_driver_sql("""SELECT reference_type,code,amount FROM general_ledger
        WHERE branch_id=? AND business_date=? AND reference_type IN ('PAYROLL_DISBURSEMENT','SUPPLIER_PAYMENT','FINANCE_WITHDRAWAL')""",
        (branch["id"],day)).mappings():
        if item["reference_type"]=="PAYROLL_DISBURSEMENT" and item["code"]=="OUTSTANDING_SALARIES":
            salary += int(item["amount"])
        if item["reference_type"]=="SUPPLIER_PAYMENT" and item["code"]=="SUPPLIER_PAYABLE":
            supplier += int(item["amount"])
        if item["reference_type"]=="FINANCE_WITHDRAWAL" and item["code"]=="OWNER_WITHDRAWALS":
            owner += int(item["amount"])
    pending_outgoing = 0
    for statement in (
        """SELECT p.amount FROM supplier_payments p JOIN purchases s ON s.id=p.purchase_id
            LEFT JOIN supplier_payment_decisions d ON d.payment_id=p.id AND date(d.created_at,'+5 hours')<=?
            WHERE s.branch_id=? AND date(p.created_at,'+5 hours')<=? AND p.method!='CASH' AND d.payment_id IS NULL""",
        """SELECT p.amount FROM payroll_disbursements p LEFT JOIN payroll_payment_decisions d
            ON d.payment_id=p.id AND date(d.created_at,'+5 hours')<=?
            WHERE p.branch_id=? AND date(p.created_at,'+5 hours')<=? AND p.status='PENDING' AND d.payment_id IS NULL""",
    ):
        pending_outgoing += sum(value for value, in db.exec_driver_sql(statement,(day,branch["id"],day)))
    for item in db.exec_driver_sql("""SELECT e.id,e.amount,e.initial_payment,
        (SELECT action FROM expense_events v WHERE v.expense_id=e.id AND date(v.created_at,'+5 hours')<=?
         AND action IN ('SUBMIT_PAYMENT','CONFIRM_PAYMENT','REJECT_PAYMENT','RECOVER') ORDER BY id DESC LIMIT 1) latest
        FROM expenses e WHERE e.branch_id=? AND date(e.created_at,'+5 hours')<=?""",(day,branch["id"],day)).mappings():
        if item["latest"]=="SUBMIT_PAYMENT" or (item["latest"] is None and item["initial_payment"]=="PENDING_VERIFICATION"):
            pending_outgoing += item["amount"]
    return {**report,"pending_outgoing":str(pending_outgoing),"salary_payments":str(salary),"supplier_payments":str(supplier),"owner_withdrawals":str(owner)}


def register_closing(app, branch_scope, require_schema):
    def operation(db,branch,grant,kind,body,target,write):
        actor = authorize(db,grant)
        def audited(conn,key):
            result = write(conn,actor)
            activity(db,"CLOSING_REASON",result,branch.id,after={"action":kind,"reason":body.reason},operation=key+":reason")
            return result
        return perform(db,branch.id,actor["id"],"CLOSING_"+kind,body,target,audited)

    @app.get("/closing")
    def dashboard(day:date|None=None, consolidated:bool=False, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor,grants = authorize_closing(db)
        reviewer = "closing_review" in grants
        if consolidated and not reviewer:
            authorize(db,"closing_review")
        conn = db.connection()
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("BEGIN")
        chosen = valid_day(day or date.fromisoformat(pk_date()))
        branches = account_branches(conn,actor["id"]) if consolidated else [{"id":branch.id,"name":branch.name}]
        data = []
        for b in branches:
            employees = [dict(r) for r in conn.exec_driver_sql("""SELECT e.id,e.full_name FROM employees e
                JOIN employee_branches a ON a.employee_id=e.id WHERE a.branch_id=? AND e.active=1 ORDER BY e.full_name""",
                (b["id"],)).mappings()] if actor["role"]=="OWNER" else []
            drawers,digital = [],[]
            for item in account_rows(conn,b["id"]):
                if item["method"]!="CASH":
                    if reviewer:
                        digital.append(digital_values(conn,item,chosen))
                    continue
                current = row(conn,"SELECT * FROM closing_current WHERE account_id=? AND day=?",(item["id"],chosen))
                if not (reviewer or assigned(conn,item["id"],actor["id"])):
                    continue
                if current and not reviewer and current["employee_id"]!=actor["id"]:
                    continue
                if not item["active"] and not current:
                    continue
                carry = previous_balance(conn,item,chosen)
                drawers.append({"id":item["id"],"name":item["name"],"active":bool(item["active"]),
                    "carry":str(carry) if carry is not None else None,
                    "assignees":[r[0] for r in conn.exec_driver_sql("SELECT employee_id FROM closing_assignments WHERE account_id=?",(item["id"],))] if actor["role"]=="OWNER" else [],
                    "session":session_view(conn,current,reviewer) if current else None})
            data.append({"branch":b,"registers":drawers,"digital":digital,"employees":employees,
                         "financial":report_for(conn,b,chosen) if reviewer else None})
        combined = None
        if consolidated:
            financial = {}
            counts = {"missing":0,"pending":0,"shortage":0,"surplus":0,"digital_unresolved":0}
            for entry in data:
                for key,value in entry["financial"].items():
                    financial[key] = str(int(financial.get(key,"0"))+int(value))
                counts["digital_unresolved"] += sum(item["status"]!="MATCHED" for item in entry["digital"])
                for register in entry["registers"]:
                    session = register["session"]
                    if not session or session["state"] in {"OPEN","REOPENED"}:
                        counts["missing"] += 1
                        continue
                    counts["pending"] += session["state"] in {"SUBMITTED","UNDER_REVIEW"}
                    difference = int(session["counts"][0]["difference"])
                    counts["shortage"] += max(0,-difference)
                    counts["surplus"] += max(0,difference)
            combined = {"financial":financial,**{key:str(value) for key,value in counts.items()}}
        return {"day":chosen,"branches":data,"consolidated":consolidated,"totals":combined}

    @app.put("/closing/registers/{account_id}/assignment")
    def assignment(account_id:int,body:Assignment,branch=Depends(branch_scope),db=Depends(require_schema)):
        actor = authorize(db,"closing_review")
        if actor["role"]!="OWNER":
            fail("Only an owner can assign registers.",403)
        conn = db.connection()
        item = funds(conn,branch.id,account_id)
        if item["method"]!="CASH" or not row(conn,"SELECT 1 FROM employee_branches WHERE employee_id=? AND branch_id=?",
                                               (body.employee_id,branch.id)):
            fail("Choose a cash register and an employee assigned to this branch.")
        if body.assigned:
            conn.exec_driver_sql("INSERT OR IGNORE INTO closing_assignments VALUES (?,?)",(account_id,body.employee_id))
        else:
            conn.exec_driver_sql("DELETE FROM closing_assignments WHERE account_id=? AND employee_id=?",(account_id,body.employee_id))
        activity(db,"CLOSING_REGISTER_ASSIGNMENT",account_id,branch.id,after=body.model_dump())
        db.commit()
        return {"assigned":body.assigned}

    @app.post("/closing/open")
    def opening(body:Opening,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor):
            item = funds(conn,branch.id,body.account_id)
            day = valid_day(body.day)
            employee = body.employee_id or actor["id"]
            if item["method"]!="CASH" or not body.verified:
                fail("Explicitly verify opening cash for an active cash register.")
            if employee!=actor["id"] and actor["role"]!="OWNER":
                fail("Only the owner can choose another responsible worker.",403)
            if not row(conn,"SELECT 1 FROM employee_branches WHERE employee_id=? AND branch_id=?",(employee,branch.id)) or (
                (employee!=actor["id"] or actor["role"]!="OWNER") and not assigned(conn,item["id"],employee)
            ):
                fail("The responsible worker must be assigned to this register and branch.",403)
            if row(conn,"SELECT id FROM register_sessions WHERE account_id=? AND day=?",(item["id"],day)):
                fail("This register already has a session for the date.",409)
            if body.actual is None:
                opening_amount = previous_balance(conn,item,day)
                if opening_amount is None:
                    fail("Opening amount is unknown. Enter an explicitly checked physical amount.")
                basis, anchor = "CARRIED",0
            else:
                opening_amount, basis = payment_amount(body.actual),"COUNTED"
                anchor = max((r["entry_id"] for r in lines(conn,branch.id,item["id"],day)),default=0) if day==pk_date() else 0
            return conn.exec_driver_sql("""INSERT INTO register_sessions(branch_id,account_id,day,employee_id,opened_by,
                opening,opening_basis,opening_note,anchor) VALUES (?,?,?,?,?,?,?,?,?)""",
                (branch.id,item["id"],day,employee,actor["id"],opening_amount,basis,body.reason,anchor)).lastrowid
        return operation(db,branch,"closing_submit","OPEN",body,None,write)

    @app.post("/closing/{session_id}/counts")
    def submit(session_id:int,body:Count,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor):
            session = closing_at(conn,branch.id,session_id)
            if not can_submit(conn,actor,session):
                fail("You are not assigned to this session.",403)
            if session["state"] not in {"OPEN","REOPENED"}:
                fail("Reopen this session before submitting another count.",409)
            actual = cash_count(body)
            expected,last,movements = tally(conn,session)
            difference = actual-expected
            if difference and not body.difference_reason.strip():
                fail("Enter a discrepancy explanation. The expected amount remains hidden until a count is accepted.")
            count = conn.exec_driver_sql("""INSERT INTO closing_counts(session_id,actor_id,expected,actual,difference,last_entry,
                denominations,movements,reason,evidence) VALUES (?,?,?,?,?,?,?,?,?,?)""",(session_id,actor["id"],str(expected),actual,
                str(difference),last,json.dumps(body.denominations or {}),json.dumps(movements),body.difference_reason.strip() or body.reason,
                body.evidence.strip())).lastrowid
            conn.exec_driver_sql("INSERT INTO closing_events(session_id,actor_id,state,reason,snapshot_id) VALUES (?,?,'SUBMITTED',?,?)",
                                 (session_id,actor["id"],body.reason,count))
            return count
        return operation(db,branch,"closing_submit","SUBMIT",body,session_id,write)

    @app.post("/closing/{session_id}/review")
    def review(session_id:int,body:Action,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor):
            session = closing_at(conn,branch.id,session_id)
            current = snapshot(conn,session_id)
            if not current or (session["state"],body.state) not in {
                ("SUBMITTED","UNDER_REVIEW"),("UNDER_REVIEW","APPROVED"),("SUBMITTED","REOPENED"),
                ("UNDER_REVIEW","REOPENED"),("APPROVED","REOPENED")}:
                fail("This closing transition is unavailable.",409)
            if body.state=="REOPENED" and session["state"]=="APPROVED":
                if actor["role"]!="OWNER":
                    fail("Only owners can reopen approved closings.",403)
                if row(conn,"SELECT 1 FROM register_sessions WHERE account_id=? AND day>? AND opening_basis='CARRIED'",
                       (session["account_id"],session["day"])):
                    fail("A later opening carried this balance. Resolve through a current-day correction.",409)
            if body.state=="APPROVED":
                own_drawer = actor["role"]=="OWNER" and actor["id"]==session["employee_id"]==current["actor_id"]
                if actor["id"] in {session["employee_id"],current["actor_id"]} and not own_drawer:
                    fail("An independent reviewer must approve this worker's count.",403)
                expected,last,_ = tally(conn,session)
                if last!=current["last_entry"] or expected!=int(current["expected"]):
                    fail("New cash activity was posted after submission. Reopen and submit a fresh count.",409,"late_activity")
            return conn.exec_driver_sql("""INSERT INTO closing_events(session_id,actor_id,state,reason,snapshot_id)
                VALUES (?,?,?,?,?)""",(session_id,actor["id"],body.state,body.reason,current["id"])).lastrowid
        return operation(db,branch,"closing_review","REVIEW",body,session_id,write)

    @app.post("/closing/{session_id}/resolve")
    def resolve(session_id:int,body:Resolution,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor):
            if actor["role"]!="OWNER":
                fail("Only an owner can authorize a discrepancy resolution.",403)
            session = closing_at(conn,branch.id,session_id)
            current = snapshot(conn,session_id)
            if session["state"]!="APPROVED" or not current or not int(current["difference"]):
                fail("Resolve an approved, nonzero discrepancy.",409)
            if row(conn,"SELECT count_id FROM closing_resolutions WHERE count_id=?",(current["id"],)):
                fail("This discrepancy was already resolved.",409)
            difference = int(current["difference"])
            journal = None
            if body.classification=="POST_VARIANCE":
                if row(conn,"""SELECT 1 FROM closing_resolutions r JOIN closing_counts c ON c.id=r.count_id
                    WHERE c.session_id=? AND r.journal_id IS NOT NULL""",(session_id,)):
                    fail("This session already has a posted adjustment. Investigate further through a documented correction.",409)
                journal = post(conn,branch.id,"CLOSING_VARIANCE",current["id"],body.reason,actor["id"],
                    [(funds_code(session["account_id"]),difference),
                     ("CASH_VARIANCE_EXPENSE" if difference<0 else "CASH_VARIANCE_INCOME",-difference)])
            conn.exec_driver_sql("INSERT INTO closing_resolutions(count_id,actor_id,classification,reason,evidence,journal_id) VALUES (?,?,?,?,?,?)",
                                 (current["id"],actor["id"],body.classification,body.reason,body.evidence,journal))
            return current["id"]
        return operation(db,branch,"closing_review","RESOLVE",body,session_id,write)

    @app.post("/closing/statements")
    def statements(body:Statement,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor):
            item = funds(conn,branch.id,body.account_id,active=False)
            day = valid_day(body.day)
            if item["method"]=="CASH" or not body.checked:
                fail("Confirm that you checked a digital statement for this date.")
            attachment = checked_receipt(body.attachment)
            figures = digital_values(conn,item,day)
            return conn.exec_driver_sql("""INSERT INTO closing_statements(branch_id,account_id,day,actor_id,reference,actual,
                expected,last_entry,reason,mime,attachment) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (branch.id,item["id"],day,actor["id"],body.reference,payment_amount(body.actual),figures["expected"],
                 figures["last_entry"],body.reason,*(attachment or (None,None)))).lastrowid
        return operation(db,branch,"closing_review","STATEMENT",body,None,write)

    @app.get("/closing/statements/{statement_id}/attachment")
    def attachment(statement_id:int,branch=Depends(branch_scope),db=Depends(require_schema)):
        authorize(db,"closing_review")
        item = row(db.connection(),"SELECT mime,attachment FROM closing_statements WHERE branch_id=? AND id=?",(branch.id,statement_id))
        if not item or not item["attachment"]:
            fail("Statement attachment unavailable.",404)
        ext = {"image/png":"png","image/jpeg":"jpg","application/pdf":"pdf"}[item["mime"]]
        return Response(item["attachment"],media_type=item["mime"],headers={"Content-Disposition":f'attachment; filename="statement-{statement_id}.{ext}"',
            "Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})
