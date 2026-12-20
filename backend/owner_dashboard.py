"""Owner dashboard over one authorized accounting snapshot."""
from collections import defaultdict
from datetime import date, timedelta
import json
from pathlib import Path
from typing import Literal

from fastapi import Depends, Header

from accounting import pk_date
from auth import account_branches, authorize
from financial_reports import BranchReport, csv_report, decimal_strings, report_error, sql, table
from inventory_costing import rounded_ratio
from owner_operations import owner_operations
from backup_manager import BackupError, BackupManager

PERIODS = Literal['today', 'yesterday', 'week', 'month', 'previous-month', 'year', 'custom']
SALES_CODES = {'SALES': 'merchandise', 'SERVICES': 'grinding'}
PRODUCTION_CODES = {'CHAKKI_PRODUCTION_COST', 'CHAKKI_ABNORMAL_LOSS', 'GRINDING_DIRECT'}
RECEIPT_TYPES = {'CUSTOMER_PAYMENT', 'UDHAAR_RECEIPT'}
FLOW_FIELDS = ('recognized_revenue', 'cogs', 'gross_profit', 'operating_expenses', 'salary_expense',
               'production_expense', 'production_output_cost', 'net_profit', 'confirmed_receipts',
               'cash_receipts', 'digital_receipts', 'credit_sales', 'merchandise', 'grinding')
BALANCE_FIELDS = ('funds', 'cash', 'jazzcash', 'easypaisa', 'bank', 'inventory_carrying', 'receivables',
                  'supplier_liabilities', 'outstanding_salaries', 'customer_deposits', 'funds_in_transit',
                  'interbranch_inventory_in_transit','interbranch_funds_in_transit')
TREND_FIELDS = ('merchandise', 'grinding', 'recognized_revenue', 'cash_receipts', 'digital_receipts', 'credit_sales')


def date_range(period, start, end, today):
    if period != 'custom' and (start is not None or end is not None):
        report_error('Use custom dates with the custom period.')
    if period == 'custom':
        if not start or not end or start > end or end > today:
            report_error('Enter an ordered custom range ending on or before today in Pakistan.')
        return start, end
    if period == 'yesterday':
        start = end = today - timedelta(days=1)
    elif period == 'previous-month':
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
    else:
        end = today
        start = {'today': today, 'week': today - timedelta(days=today.weekday()),
                 'month': today.replace(day=1), 'year': today.replace(month=1, day=1)}[period]
    return start, end


def closing_at(db, branch, end, today):
    records = sql(db, """SELECT a.name, coalesce((SELECT e.state FROM closing_events e
        WHERE e.session_id=s.id AND date(e.created_at,'+5 hours')<=? ORDER BY e.id DESC LIMIT 1),
        CASE WHEN s.id IS NULL THEN 'NOT_OPENED' ELSE 'OPEN' END) state
        FROM receiving_accounts a LEFT JOIN register_sessions s ON s.account_id=a.id AND s.day=?
        AND date(s.opened_at,'+5 hours')<=? WHERE a.branch_id=? AND a.method='CASH'
        AND (s.id IS NOT NULL OR (a.active=1 AND ?=?)) ORDER BY a.id""", (end, end, end, branch, end, today))
    return [dict(row) for row in records]


def branch_period(db, branch, start, end, today, daily=None):
    report = BranchReport(db, branch, start, end, today, 'totals')
    report.statements()
    result = report.totals
    result['funds'] = sum(result[key] for key in ('cash', 'jazzcash', 'easypaisa', 'bank'))
    result['receivables'] = report.after['CUSTOMER_RECEIVABLES']
    result['production_expense'] = sum(report.activity[code] for code in PRODUCTION_CODES)
    activity = False
    for row in sql(db, """SELECT business_date,code,amount,reference_type FROM general_ledger
        WHERE branch_id=? AND business_date BETWEEN ? AND ?""", (branch['id'], start, end)):
        activity = True
        code, amount, source = row['code'], int(row['amount']), row['reference_type']
        if source in RECEIPT_TYPES and code.startswith('FUNDS:'):
            method = report.accounts[code]['method']
            key = 'cash_receipts' if method == 'CASH' else 'digital_receipts'
            result[key] += amount
            result['confirmed_receipts'] += amount
        elif source == 'SALE_RELEASE' and code == 'CUSTOMER_RECEIVABLES':
            key = 'credit_sales'
            result[key] += amount
        elif code in SALES_CODES:
            key, amount = SALES_CODES[code], -amount
        else:
            continue
        if daily is not None:
            daily[row['business_date']][key] += amount
    for row in sql(db, """SELECT j.reference_type, complete.data FROM journal_entries j
        JOIN journal_postings p ON p.entry_id=j.id
        JOIN chakki_batches b ON b.id=cast(j.reference_id AS integer) AND b.branch_id=j.branch_id
        JOIN chakki_batch_events complete ON complete.batch_id=b.id AND complete.action='COMPLETE'
        WHERE j.branch_id=? AND j.reference_type IN ('CHAKKI_COMPLETE','CHAKKI_CORRECT')
        AND j.business_date BETWEEN ? AND ?""", (branch['id'], start, end)):
        cost = json.loads(row['data'])['cost']
        result['production_output_cost'] += cost if row['reference_type'] == 'CHAKKI_COMPLETE' else -cost
    return {key: result[key] for key in (*FLOW_FIELDS, *BALANCE_FIELDS)}, activity


