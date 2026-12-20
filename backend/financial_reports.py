"""Financial reporting over one authorized, consistent SQLite snapshot."""
from collections import defaultdict
from datetime import date, timedelta
import csv
import io
import json
from typing import Literal

from fastapi import Depends
from fastapi.responses import Response

from accounting import CHART, pk_date, reporting_section
from accounting_opening import opening_accounts
from api_errors import ApiError
from auth import account_branches, authorize
from inventory_costing import rounded_ratio

REPORTS = {
    "profit-loss": "Profit and Loss Statement", "balance-sheet": "Balance Sheet", "trial-balance": "Trial Balance",
    "ledger": "General Ledger", "funds-movement": "Cash and Funds Movement", "inventory": "Inventory Valuation",
    "supplier-payables": "Supplier Payable Summary", "customer-deposits": "Customer Deposit Summary",
    "outstanding-payments": "Outstanding Payment Summary", "reconciliation": "Financial Reconciliation",
}
METHOD_KEYS = {"CASH":"cash","JAZZCASH":"jazzcash","EASYPAISA":"easypaisa","BANK_TRANSFER":"bank"}
COST_CODES = {"COGS","CHAKKI_PRODUCTION_COST","CHAKKI_ABNORMAL_LOSS","GRINDING_DIRECT","INVENTORY_VARIANCE"}


def sql(db, statement, args=()):
    return db.exec_driver_sql(statement,args).mappings()


def decimal_strings(item):
    return {k:str(v) if type(v) is int else v for k,v in item.items()}


def table(title, columns, rows):
    return {"title":title,"columns":columns,"rows":[decimal_strings(row) for row in rows]}


def report_error(message, status=422):
    raise ApiError(status,"Financial report unavailable","report_unavailable",message)


def period_range(period, start, end):
    today = date.fromisoformat(pk_date())
    end = end or today
    if period=="custom":
        if not start:
            report_error("Enter a start date for a custom range.")
    elif period=="daily":
        start = end
    elif period=="weekly":
        start = end-timedelta(days=end.weekday())
    elif period=="monthly":
        start = end.replace(day=1)
    else:
        start = end.replace(month=1,day=1)
    if start>end or end>today:
        report_error("Choose a valid range ending on or before today's Pakistan business date.")
    return start.isoformat(),end.isoformat(),today.isoformat()


