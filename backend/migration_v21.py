"""Schema 21. Transactional, allowlisted change capture without a transport."""
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid4, uuid5

from database import DEMO_APPLICATION_ID


@dataclass(frozen=True)
class Capture:
    table: str
    event: str | None = None
    fields: str = ''
    links: tuple[tuple[str, str], ...] = ()
    key: str = 'id'
    branch: str | tuple[str, str] | None = 'branch_id'
    updates: bool = False
    timestamp: str | None = 'created_at'


# The payload allowlist deliberately excludes free text, names of people, raw JSON,
# payment references, credentials, account hints, attachments and employee identifiers.
CAPTURES = (
    Capture('products', branch=None),
    Capture('suppliers', branch=None),
    Capture('receiving_accounts', 'FUNDS_ACCOUNT', 'method active', updates=True, timestamp=None),
    Capture('employment_profiles', branch=None),
    Capture('ledger_accounts'),
    Capture('journal_entries'),
    Capture('stock_movements', 'STOCK_MOVEMENT', 'movement_type previous_quantity quantity_change resulting_quantity unit',
            (('product_id','products'),)),
    Capture('price_history', 'BRANCH_PRICE', 'previous_selling_price new_selling_price previous_purchase_price new_purchase_price',
            (('product_id','products'),)),
    Capture('employee_activity', 'BRANCH_AUDIT', 'action'),
    Capture('sales', 'SALE', 'status total'),
    Capture('sale_items', 'SALE_LINE', 'unit quantity_micro selling_price line_total',
            (('sale_id','sales'),('product_id','products')), branch=('sale_id','sales'), timestamp=None),
    Capture('sale_payments', 'SALE_PAYMENT', 'method status amount', (('sale_id','sales'),('account_id','receiving_accounts')), timestamp='recorded_at'),
    Capture('payment_decisions', 'SALE_PAYMENT_DECISION', 'status', (('payment_id','sale_payments'),),
            key='payment_id', branch=('payment_id','sale_payments'), timestamp='decided_at'),
    Capture('sale_holds', 'SALE_HELD', links=(('sale_id','sales'),), key='sale_id', branch=('sale_id','sales'), timestamp=None),
    Capture('sale_releases', 'SALE_RELEASED', links=(('sale_id','sales'),), key='sale_id', branch=('sale_id','sales'), timestamp='released_at'),
    Capture('fulfillment_costs', 'FULFILLMENT_COST', 'quantity carrying_cost', (('item_id','sale_items'),), key='item_id', branch=('item_id','sale_items')),
    Capture('purchases', 'PURCHASE', 'purchase_date subtotal discount freight total', (('supplier_id','suppliers'),)),
    Capture('purchase_items', 'PURCHASE_LINE', 'unit quantity base_cost subtotal acquisition',
            (('purchase_id','purchases'),('product_id','products')), branch=('purchase_id','purchases'), timestamp=None),
    Capture('supplier_payments', 'SUPPLIER_PAYMENT', 'method amount', (('purchase_id','purchases'),('account_id','receiving_accounts')),
            branch=('purchase_id','purchases')),
    Capture('supplier_payment_decisions', 'SUPPLIER_PAYMENT_DECISION', 'decision', (('payment_id','supplier_payments'),),
            key='payment_id', branch=('payment_id','supplier_payments')),
    Capture('purchase_returns', 'PURCHASE_RETURN', 'quantity credit carrying_cost', (('item_id','purchase_items'),), branch=('item_id','purchase_items')),
    Capture('supplier_adjustments', 'SUPPLIER_ADJUSTMENT', 'kind amount', (('supplier_id','suppliers'),)),
    Capture('finance_events', 'FINANCE_EVENT', 'kind amount initial_status',
            (('source_account','receiving_accounts'),('destination_account','receiving_accounts'),('customer_payment','sale_payments'),
             ('source_purchase','purchases'),('destination_purchase','purchases'),('original_event','finance_events'),('stock_movement','stock_movements'))),
    Capture('finance_decisions', 'FINANCE_DECISION', 'status', (('event_id','finance_events'),), branch=('event_id','finance_events')),
    Capture('expenses', 'EXPENSE', 'amount method initial_approval initial_payment', (('account_id','receiving_accounts'),)),
    Capture('expense_events', 'EXPENSE_EVENT', 'action', (('expense_id','expenses'),), branch=('expense_id','expenses')),
    Capture('attendance_days', 'ATTENDANCE_DAY', 'day', (('profile_id','employment_profiles'),), timestamp=None),
    Capture('attendance_events', 'ATTENDANCE_EVENT', 'status minutes overtime approved', (('day_id','attendance_days'),), branch=('day_id','attendance_days')),
    Capture('payroll_runs', 'PAYROLL_RUN', 'start_day end_day gross net deductions recovery',
            (('profile_id','employment_profiles'),('replaces','payroll_runs'))),
    Capture('payroll_events', 'PAYROLL_EVENT', 'action', (('run_id','payroll_runs'),), branch=('run_id','payroll_runs')),
    Capture('payroll_disbursements', 'PAYROLL_DISBURSEMENT', 'amount status', (('run_id','payroll_runs'),('account_id','receiving_accounts'))),
    Capture('payroll_payment_decisions', 'PAYROLL_PAYMENT_DECISION', 'status', (('payment_id','payroll_disbursements'),),
            key='payment_id', branch=('payment_id','payroll_disbursements')),
    Capture('register_sessions', 'REGISTER_SESSION', 'day opening opening_basis', (('account_id','receiving_accounts'),), timestamp='opened_at'),
    Capture('closing_counts', 'REGISTER_COUNT', 'expected actual difference', (('session_id','register_sessions'),), branch=('session_id','register_sessions')),
    Capture('closing_events', 'REGISTER_EVENT', 'state', (('session_id','register_sessions'),('snapshot_id','closing_counts')), branch=('session_id','register_sessions')),
    Capture('closing_statements', 'DIGITAL_CLOSING', 'day actual expected', (('account_id','receiving_accounts'),)),
    Capture('chakki_recipes'),
    Capture('chakki_batches', 'PRODUCTION_BATCH', links=(('recipe_id','chakki_recipes'),)),
    Capture('chakki_batch_events', 'PRODUCTION_EVENT', 'action', (('batch_id','chakki_batches'),), branch=('batch_id','chakki_batches')),
    Capture('grinding_orders', 'GRINDING_ORDER', 'input', (('sale_id','sales'),)),
    Capture('grinding_events', 'GRINDING_EVENT', 'action output returned', (('order_id','grinding_orders'),), branch=('order_id','grinding_orders')),
    Capture('credit_customers', 'CREDIT_ACCOUNT', 'credit_limit terms_days status', updates=True),
    Capture('credit_authorizations', 'CREDIT_AUTHORIZATION', 'ceiling', (('sale_id','sales'),('customer_id','credit_customers')), key='sale_id'),
    Capture('credit_receipts', 'CREDIT_RECEIPT', 'method amount allow_deposit', (('customer_id','credit_customers'),('account_id','receiving_accounts'))),
    Capture('credit_receipt_decisions', 'CREDIT_RECEIPT_DECISION', 'decision deposit', (('receipt_id','credit_receipts'),),
            key='receipt_id', branch=('receipt_id','credit_receipts')),
    Capture('credit_entries', 'CREDIT_ENTRY', 'business_date kind amount due_date booked_opening',
            (('customer_id','credit_customers'),('sale_id','sales'),('invoice_id','credit_entries'),('receipt_id','credit_receipts'),('original_id','credit_entries'))),
    Capture('journal_postings', 'JOURNAL_POSTED',
            key='entry_id', branch=('entry_id','journal_entries'), timestamp=None),
    Capture('closing_resolutions', 'CLOSING_RESOLUTION', 'classification',
            (('count_id','closing_counts'),('journal_id','journal_postings')), key='count_id', branch=('count_id','closing_counts')),
)

