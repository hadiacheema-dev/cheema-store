"""Append-only branch journals. Positive amounts are debits."""
from datetime import date, datetime, timedelta, timezone

from fastapi import Depends
from sqlalchemy.exc import IntegrityError

from api_errors import ApiError

from auth import authorize
from inventory_costing import rounded_ratio

CHART = {
    "INTERBRANCH_STOCK_TRANSIT": ("Inter-branch inventory in transit", "ASSET"),
    "INTERBRANCH_FUNDS_TRANSIT": ("Inter-branch funds in transit", "ASSET"),
    "INTERBRANCH_DUE_FROM": ("Due from other branches", "ASSET"),
    "INTERBRANCH_DUE_TO": ("Due to other branches", "LIABILITY"),
    "INTERBRANCH_ROUNDING": ("Internal transfer cost rounding", "EQUITY"),
    "INTERBRANCH_LOSS": ("Approved inter-branch transfer losses", "EXPENSE"),
    "FUNDS_CLEARING": ("Funds in transit", "ASSET"),
    "SALES_REFUNDS": ("Customer refunds", "REVENUE"),
    "EXP_WATER": ("Water", "EXPENSE"),
    "EXPENSE_PAYABLE": ("Operating and capital expense payables", "LIABILITY"),
    "EXPENSE_REVIEW": ("Paid expenses awaiting classification or recovery", "ASSET"),
    "CAPITAL_ASSETS": ("Capital equipment and machinery", "ASSET"),
    "CASH_VARIANCE_EXPENSE": ("Approved cash shortages", "EXPENSE"),
    "CASH_VARIANCE_INCOME": ("Approved cash surpluses", "REVENUE"),
    "CHAKKI_WIP": ("Chakki work in progress", "ASSET"),
    "CHAKKI_ABNORMAL_LOSS": ("Abnormal production loss", "EXPENSE"),
    "GRINDING_DIRECT": ("Direct grinding service costs", "EXPENSE"),
    "INVENTORY": ("Inventory", "ASSET"),
    "CUSTOMER_RECEIVABLES": ("Customer receivables", "ASSET"),
    "BAD_DEBT": ("Bad debt write-offs", "EXPENSE"),
    "CREDIT_VARIANCE": ("Customer receivable corrections", "EXPENSE"),
    "SUPPLIER_ADVANCES": ("Supplier advances", "ASSET"),
    "OTHER_ASSETS": ("Other assets", "ASSET"),
    "SUPPLIER_CREDIT": ("Supplier refunds due", "ASSET"),
    "SUPPLIER_PAYABLE": ("Supplier payables", "LIABILITY"),
    "CUSTOMER_DEPOSITS": ("Customer deposits", "LIABILITY"),
    "EMPLOYEE_ADVANCES": ("Employee salary advances", "ASSET"),
    "PAYROLL_DEDUCTIONS": ("Authorized payroll deductions payable", "LIABILITY"),
    "OUTSTANDING_SALARIES": ("Outstanding salaries", "LIABILITY"),
    "OTHER_LIABILITIES": ("Other liabilities", "LIABILITY"),
    "OWNER_CAPITAL": ("Owner capital", "EQUITY"),
    "OWNER_WITHDRAWALS": ("Owner withdrawals", "EQUITY"),
    "RETAINED_EARNINGS": ("Retained earnings", "EQUITY"),
    "OPENING": ("Opening balance equity", "EQUITY"),
    "SALES": ("Merchandise sales", "REVENUE"),
    "SERVICES": ("Grinding service revenue", "REVENUE"),
    "OTHER_INCOME": ("Other business income", "REVENUE"),
    "COGS": ("Merchandise carrying cost", "EXPENSE"),
    "CHAKKI_PRODUCTION_COST": ("Future chakki production costs", "EXPENSE"),
    "INVENTORY_VARIANCE": ("Inventory cost adjustments and return variance", "EXPENSE"),
    "SUPPLIER_VARIANCE": ("Supplier balance corrections", "EXPENSE"),
    "EXP_SALARIES": ("Salaries", "EXPENSE"),
    "EXP_ELECTRICITY": ("Electricity", "EXPENSE"),
    "EXP_RENT": ("Rent", "EXPENSE"),
    "EXP_MEALS": ("Employee meals", "EXPENSE"),
    "EXP_TRANSPORT": ("Transport", "EXPENSE"),
    "EXP_MAINTENANCE": ("Maintenance", "EXPENSE"),
    "EXP_PACKAGING": ("Packaging", "EXPENSE"),
    "EXP_TELECOM": ("Internet and telephone", "EXPENSE"),
    "EXP_MISC": ("Miscellaneous expenses", "EXPENSE"),
}
FUNDS = {"CASH":"Cash register","JAZZCASH":"JazzCash","EASYPAISA":"EasyPaisa","BANK_TRANSFER":"Bank account"}


def pk_date():
    return datetime.now(timezone(timedelta(hours=5))).date().isoformat()