class BranchReport:
    def __init__(self, db, branch, start, end, today, detail):
        self.db = db
        self.branch = branch["id"]
        self.name = branch["name"]
        self.end = end
        self.today = today
        # The owner Home page shows totals only, so the database adds them up instead of reading every line.
        totals_only = detail == "totals"
        self.opening = [] if totals_only else opening_accounts(db,self.branch,end)
        self.accounts = {r["code"]:dict(r) for r in sql(db,"""SELECT a.*, r.method FROM ledger_accounts a
            LEFT JOIN receiving_accounts r ON r.branch_id=a.branch_id AND a.code='FUNDS:'||r.id
            WHERE a.branch_id=? ORDER BY a.category,a.code""",(self.branch,))}
        self.before = defaultdict(int)
        self.activity = defaultdict(int)
        self.after = defaultdict(int)
        self.totals = defaultdict(int)
        selected_codes = {code for code,item in self.accounts.items() if item["method"]} | {"FUNDS_CLEARING"}
        self.ledger_rows = []
        self.fund_rows = []
        self.journals = 0
        self.journal_errors = []
        groups = defaultdict(list)
        if totals_only:
            for row in sql(db,"""SELECT code,sum(cast(amount AS integer)) total,
                sum(CASE WHEN business_date>=? THEN cast(amount AS integer) ELSE 0 END) period
                FROM general_ledger WHERE branch_id=? AND business_date<=? GROUP BY code""",(start,self.branch,end)):
                self.after[row["code"]] = row["total"]
                self.activity[row["code"]] = row["period"]
                self.before[row["code"]] = row["total"]-row["period"]
        for entry in () if totals_only else sql(db,"""SELECT * FROM general_ledger WHERE branch_id=? AND business_date<=?
            ORDER BY business_date,entry_id,line""",(self.branch,end)):
            code, amount = entry["code"],int(entry["amount"])
            self.after[code] += amount
            groups[entry["entry_id"]].append(amount)
            if entry["business_date"]<start:
                self.before[code] += amount
                continue
            self.activity[code] += amount
            if detail in {"ledger","funds-movement"}:
                record = {"branch":self.name,"date":entry["business_date"],"entry":entry["entry_id"],
                          "reference":entry["reference_type"]+" "+entry["reference_id"],"description":entry["description"],
                          "account":self.account_name(code),"debit":max(0,amount),"credit":max(0,-amount)}
                if detail=="ledger":
                    self.ledger_rows.append(record)
                if detail=="funds-movement" and code in selected_codes:
                    self.fund_rows.append(record)
        self.journals = len(groups)
        for entry_id, amounts in groups.items():
            self.totals["journal_debits"] += sum(a for a in amounts if a>0)
            self.totals["journal_credits"] += -sum(a for a in amounts if a<0)
            if len(amounts)<2 or sum(amounts):
                self.journal_errors.append(entry_id)
        self.inventory_rows = []
        self.supplier_rows = []
        self.deposit_rows = []
        self.outstanding_rows = []

    def account_name(self, code):
        return CHART.get(code,(self.accounts[code]["name"],))[0]

    def statements(self):
        a = self.activity
        self.totals.update(
            merchandise=-a["SALES"],grinding=-a["SERVICES"],other_income=-a["OTHER_INCOME"]-a["CASH_VARIANCE_INCOME"],
            sales_refunds=a["SALES_REFUNDS"],cogs=sum(a[code] for code in COST_CODES),
            operating_expenses=sum(a[code] for code,item in self.accounts.items()
                                   if reporting_section(code,item["category"])=="OPERATING_EXPENSE"),
            supplier_liabilities=-self.after["SUPPLIER_PAYABLE"],customer_deposits=-self.after["CUSTOMER_DEPOSITS"],
            salary_expense=a["EXP_SALARIES"],outstanding_salaries=-self.after["OUTSTANDING_SALARIES"],
            employee_advances=self.after["EMPLOYEE_ADVANCES"],
            inventory_carrying=self.after["INVENTORY"],funds_in_transit=self.after["FUNDS_CLEARING"],
            interbranch_inventory_in_transit=self.after["INTERBRANCH_STOCK_TRANSIT"],
            interbranch_funds_in_transit=self.after["INTERBRANCH_FUNDS_TRANSIT"],
        )
        self.totals["recognized_revenue"]=self.totals["merchandise"]+self.totals["grinding"]
        self.totals["net_sales"]=self.totals["recognized_revenue"]-self.totals["sales_refunds"]
        self.totals["gross_profit"]=self.totals["net_sales"]-self.totals["cogs"]
        self.totals["net_profit"]=self.totals["gross_profit"]+self.totals["other_income"]-self.totals["operating_expenses"]
        for code, item in self.accounts.items():
            if item["method"]:
                self.totals[METHOD_KEYS[item["method"]]] += self.after[code]
            group = item["category"].lower()
            self.totals[group] += self.after[code] if group=="asset" else -self.after[code]
        self.totals["current_earnings"] = self.totals["revenue"]+self.totals["expense"]
        self.totals["equity_total"] = self.totals["equity"]+self.totals["current_earnings"]
        self.totals["sheet_difference"] = self.totals["asset"]-self.totals["liability"]-self.totals["equity_total"]

    def funding(self, start):
        self.totals["confirmed_receipts"] += self.db.exec_driver_sql("""SELECT coalesce(sum(amount),0)
            FROM general_ledger WHERE branch_id=? AND business_date BETWEEN ? AND ?
            AND reference_type='UDHAAR_RECEIPT' AND code LIKE 'FUNDS:%'""",
            (self.branch,start,self.end)).scalar_one()
        for item in sql(self.db,"""SELECT p.sale_id,p.method,p.amount,p.status,d.status decision,d.decided_at,
            date(p.recorded_at,'+5 hours') recorded,date(d.decided_at,'+5 hours') decided,
            CASE WHEN p.status='RECEIVED' THEN date(p.recorded_at,'+5 hours')
                 WHEN d.status='VERIFIED' THEN date(d.decided_at,'+5 hours') END confirmed
            FROM sale_payments p LEFT JOIN payment_decisions d ON d.payment_id=p.id
            WHERE p.branch_id=? AND date(p.recorded_at,'+5 hours')<=?""",(self.branch,self.end)):
            sid = item["sale_id"]
            record = self.invoice_payments[sid]
            if item["confirmed"] and item["confirmed"]<=self.end:
                record["confirmed"] += item["amount"]
                if item["confirmed"]>=start:
                    self.totals["confirmed_receipts"] += item["amount"]
            elif item["status"]=="PENDING_VERIFICATION" and (not item["decided"] or item["decided"]>self.end):
                record["pending"] += item["amount"]
        for item in sql(self.db,"""SELECT f.*,p.sale_id, date(f.created_at,'+5 hours') started,
            (SELECT d.status FROM finance_decisions d WHERE d.event_id=f.id AND date(d.created_at,'+5 hours')<=?
                ORDER BY d.id DESC LIMIT 1) end_status
            FROM finance_events f LEFT JOIN sale_payments p ON p.id=f.customer_payment
            WHERE f.branch_id=? AND date(f.created_at,'+5 hours')<=? AND f.kind IN ('TRANSFER','CUSTOMER_REFUND','SUPPLIER_REFUND')""",
            (self.end,self.branch,self.end)):
            status = item["end_status"] or item["initial_status"]
            pending = status in {"REQUESTED","PENDING_VERIFICATION"}
            if item["kind"]=="TRANSFER":
                if pending:
                    self.totals["transfer_expected"] += item["amount"]
            elif pending:
                self.totals["pending_refunds"] += item["amount"]
                if item["sale_id"] is not None:
                    self.invoice_payments[item["sale_id"]]["refund_pending"] += item["amount"]
            elif item["sale_id"] is not None and status=="CONFIRMED":
                self.invoice_payments[item["sale_id"]]["refunded"] += item["amount"]

    def invoices(self, start):
        self.invoice_payments = defaultdict(lambda: defaultdict(int))
        self.funding(start)
        for sale in sql(self.db,"""SELECT s.id,s.invoice_number,s.total,date(s.created_at,'+5 hours') issued,
            h.sale_id held,date(r.released_at,'+5 hours') released FROM sales s
            LEFT JOIN sale_holds h ON h.sale_id=s.id LEFT JOIN sale_releases r ON r.sale_id=s.id
            WHERE s.branch_id=? AND date(s.created_at,'+5 hours')<=? AND NOT EXISTS(SELECT 1 FROM grinding_orders g
                JOIN grinding_events e ON e.order_id=g.id WHERE g.sale_id=s.id AND e.action='CANCELLED'
                AND date(e.created_at,'+5 hours')<=?) ORDER BY s.created_at,s.id""",(self.branch,self.end,self.end)):
            values = self.invoice_payments[sale["id"]]
            confirmed = values["confirmed"]-values["refunded"]
            pending = values["pending"]
            held = sale["held"] is not None and (not sale["released"] or sale["released"]>self.end)
            self.totals["pending_digital"] += pending
            due = max(0,sale["total"]-confirmed) if held else 0
            self.totals["outstanding_payments"] += due
            record = {"branch":self.name,"invoice":sale["invoice_number"],"date":sale["issued"],"total":sale["total"],
                      "confirmed":confirmed,"pending":pending,"outstanding":due,"pending_refund":values["refund_pending"]}
            if held and confirmed:
                self.totals["deposit_expected"] += confirmed
                self.deposit_rows.append(record)
            if due or pending or values["refund_pending"]:
                self.outstanding_rows.append(record)

    def supplier_obligations(self):
        # Reconstruct balances at cutoff using recorded event dates, including still-pending verification.
        data = defaultdict(lambda: defaultdict(int))
        supplier_by_purchase = {}
        balances = {}
        cutoff = self.end
        for p in sql(self.db,"""SELECT p.id,p.supplier_id,p.total,s.name FROM purchases p JOIN suppliers s ON s.id=p.supplier_id
            WHERE p.branch_id=? AND date(p.created_at,'+5 hours')<=?""",(self.branch,cutoff)):
            supplier_by_purchase[p["id"]] = p["supplier_id"]
            balances[p["id"]] = p["total"]
            data[(p["supplier_id"],p["name"])]["purchases"] += p["total"]
        for change in sql(self.db,"""SELECT i.purchase_id,-r.credit amount FROM purchase_returns r JOIN purchase_items i ON i.id=r.item_id
            JOIN purchases p ON p.id=i.purchase_id WHERE p.branch_id=? AND date(r.created_at,'+5 hours')<=?
            UNION ALL SELECT t.purchase_id,-t.amount FROM supplier_payments t JOIN purchases p ON p.id=t.purchase_id
            LEFT JOIN supplier_payment_decisions d ON d.payment_id=t.id WHERE p.branch_id=? AND date(t.created_at,'+5 hours')<=?
            AND (t.method='CASH' OR (d.decision='VERIFIED' AND date(d.created_at,'+5 hours')<=?))""",
            (self.branch,cutoff,self.branch,cutoff,cutoff)):
            if change["purchase_id"] in balances:
                balances[change["purchase_id"]] += change["amount"]
        for event in sql(self.db,"""SELECT f.kind,f.amount,f.source_purchase,f.destination_purchase FROM finance_events f
            LEFT JOIN finance_events orig ON orig.id=f.original_event WHERE f.branch_id=? AND date(f.created_at,'+5 hours')<=?
            AND (f.kind='SUPPLIER_CREDIT' OR (f.kind='REVERSAL' AND orig.kind='SUPPLIER_CREDIT') OR
                 (f.kind='SUPPLIER_REFUND' AND EXISTS(SELECT 1 FROM finance_decisions d WHERE d.event_id=f.id
                   AND d.status='CONFIRMED' AND date(d.created_at,'+5 hours')<=?)))""",(self.branch,cutoff,cutoff)):
            direction = -1 if event["kind"]=="REVERSAL" else 1
            if event["source_purchase"] in balances:
                balances[event["source_purchase"]] += direction*event["amount"]
            if event["destination_purchase"] in balances:
                balances[event["destination_purchase"]] -= direction*event["amount"]
        by_id = {item[0]:item for item in data}
        for purchase, value in balances.items():
            ref = by_id[supplier_by_purchase[purchase]]
            data[ref]["payable"] += max(0,value)
            data[ref]["credit"] += max(0,-value)
        for item in sql(self.db,"""SELECT s.id,s.name,a.amount FROM supplier_adjustments a JOIN suppliers s ON s.id=a.supplier_id
            WHERE a.branch_id=? AND date(a.created_at,'+5 hours')<=?""",(self.branch,cutoff)):
            data[(item["id"],item["name"])]["adjustment"] += item["amount"]
        for (_,name), item in sorted(data.items()):
            payable = item["payable"]+item["adjustment"]
            self.totals["supplier_expected"] += payable
            self.totals["supplier_credit_expected"] += item["credit"]
            self.supplier_rows.append({"branch":self.name,"supplier":name,"purchases":item["purchases"],
                                       "adjustments":item["adjustment"],"payable":payable,"credit":item["credit"]})
        opening = next(item for item in self.opening if item["code"]=="SUPPLIER_PAYABLE")
        approval = opening["approval"]
        if approval and approval["status"]=="RECORDED":
            amount = int(approval["amount"])
            self.totals["supplier_expected"] += amount
            self.supplier_rows.append({"branch":self.name,"supplier":"Unallocated owner opening liability",
                                       "purchases":0,"adjustments":amount,"payable":amount,"credit":0})

    def inventory(self, detail):
        if self.end!=self.today:
            return
        for item in sql(self.db,"""SELECT p.name,p.unit,i.stock_quantity,c.carrying FROM branch_inventory i
            JOIN products p ON p.id=i.product_id LEFT JOIN inventory_costs c ON c.inventory_id=i.id
            WHERE i.branch_id=? AND p.product_type<>'SERVICE' ORDER BY p.name""",(self.branch,)):
            carrying = rounded_ratio(int(item["carrying"]),1000) if item["carrying"] is not None else 0
            self.totals["inventory_expected"] += carrying
            self.totals["inventory_missing_rows"] += int(item["carrying"] is None)
            if detail=="inventory":
                self.inventory_rows.append({"branch":self.name,"product":item["name"],"unit":item["unit"],
                                            "quantity":item["stock_quantity"],"carrying_value":carrying if item["carrying"] is not None else None})

    def verify_postings(self):
        exceptions = []
        journals = defaultdict(dict)
        for item in sql(self.db,"""SELECT reference_type,reference_id,code,amount FROM general_ledger
            WHERE branch_id=? AND business_date<=? AND reference_type IN
            ('TRANSFER_DISPATCH','FINANCE_TRANSFER','TRANSFER_RETURN','FINANCE_CUSTOMER_REFUND',
             'FINANCE_SUPPLIER_REFUND','FINANCE_REVERSAL','SUPPLIER_CREDIT_APPLIED')""",(self.branch,self.end)):
            journals[(item["reference_type"],item["reference_id"])][item["code"]] = int(item["amount"])
        for event in sql(self.db,"""SELECT f.*,orig.kind original_kind,s.id sale_id,h.sale_id held,r.released_at,
            (SELECT d.status FROM finance_decisions d WHERE d.event_id=f.id AND date(d.created_at,'+5 hours')<=?
                ORDER BY d.id DESC LIMIT 1) end_status,
            (SELECT d.created_at FROM finance_decisions d WHERE d.event_id=f.id AND d.status='CONFIRMED') confirmed_at
            FROM finance_events f LEFT JOIN finance_events orig ON orig.id=f.original_event
            LEFT JOIN sale_payments p ON p.id=f.customer_payment LEFT JOIN sales s ON s.id=p.sale_id
            LEFT JOIN sale_holds h ON h.sale_id=s.id LEFT JOIN sale_releases r ON r.sale_id=s.id
            WHERE f.branch_id=? AND date(f.created_at,'+5 hours')<=?""",(self.end,self.branch,self.end)):
            kind,status,amount = event["kind"],event["end_status"] or event["initial_status"],event["amount"]
            source = f"FUNDS:{event['source_account']}"
            destination = f"FUNDS:{event['destination_account']}"
            expected = {}
            if kind=="TRANSFER":
                expected["TRANSFER_DISPATCH"] = {"FUNDS_CLEARING":amount,source:-amount}
                if status=="CONFIRMED":
                    expected["FINANCE_TRANSFER"] = {destination:amount,"FUNDS_CLEARING":-amount}
                elif status=="REJECTED":
                    expected["TRANSFER_RETURN"] = {source:amount,"FUNDS_CLEARING":-amount}
            elif kind=="CUSTOMER_REFUND":
                if status=="CONFIRMED":
                    held = event["held"] is not None and (not event["released_at"] or event["released_at"]>=event["confirmed_at"])
                    # Same-second release and refund timestamps are disambiguated by immutable journal ordering.
                    if event["released_at"] and event["released_at"]==event["confirmed_at"]:
                        order = sql(self.db,"""SELECT reference_type FROM journal_entries WHERE branch_id=? AND
                            ((reference_type='SALE_RELEASE' AND reference_id=?) OR
                             (reference_type='FINANCE_CUSTOMER_REFUND' AND reference_id=?)) ORDER BY id""",
                            (self.branch,str(event["sale_id"]),str(event["id"]))).all()
                        if len(order)==2:
                            held = order[0]["reference_type"]=="FINANCE_CUSTOMER_REFUND"
                    expected["FINANCE_CUSTOMER_REFUND"] = {"CUSTOMER_DEPOSITS" if held else "SALES_REFUNDS":amount,source:-amount}
                else:
                    expected["FINANCE_CUSTOMER_REFUND"] = {}
            elif kind=="SUPPLIER_REFUND":
                expected["FINANCE_SUPPLIER_REFUND"] = {destination:amount,"SUPPLIER_CREDIT":-amount} if status=="CONFIRMED" else {}
            elif kind=="SUPPLIER_CREDIT":
                expected["SUPPLIER_CREDIT_APPLIED"] = {"SUPPLIER_PAYABLE":amount,"SUPPLIER_CREDIT":-amount}
            elif kind=="REVERSAL":
                expected["FINANCE_REVERSAL"] = {
                    "TRANSFER":{destination:amount,source:-amount},
                    "CAPITAL":{"OWNER_CAPITAL":amount,source:-amount},
                    "WITHDRAWAL":{destination:amount,"OWNER_WITHDRAWALS":-amount},
                    "SUPPLIER_CREDIT":{"SUPPLIER_CREDIT":amount,"SUPPLIER_PAYABLE":-amount},
                }.get(event["original_kind"],{})
            for journal, lines in expected.items():
                if journals.get((journal,str(event["id"])),{})!=lines:
                    exceptions.append({"branch":self.name,"reference":f"{journal} {event['id']}",
                                       "explanation":"Posted lines differ from the source event."})
        for item in sql(self.db,"""SELECT e.id FROM journal_entries e LEFT JOIN journal_postings p ON p.entry_id=e.id
            WHERE e.branch_id=? AND e.business_date<=? AND p.entry_id IS NULL""",(self.branch,self.end)):
            exceptions.append({"branch":self.name,"reference":f"Journal {item['id']}",
                               "explanation":"Journal header has no finalized posting."})
        return exceptions

    def comparisons(self):
        t = self.totals
        credit_deposits = self.db.exec_driver_sql("""SELECT coalesce(sum(d.deposit),0) FROM credit_receipt_decisions d
            JOIN credit_receipts r ON r.id=d.receipt_id WHERE r.branch_id=? AND date(d.created_at,'+5 hours')<=?""",
            (self.branch,self.end)).scalar_one()
        receivables = self.db.exec_driver_sql("""SELECT coalesce(sum(amount),0) FROM credit_entries
            WHERE branch_id=? AND business_date<=?""",(self.branch,self.end)).scalar_one()
        checks = [("Journal credits",t["journal_debits"],t["journal_credits"]),
                  ("Assets = liabilities + equity",t["asset"],t["liability"]+t["equity_total"]),
                  ("Supplier liabilities",t["supplier_expected"],t["supplier_liabilities"]),
                  ("Supplier credits and refunds due",t["supplier_credit_expected"],self.after["SUPPLIER_CREDIT"]),
                  ("Customer deposits",t["deposit_expected"]+credit_deposits,t["customer_deposits"]),
                  ("Customer receivables",receivables,self.after["CUSTOMER_RECEIVABLES"]),
                  ("Funds in transit",t["transfer_expected"],t["funds_in_transit"])]
        work_in_progress = 0
        for data, in self.db.exec_driver_sql("""SELECT e.data FROM chakki_batch_events e JOIN chakki_batches b ON b.id=e.batch_id
            WHERE b.branch_id=? AND e.action='START' AND date(e.created_at,'+5 hours')<=?
              AND NOT EXISTS(SELECT 1 FROM chakki_batch_events x WHERE x.batch_id=b.id
                AND x.action IN ('COMPLETE','CORRECT') AND date(x.created_at,'+5 hours')<=?)""",(self.branch,self.end,self.end)):
            work_in_progress += sum(item["paisa"] for item in json.loads(data))
        checks.append(("Chakki work in progress",work_in_progress,self.after["CHAKKI_WIP"]))
        checks.append(("Inventory carrying value",t["inventory_expected"] if self.end==self.today else None,t["inventory_carrying"]))
        from transfer_protocol import parse as parse_transfer
        transfer_totals=defaultdict(int)
        for payload, in self.db.exec_driver_sql("""SELECT payload FROM transfer_events WHERE branch_id=? AND date(created_at,'+5 hours')<=?
            AND json_extract(payload,'$.action') IN ('DISPATCH','CLEAR','RESTOCK')""",(self.branch,self.end)):
            event=parse_transfer(json.loads(payload))
            value=int(event.funds)+sum(int(line.paisa) for line in event.lines)
            transfer_totals[event.kind]+=value if event.action=='DISPATCH' else -value
        checks.extend((label,transfer_totals[kind],self.after[code]) for label,kind,code in (
            ('Inter-branch inventory in transit','STOCK','INTERBRANCH_STOCK_TRANSIT'),
            ('Inter-branch funds in transit','FUNDS','INTERBRANCH_FUNDS_TRANSIT')))
        return [{"branch":self.name,"account":name,"expected":expected,"posted":posted,
                 "difference":expected-posted if expected is not None else None} for name,expected,posted in checks]

    def flags(self):
        messages = []
        if any(row["status"]!="RECORDED" and row["status"] not in {"VERIFIED_ZERO","VERIFIED_EXISTING"} for row in self.opening):
            messages.append("Some opening balances are unverified.")
        configured = {row["method"] for row in self.opening}
        missing = [name for method,name in METHOD_KEYS.items() if method not in configured]
        if missing:
            messages.append("Funds account types awaiting configuration: "+", ".join(missing)+".")
        if any(r["code"]=="INVENTORY" and r["status"]=="ESTIMATED" for r in self.opening):
            messages.append("Opening inventory carrying value includes an unverified estimate.")
        snapshot = self.db.exec_driver_sql("SELECT report FROM accounting_migration_reconciliation WHERE branch_id=?",(self.branch,)).scalar()
        if snapshot:
            historical = json.loads(snapshot)
            if historical["review"] or any(int(item["difference"]) for item in historical.get("comparisons",[])):
                messages.append("Migration reconciliation contains unresolved review items.")
        if self.totals["pending_digital"]:
            messages.append("Customer digital payments await verification.")
        if self.totals["pending_refunds"]:
            messages.append("Customer or supplier refunds await completion.")
        if self.totals["inventory_missing_rows"]:
            messages.append("Some inventory records lack carrying costs.")
        messages.extend(("Operating expense totals reflect posted records. Verify that all expenses have been entered.",
                         "Payroll totals reflect approved postings. Verify that all pay periods are finalized.",
                         "Chakki profit is provisional where direct costs or production allocations are incomplete."))
        return [{"branch":self.name,"explanation":message} for message in messages]