JOURNAL_SOURCES = {
    'SALE_RELEASE': 'sales', 'CUSTOMER_PAYMENT': 'sale_payments', 'PURCHASE_RECEIPT': 'purchases',
    'SUPPLIER_PAYMENT': 'supplier_payments', 'PURCHASE_RETURN': 'purchase_returns',
    'SUPPLIER_ADJUSTMENT': 'supplier_adjustments', 'EXPENSE_CASH': 'expenses', 'EXPENSE_RECOGNIZED': 'expenses',
    'EXPENSE_EVENT': 'expense_events', 'PAYROLL_APPROVE': 'payroll_runs', 'PAYROLL_REVERSE': 'payroll_runs',
    'PAYROLL_DISBURSEMENT': 'payroll_disbursements', 'CHAKKI_START': 'chakki_batches',
    'CHAKKI_COMPLETE': 'chakki_batches', 'CHAKKI_CORRECT': 'chakki_batches', 'UDHAAR_RECEIPT': 'credit_receipts',
    'UDHAAR_OPENING': 'credit_entries', 'UDHAAR_ADJUST': 'credit_entries', 'UDHAAR_REFUND': 'credit_entries',
}


def identity_lookup(kind, value, result='global_id'):
    return f"(SELECT {result} FROM sync_entities WHERE entity_type='{kind}' AND local_id={value})"


