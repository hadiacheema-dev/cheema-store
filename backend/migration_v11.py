"""Version 11 adds branch accounts, payment decisions and goods-release records."""
def migrate_version_11(db):
    statements = (
        """CREATE TABLE receiving_accounts (
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
            name TEXT NOT NULL COLLATE NOCASE, method TEXT NOT NULL CHECK(method IN ('CASH','JAZZCASH','EASYPAISA','BANK_TRANSFER')),
            identifier_last4 TEXT CHECK(identifier_last4 IS NULL OR length(identifier_last4)=4),
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), UNIQUE(branch_id,name), UNIQUE(id,branch_id,method)
        )""",
        "ALTER TABLE sale_payments RENAME TO sale_payments_v10",
        """CREATE TABLE sale_payments (
            id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            method TEXT NOT NULL CHECK(method IN ('CASH','JAZZCASH','EASYPAISA','BANK_TRANSFER','UDHAAR')),
            status TEXT NOT NULL CHECK(status IN ('RECEIVED','PENDING_VERIFICATION','REJECTED')),
            amount INTEGER NOT NULL CHECK(typeof(amount)='integer' AND amount>=0),
            cash_received INTEGER, change_returned INTEGER,
            account_id INTEGER, account_name TEXT, account_hint TEXT,
            transaction_reference TEXT, reference_key TEXT, notes TEXT,
            employee_id INTEGER NOT NULL REFERENCES employees(id),
            recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            operation_id TEXT NOT NULL UNIQUE,
            FOREIGN KEY(account_id,branch_id,method) REFERENCES receiving_accounts(id,branch_id,method),
            CHECK(method!='CASH' OR (cash_received IS NOT NULL AND change_returned IS NOT NULL
                AND typeof(cash_received)='integer' AND typeof(change_returned)='integer'
                AND cash_received>=amount AND change_returned=cash_received-amount)),
            CHECK(method='CASH' OR status!='RECEIVED')
        )""",
        """INSERT INTO sale_payments
            (id,sale_id,branch_id,method,status,amount,cash_received,change_returned,transaction_reference,employee_id,recorded_at,operation_id)
            SELECT p.id,p.sale_id,s.branch_id,p.method,
                CASE WHEN p.method='CASH' AND p.status='RECEIVED' THEN 'RECEIVED'
                     WHEN p.status='FAILED' THEN 'REJECTED' ELSE 'PENDING_VERIFICATION' END,
                p.amount,p.cash_received,p.change_returned,p.verification_reference,s.employee_id,s.created_at,'legacy:'||p.id
            FROM sale_payments_v10 p JOIN sales s ON s.id=p.sale_id""",
        "DROP TABLE sale_payments_v10",
        "CREATE INDEX ix_sale_payments_sale ON sale_payments(sale_id)",
        "CREATE INDEX ix_sale_payments_branch_date ON sale_payments(branch_id,recorded_at)",
        "CREATE UNIQUE INDEX ux_payment_reference ON sale_payments(method,account_id,reference_key) WHERE reference_key IS NOT NULL",
        """CREATE TABLE payment_decisions (
            payment_id INTEGER PRIMARY KEY REFERENCES sale_payments(id), employee_id INTEGER NOT NULL REFERENCES employees(id),
            status TEXT NOT NULL CHECK(status IN ('VERIFIED','REJECTED')),
            source TEXT NOT NULL CHECK(source IN ('MANUAL','PROVIDER')), reason TEXT,
            decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, operation_id TEXT NOT NULL UNIQUE,
            CHECK(status!='REJECTED' OR coalesce(length(trim(reason)),0)>0)
        )""",
        """CREATE TABLE sale_holds (sale_id INTEGER PRIMARY KEY REFERENCES sales(id))""",
        """CREATE TABLE sale_releases (
            sale_id INTEGER PRIMARY KEY REFERENCES sale_holds(sale_id),
            employee_id INTEGER NOT NULL REFERENCES employees(id),
            released_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, operation_id TEXT NOT NULL UNIQUE
        )""",
        """CREATE TABLE payment_batches (
            operation_id TEXT PRIMARY KEY NOT NULL, sale_id INTEGER NOT NULL REFERENCES sales(id),
            employee_id INTEGER NOT NULL REFERENCES employees(id), payload_hash TEXT NOT NULL
        )""",
        """CREATE TRIGGER sale_payment_valid_scope BEFORE INSERT ON sale_payments
            WHEN NEW.account_id IS NULL OR NEW.amount <= 0
              OR NEW.branch_id != (SELECT branch_id FROM sales WHERE id=NEW.sale_id)
              OR (NEW.method!='CASH' AND (NEW.status!='PENDING_VERIFICATION' OR coalesce(length(NEW.reference_key),0)=0))
            BEGIN SELECT RAISE(ABORT,'Payment requires a branch account and valid allocation'); END""",
        """CREATE TRIGGER payment_decision_requires_pending BEFORE INSERT ON payment_decisions
            WHEN NOT EXISTS(SELECT 1 FROM sale_payments WHERE id=NEW.payment_id AND status='PENDING_VERIFICATION')
            BEGIN SELECT RAISE(ABORT,'Only a pending payment can be verified'); END""",
        """CREATE TRIGGER sale_release_requires_payment BEFORE INSERT ON sale_releases
            WHEN (SELECT total FROM sales WHERE id=NEW.sale_id) >
                (SELECT coalesce(sum(p.amount),0) FROM sale_payments p LEFT JOIN payment_decisions d ON d.payment_id=p.id
                 WHERE p.sale_id=NEW.sale_id AND coalesce(d.status,p.status) IN ('RECEIVED','VERIFIED'))
            BEGIN SELECT RAISE(ABORT,'Invoice must be settled before release'); END""",
    )
    for sql in statements:
        db.exec_driver_sql(sql)
    identities = {
        "sale_payments": "id=NEW.id OR operation_id=NEW.operation_id OR (NEW.reference_key IS NOT NULL AND method=NEW.method AND account_id=NEW.account_id AND reference_key=NEW.reference_key)",
        "payment_decisions": "payment_id=NEW.payment_id OR operation_id=NEW.operation_id",
        "sale_holds": "sale_id=NEW.sale_id",
        "sale_releases": "sale_id=NEW.sale_id OR operation_id=NEW.operation_id",
        "payment_batches": "operation_id=NEW.operation_id",
    }
    for table, duplicate in identities.items():
        for verb in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_{verb.lower()} BEFORE {verb} ON {table}
                BEGIN SELECT RAISE(ABORT,'Payment history is append-only'); END""")
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_replace BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM {table} WHERE {duplicate})
            BEGIN SELECT RAISE(ABORT,'Payment history cannot be replaced'); END""")
    if db.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Payment migration integrity check failed")
    db.exec_driver_sql("PRAGMA user_version = 11")
