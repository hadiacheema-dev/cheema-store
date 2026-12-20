"""Effective-dated employment, attendance and transaction-safe payroll."""
from calendar import monthrange
import csv
from datetime import date, timedelta
from fractions import Fraction
import io
import json
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from accounting import pk_date, post
from auth import account_branches, activity, authorize, permissions
from api_errors import ApiError
from finance import funds, funds_code
from financial_reports import csv_value
from inventory_costing import rounded_ratio
from purchases import perform, row


Text = Annotated[str, StringConstraints(strip_whitespace=True,min_length=1,max_length=200)]
Money = Annotated[Decimal, Field(ge=0,max_digits=12,decimal_places=2)]
Status = Literal["PRESENT","ABSENT","HALF_DAY","PAID_LEAVE","UNPAID_LEAVE","WEEKLY_HOLIDAY"]


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    reason: Text


class Profile(Operation):
    name: Text
    phone: str = Field(default="",max_length=60)
    joined: date
    login_id: int | None = None
    emergency: str = Field(default="",max_length=150)
    notes: str = Field(default="",max_length=500)


class Terms(Operation):
    effective: date
    designation: Text
    status: Literal["ACTIVE","ENDED"]
    kind: Literal["MONTHLY","DAILY","HOURLY"]
    rate: Money
    preference: Literal["CASH","JAZZCASH","EASYPAISA","BANK_TRANSFER"]
    scheduled_minutes: int = Field(gt=0,le=1440)
    overtime_percent: int = Field(ge=0,le=1000)
    paid_weekly_holiday: bool
    policy_confirmed: Literal[True]


class Attendance(Operation):
    profile_id: int
    day: date
    status: Status
    minutes: int = Field(default=0,ge=0,le=1440)
    overtime: int = Field(default=0,ge=0,le=1440)
    approved: bool = False


class Draft(Operation):
    profile_id: int
    start: date
    end: date
    bonus: Money = Decimal(0)
    allowance: Money = Decimal(0)
    deductions: Money = Decimal(0)
    recovery: Money = Decimal(0)
    replaces: int | None = Field(default=None,gt=0)


class Transition(Operation):
    action: Literal["SUBMIT","APPROVE","REVERSE"]


class Payment(Operation):
    account_id: int
    amount: Money
    reference: str = Field(default="",max_length=100)


class Verify(Operation):
    status: Literal["CONFIRMED","REJECTED"]
    checked: bool


def fail(message,status=422):
    raise ApiError(status,"Payroll request refused","payroll_error",message)


def cash(value):
    return int(value.scaleb(2))


def records(db, sql, args=()):
    return db.exec_driver_sql(sql,args).mappings()


def required(db,sql,args):
    result = row(db,sql,args)
    if result is None:
        fail("This employment record is unavailable.",404)
    return result


def terms_at(db,profile,day):
    return row(db,"SELECT * FROM employment_terms WHERE profile_id=? AND effective<=? ORDER BY effective DESC LIMIT 1",(profile,day))


def scoped_terms(db,branch,profile,day):
    result = terms_at(db,profile,day)
    if not result or result["branch_id"]!=branch:
        fail("No employment terms are effective for this employee at this branch on that date.",404)
    return result


def latest_attendance(db,profile,day):
    return row(db,"""SELECT d.branch_id,e.* FROM attendance_days d JOIN attendance_events e ON e.day_id=d.id
        WHERE d.profile_id=? AND d.day=? ORDER BY e.id DESC LIMIT 1""",(profile,day))


def status_at(db,run):
    return db.exec_driver_sql("SELECT action FROM payroll_events WHERE run_id=? ORDER BY id DESC LIMIT 1",(run,)).scalar() or "DRAFT"


def paid(db,run):
    return db.exec_driver_sql("""SELECT coalesce(sum(CASE WHEN coalesce(v.status,p.status)='CONFIRMED' THEN p.amount ELSE 0 END),0),
        coalesce(sum(CASE WHEN coalesce(v.status,p.status)='PENDING' THEN p.amount ELSE 0 END),0)
        FROM payroll_disbursements p LEFT JOIN payroll_payment_decisions v ON v.payment_id=p.id WHERE p.run_id=?""",(run,)).one()