LEDGER_COLUMNS = ["branch","date","entry","reference","description","account","debit","credit"]
INVOICE_COLUMNS = ["branch","invoice","date","total","confirmed","pending","outstanding","pending_refund"]
MONEY_COLUMNS = {"amount","balance","opening","movement","closing","debit","credit","total","confirmed","pending",
                 "outstanding","pending_refund","carrying_value","purchases","adjustments","payable","expected","posted","difference"}
OVERVIEW = {
    "recognized_revenue":"Recognized sales revenue","merchandise":"Merchandise revenue","grinding":"Grinding service revenue",
    "sales_refunds":"Recognized sales refunds","net_sales":"Net sales","cogs":"Cost of goods sold","gross_profit":"Gross profit",
    "operating_expenses":"Recorded operating expenses","net_profit":"Provisional net profit or loss",
    "confirmed_receipts":"Confirmed customer receipts","outstanding_payments":"Outstanding customer payments",
    "pending_digital":"Pending digital customer payments","supplier_liabilities":"Supplier liabilities",
    "customer_deposits":"Customer deposits","pending_refunds":"Pending customer and supplier refunds",
    "salary_expense":"Posted salary expense","outstanding_salaries":"Outstanding salaries","employee_advances":"Employee advances",
    "cash":"Recorded cash","jazzcash":"Recorded JazzCash","easypaisa":"Recorded EasyPaisa","bank":"Recorded bank",
    "funds_in_transit":"Funds in transit","inventory_carrying":"Inventory carrying value",
    "interbranch_inventory_in_transit":"Inter-branch inventory in transit",
    "interbranch_funds_in_transit":"Inter-branch funds in transit",
}