def execute(db, sql, params=()):
    return db.exec_driver_sql(sql,params) if hasattr(db,"exec_driver_sql") else db.execute(sql,params)


def account(db, branch, code):
    existing = execute(db,"SELECT id FROM ledger_accounts WHERE branch_id=? AND code=?",(branch,code)).fetchone()
    if existing is not None:
        return existing[0]
    if code.startswith("FUNDS:"):
        reference = int(code.split(":")[1])
        funds = execute(db,"SELECT name,method FROM receiving_accounts WHERE branch_id=? AND id=?",
                                   (branch,reference)).fetchone()
        label,category = f"{FUNDS[funds[1]]} · {funds[0]}","ASSET"
    else:
        label,category = CHART[code]
    return execute(db,"INSERT INTO ledger_accounts(branch_id,code,name,category) VALUES (?,?,?,?)",
                              (branch,code,label,category)).lastrowid


def post(db, branch, kind, reference, description, actor, lines, business_date=None):
    combined = {}
    for code, amount in lines:
        combined[code] = combined.get(code,0)+amount
    entries = [(code,amount) for code,amount in combined.items() if amount]
    if not entries:
        return
    if sum(amount for _,amount in entries):
        raise ValueError("Unbalanced journal entry")
    journal = execute(db,"""INSERT INTO journal_entries
        (branch_id,reference_type,reference_id,description,actor_id,business_date) VALUES (?,?,?,?,?,?)""",
        (branch,kind,str(reference),description,actor,business_date or pk_date())).lastrowid
    for index,(code,amount) in enumerate(entries,1):
        execute(db,"INSERT INTO journal_lines(entry_id,branch_id,line,account_id,amount) VALUES (?,?,?,?,?)",
                           (journal,branch,index,account(db,branch,code),str(amount)))
    try:
        execute(db,"INSERT INTO journal_postings VALUES (?)",(journal,))
    except IntegrityError as error:
        if "Reopen the approved cash closing before posting" in str(error.orig):
            raise ApiError(409,"Register closed","register_closed","An owner must reopen the approved register closing before posting cash for this date.") from error
        raise
    return journal


def carrying_paisa(db, inventory_id):
    value = db.exec_driver_sql("SELECT carrying FROM inventory_costs WHERE inventory_id=?",(inventory_id,)).scalar()
    return rounded_ratio(int(value),1000) if value else 0


def initialize_ledger(db):
    for (branch,) in db.exec_driver_sql("SELECT id FROM branches").all():
        for code in CHART:
            account(db,branch,code)
        for (funds,) in db.exec_driver_sql("SELECT id FROM receiving_accounts WHERE branch_id=?",(branch,)).all():
            account(db,branch,f"FUNDS:{funds}")
        # Seed only amounts that can be established from the operational subledgers.
        values = db.exec_driver_sql("""SELECT c.carrying FROM inventory_costs c JOIN branch_inventory i
            ON i.id=c.inventory_id WHERE i.branch_id=?""",(branch,))
        inventory = sum(rounded_ratio(int(carrying),1000) for (carrying,) in values)
        lines = [("INVENTORY",inventory)]
        from purchases import balances
        for purchase in db.exec_driver_sql("SELECT * FROM purchases WHERE branch_id=?",(branch,)).mappings():
            outstanding = balances(db,purchase,with_credits=False)[3]
            lines.append(("SUPPLIER_PAYABLE",-outstanding) if outstanding>=0 else ("SUPPLIER_CREDIT",-outstanding))
        adjustments = db.exec_driver_sql("SELECT amount FROM supplier_adjustments WHERE branch_id=?",(branch,))
        lines.extend(("SUPPLIER_PAYABLE",-amount) for (amount,) in adjustments)
        for payment in db.exec_driver_sql("""SELECT p.amount FROM sale_payments p JOIN sale_holds h ON h.sale_id=p.sale_id
            LEFT JOIN sale_releases r ON r.sale_id=h.sale_id LEFT JOIN payment_decisions d ON d.payment_id=p.id
            WHERE p.branch_id=? AND r.sale_id IS NULL AND coalesce(d.status,p.status) IN ('VERIFIED','RECEIVED')""",(branch,)):
            lines.append(("CUSTOMER_DEPOSITS",-payment.amount))
        lines.append(("OPENING",-sum(value for _,value in lines)))
        post(db,branch,"CUTOVER",branch,"Opening estimates from operational subledgers",None,lines)


def funds_payment(db, branch, kind, payment_id, amount, funds_id, actor):
    if kind=="SUPPLIER_PAYMENT":
        lines = [("SUPPLIER_PAYABLE",amount),(f"FUNDS:{funds_id}",-amount)]
    else:
        lines = [(f"FUNDS:{funds_id}",amount),("CUSTOMER_DEPOSITS",-amount)]
    post(db,branch,kind,payment_id,"Confirmed "+kind.lower().replace("_"," "),actor,lines)