def branch_expression(spec, qualifier):
    if isinstance(spec.branch, tuple):
        column, kind = spec.branch
        return identity_lookup(kind, f'{qualifier}.{column}', 'branch_id')
    return f'{qualifier}.{spec.branch}' if spec.branch else 'NULL'


def payload_expression(spec):
    if spec.table == 'journal_postings':
        return """(SELECT json_object('business_date',j.business_date,'reference_type',j.reference_type,'lines',
            json((SELECT json_group_array(json_object('account_id',account_gid,'code',code,'amount',amount)) FROM (
                SELECT m.global_id account_gid,CASE WHEN a.code LIKE 'FUNDS:%' THEN 'FUNDS' ELSE a.code END code,l.amount
                FROM journal_lines l JOIN ledger_accounts a ON a.id=l.account_id
                JOIN sync_entities m ON m.entity_type='ledger_accounts' AND m.local_id=a.id
                WHERE l.entry_id=NEW.entry_id ORDER BY l.line)))) FROM journal_entries j WHERE j.id=NEW.entry_id)"""
    if spec.table == 'chakki_batch_events':
        return """json_object('action',NEW.action,'cost',json_extract(NEW.data,'$.cost'),
            'normal_loss',json_extract(NEW.data,'$.normal_loss'),'abnormal_loss',json_extract(NEW.data,'$.abnormal_loss'),
            'grams',CASE WHEN NEW.action='START' THEN (SELECT sum(json_extract(value,'$.quantity')) FROM json_each(NEW.data))
                WHEN NEW.action='COMPLETE' THEN (SELECT sum(json_extract(value,'$.quantity')) FROM json_each(NEW.data,'$.outputs')) END)"""
    pairs = ','.join(f"'{field}',NEW.{field}" for field in spec.fields.split())
    return f'json_object({pairs})'