def eliminate_internal_balances(db, choices, end, totals):
    branches={item['id'] for item in choices}
    if len(branches)<2:
        return
    pairs=sql(db,"""SELECT f.branch_id source,t.branch_id destination,f.amount FROM general_ledger f JOIN general_ledger t
        ON t.reference_id=f.reference_id AND t.reference_type='BRANCH_TRANSFER_RECEIVE' AND t.code='INTERBRANCH_DUE_TO'
        WHERE f.reference_type='BRANCH_TRANSFER_CLEAR' AND f.code='INTERBRANCH_DUE_FROM'
        AND f.business_date<=? AND t.business_date<=?""",(end,end))
    matched=sum(int(item['amount']) for item in pairs if {item['source'],item['destination']}<=branches)
    totals['asset']-=matched
    totals['liability']-=matched
    totals['eliminated_internal_transfers']=matched


def report_tables(report, branches, totals):
    def collect(attr):
        return [row for branch in branches for row in getattr(branch,attr)]

    if report=="overview":
        return [table("Financial overview",["metric","amount"],({"metric":title,"amount":totals[key]} for key,title in OVERVIEW.items()))]
    if report=="profit-loss":
        keys = ("merchandise","grinding","recognized_revenue","sales_refunds","net_sales","cogs","gross_profit",
                "other_income","operating_expenses","net_profit")
        return [table("Statement",["metric","amount"],({"metric":OVERVIEW.get(key,"Other business income"),"amount":totals[key]} for key in keys)),
                table("Posted accounts",["branch","section","account","balance"],
                      ({"branch":b.name,"section":reporting_section(code,r["category"]),"account":b.account_name(code),
                        "balance":-b.activity[code] if r["category"]=="REVENUE" else b.activity[code]}
                       for b in branches for code,r in b.accounts.items() if r["category"] in {"REVENUE","EXPENSE"}))]
    if report=="balance-sheet":
        return [table("Balance sheet totals",["metric","amount"],({"metric":title,"amount":totals[key]} for key,title in (
                    ("asset","Assets"),("liability","Liabilities"),("equity","Posted equity"),
                    ("current_earnings","Earnings through reporting date"),("equity_total","Total equity"),
                    ("sheet_difference","Assets less liabilities and equity"),
                    ("eliminated_internal_transfers","Eliminated matching branch balances")))),
                table("Balance sheet accounts",["branch","section","account","balance"],(
                    {"branch":b.name,"section":r["category"],"account":b.account_name(code),
                     "balance":b.after[code] if r["category"]=="ASSET" else -b.after[code]}
                    for b in branches for code,r in b.accounts.items() if r["category"] in {"ASSET","LIABILITY","EQUITY"}))]
    if report=="trial-balance":
        rows = [{"branch":b.name,"account":b.account_name(code),"debit":max(0,b.after[code]),"credit":max(0,-b.after[code])}
                for b in branches for code in b.accounts]
        rows.append({"branch":"Total","account":"","debit":sum(r["debit"] for r in rows),"credit":sum(r["credit"] for r in rows)})
        return [table("Trial balance",["branch","account","debit","credit"],rows)]
    if report=="ledger":
        return [table("Posted journal lines",LEDGER_COLUMNS,collect("ledger_rows"))]
    if report=="funds-movement":
        balances = [{"branch":b.name,"account":b.account_name(code),"opening":b.before[code],"movement":b.activity[code],"closing":b.after[code]}
                    for b in branches for code,r in b.accounts.items() if r["method"] or code=="FUNDS_CLEARING"]
        return [table("Fund balances",["branch","account","opening","movement","closing"],balances),
                table("Posted fund movements",LEDGER_COLUMNS,collect("fund_rows"))]
    if report=="inventory":
        rows = [{"branch":b.name,"carrying_value":b.totals["inventory_carrying"]} for b in branches]
        return [table("Posted inventory value through report date",["branch","carrying_value"],rows),
                table("Current product carrying values",["branch","product","unit","quantity","carrying_value"],collect("inventory_rows"))]
    if report=="supplier-payables":
        return [table("Supplier balances",["branch","supplier","purchases","adjustments","payable","credit"],collect("supplier_rows"))]
    if report=="customer-deposits":
        return [table("Held invoices with confirmed deposits",INVOICE_COLUMNS,collect("deposit_rows"))]
    if report=="outstanding-payments":
        return [table("Open invoice balances and verification",INVOICE_COLUMNS,collect("outstanding_rows"))]
    return [
        table("Reconciliation checks",["branch","account","expected","posted","difference"],
              (row for branch in branches for row in branch.comparisons())),
        table("Journal and posting exceptions",["branch","reference","explanation"],
              (row for branch in branches for row in branch.verify_postings()+[
                  {"branch":branch.name,"reference":f"Journal {entry}","explanation":"Invalid posted journal."}
                  for entry in branch.journal_errors])),
    ]