def sale_revenue(db, sale, actor, cost, credit=0):
    branch = sale["branch_id"]
    service = db.exec_driver_sql("SELECT coalesce(sum(line_total),0) FROM sale_items WHERE sale_id=? AND purchase_cost IS NULL",
                                (sale["id"],)).scalar_one()
    total = sale["total"]
    post(db,branch,"SALE_RELEASE",sale["id"],sale["invoice_number"],actor,
         [("CUSTOMER_DEPOSITS",total-credit),("CUSTOMER_RECEIVABLES",credit),
          ("SALES",service-total),("SERVICES",-service),
          ("COGS",cost),("INVENTORY",-cost)])


def account_balances(db, branch, start, end):
    balances = {}
    for account_id, amount in db.exec_driver_sql("""SELECT account_id,amount FROM general_ledger
        WHERE branch_id=? AND business_date BETWEEN ? AND ?""",(branch,start,end)):
        balances[account_id] = balances.get(account_id,0)+int(amount)
    return balances


def reporting_section(code, category):
    if code in {"COGS","CHAKKI_PRODUCTION_COST","CHAKKI_ABNORMAL_LOSS","GRINDING_DIRECT","INVENTORY_VARIANCE"}:
        return "COST_OF_GOODS_SOLD"
    if category=="EXPENSE":
        return "OPERATING_EXPENSE"
    return category


def register_accounting_routes(app, branch_scope, require_schema):
    @app.get("/accounting/accounts")
    def accounts(branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"accounting")
        return [{**r,"name":CHART.get(r["code"],(r["name"],))[0],
                 "section":reporting_section(r["code"],r["category"])} for r in db.connection().exec_driver_sql("SELECT * FROM ledger_accounts WHERE branch_id=? ORDER BY category,code",
                                                               (branch.id,)).mappings()]

    @app.get("/accounting/trial-balance")
    def trial_balance(through:date|None=None, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"accounting")
        connection = db.connection()
        cutoff = str(through or pk_date())
        balances = account_balances(connection,branch.id,date.min.isoformat(),cutoff)
        from accounting_opening import opening_accounts
        opening = {item["code"]:item["status"] for item in opening_accounts(connection,branch.id,cutoff)}
        data = []
        debit_total = credit_total = 0
        for row in connection.exec_driver_sql("SELECT * FROM ledger_accounts WHERE branch_id=? ORDER BY category,code",
                                              (branch.id,)).mappings():
            balance = balances.get(row["id"],0)
            debit,credit = max(0,balance),max(0,-balance)
            debit_total += debit
            credit_total += credit
            data.append({**row,"name":CHART.get(row["code"],(row["name"],))[0],"balance":str(balance),"debit":str(debit),"credit":str(credit),
                         "section":reporting_section(row["code"],row["category"]),
                         "opening_status":opening.get(row["code"])})
        return {"branch":branch.name,"accounts":data,"debit":str(debit_total),"credit":str(credit_total)}

    @app.get("/accounting/ledger")
    def ledger(before_id:int=9223372036854775807, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"accounting")
        records = db.connection().exec_driver_sql("""SELECT e.* FROM journal_entries e JOIN journal_postings p ON p.entry_id=e.id
            WHERE e.branch_id=? AND e.id<? ORDER BY e.id DESC LIMIT 51""",(branch.id,before_id)).mappings().all()
        result = []
        for journal in records[:50]:
            lines = db.connection().exec_driver_sql("""SELECT g.amount,g.code,a.name FROM general_ledger g
                JOIN ledger_accounts a ON a.id=g.account_id WHERE entry_id=? ORDER BY line""",(journal["id"],)).mappings()
            result.append({**journal,"lines":[dict(line) for line in lines]})
        return {"records":result,"next_before_id":records[49]["id"] if len(records)>50 else None}

    @app.get("/accounting/profit-loss")
    def profit_loss(start:date|None=None, end:date|None=None, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"accounting")
        connection = db.connection()
        balances = account_balances(connection,branch.id,str(start or date.min),str(end or pk_date()))
        lines = []
        revenue = expenses = cost_of_goods = 0
        for row in connection.exec_driver_sql("""SELECT id,code,name,category FROM ledger_accounts WHERE branch_id=?
            AND category IN ('REVENUE','EXPENSE') ORDER BY category,code""",(branch.id,)).mappings():
            balance = balances.get(row["id"],0)
            if balance:
                section = reporting_section(row["code"],row["category"])
                lines.append({**row,"name":CHART[row["code"]][0],"balance":str(balance),"section":section})
                if row["category"]=="REVENUE":
                    revenue -= balance
                elif section=="COST_OF_GOODS_SOLD":
                    cost_of_goods += balance
                else:
                    expenses += balance
        return {"lines":lines,"revenue":str(revenue),"expenses":str(expenses+cost_of_goods),
                "cost_of_goods":str(cost_of_goods),"operating_expenses":str(expenses),
                "gross_profit":str(revenue-cost_of_goods),"net":str(revenue-expenses-cost_of_goods)}

    from accounting_opening import register_opening_routes
    register_opening_routes(app,branch_scope,require_schema)