def capture_trigger(db, spec, operation):
    branch = branch_expression(spec, 'NEW')
    current = identity_lookup(spec.table, f'NEW.{spec.key}')
    guard = f"{branch} IS NOT NULL"
    if spec.table == 'employee_activity':
        guard += " AND NEW.action NOT GLOB 'EMPLOYEE_*' AND NEW.action NOT GLOB '*LOGIN*' AND NEW.action NOT GLOB '*PASSWORD*' AND NEW.action NOT GLOB '*SESSION*'"
    if operation == 'UPDATE':
        changed = ' OR '.join(f'NEW.{name} IS NOT OLD.{name}' for name in spec.fields.split())
        when = f'WHEN {changed}'
        mapping = ''
    else:
        when = ''
        mapping = f"""INSERT INTO sync_entities(entity_type,local_id,branch_id)
            VALUES ('{spec.table}',NEW.{spec.key},{branch});"""
    owner_guard = ''
    if spec.branch is not None:
        owner_guard = f"""SELECT CASE WHEN {branch} IS NOT NULL AND EXISTS(SELECT 1 FROM sync_installation
          WHERE branch_id IS NOT NULL AND branch_id!={branch}) THEN raise(ABORT,'Installation does not own this branch') END;"""
    emit = ''
    if spec.event:
        pairs = ','.join(f"'{col}',{identity_lookup(kind, f'NEW.{col}')}" for col,kind in spec.links)
        if spec.table == 'journal_postings':
            kinds = ' '.join(f"WHEN '{reference}' THEN '{table}'" for reference, table in JOURNAL_SOURCES.items())
            pairs = f"""'source_id',(SELECT m.global_id FROM journal_entries j JOIN sync_entities m
                ON m.entity_type=(CASE j.reference_type {kinds} END) AND m.branch_id=j.branch_id
                AND cast(m.local_id AS text)=j.reference_id WHERE j.id=NEW.entry_id)"""
        checks = '\n'.join(f"""SELECT CASE WHEN {guard} AND NEW.{col} IS NOT NULL AND NOT EXISTS(
            SELECT 1 FROM sync_entities WHERE entity_type='{kind}' AND local_id=NEW.{col}
                AND (branch_id IS NULL OR branch_id={branch})) THEN raise(ABORT,'Invalid synchronization dependency') END;"""
            for col,kind in spec.links)
        stamp = f'coalesce(NEW.{spec.timestamp},CURRENT_TIMESTAMP)' if spec.timestamp else 'CURRENT_TIMESTAMP'
        emit = f"""{checks}
        INSERT INTO sync_outbox(event_type,entity_id,revision,branch_id,installation_id,device_id,schema_version,created_at,dependencies,payload)
        SELECT '{spec.event}',{current},
            (SELECT coalesce(max(revision),0)+1 FROM sync_outbox WHERE entity_id={current}),
            b.global_id,i.installation_id,i.device_id,21,{stamp},json_object({pairs}),{payload_expression(spec)}
        FROM sync_installation i JOIN sync_branches b ON b.local_id={branch} WHERE {guard};"""
    db.exec_driver_sql(f"CREATE TRIGGER sync_{spec.table}_{operation.lower()} AFTER {operation} ON {spec.table} {when} BEGIN {owner_guard} {mapping} {emit} END")