def bill_count(db, branches, start, end):
    return sum(db.exec_driver_sql("""SELECT count(*) FROM journal_entries WHERE branch_id=?
        AND reference_type='SALE_RELEASE' AND business_date BETWEEN ? AND ?""",
        (branch['id'], start, end)).scalar_one() for branch in branches)


def product_sales(db, branches, start, end):
    products = {}
    categories = defaultdict(int)
    for branch in branches:
        for row in sql(db, """SELECT i.*,p.category,f.carrying_cost FROM journal_entries j
            JOIN journal_postings posting ON posting.entry_id=j.id
            JOIN sales s ON s.id=cast(j.reference_id AS integer) AND s.branch_id=j.branch_id
            JOIN sale_items i ON i.sale_id=s.id JOIN products p ON p.id=i.product_id
            LEFT JOIN fulfillment_costs f ON f.item_id=i.id
            WHERE j.branch_id=? AND j.reference_type='SALE_RELEASE' AND j.business_date BETWEEN ? AND ?
            ORDER BY j.business_date,j.id,i.id""", (branch['id'], start, end)):
            categories[row['category'] or 'Uncategorized'] += row['line_total']
            if row['purchase_cost'] is None:
                continue
            key = row['product_id'], row['unit']
            item = products.setdefault(key, {'product_id': row['product_id'], 'product': row['product_name'], 'unit': row['unit'],
                'quantity_micro': 0, 'revenue': 0, 'cost': 0, 'cost_complete': True})
            item['product'] = row['product_name']
            item['quantity_micro'] += row['quantity_micro']
            item['revenue'] += row['line_total']
            if row['carrying_cost'] is None:
                item['cost_complete'] = False
            else:
                item['cost'] += int(row['carrying_cost'])
    rows = []
    for item in products.values():
        cost = rounded_ratio(item.pop('cost'), 1000)
        item['gross_profit'] = item['revenue'] - cost if item.pop('cost_complete') else None
        rows.append(item)
    return rows, categories


def trend_rows(daily, start, end, grain):
    groups = {}
    span = (end - start).days
    days = ((start + timedelta(days=offset) for offset in range(span + 1)) if span < 3660 else
            (date.fromisoformat(day) for day in sorted(daily)))
    for day in days:
        if grain == 'weekly':
            key = day - timedelta(days=day.weekday())
        elif grain == 'monthly':
            key = day.replace(day=1)
        else:
            key = day
        label = max(start, key).isoformat()
        values = groups.setdefault(label, dict.fromkeys(TREND_FIELDS, 0))
        for field, amount in daily.get(day.isoformat(), {}).items():
            values[field] += amount
        values['recognized_revenue'] = values['merchandise'] + values['grinding']
    return [dict(date=key, **values) for key, values in groups.items()]