def build_report(db, choices, report, start, end, today, consolidated):
    branches = [BranchReport(db,item,start,end,today,report) for item in choices]
    totals = defaultdict(int)
    completeness = []
    for branch in branches:
        branch.statements()
        branch.invoices(start)
        branch.supplier_obligations()
        branch.inventory(report)
        for key, value in branch.totals.items():
            totals[key] += value
        completeness.extend(branch.flags())
        if any(item["difference"] for item in branch.comparisons()):
            completeness.append({"branch":branch.name,"explanation":"A reconciliation difference requires review."})
    if consolidated:
        eliminate_internal_balances(db,choices,end,totals)
    notes = [
        "Flow amounts cover the selected period. Balances and open obligations are measured through its last Pakistan business date.",
        "Funds balances are recorded ledger amounts. Verify external balances separately in Funds Management.",
        "Consolidation includes authorized branches in this connected database only. Separate offline databases are not synchronized.",
    ]
    if end!=today:
        notes.append("Historical inventory uses the posted ledger total. Historical product-level carrying snapshots and independent historical inventory reconciliation are unavailable.")
    for key in OVERVIEW:
        totals.setdefault(key,0)
    result = {"report":report,"title":"Financial Overview" if report=="overview" else REPORTS[report],
              "start":start,"end":end,"consolidated":consolidated,"provisional":True,"notes":notes,
              "branches":choices,"summary":decimal_strings(totals),"completeness":completeness}
    result["tables"] = report_tables(report,branches,totals)
    return result