def advances(db,branch,profile):
    issued = db.exec_driver_sql("""SELECT coalesce(sum(p.amount),0) FROM payroll_disbursements p
        LEFT JOIN payroll_payment_decisions d ON d.payment_id=p.id WHERE p.branch_id=? AND p.profile_id=?
        AND p.run_id IS NULL AND coalesce(d.status,p.status)='CONFIRMED'""",(branch,profile)).scalar_one()
    recovered = db.exec_driver_sql("""SELECT coalesce(sum(p.recovery),0) FROM payroll_runs p WHERE p.branch_id=?
        AND p.profile_id=? AND EXISTS(SELECT 1 FROM payroll_events WHERE run_id=p.id AND action='APPROVE')
        AND NOT EXISTS(SELECT 1 FROM payroll_events WHERE run_id=p.id AND action='REVERSE')""",(branch,profile)).scalar_one()
    return issued-recovered


def calculate(db,branch,body):
    if body.end<body.start or (body.end-body.start).days>61 or str(body.end)>pk_date():
        fail("Choose a completed payroll period of at most 62 days.")
    basic = extra = Fraction(0)
    snapshot = []
    for offset in range((body.end-body.start).days+1):
        day = body.start+timedelta(days=offset)
        term = scoped_terms(db,branch,body.profile_id,str(day))
        if term["status"]!="ACTIVE":
            fail("Payroll must cover active employment days only.")
        attendance = latest_attendance(db,body.profile_id,str(day))
        if term["kind"] == "MONTHLY" and attendance is None:
            basic += Fraction(term["rate"], monthrange(day.year,day.month)[1])
            snapshot.append({"day":str(day),"terms":term["id"],"attendance":None})
            continue
        if not attendance or not attendance["approved"] or attendance["branch_id"]!=branch:
            fail(f"Approved attendance is missing for {day}.")
        kind = term["kind"]
        rate = Fraction(term["rate"])
        scheduled = term["scheduled_minutes"]
        day_rate = rate/monthrange(day.year,day.month)[1] if kind=="MONTHLY" else rate if kind=="DAILY" else rate*scheduled/60
        paid_status = attendance["status"]
        if paid_status in {"PRESENT","HALF_DAY","PAID_LEAVE","WEEKLY_HOLIDAY"}:
            if kind=="HOURLY" and paid_status in {"PRESENT","HALF_DAY"}:
                basic += rate*attendance["minutes"]/60
            elif paid_status!="WEEKLY_HOLIDAY" or term["paid_weekly_holiday"]:
                basic += day_rate/(2 if paid_status=="HALF_DAY" else 1)
        extra += day_rate*attendance["overtime"]*term["overtime_percent"]/scheduled/100
        snapshot.append({"day":str(day),"terms":term["id"],"attendance":attendance["id"]})
    base, overtime = (rounded_ratio(item.numerator,item.denominator) for item in (basic,extra))
    bonus,allowance,deductions,recovery = map(cash,(body.bonus,body.allowance,body.deductions,body.recovery))
    gross = base+overtime+bonus+allowance
    net = gross-deductions-recovery
    if net<0 or not 0<gross<=999_999_999_999 or recovery>advances(db,branch,body.profile_id):
        fail("Check earnings, deductions and the confirmed advance balance.")
    return (base,overtime,bonus,allowance,deductions,recovery,gross,net,json.dumps(snapshot))


