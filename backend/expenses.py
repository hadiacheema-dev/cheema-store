"""Branch expense entry, approval, payment verification and recovery."""
import base64
import binascii
import csv
from datetime import date
from decimal import Decimal
import io
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from accounting import CHART, pk_date, post
from api_errors import ApiError
from auth import activity, authorize, permissions
from finance import funds, funds_code
from financial_reports import csv_value
from purchases import perform, row

Text = Annotated[str, StringConstraints(strip_whitespace=True,min_length=1,max_length=200)]
Money = Annotated[Decimal, Field(gt=0,max_digits=12,decimal_places=2)]
ACCOUNT_CODES = {code for code in CHART if code.startswith("EXP_") and code!="EXP_SALARIES"}


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID


class Category(BaseModel):
    name: Text
    urdu: Text
    account_code: str
    active: bool = True


class Policy(BaseModel):
    limit_amount: Money | None = None
    require_approval: bool = True
    require_receipt: bool = False


class Entry(Operation):
    category_id: int
    account_id: int
    amount: Money
    description: Text
    state: Literal["PAID_CASH","DIGITAL_CLAIM","UNPAID"]
    classification: Literal["OPERATING","REVIEW"] = "OPERATING"
    reference: str = Field(default="",max_length=100)
    notes: str = Field(default="",max_length=500)
    receipt: str | None = Field(default=None,max_length=5592408)


class Decision(Operation):
    action: Literal["APPROVE","REJECT","SUBMIT_PAYMENT","CONFIRM_PAYMENT","REJECT_PAYMENT","CORRECT","RECOVER"]
    reason: Text
    reference: str = Field(default="",max_length=100)
    classification: Literal["OPERATING","CAPITAL"] | None = None
    checked: bool = False


def deny(message, status=422):
    raise ApiError(status,"Expense request refused","expense_error",message)


def paisa(amount):
    return int(amount.scaleb(2))


def checked_receipt(value):
    if value is None:
        return None
    try:
        content = base64.b64decode(value,validate=True)
    except (ValueError,binascii.Error):
        deny("Choose a valid PDF, PNG or JPEG receipt.")
    kinds = ((b"%PDF-","application/pdf","pdf"),(b"\x89PNG\r\n\x1a\n","image/png","png"),(b"\xff\xd8\xff","image/jpeg","jpg"))
    if len(content)<=4194304:
        for signature,mime,_ in kinds:
            if content.startswith(signature):
                return mime,content
    deny("Receipts must be PDF, PNG or JPEG files up to 4 MiB.")


def policy(db, branch, employee):
    return row(db,"SELECT * FROM expense_policies WHERE branch_id=? AND employee_id=?",(branch,employee))


def visible(session, write=False):
    actor = authorize(session,"browse")
    grants = permissions(actor)
    if write and "expense_entry" not in grants:
        authorize(session,"expense_entry")
    if not grants.intersection({"expense_entry","expense_review"}):
        authorize(session,"expense_review")
    return actor, "expense_review" in grants


def state(db, expense):
    approval,payment,code = expense["initial_approval"],expense["initial_payment"],expense["account_code"]
    actions = [dict(r) for r in db.exec_driver_sql("SELECT * FROM expense_events WHERE expense_id=? ORDER BY id",
                                                (expense["id"],)).mappings()]
    for decision in actions:
        action = decision["action"]
        if action in {"APPROVE","APPROVE_CAPITAL","REJECT","CORRECT"}:
            approval = {"APPROVE":"APPROVED","APPROVE_CAPITAL":"APPROVED","REJECT":"REJECTED","CORRECT":"CORRECTED"}[action]
            if action=="APPROVE_CAPITAL":
                code = "CAPITAL_ASSETS"
        if action in {"SUBMIT_PAYMENT","CONFIRM_PAYMENT","REJECT_PAYMENT","RECOVER"}:
            payment = {"SUBMIT_PAYMENT":"PENDING_VERIFICATION","CONFIRM_PAYMENT":"CONFIRMED",
                       "REJECT_PAYMENT":"PAYMENT_REJECTED","RECOVER":"RECOVERED"}[action]
    return approval,payment,code,actions


def detail(db, expense):
    approval,payment,code,actions = state(db,expense)
    return {**expense,"amount":str(expense["amount"]),"approval":approval,"payment":payment,"posted_account":code,"events":actions}


