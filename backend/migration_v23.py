"""Schema 23 branch transfers and authenticated transfer inbox."""


def migrate_version_23(db):
    for ddl in (
        """CREATE TABLE transfer_events(id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, transfer_id TEXT NOT NULL,
          branch_id INTEGER NOT NULL REFERENCES branches(id), origin TEXT NOT NULL CHECK(origin IN ('LOCAL','CENTRAL')),
          employee_id INTEGER REFERENCES employees(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          payload TEXT NOT NULL CHECK(json_type(payload)='object'), local_detail TEXT NOT NULL CHECK(json_type(local_detail)='object'),
          reason TEXT NOT NULL, request_hash TEXT, CHECK(origin!='LOCAL' OR request_hash IS NOT NULL))""",
        "CREATE INDEX transfer_events_order ON transfer_events(transfer_id,id)",
        "CREATE INDEX transfer_events_branch ON transfer_events(branch_id,id)",
        """CREATE TABLE transfer_products(branch_id INTEGER NOT NULL REFERENCES branches(id), source_product TEXT NOT NULL,
          product_id INTEGER NOT NULL REFERENCES products(id), PRIMARY KEY(branch_id,source_product),
          FOREIGN KEY(branch_id,product_id) REFERENCES branch_inventory(branch_id,product_id)) WITHOUT ROWID""",
        """CREATE TABLE transfer_observations(id TEXT PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
          transfer_id TEXT NOT NULL, employee_id INTEGER NOT NULL REFERENCES employees(id), reason TEXT NOT NULL,
          detail TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE transfer_dispatch_references(branch_id INTEGER NOT NULL,account_id INTEGER NOT NULL,
          reference_key TEXT NOT NULL,event_key TEXT NOT NULL,PRIMARY KEY(branch_id,account_id,reference_key)) WITHOUT ROWID""",
        """CREATE TABLE transfer_receipt_references(branch_id INTEGER NOT NULL,account_id INTEGER NOT NULL,
          reference_key TEXT NOT NULL,event_key TEXT NOT NULL,PRIMARY KEY(branch_id,account_id,reference_key)) WITHOUT ROWID""",
        "CREATE TABLE transfer_cursor(singleton INTEGER PRIMARY KEY CHECK(singleton=1), cursor INTEGER NOT NULL DEFAULT 0)",
        "INSERT INTO transfer_cursor(singleton) VALUES(1)",
        """CREATE TRIGGER capture_local_transfer AFTER INSERT ON transfer_events WHEN NEW.origin='LOCAL' BEGIN
          SELECT CASE WHEN EXISTS(SELECT 1 FROM sync_installation WHERE branch_id IS NOT NULL AND branch_id!=NEW.branch_id)
            THEN raise(ABORT,'Installation does not own this branch') END;
          INSERT INTO sync_entities(entity_type,local_id,branch_id,global_id) VALUES('transfer_events',NEW.id,NEW.branch_id,NEW.event_key);
          INSERT INTO sync_outbox(event_id,event_type,entity_id,revision,branch_id,installation_id,device_id,schema_version,created_at,dependencies,payload)
          SELECT NEW.event_key,'BRANCH_TRANSFER',NEW.event_key,1,b.global_id,i.installation_id,i.device_id,21,NEW.created_at,'{}',NEW.payload
          FROM sync_installation i JOIN sync_branches b ON b.local_id=NEW.branch_id; END""",
    ):
        db.exec_driver_sql(ddl)
    for table in ('transfer_events','transfer_observations'):
        for action in ('UPDATE','DELETE'):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
              BEGIN SELECT raise(ABORT,'Transfer history is append-only'); END""")
        key='event_key' if table=='transfer_events' else 'id'
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {key}=NEW.{key})
            BEGIN SELECT raise(ABORT,'Transfer history already exists'); END""")
    for table,field,registries in (
        ('finance_references','reference_key',(('dispatch',"NEW.direction='OUT'"),('receipt',"NEW.direction='IN'"))),
        ('expense_payment_references','reference_key',(('dispatch','1'),)),
        ('supplier_payments','reference_key',(('dispatch','1'),)),
        ('payroll_disbursements','reference',(('dispatch','1'),)),
        ('sale_payments','reference_key',(('receipt','1'),)),
        ('credit_receipts','reference_key',(('receipt','1'),)),
    ):
        for registry,condition in registries:
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_reject_transfer_{registry} BEFORE INSERT ON {table}
              WHEN {condition} AND EXISTS(SELECT 1 FROM transfer_{registry}_references
                WHERE account_id=NEW.account_id AND reference_key=NEW.{field})
              BEGIN SELECT raise(ABORT,'This payment reference belongs to an inter-branch transfer'); END""")
    if db.exec_driver_sql('PRAGMA integrity_check').all()!= [('ok',)] or db.exec_driver_sql('PRAGMA foreign_key_check').all():
        raise ValueError('Branch transfer migration integrity check failed')
    db.exec_driver_sql('PRAGMA user_version=23')
