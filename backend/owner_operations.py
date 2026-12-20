"""Operational analytics for the owner report snapshot."""
from collections import Counter
import json

from financial_reports import sql
from transfer_protocol import parse as parse_transfer, summarize as transfer_state


def owner_operations(db, branch, start, end, today, registers):
    rows = []
    def record(section, metric, value, unit='count'):
        rows.append({'section': section, 'metric': metric, 'value': str(value) if value is not None else None, 'unit': unit})

    stock = db.exec_driver_sql("""SELECT count(*) FILTER(WHERE i.stock_quantity=0),
        count(*) FILTER(WHERE i.stock_quantity>0 AND i.stock_quantity<=i.minimum_stock)
        FROM branch_inventory i JOIN products p ON p.id=i.product_id
        WHERE i.branch_id=? AND i.archived_at IS NULL AND p.product_type!='SERVICE'""", (branch,)).one() if end == today else (None, None)
    for label, value in zip(('Out of stock', 'Low stock'), stock):
        record('Attention', label, value)
    branch_code=db.exec_driver_sql('SELECT branch_code FROM branches WHERE id=?',(branch,)).scalar_one()
    histories={}
    for item in sql(db,"""SELECT event_key,transfer_id,payload FROM transfer_events WHERE date(created_at,'+5 hours')<=?
        AND (json_extract(payload,'$.source')=? OR json_extract(payload,'$.destination')=?) ORDER BY id""",(end,branch_code,branch_code)):
        histories.setdefault(item['transfer_id'],[]).append((item['event_key'],parse_transfer(json.loads(item['payload']))))
    statuses=Counter()
    overdue_transfers=0
    pending_stock=0
    for history in histories.values():
        status,_,_=transfer_state(history)
        statuses[status]+=1
        pending_stock+=history[0][1].kind=='STOCK' and status in {'DRAFT','PENDING_APPROVAL','APPROVED'}
        due=history[0][1].due
        overdue_transfers+=bool(due and due<end and status not in {'RECEIVED','CANCELLED'})
    for status,label in (('PENDING_APPROVAL','Transfers awaiting approval'),('DISPATCHED','Transfers awaiting receipt'),
                         ('PARTIALLY_RECEIVED','Partially received transfers'),('DISPUTED','Unresolved transfer discrepancies')):
        record('Attention',label,statuses[status])
    record('Attention','Overdue transfers',overdue_transfers)
    record('Attention','Pending stock transfers',pending_stock)
    for row in sql(db, """SELECT movement_type,count(*) count FROM stock_movements WHERE +branch_id=?
        AND created_at>=datetime(?,'-5 hours') AND created_at<datetime(?,'+19 hours') GROUP BY movement_type ORDER BY movement_type""", (branch, start, end)):
        record('Inventory', row['movement_type'].replace('_', ' ').capitalize(), row['count'])

    overdue = db.exec_driver_sql("""SELECT e.amount + coalesce((SELECT sum(x.amount) FROM credit_entries x
        WHERE x.invoice_id=e.id AND x.business_date<=?),0) remaining FROM credit_entries e
        WHERE e.branch_id=? AND e.invoice_id IS NULL AND e.business_date<=? AND e.due_date<?""", (end, branch, end, end))
    record('Attention', 'Overdue customer balance', sum(amount for amount, in overdue if amount > 0), 'paisa')
    pending = db.exec_driver_sql("""SELECT count(*) FROM sale_payments p WHERE p.branch_id=? AND p.status='PENDING_VERIFICATION'
        AND date(p.recorded_at,'+5 hours')<=? AND NOT EXISTS(SELECT 1 FROM payment_decisions d WHERE d.payment_id=p.id
        AND date(d.decided_at,'+5 hours')<=?)""", (branch, end, end)).scalar_one()
    pending_repayments = db.exec_driver_sql("""SELECT count(*) FROM credit_receipts r WHERE r.branch_id=? AND r.method!='CASH'
        AND date(r.created_at,'+5 hours')<=? AND NOT EXISTS(SELECT 1 FROM credit_receipt_decisions d WHERE d.receipt_id=r.id
        AND date(d.created_at,'+5 hours')<=?)""", (branch, end, end)).scalar_one()
    record('Attention', 'Digital customer payments to review', pending + pending_repayments)
    record('Attention', 'Registers awaiting closing approval', sum(r['state'] != 'APPROVED' for r in registers))
    expense_reviews = db.exec_driver_sql("""SELECT count(*) FROM expenses e WHERE e.branch_id=? AND e.initial_approval='PENDING'
        AND date(e.created_at,'+5 hours')<=? AND NOT EXISTS(SELECT 1 FROM expense_events x WHERE x.expense_id=e.id
        AND x.action IN ('APPROVE','APPROVE_CAPITAL','REJECT','CORRECT') AND date(x.created_at,'+5 hours')<=?)""", (branch, end, end)).scalar_one()
    record('Attention', 'Expenses awaiting approval', expense_reviews)

    submitted = db.exec_driver_sql("""SELECT count(*) FROM payroll_runs r WHERE r.branch_id=? AND (SELECT action
        FROM payroll_events e WHERE e.run_id=r.id AND date(e.created_at,'+5 hours')<=? ORDER BY e.id DESC LIMIT 1)='SUBMIT'""", (branch, end)).scalar_one()
    record('Attention', 'Payroll runs awaiting approval', submitted)
    for action in ('APPROVE', 'REVERSE'):
        count = db.exec_driver_sql("""SELECT count(*) FROM payroll_events e JOIN payroll_runs r ON r.id=e.run_id
            WHERE r.branch_id=? AND e.action=? AND date(e.created_at,'+5 hours') BETWEEN ? AND ?""", (branch, action, start, end)).scalar_one()
        record('Payroll', 'Approved runs' if action == 'APPROVE' else 'Reversed runs', count)
    payroll_cash = Counter()
    for code, amount in db.exec_driver_sql("""SELECT code,amount FROM general_ledger WHERE branch_id=?
        AND code IN ('OUTSTANDING_SALARIES','EMPLOYEE_ADVANCES') AND reference_type='PAYROLL_DISBURSEMENT'
        AND business_date BETWEEN ? AND ?""", (branch, start, end)):
        payroll_cash[code] += int(amount)
    record('Payroll', 'Confirmed salary payments', payroll_cash['OUTSTANDING_SALARIES'], 'paisa')
    record('Payroll', 'Confirmed employee advances', payroll_cash['EMPLOYEE_ADVANCES'], 'paisa')

    production = Counter()
    for row in sql(db, """SELECT e.action,e.data FROM chakki_batch_events e JOIN chakki_batches b ON b.id=e.batch_id
        WHERE b.branch_id=? AND date(e.created_at,'+5 hours') BETWEEN ? AND ? AND e.action IN ('START','COMPLETE','CORRECT')""", (branch, start, end)):
        payload = json.loads(row['data'])
        production[row['action']] += 1
        if row['action'] == 'START':
            production['input'] += sum(line['quantity'] for line in payload)
        elif row['action'] == 'COMPLETE':
            production['output'] += sum(line['quantity'] for line in payload['outputs'])
            production['normal'] += payload['normal_loss']
            production['abnormal'] += payload['abnormal_loss']
    for key, label in (('START','Started batches'),('COMPLETE','Completed batches'),('CORRECT','Corrections recorded')):
        record('Production', label, production[key])
    for key, label in (('input','Inputs issued'),('output','Output recorded'),('normal','Normal loss'),('abnormal','Abnormal loss')):
        record('Production', label, production[key], 'grams')
    collected = db.exec_driver_sql("""SELECT count(*) FROM grinding_events e JOIN grinding_orders g ON g.id=e.order_id
        WHERE g.branch_id=? AND e.action='COLLECTED' AND date(e.created_at,'+5 hours') BETWEEN ? AND ?""", (branch, start, end)).scalar_one()
    record('Production', 'Customer grinding orders collected', collected)
    return rows