def reserve_reference(db, branch, account_id, reference, expense_id):
    # The reference registry links funds events. Expenses have their own source IDs.
    key = " ".join(reference.casefold().split())
    if not key:
        return
    if (row(db,"SELECT id FROM payroll_disbursements WHERE account_id=? AND reference=?",(account_id,key))
        or row(db,"SELECT id FROM supplier_payments WHERE account_id=? AND reference_key=?",(account_id,key))
        or row(db,"SELECT event_id FROM finance_references WHERE account_id=? AND direction='OUT' AND reference_key=?",(account_id,key))
        or row(db,"SELECT expense_id FROM expense_payment_references WHERE account_id=? AND reference_key=?",(account_id,key))
        or row(db,"SELECT id FROM credit_entries WHERE kind='REFUND' AND reference=?",(f"{account_id}:{key}",))):
        deny("This outgoing reference has already been used.",409)
    db.exec_driver_sql("INSERT INTO expense_payment_references VALUES (?,?,?)",(account_id,key,expense_id))


def register_expenses(app, branch_scope, require_schema):
    @app.get("/expenses/options")
    def options(branch=Depends(branch_scope), db=Depends(require_schema)):
        actor,review = visible(db)
        connection = db.connection()
        categories = [dict(r) for r in connection.exec_driver_sql("SELECT * FROM expense_categories ORDER BY name").mappings()]
        accounts = [dict(r) for r in connection.exec_driver_sql(
            "SELECT id,name,method FROM receiving_accounts WHERE branch_id=? AND active=1 ORDER BY name",(branch.id,)).mappings()]
        current = policy(connection,branch.id,actor["id"])
        employees = [dict(r) for r in connection.exec_driver_sql("""SELECT e.id,e.full_name,p.limit_amount,p.require_approval,p.require_receipt
            FROM employees e JOIN employee_branches b ON e.id=b.employee_id LEFT JOIN expense_policies p
            ON p.employee_id=e.id AND p.branch_id=b.branch_id WHERE b.branch_id=? ORDER BY e.full_name""",(branch.id,)).mappings()] if review else []
        return {"branch":branch.name,"today":pk_date(),"categories":categories,"accounts":accounts,
                "employees":employees,"accounts_map":{key:CHART[key][0] for key in sorted(ACCOUNT_CODES)},
                "require_receipt":bool(current and current["require_receipt"])}

    @app.put("/expenses/policies/{employee_id}")
    def configure_policy(employee_id:int, body:Policy, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"expense_admin")
        connection = db.connection()
        if not row(connection,"SELECT employee_id FROM employee_branches WHERE employee_id=? AND branch_id=?",(employee_id,branch.id)):
            deny("Choose an employee assigned to this branch.",404)
        connection.exec_driver_sql("""INSERT INTO expense_policies VALUES (?,?,?,?,?) ON CONFLICT(employee_id,branch_id)
            DO UPDATE SET limit_amount=excluded.limit_amount,require_approval=excluded.require_approval,
                require_receipt=excluded.require_receipt""",
            (employee_id,branch.id,paisa(body.limit_amount) if body.limit_amount is not None else None,
             int(body.require_approval),int(body.require_receipt)))
        activity(db,"EXPENSE_POLICY_UPDATED",employee_id,branch.id,after=body.model_dump())
        db.commit()
        return {"id":employee_id}

    @app.post("/expenses/categories")
    @app.put("/expenses/categories/{category_id}")
    def category(body:Category, category_id:int|None=None, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"expense_admin")
        if body.account_code not in ACCOUNT_CODES:
            deny("Select a valid operating expense account.")
        connection = db.connection()
        existing = row(connection,"SELECT id FROM expense_categories WHERE name=?",(body.name,))
        if existing and existing["id"]!=category_id:
            deny("This category name already exists.",409)
        fields = (body.name,body.urdu,body.account_code,int(body.active))
        if category_id is None:
            category_id = connection.exec_driver_sql(
                "INSERT INTO expense_categories(name,urdu,account_code,active) VALUES (?,?,?,?)",fields).lastrowid
        elif not connection.exec_driver_sql(
            "UPDATE expense_categories SET name=?,urdu=?,account_code=?,active=? WHERE id=?",(*fields,category_id)).rowcount:
            deny("Category unavailable.",404)
        activity(db,"EXPENSE_CATEGORY_SAVED",category_id,branch.id,after=body.model_dump())
        db.commit()
        return {"id":category_id}

    @app.post("/expenses")
    def create(body:Entry, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor,_ = visible(db,write=True)
        def write(connection,key):
            category = row(connection,"SELECT * FROM expense_categories WHERE id=? AND active=1",(body.category_id,))
            if not category:
                deny("Choose an active expense category.")
            paying = funds(connection,branch.id,body.account_id)
            reference = body.reference.strip()
            if body.state=="PAID_CASH" and paying["method"]!="CASH":
                deny("Use a cash register for cash already spent.")
            if body.state=="DIGITAL_CLAIM" and (paying["method"]=="CASH" or not reference):
                deny("Choose a digital account and enter the provider reference.")
            settings = policy(connection,branch.id,actor["id"])
            receipt = checked_receipt(body.receipt)
            if settings and settings["require_receipt"] and not receipt:
                deny("Your expense policy requires a receipt.")
            amount = paisa(body.amount)
            cap_hint = any(word in body.description.casefold() for word in ("machinery","equipment purchase","capital","machine purchase","مشین"))
            classification = "REVIEW" if body.classification=="REVIEW" or cap_hint else "OPERATING"
            require_approval = (classification=="REVIEW" or (settings and (settings["require_approval"] or
                (settings["limit_amount"] is not None and amount>settings["limit_amount"]))) or
                (not settings and actor["role"]!="OWNER"))
            approval = "PENDING" if require_approval else "APPROVED"
            payment = {"PAID_CASH":"CONFIRMED","DIGITAL_CLAIM":"PENDING_VERIFICATION","UNPAID":"UNPAID"}[body.state]
            expense = connection.exec_driver_sql("""INSERT INTO expenses(branch_id,category_id,category_name,category_urdu,account_code,
                amount,account_id,method,description,notes,reference,actor_id,employee_name,initial_approval,initial_payment,classification)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(branch.id,category["id"],category["name"],category["urdu"],category["account_code"],
                amount,paying["id"],paying["method"],body.description,body.notes.strip(),reference,actor["id"],actor["full_name"],approval,payment,classification)).lastrowid
            if receipt:
                connection.exec_driver_sql("INSERT INTO expense_receipts VALUES (?,?,?)",(expense,*receipt))
            if payment=="PENDING_VERIFICATION":
                reserve_reference(connection,branch.id,paying["id"],reference,expense)
            if payment=="CONFIRMED":
                post(connection,branch.id,"EXPENSE_CASH",expense,body.description,actor["id"],
                     [(category["account_code"] if approval=="APPROVED" else "EXPENSE_REVIEW",amount),(funds_code(paying["id"]),-amount)])
            elif approval=="APPROVED":
                post(connection,branch.id,"EXPENSE_RECOGNIZED",expense,body.description,actor["id"],
                     [(category["account_code"],amount),("EXPENSE_PAYABLE",-amount)])
            return expense
        return perform(db,branch.id,actor["id"],"EXPENSE_CREATED",body,None,write)

    @app.post("/expenses/{expense_id}/decisions")
    def decide(expense_id:int, body:Decision, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db,"expense_review")
        def write(connection,key):
            expense = row(connection,"SELECT * FROM expenses WHERE id=? AND branch_id=?",(expense_id,branch.id))
            if not expense:
                deny("Expense unavailable at this branch.",404)
            approval,payment,code,_ = state(connection,expense)
            action, amount = body.action,expense["amount"]
            cash_code = funds_code(expense["account_id"])
            entries = []
            reference = body.reference.strip()
            if action in {"APPROVE","REJECT"}:
                if approval!="PENDING" or (actor["id"]==expense["actor_id"] and actor["role"]!="OWNER"):
                    deny("An authorized reviewer must review this pending expense. Staff cannot approve their own expenses.",409)
                if action=="APPROVE":
                    if expense["classification"]=="REVIEW" and (actor["role"]!="OWNER" or body.classification is None):
                        deny("An owner must explicitly classify this expense.")
                    if body.classification=="CAPITAL":
                        if actor["role"]!="OWNER":
                            deny("Only an owner may classify capital assets.",403)
                        action,code = "APPROVE_CAPITAL","CAPITAL_ASSETS"
                    entries = [(code,amount),("EXPENSE_REVIEW" if payment=="CONFIRMED" else "EXPENSE_PAYABLE",-amount)]
            elif action=="SUBMIT_PAYMENT":
                if payment not in {"UNPAID","PAYMENT_REJECTED"} or approval in {"REJECTED","CORRECTED"}:
                    deny("This expense cannot accept another settlement.",409)
                if expense["method"]!="CASH" and not reference:
                    deny("Enter the digital payment reference.")
                reserve_reference(connection,branch.id,expense["account_id"],reference,expense_id)
            elif action in {"CONFIRM_PAYMENT","REJECT_PAYMENT"}:
                if payment!="PENDING_VERIFICATION" or not body.checked:
                    deny("Check the payment evidence before recording a decision.",409)
                if expense["method"]!="CASH" and actor["id"]==expense["actor_id"] and actor["role"]!="OWNER":
                    deny("Another authorized employee must verify the digital payment.",403)
                if action=="CONFIRM_PAYMENT":
                    entries = [("EXPENSE_PAYABLE" if approval=="APPROVED" else "EXPENSE_REVIEW",amount),(cash_code,-amount)]
            elif action=="CORRECT":
                if row(connection,"""SELECT a.id FROM chakki_cost_allocations a JOIN journal_entries j ON j.id=a.entry_id
                    LEFT JOIN expense_events ev ON j.reference_type='EXPENSE_EVENT' AND ev.id=CAST(j.reference_id AS INTEGER)
                    WHERE (a.batch_id IS NULL OR NOT EXISTS(SELECT 1 FROM chakki_batch_events b WHERE b.batch_id=a.batch_id AND b.action='CORRECT'))
                    AND ((j.reference_type IN ('EXPENSE_RECOGNIZED','EXPENSE_CASH') AND CAST(j.reference_id AS INTEGER)=?)
                         OR ev.expense_id=?)""",(expense_id,expense_id)):
                    deny("This expense cost is allocated to Chakki. Resolve that allocation before correction.",409)

                if approval!="APPROVED" or payment=="PENDING_VERIFICATION":
                    deny("Resolve payment verification first. Only an approved expense can be reversed.",409)
                entries = [(code,-amount),("EXPENSE_REVIEW" if payment=="CONFIRMED" else "EXPENSE_PAYABLE",amount)]
            elif action=="RECOVER":
                if approval not in {"REJECTED","CORRECTED"} or payment!="CONFIRMED" or not body.checked:
                    deny("Only confirmed recovery of a rejected or corrected paid expense can increase funds.",409)
                if expense["method"]!="CASH" and not reference:
                    deny("Enter the verified recovery reference.")
                if reference:
                    normalize = " ".join(reference.casefold().split())
                    if row(connection,"SELECT id FROM expense_events WHERE action='RECOVER' AND lower(reference)=?",(normalize,)):
                        deny("Recovery reference already used.",409)
                    reference = normalize
                entries = [(cash_code,amount),("EXPENSE_REVIEW",-amount)]
            event = connection.exec_driver_sql("INSERT INTO expense_events(expense_id,actor_id,action,reason,reference) VALUES (?,?,?,?,?)",
                                               (expense_id,actor["id"],action,body.reason,reference)).lastrowid
            if entries:
                post(connection,branch.id,"EXPENSE_EVENT",event,body.reason,actor["id"],entries)
            return event
        return perform(db,branch.id,actor["id"],"EXPENSE_"+body.action,body,expense_id,write)

    @app.get("/expenses/{expense_id}/receipt")
    def attachment(expense_id:int, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor,review = visible(db)
        item = row(db.connection(),"""SELECT r.* FROM expense_receipts r JOIN expenses e ON e.id=r.expense_id
            WHERE e.branch_id=? AND e.id=? AND (e.actor_id=? OR ?)""",(branch.id,expense_id,actor["id"],review))
        if not item:
            deny("Receipt unavailable.",404)
        extension = {"application/pdf":"pdf","image/png":"png","image/jpeg":"jpg"}[item["mime"]]
        return Response(item["body"],media_type=item["mime"],headers={"Content-Disposition":f'attachment; filename="receipt-{expense_id}.{extension}"',
                         "X-Content-Type-Options":"nosniff","Cache-Control":"private, no-store"})

    @app.get("/expenses")
    def register(search:str=Query(default="",max_length=200), category_id:int|None=None, employee_id:int|None=None,
                 start:date|None=None,end:date|None=None,sort:Literal["newest","oldest","amount"]="newest",
                 page:int=Query(default=1,ge=1,le=1000000),export:Literal["csv"]|None=None,
                 branch=Depends(branch_scope), db=Depends(require_schema)):
        actor,review = visible(db)
        if export and not review:
            authorize(db,"expense_review")
        if start and end and start>end:
            deny("Choose a valid expense date range.")
        connection = db.connection()
        order = {"newest":"e.id DESC","oldest":"e.id","amount":"e.amount DESC,e.id DESC"}[sort]
        where = """ FROM expenses e WHERE e.branch_id=? AND (e.actor_id=? OR ?)
            AND date(e.created_at,'+5 hours') BETWEEN ? AND ? AND (? IS NULL OR e.category_id=?)
            AND (? IS NULL OR e.actor_id=?) AND (instr(lower(e.description),lower(?))>0
              OR instr(lower(e.category_name),lower(?))>0 OR CAST(e.id AS TEXT)=?)"""
        args = (branch.id,actor["id"],review,str(start or date.min),str(end or date.max),
                category_id,category_id,employee_id,employee_id,search,search,search)
        count = connection.exec_driver_sql("SELECT count(*)"+where,args).scalar_one()
        statement = """SELECT e.*,EXISTS(SELECT 1 FROM expense_receipts r WHERE r.expense_id=e.id) receipt_available,
            (SELECT CASE mime WHEN 'image/png' THEN 'png' WHEN 'image/jpeg' THEN 'jpg' ELSE 'pdf' END
             FROM expense_receipts r WHERE r.expense_id=e.id) receipt_extension"""
        rows = connection.exec_driver_sql(statement+where+" ORDER BY "+order+("" if export else " LIMIT 25 OFFSET ?"),
                                          args if export else (*args,(page-1)*25)).mappings()
        records = [detail(connection,item) for item in rows]
        if export:
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(["ID","Pakistan date and time","Branch","Category","Description","Amount PKR","Method","Employee","Approval","Payment","Receipt"])
            for item in records:
                writer.writerow([item["id"],local_time(item["created_at"]),csv_value("",branch.name),csv_value("",item["category_name"]),
                                 csv_value("",item["description"]),csv_value("amount",item["amount"]),item["method"],
                                 csv_value("",item["employee_name"]),item["approval"],item["payment"],bool(item["receipt_available"])])
            return Response("\ufeff"+output.getvalue(),media_type="text/csv",
                            headers={"Content-Disposition":'attachment; filename="expense-register.csv"',"Cache-Control":"private, no-store"})
        return {"records":records,"page":page,"total":count}

    @app.get("/expenses/dashboard")
    def dashboard(branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"expense_review")
        return dashboard_data(db.connection(),branch.id,branch.name)


def local_time(value):
    from datetime import datetime, timedelta
    return (datetime.fromisoformat(value)+timedelta(hours=5)).isoformat(sep=" ",timespec="seconds")


def dashboard_data(connection, branch, name):
    today = pk_date()
    result = {"branch":name,"today":"0","monthly":"0","pending":0,"unverified":0,
              "category":{},"employee":{},"method":{}}
    day_amount = month_amount = 0
    for expense in connection.exec_driver_sql("SELECT * FROM expenses WHERE branch_id=?",(branch,)).mappings():
        approval,payment,_,_ = state(connection,expense)
        result["pending"] += approval=="PENDING"
        result["unverified"] += payment=="PENDING_VERIFICATION"
        local = local_time(expense["created_at"])
        if local[:10]==today:
            day_amount += expense["amount"]
        if local[:7]!=today[:7]:
            continue
        month_amount += expense["amount"]
        for field,key in (("category",expense["category_name"]),("employee",expense["employee_name"]),
                          ("method","Cash" if expense["method"]=="CASH" else "Digital")):
            group = result[field]
            group[key] = str(int(group.get(key,"0"))+expense["amount"])
    result.update(today=str(day_amount),monthly=str(month_amount))
    return result