def migrate_version_21(db):
    for statement in (
        """CREATE TABLE sync_branches(local_id INTEGER PRIMARY KEY REFERENCES branches(id), global_id TEXT NOT NULL UNIQUE)""",
        """CREATE TABLE sync_devices(device_id TEXT PRIMARY KEY, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP) WITHOUT ROWID""",
        """CREATE TABLE sync_installation(singleton INTEGER PRIMARY KEY CHECK(singleton=1), installation_id TEXT NOT NULL UNIQUE,
            device_id TEXT NOT NULL REFERENCES sync_devices(device_id), branch_id INTEGER REFERENCES sync_branches(local_id),
            demo INTEGER NOT NULL CHECK(demo IN (0,1)), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE sync_entities(entity_type TEXT NOT NULL,local_id INTEGER NOT NULL,branch_id INTEGER REFERENCES branches(id),
            global_id TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))), PRIMARY KEY(entity_type,local_id)) WITHOUT ROWID""",
        """CREATE TABLE sync_outbox(sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))), event_type TEXT NOT NULL,
            entity_id TEXT NOT NULL REFERENCES sync_entities(global_id), revision INTEGER NOT NULL CHECK(revision>0),
            branch_id TEXT NOT NULL REFERENCES sync_branches(global_id), installation_id TEXT NOT NULL REFERENCES sync_installation(installation_id),
            device_id TEXT NOT NULL REFERENCES sync_devices(device_id), schema_version INTEGER NOT NULL,
            created_at TEXT NOT NULL, dependencies TEXT NOT NULL CHECK(json_type(dependencies)='object'),
            payload TEXT NOT NULL CHECK(json_type(payload)='object'), UNIQUE(entity_id,revision))""",
        """CREATE TABLE sync_delivery(sequence INTEGER PRIMARY KEY REFERENCES sync_outbox(sequence),
            status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','ACKNOWLEDGED','FAILED','CONFLICT')),
            retry_count INTEGER NOT NULL DEFAULT 0 CHECK(retry_count>=0),last_error TEXT,acknowledged_at TEXT,
            CHECK((status='ACKNOWLEDGED')=(acknowledged_at IS NOT NULL)))""",
        "CREATE INDEX sync_outbox_branch ON sync_outbox(branch_id,sequence)",
        "CREATE INDEX sync_delivery_status ON sync_delivery(status,sequence)",
        """CREATE TRIGGER sync_queue_delivery AFTER INSERT ON sync_outbox BEGIN
            INSERT INTO sync_delivery(sequence) VALUES(NEW.sequence); END""",
        """CREATE TRIGGER sync_installation_identity BEFORE UPDATE ON sync_installation
            WHEN NEW.installation_id!=OLD.installation_id OR NEW.device_id!=OLD.device_id OR NEW.demo!=OLD.demo
              OR NEW.singleton!=OLD.singleton OR NEW.created_at!=OLD.created_at OR OLD.branch_id IS NOT NULL
            BEGIN SELECT raise(ABORT,'Installation identity or branch is already established'); END""",
        """CREATE TRIGGER sync_installation_delete BEFORE DELETE ON sync_installation
            BEGIN SELECT raise(ABORT,'Installation identity is permanent'); END""",
        """CREATE TRIGGER sync_installation_replace BEFORE INSERT ON sync_installation
            WHEN EXISTS(SELECT 1 FROM sync_installation)
            BEGIN SELECT raise(ABORT,'Installation identity is permanent'); END""",
        """CREATE TRIGGER sync_delivery_delete BEFORE DELETE ON sync_delivery
            BEGIN SELECT raise(ABORT,'Delivery history is permanent'); END""",
    ):
        db.exec_driver_sql(statement)
    is_demo = db.exec_driver_sql('PRAGMA application_id').scalar_one() == DEMO_APPLICATION_ID
    for branch_id, code in db.exec_driver_sql('SELECT id,branch_code FROM branches').all():
        namespace = 'demo' if is_demo else 'original'
        branch_uuid = uuid5(NAMESPACE_URL, f'urn:cheema-atta-chakki-store:{namespace}:branch:{code}').hex
        db.exec_driver_sql('INSERT INTO sync_branches VALUES (?,?)',(branch_id,branch_uuid))
    device = uuid4().hex
    db.exec_driver_sql('INSERT INTO sync_devices(device_id) VALUES (?)',(device,))
    db.exec_driver_sql('INSERT INTO sync_installation(singleton,installation_id,device_id,demo) VALUES(1,?,?,?)',
                       (uuid4().hex,device,int(is_demo)))
    for spec in CAPTURES:
        db.exec_driver_sql(f"""INSERT INTO sync_entities(entity_type,local_id,branch_id)
            SELECT '{spec.table}',s.{spec.key},{branch_expression(spec,'s')} FROM {spec.table} s""")
        capture_trigger(db,spec,'INSERT')
        if spec.updates:
            capture_trigger(db,spec,'UPDATE')
    for table in ('sync_branches','sync_devices','sync_entities','sync_outbox'):
        for action in ('UPDATE','DELETE'):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
                BEGIN SELECT raise(ABORT,'Synchronization identity and history are append-only'); END""")
    for table, duplicate in (
        ('sync_branches','local_id=NEW.local_id OR global_id=NEW.global_id'),
        ('sync_devices','device_id=NEW.device_id'),
        ('sync_entities','global_id=NEW.global_id OR (entity_type=NEW.entity_type AND local_id=NEW.local_id)'),
        ('sync_outbox','sequence=NEW.sequence OR event_id=NEW.event_id OR (entity_id=NEW.entity_id AND revision=NEW.revision)'),
        ('sync_delivery','sequence=NEW.sequence'),
    ):
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {duplicate})
            BEGIN SELECT raise(ABORT,'Synchronization records already exist'); END""")
    if db.exec_driver_sql('PRAGMA integrity_check').all() != [('ok',)] or db.exec_driver_sql('PRAGMA foreign_key_check').all():
        raise ValueError('Synchronization migration failed integrity checks')
    db.exec_driver_sql('PRAGMA user_version=21')