def register_owner_dashboard(app, require_schema, current_employee):
    @app.get('/owner-dashboard')
    def dashboard(period: PERIODS = 'month', start: date | None = None, end: date | None = None,
                  branch_id: int | None = None, consolidated: bool = False,
                  export: Literal['csv'] | None = None, selected_branch: int | None = Header(None, alias='X-Branch-Id'),
                  _employee=Depends(current_employee), db=Depends(require_schema)):
        actor = authorize(db, 'financial_reports')
        if actor['role'] != 'OWNER':
            report_error('The owner dashboard requires an owner account.', 403)
        conn = db.connection()
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql('BEGIN')
        branches = account_branches(conn, actor['id'])
        if consolidated and branch_id is not None:
            report_error('Choose one branch or a consolidated view.')
        if not consolidated and branches:
            choice = branch_id if branch_id is not None else selected_branch or branches[0]['id']
            branches = [item for item in branches if item['id'] == choice]
        if not branches:
            report_error('Choose an authorized branch.', 403)
        today = date.fromisoformat(pk_date())
        first, last = date_range(period, start, end, today)
        days = (last - first).days + 1
        prior_first = first - timedelta(days=days) if first.toordinal() > days else None
        prior_last = first - timedelta(days=1) if prior_first else None
        start, end, cutoff = first.isoformat(), last.isoformat(), today.isoformat()
        totals, previous = defaultdict(int), defaultdict(int)
        daily = defaultdict(lambda: defaultdict(int))
        branch_rows = []
        operations = []
        previous_available = False
        for branch in branches:
            amounts, _ = branch_period(conn, branch, start, end, cutoff, daily)
            for key, value in amounts.items():
                totals[key] += value
            if prior_first:
                earlier, activity = branch_period(conn, branch, prior_first.isoformat(), prior_last.isoformat(), cutoff)
                previous_available |= activity
                for key in (*FLOW_FIELDS, *BALANCE_FIELDS):
                    previous[key] += earlier[key]
            registers = closing_at(conn, branch['id'], end, cutoff)
            branch_rows.append({**branch, **decimal_strings(amounts), 'registers': registers})
            operations.extend({'branch': branch['name'], **row} for row in owner_operations(
                conn, branch['id'], start, end, cutoff, registers))
        database_path = db.get_bind().url.database
        if database_path and Path(database_path).is_file():
            try:
                health = BackupManager(database_path).status(verify_files=True)
                last_backup = health["last_successful_backup"]
                failure = health["last_failed_backup"]
                rehearsal = health["latest_recovery_rehearsal"]
                alerts = []
                if not health["encryption"]["ready"]:
                    alerts.append("Backup encryption or recovery key unavailable")
                if not last_backup:
                    alerts.append("No successful database backup")
                elif health["overdue"]:
                    alerts.append("Database backup overdue")
                if failure and (not last_backup or failure["created_at"] > last_backup["created_at"]):
                    alerts.append("Database backup failed")
                if health["secondary_backup_problem"]:
                    alerts.append("Secondary backup destination unavailable")
                if health["insufficient_storage"]:
                    alerts.append("Insufficient backup storage")
                if rehearsal and rehearsal["status"] == "FAILED":
                    alerts.append("Backup recovery rehearsal failed")
                if health["corrupted_backups"]:
                    alerts.append("Corrupted database backup")
                operations.extend({"branch": "System", "section": "Attention", "metric": alert,
                                   "value": 1, "unit": "count"} for alert in alerts)
            except BackupError:
                operations.append({"branch": "System", "section": "Attention",
                                   "metric": "Backup health unavailable", "value": 1, "unit": "count"})
        products, categories = product_sales(conn, branches, start, end)
        trend = {grain: [decimal_strings(row) for row in trend_rows(daily, first, last, grain)]
                 for grain in ('daily', 'weekly', 'monthly')}
        category_rows = [{'category': name, 'revenue': value} for name, value in sorted(categories.items(), key=lambda item: (-item[1], item[0]))]
        notes = [
            'Flows cover the selected Pakistan business dates. Balances and register status are as of the end date.',
            'Profit measures recognized activity. Recorded funds balances show ledger cash, wallets and bank; funds in transit are separate.',
            'Production expense is included in cost of goods sold. Completed batch cost is operational and may be capitalized into inventory.',
            'Rankings use fulfilled merchandise before refunds and recorded carrying costs. Category figures use current catalogue categories. Compare quantities within the same unit.',
            'Separate offline databases are not synchronized. Consolidation covers authorized branches in this connected database.',
        ]
        if days > 3660:
            notes.append('For long ranges, trend rows show periods with sales, receipts or credit activity.')
        result = {'report': 'owner-dashboard', 'title': 'Owner Dashboard', 'start': start, 'end': end,
                  'bills': bill_count(conn, branches, start, end),
                  'branches': branches, 'summary': decimal_strings(totals), 'branch_rows': branch_rows,
                  'previous': {'start': prior_first, 'end': prior_last,
                               'bills': bill_count(conn, branches, prior_first.isoformat(), prior_last.isoformat()) if prior_first else 0,
                               'summary': decimal_strings(previous) if previous_available else None},
                  'trend': trend, 'products': [decimal_strings(row) for row in products],
                  'categories': [decimal_strings(row) for row in category_rows], 'operations': operations, 'notes': notes}
        if export:
            result['tables'] = dashboard_tables(result)
            result['completeness'] = []
            return csv_report(result, money_columns=set(FLOW_FIELDS + BALANCE_FIELDS) | {
                'amount', 'previous_amount', 'revenue', 'gross_profit'})
        return result


def dashboard_tables(result):
    summary = result['summary']
    prior = result['previous']
    comparison = [{'metric': key, 'amount': value, 'previous_amount': (prior['summary'] or {}).get(key)}
                  for key, value in summary.items()]
    register_rows = [{'branch': branch['name'], 'register': register['name'], 'status': register['state']}
                     for branch in result['branch_rows'] for register in branch['registers']]
    previous_label = f"Comparison period {prior['start']} to {prior['end']}" if prior['start'] else 'Comparison unavailable'
    return [table(previous_label, ['metric', 'amount', 'previous_amount'], comparison),
            table('Branch performance', ['name', *FLOW_FIELDS, *BALANCE_FIELDS], result['branch_rows']),
            table('Register status on end date', ['branch', 'register', 'status'], register_rows),
            table('Operational analytics', ['section', 'branch', 'metric', 'value', 'unit'], result['operations']),
            *(table(f'{grain.title()} sales', ['date', *TREND_FIELDS], rows) for grain, rows in result['trend'].items()),
            table('Merchandise by product', ['product', 'unit', 'quantity_micro', 'revenue', 'gross_profit'], result['products']),
            table('Sales by category', ['category', 'revenue'], result['categories'])]