def register_payroll(app, branch_scope, require_schema):
    def mutate(session,branch,grant,body,kind,target,write):
        actor = authorize(session,grant)
        def record(conn,key):
            result = write(conn,actor,key)
            activity(session,"PAYROLL_REASON",result,branch.id,after={"action":kind,"reason":body.reason},operation=key+":reason")
            return result
        return perform(session,branch.id,actor["id"],"PAYROLL_"+kind,body,target,record)

    def readers(session):
        actor = authorize(session,"browse")
        grants = permissions(actor)
        if not grants & {"attendance","payroll","own_payslips","employment_admin"}:
            authorize(session,"payroll")
        return actor, grants

    @app.get("/employment")
    def profiles(branch=Depends(branch_scope), db=Depends(require_schema)):
        actor,grants = readers(db)
        connection = db.connection()
        authorized = "payroll" in grants or "employment_admin" in grants
        values = []
        for p in records(connection,"""SELECT p.* FROM employment_profiles p WHERE EXISTS(
            SELECT 1 FROM employment_terms t WHERE t.profile_id=p.id AND t.branch_id=?)
            OR (NOT EXISTS(SELECT 1 FROM employment_terms t WHERE t.profile_id=p.id) AND p.login_id IN
               (SELECT employee_id FROM employee_branches WHERE branch_id=?))
            OR (NOT EXISTS(SELECT 1 FROM employment_terms t WHERE t.profile_id=p.id) AND p.id IN
               (SELECT result_id FROM purchase_operations WHERE kind='PAYROLL_PROFILE' AND branch_id=?))""",(branch.id,branch.id,branch.id)):
            if not authorized and "attendance" not in grants and p["login_id"]!=actor["id"]:
                continue
            history = [dict(t) for t in records(connection,"SELECT * FROM employment_terms WHERE profile_id=? AND branch_id=? ORDER BY effective DESC",(p["id"],branch.id))]
            values.append({**p,"terms":history,"advance_balance":str(advances(connection,branch.id,p["id"]))} if authorized
                          else {"id":p["id"],"name":p["name"]})
        logins = [dict(r) for r in records(connection,"""SELECT e.id,e.full_name FROM employees e JOIN employee_branches b ON b.employee_id=e.id
            WHERE b.branch_id=? AND NOT EXISTS(SELECT 1 FROM employment_profiles p WHERE p.login_id=e.id)""",(branch.id,))] if "employment_admin" in grants else []
        accounts = [dict(r) for r in records(connection,"SELECT id,name,method FROM receiving_accounts WHERE branch_id=? AND active=1",(branch.id,))] if authorized else []
        return {"branch":branch.name,"today":pk_date(),"profiles":values,"available_logins":logins,"accounts":accounts}

    @app.post("/employment")
    def profile(body:Profile, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            if body.login_id:
                required(conn,"SELECT employee_id FROM employee_branches WHERE employee_id=? AND branch_id=?",(body.login_id,branch.id))
                if row(conn,"SELECT id FROM employment_profiles WHERE login_id=?",(body.login_id,)):
                    fail("This login already has an employment profile.",409)
            return conn.exec_driver_sql("INSERT INTO employment_profiles(login_id,name,phone,joined,emergency,notes) VALUES (?,?,?,?,?,?)",
                (body.login_id,body.name,body.phone,str(body.joined),body.emergency,body.notes)).lastrowid
        return mutate(db,branch,"employment_admin",body,"PROFILE",None,write)

    @app.post("/employment/{profile_id}/terms")
    def terms(profile_id:int, body:Terms, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            p = required(conn,"SELECT * FROM employment_profiles WHERE id=?",(profile_id,))
            scope = {x["id"] for x in account_branches(conn,actor["id"])}
            existing = list(records(conn,"SELECT branch_id,effective FROM employment_terms WHERE profile_id=? ORDER BY effective DESC",(profile_id,)))
            if existing and existing[0]["branch_id"] not in scope:
                fail("The current employment branch is outside your scope.",403)
            if not existing:
                login = p["login_id"]
                home = row(conn,"SELECT branch_id FROM purchase_operations WHERE kind='PAYROLL_PROFILE' AND result_id=?",(profile_id,))
                if (login and not row(conn,"SELECT employee_id FROM employee_branches WHERE employee_id=? AND branch_id=?",(login,branch.id))) or (home and home["branch_id"] not in scope):
                    fail("The employee profile is outside your scope.",403)
            if (existing and str(body.effective)<=existing[0]["effective"]) or str(body.effective)<p["joined"] or not body.rate:
                fail("Use a positive rate and a new effective date on or after joining.")
            for table,column in (("attendance_days","day"),("payroll_runs","end_day")):
                if row(conn,f"SELECT id FROM {table} WHERE profile_id=? AND {column}>=?",(profile_id,str(body.effective))):
                    fail("The date overlaps recorded attendance or payroll.",409)
            return conn.exec_driver_sql("""INSERT INTO employment_terms(profile_id,branch_id,effective,designation,status,kind,rate,
                preference,scheduled_minutes,overtime_percent,paid_weekly_holiday,actor_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (profile_id,branch.id,str(body.effective),body.designation,body.status,body.kind,cash(body.rate),
                 body.preference,body.scheduled_minutes,body.overtime_percent,int(body.paid_weekly_holiday),actor["id"])).lastrowid
        return mutate(db,branch,"employment_admin",body,"TERMS",profile_id,write)

    @app.get("/attendance")
    def attendance_list(day:date, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"attendance")
        connection = db.connection()
        result = []
        for p in records(connection,"SELECT id,name FROM employment_profiles"):
            term = terms_at(connection,p["id"],str(day))
            if term and term["branch_id"]==branch.id and term["status"]=="ACTIVE":
                event = latest_attendance(connection,p["id"],str(day))
                result.append({**p,"attendance":dict(event) if event else None})
        return result

    @app.post("/attendance")
    def attendance(body:Attendance, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            term = scoped_terms(conn,branch.id,body.profile_id,str(body.day))
            if term["status"]!="ACTIVE" or str(body.day)>pk_date():
                fail("Use an active employment date through today.")
            if body.minutes+body.overtime>1440 or (body.status not in {"PRESENT","HALF_DAY"} and body.minutes) or (body.overtime and not term["overtime_percent"]):
                fail("Working time or overtime conflicts with the approved terms.")
            if row(conn,"""SELECT p.id FROM payroll_runs p JOIN payroll_events e ON e.run_id=p.id AND e.action='APPROVE'
                WHERE p.profile_id=? AND ? BETWEEN p.start_day AND p.end_day
                AND NOT EXISTS(SELECT 1 FROM payroll_events r WHERE r.run_id=p.id AND r.action='REVERSE')""",(body.profile_id,str(body.day))):
                fail("Reverse the unsettled payroll before correcting finalized attendance.",409)
            item = row(conn,"SELECT id FROM attendance_days WHERE profile_id=? AND day=?",(body.profile_id,str(body.day)))
            day_id = item["id"] if item else conn.exec_driver_sql("INSERT INTO attendance_days(profile_id,branch_id,day) VALUES (?,?,?)",
                                                                  (body.profile_id,branch.id,str(body.day))).lastrowid
            current = latest_attendance(conn,body.profile_id,str(body.day))
            if current and (current["status"],current["minutes"],current["overtime"],bool(current["approved"])) == (body.status,body.minutes,body.overtime,body.approved):
                fail("This attendance is already recorded.",409)
            return conn.exec_driver_sql("""INSERT INTO attendance_events(day_id,status,minutes,overtime,approved,reason,actor_id)
                VALUES (?,?,?,?,?,?,?)""",(day_id,body.status,body.minutes,body.overtime,int(body.approved),body.reason,actor["id"])).lastrowid
        return mutate(db,branch,"attendance",body,"ATTENDANCE",body.profile_id,write)

    @app.post("/payroll")
    def draft(body:Draft, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            if row(conn,"""SELECT id FROM payroll_runs p WHERE profile_id=? AND start_day<=? AND end_day>=?
                AND NOT EXISTS(SELECT 1 FROM payroll_events r WHERE r.run_id=p.id AND r.action='REVERSE')""",
                (body.profile_id,str(body.end),str(body.start))):
                fail("An active payroll already overlaps this period.",409)
            if body.replaces is not None:
                original = required(conn,"SELECT * FROM payroll_runs WHERE id=? AND branch_id=? AND profile_id=?",
                                    (body.replaces,branch.id,body.profile_id))
                if (status_at(conn,body.replaces)!="REVERSE" or
                    (original["start_day"],original["end_day"])!=(str(body.start),str(body.end))):
                    fail("Link the reversed payroll for the same branch, employee and period.",409)
            values = calculate(conn,branch.id,body)
            return conn.exec_driver_sql("""INSERT INTO payroll_runs(profile_id,branch_id,start_day,end_day,basic,overtime,bonus,allowance,
                deductions,recovery,gross,net,snapshot,replaces,actor_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (body.profile_id,branch.id,str(body.start),str(body.end),*values,body.replaces,actor["id"])).lastrowid
        return mutate(db,branch,"payroll",body,"DRAFT",None,write)

    @app.post("/payroll/{run_id}/transition")
    def transition(run_id:int, body:Transition, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            run = required(conn,"SELECT * FROM payroll_runs WHERE id=? AND branch_id=?",(run_id,branch.id))
            previous = status_at(conn,run_id)
            if (previous,body.action) not in {("DRAFT","SUBMIT"),("SUBMIT","APPROVE"),("APPROVE","REVERSE"),("DRAFT","REVERSE"),("SUBMIT","REVERSE")}:
                fail("This payroll transition is unavailable.",409)
            if body.action=="APPROVE":
                p = required(conn,"SELECT login_id FROM employment_profiles WHERE id=?",(run["profile_id"],))
                if actor["role"]!="OWNER" or p["login_id"]==actor["id"]:
                    fail("An owner other than the payee must approve payroll.",403)
                if run["recovery"]>advances(conn,branch.id,run["profile_id"]):
                    fail("Confirmed advance balance changed.",409)
                for item in json.loads(run["snapshot"]):
                    latest = latest_attendance(conn,run["profile_id"],item["day"])
                    if (latest["id"] if latest else None)!=item["attendance"]:
                        fail("Attendance changed. Cancel the draft and recalculate.",409)
            if body.action=="REVERSE":
                if row(conn,"""SELECT a.id FROM chakki_cost_allocations a JOIN journal_entries j ON j.id=a.entry_id
                    WHERE j.reference_type='PAYROLL_APPROVE' AND j.reference_id=?
                    AND (a.batch_id IS NULL OR NOT EXISTS(SELECT 1 FROM chakki_batch_events b
                                                          WHERE b.batch_id=a.batch_id AND b.action='CORRECT'))""",(str(run_id),)):
                    fail("This payroll has allocated Chakki costs. Resolve those allocations before reversing.",409)

                if actor["role"]!="OWNER" or any(paid(conn,run_id)):
                    fail("Only an owner can reverse an unsettled payroll.",409)
            event = conn.exec_driver_sql("INSERT INTO payroll_events(run_id,action,reason,actor_id) VALUES (?,?,?,?)",
                                        (run_id,body.action,body.reason,actor["id"])).lastrowid
            if body.action=="APPROVE" or (body.action=="REVERSE" and previous=="APPROVE"):
                sign = 1 if body.action=="APPROVE" else -1
                post(conn,branch.id,"PAYROLL_"+body.action,run_id,body.reason,actor["id"],
                     [("EXP_SALARIES",sign*run["gross"]),("OUTSTANDING_SALARIES",-sign*run["net"]),
                      ("EMPLOYEE_ADVANCES",-sign*run["recovery"]),("PAYROLL_DEDUCTIONS",-sign*run["deductions"])])
            return event
        return mutate(db,branch,"payroll",body,body.action,run_id,write)

    def disburse(conn,branch,actor,body,profile,run_id):
        account = funds(conn,branch,body.account_id)
        ref = " ".join(body.reference.casefold().split()) or None
        digital = account["method"]!="CASH"
        if not body.amount or (digital and not ref):
            fail("Enter a positive amount and the digital reference where required.")
        if ref and (row(conn,"SELECT id FROM payroll_disbursements WHERE account_id=? AND reference=?",(account["id"],ref))
                    or row(conn,"SELECT expense_id FROM expense_payment_references WHERE account_id=? AND reference_key=?",(account["id"],ref))
                    or row(conn,"SELECT id FROM supplier_payments WHERE account_id=? AND reference_key=?",(account["id"],ref))
                    or row(conn,"SELECT event_id FROM finance_references WHERE account_id=? AND direction='OUT' AND reference_key=?",(account["id"],ref))
                    or row(conn,"SELECT id FROM credit_entries WHERE kind='REFUND' AND reference=?",(f"{account['id']}:{ref}",))):
            fail("The outgoing account reference was already used.",409)
        amount = cash(body.amount)
        if run_id:
            run = required(conn,"SELECT * FROM payroll_runs WHERE id=? AND branch_id=?",(run_id,branch))
            if status_at(conn,run_id)!="APPROVE" or amount+sum(paid(conn,run_id))>run["net"]:
                fail("The payroll cannot accept this payment.",409)
        event = conn.exec_driver_sql("""INSERT INTO payroll_disbursements(profile_id,run_id,branch_id,account_id,amount,reference,actor_id,status)
                VALUES (?,?,?,?,?,?,?,?)""",(profile,run_id,branch,account["id"],amount,ref,actor["id"],"PENDING" if digital else "CONFIRMED")).lastrowid
        if not digital:
            post_payment(conn,branch,event,actor["id"],run_id,account["id"],amount,body.reason)
        return event

    def post_payment(conn,branch,event,actor,run,account_id,amount,reason):
        post(conn,branch,"PAYROLL_DISBURSEMENT",event,reason,actor,[
            ("OUTSTANDING_SALARIES" if run else "EMPLOYEE_ADVANCES",amount),(funds_code(account_id),-amount)])

    @app.post("/employment/{profile_id}/advances")
    def advance(profile_id:int, body:Payment, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            if actor["role"]!="OWNER":
                fail("Only owners can issue an advance.",403)
            term = scoped_terms(conn,branch.id,profile_id,pk_date())
            if term["status"]!="ACTIVE":
                fail("Salary advance requires active employment.")
            return disburse(conn,branch.id,actor,body,profile_id,None)
        return mutate(db,branch,"payroll",body,"ADVANCE",profile_id,write)

    @app.post("/payroll/{run_id}/payments")
    def settlement(run_id:int, body:Payment, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            run = required(conn,"SELECT profile_id FROM payroll_runs WHERE id=? AND branch_id=?",(run_id,branch.id))
            return disburse(conn,branch.id,actor,body,run["profile_id"],run_id)
        return mutate(db,branch,"payroll",body,"PAYMENT",run_id,write)

    @app.post("/payroll/payments/{payment_id}/decision")
    def verify(payment_id:int, body:Verify, branch=Depends(branch_scope), db=Depends(require_schema)):
        def write(conn,actor,key):
            item = required(conn,"SELECT * FROM payroll_disbursements WHERE id=? AND branch_id=?",(payment_id,branch.id))
            if not body.checked or item["status"]!="PENDING" or row(conn,"SELECT payment_id FROM payroll_payment_decisions WHERE payment_id=?",(payment_id,)):
                fail("Check the external evidence for a pending payment before deciding.",409)
            if actor["id"]==item["actor_id"] and actor["role"]!="OWNER":
                fail("Another authorized employee must verify this payment.",403)
            conn.exec_driver_sql("INSERT INTO payroll_payment_decisions(payment_id,status,reason,actor_id) VALUES (?,?,?,?)",
                                 (payment_id,body.status,body.reason,actor["id"]))
            if body.status=="CONFIRMED":
                post_payment(conn,branch.id,payment_id,actor["id"],item["run_id"],item["account_id"],item["amount"],body.reason)
            return payment_id
        return mutate(db,branch,"payroll",body,"VERIFY",payment_id,write)

    @app.get("/payroll")
    def history(start:date|None=None,end:date|None=None,profile_id:int|None=None,export:Literal["csv"]|None=None,
                branch=Depends(branch_scope),db=Depends(require_schema)):
        actor,grants = readers(db)
        full = "payroll" in grants
        if not full and ("own_payslips" not in grants or export):
            authorize(db,"payroll")
        connection = db.connection()
        values = []
        for run in records(connection,"""SELECT r.*,p.name FROM payroll_runs r JOIN employment_profiles p ON p.id=r.profile_id
            WHERE r.branch_id=? AND r.start_day<=? AND r.end_day>=? AND (? IS NULL OR r.profile_id=?)
            AND (? OR p.login_id=?) ORDER BY r.id DESC""",(branch.id,str(end or date.max),str(start or date.min),profile_id,profile_id,full,actor["id"])):
            state = status_at(connection,run["id"])
            if not full and state not in {"APPROVE","REVERSE"}:
                continue
            confirmed,pending = paid(connection,run["id"])
            due = run["net"]-confirmed if state=="APPROVE" else 0
            status = {"DRAFT":"DRAFT","SUBMIT":"PENDING_APPROVAL","REVERSE":"REVERSED"}.get(state)
            if state=="APPROVE":
                status = "PAID" if not due else "PARTIALLY_PAID" if confirmed else "APPROVED"
            payments = [dict(x) for x in records(connection,"""SELECT p.id,p.amount,p.reference,p.created_at,
                coalesce(d.status,p.status) status,a.name account FROM payroll_disbursements p
                JOIN receiving_accounts a ON a.id=p.account_id LEFT JOIN payroll_payment_decisions d ON d.payment_id=p.id
                WHERE p.run_id=?""",(run["id"],))]
            values.append({**run,"state":status,"paid":confirmed,"pending":pending,"outstanding":due,"payments":payments})
        if export:
            csvfile = io.StringIO()
            writer = csv.writer(csvfile)
            columns = ("id","name","start_day","end_day","state","basic","overtime","bonus","allowance","deductions","recovery","gross","net","paid","outstanding")
            writer.writerow(columns)
            for item in values:
                writer.writerow(csv_value("amount" if i>=5 else "",item[key]) for i,key in enumerate(columns))
            return Response("\ufeff"+csvfile.getvalue(),media_type="text/csv",headers={"Content-Disposition":'attachment; filename="payroll.csv"',"Cache-Control":"private, no-store"})
        advance_rows = [dict(x) for x in records(connection,"""SELECT d.id,d.profile_id,d.amount,d.reference,d.created_at,
            p.name,a.name account,coalesce(v.status,d.status) status,v.reason decision_reason
            FROM payroll_disbursements d JOIN employment_profiles p ON p.id=d.profile_id JOIN receiving_accounts a ON a.id=d.account_id
            LEFT JOIN payroll_payment_decisions v ON v.payment_id=d.id WHERE d.branch_id=? AND d.run_id IS NULL
            AND (? IS NULL OR d.profile_id=?) AND date(d.created_at,'+5 hours') BETWEEN ? AND ? ORDER BY d.id DESC""",
            (branch.id,profile_id,profile_id,str(start or date.min),str(end or date.max)))] if full else []
        return {"branch":branch.name,"runs":values,"advances":advance_rows,
                "approved_total":str(sum(x["gross"] for x in values if x["state"] in {"APPROVED","PARTIALLY_PAID","PAID"})),
                "salary_expense":str(sum(int(value) for value, in connection.exec_driver_sql("""SELECT amount FROM general_ledger
                    WHERE branch_id=? AND code='EXP_SALARIES' AND business_date BETWEEN ? AND ?""",
                    (branch.id,str(start or date.fromisoformat(pk_date()).replace(day=1)),str(end or date.max))))) if full and profile_id is None else None,
                "paid_total":str(sum(x["paid"] for x in values)),"outstanding_total":str(sum(x["outstanding"] for x in values))}