def csv_value(key, value, money_columns=MONEY_COLUMNS):
    if value is None:
        return ""
    if key in money_columns:
        amount = int(value)
        return f"{'-' if amount<0 else ''}{abs(amount)//100}.{abs(amount)%100:02d}"
    if key in {"quantity", "quantity_micro"}:
        value = int(value)
        return f"{value//1000000}.{value%1000000:06d}" if key=="quantity_micro" else f"{value//1000}.{value%1000:03d}"
    value = str(value)
    return "'"+value if value.lstrip().startswith(("=","+","-","@")) or value.startswith(("\t","\r","\n")) else value


def csv_report(result, *, money_columns=MONEY_COLUMNS):
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow([result["title"],result["start"],result["end"],"PKR","Provisional where incomplete"])
    writer.writerow(["Branches",*(csv_value("branch",row["name"]) for row in result["branches"])])
    for item in result["tables"]:
        writer.writerow([])
        writer.writerow([item["title"]])
        writer.writerow(item["columns"])
        for row in item["rows"]:
            writer.writerow(csv_value(key,row.get(key),money_columns) for key in item["columns"])
    writer.writerow([])
    for note in result["notes"]:
        writer.writerow([note])
    for flag in result["completeness"]:
        writer.writerow([csv_value("branch",flag["branch"]),flag["explanation"]])
    return Response("\ufeff"+stream.getvalue(),media_type="text/csv",
                    headers={"Content-Disposition":f'attachment; filename="{result["report"]}-{result["end"]}.csv"',
                             "Cache-Control":"private, no-store"})


def register_financial_reports(app, require_schema, current_employee):
    @app.get("/financial-reports/{report}")
    def financial_report(report:str, period:Literal["daily","weekly","monthly","yearly","custom"]="monthly",
                         start:date|None=None, end:date|None=None, branch_id:int|None=None,
                         consolidated:bool=False, export:Literal["csv"]|None=None,
                         _employee=Depends(current_employee), db=Depends(require_schema)):
        actor = authorize(db,"financial_reports")
        if report not in {"overview",*REPORTS}:
            report_error("This report does not exist.",404)
        if consolidated and branch_id is not None:
            report_error("Choose either one branch or a consolidated report.")
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN")
        branches = account_branches(connection,actor["id"])
        if consolidated:
            selected = branches
        else:
            choice = branch_id if branch_id is not None else (branches[0]["id"] if branches else None)
            selected = [item for item in branches if item["id"]==choice]
        if not selected:
            report_error("Choose an authorized branch.",403)
        first,last,today = period_range(period,start,end)
        result = build_report(connection,selected,report,first,last,today,consolidated)
        return csv_report(result) if export else result
