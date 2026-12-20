"""Add branch-scoped customer accounts and append-only receivable records."""


def migrate_version_20(db):
    for ddl in (
        """CREATE TABLE credit_customers (
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
            name TEXT NOT NULL, phone TEXT NOT NULL, phone_key TEXT NOT NULL,
            address TEXT NOT NULL, notes TEXT NOT NULL, credit_limit INTEGER NOT NULL CHECK(credit_limit>=0),
            terms_days INTEGER NOT NULL CHECK(terms_days BETWEEN 0 AND 365),
            status TEXT NOT NULL CHECK(status IN ('ACTIVE','CREDIT_BLOCKED','ARCHIVED')),
            actor_id INTEGER NOT NULL REFERENCES employees(id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(branch_id,phone_key),
            UNIQUE(branch_id,id))""",
        """CREATE TABLE credit_authorizations (
            sale_id INTEGER PRIMARY KEY REFERENCES sales(id), branch_id INTEGER NOT NULL,
            customer_id INTEGER NOT NULL, ceiling INTEGER NOT NULL CHECK(ceiling>0),
            override_reason TEXT, actor_id INTEGER NOT NULL REFERENCES employees(id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(branch_id,customer_id) REFERENCES credit_customers(branch_id,id))""",
        """CREATE TABLE credit_receipts (
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL, customer_id INTEGER NOT NULL,
            actor_id INTEGER NOT NULL REFERENCES employees(id), account_id INTEGER NOT NULL REFERENCES receiving_accounts(id),
            method TEXT NOT NULL, amount INTEGER NOT NULL CHECK(amount>0), reference TEXT, reference_key TEXT,
            invoice_ids TEXT NOT NULL CHECK(json_valid(invoice_ids)), allow_deposit INTEGER NOT NULL CHECK(allow_deposit IN (0,1)),
            reason TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(account_id,reference_key),
            FOREIGN KEY(branch_id,customer_id) REFERENCES credit_customers(branch_id,id))""",
        """CREATE TABLE credit_receipt_decisions (
            receipt_id INTEGER PRIMARY KEY REFERENCES credit_receipts(id),
            actor_id INTEGER NOT NULL REFERENCES employees(id), reason TEXT NOT NULL,
            decision TEXT NOT NULL CHECK(decision IN ('CONFIRMED','REJECTED')),
            deposit INTEGER NOT NULL CHECK(deposit>=0), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE credit_entries (
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL, customer_id INTEGER NOT NULL,
            actor_id INTEGER NOT NULL REFERENCES employees(id), business_date TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, operation_id TEXT NOT NULL, reason TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('OPENING','SALE','GRINDING','REPAYMENT','REFUND','CREDIT_NOTE','CORRECTION','WRITE_OFF')),
            amount INTEGER NOT NULL CHECK(typeof(amount)='integer' AND amount!=0),
            due_date TEXT, sale_id INTEGER UNIQUE REFERENCES sales(id),
            invoice_id INTEGER REFERENCES credit_entries(id), receipt_id INTEGER REFERENCES credit_receipts(id),
            original_id INTEGER REFERENCES credit_entries(id), reference TEXT,
            booked_opening INTEGER NOT NULL DEFAULT 0 CHECK(booked_opening IN (0,1)),
            CHECK((invoice_id IS NULL AND amount>0 AND due_date IS NOT NULL)
               OR (invoice_id IS NOT NULL AND due_date IS NULL)),
            FOREIGN KEY(branch_id,customer_id) REFERENCES credit_customers(branch_id,id))""",
        "CREATE UNIQUE INDEX credit_single_opening ON credit_entries(customer_id) WHERE kind='OPENING'",
        "CREATE INDEX credit_entries_customer ON credit_entries(branch_id,customer_id,business_date,id)",
        "CREATE INDEX credit_entries_invoice ON credit_entries(invoice_id)",
        "CREATE INDEX credit_entries_receipt ON credit_entries(receipt_id)",
        "CREATE INDEX credit_receipts_branch ON credit_receipts(branch_id,id)",
        """CREATE UNIQUE INDEX credit_refund_reference ON credit_entries(reference)
            WHERE kind='REFUND' AND reference IS NOT NULL""",
        """CREATE TRIGGER credit_customer_delete BEFORE DELETE ON credit_customers
            BEGIN SELECT raise(ABORT,'Archive customer accounts'); END""",
        """CREATE TRIGGER credit_customer_replace BEFORE INSERT ON credit_customers
            WHEN EXISTS(SELECT 1 FROM credit_customers WHERE id=NEW.id)
            BEGIN SELECT raise(ABORT,'Update the existing customer'); END""",
    ):
        db.exec_driver_sql(ddl)
    for table, key in (
        ("credit_authorizations", "sale_id=NEW.sale_id"),
        ("credit_receipts", "id=NEW.id OR (account_id=NEW.account_id AND reference_key=NEW.reference_key)"),
        ("credit_receipt_decisions", "receipt_id=NEW.receipt_id"),
        ("credit_entries", """id=NEW.id OR sale_id=NEW.sale_id OR
          (kind='OPENING' AND NEW.kind='OPENING' AND customer_id=NEW.customer_id)
          OR (kind='REFUND' AND NEW.kind='REFUND' AND reference=NEW.reference)"""),
    ):
        for action in ("UPDATE", "DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_{action.lower()} BEFORE {action} ON {table}
                BEGIN SELECT raise(ABORT,'Customer credit history is append-only'); END""")
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {key})
            BEGIN SELECT raise(ABORT,'Customer credit history is append-only'); END""")
    # Older releases required full payment. Count only an actual receivable backed by its authorization.
    db.exec_driver_sql("DROP TRIGGER sale_release_requires_payment")
    db.exec_driver_sql("DROP TRIGGER finance_release_guard")
    db.exec_driver_sql("""CREATE TRIGGER sale_release_requires_settlement BEFORE INSERT ON sale_releases
        WHEN EXISTS(SELECT 1 FROM finance_status f JOIN sale_payments p ON p.id=f.customer_payment
            WHERE p.sale_id=NEW.sale_id AND f.status IN ('REQUESTED','PENDING_VERIFICATION'))
        OR EXISTS(SELECT 1 FROM sale_payments p LEFT JOIN payment_decisions d ON d.payment_id=p.id
            WHERE p.sale_id=NEW.sale_id AND coalesce(d.status,p.status)='PENDING_VERIFICATION')
        OR EXISTS(SELECT 1 FROM grinding_orders g WHERE g.sale_id=NEW.sale_id AND NOT EXISTS(
            SELECT 1 FROM grinding_events e WHERE e.order_id=g.id AND e.action='COLLECTED'))
        OR (SELECT total FROM sales WHERE id=NEW.sale_id) !=
            (SELECT coalesce(sum(p.amount),0) FROM sale_payments p LEFT JOIN payment_decisions d ON d.payment_id=p.id
                WHERE p.sale_id=NEW.sale_id AND coalesce(d.status,p.status) IN ('VERIFIED','RECEIVED'))
            - (SELECT coalesce(sum(f.amount),0) FROM finance_status f JOIN sale_payments p ON p.id=f.customer_payment
                WHERE p.sale_id=NEW.sale_id AND f.status='CONFIRMED')
            + coalesce((SELECT e.amount FROM credit_entries e JOIN credit_authorizations a ON a.sale_id=e.sale_id
                WHERE e.sale_id=NEW.sale_id AND e.branch_id=a.branch_id AND e.customer_id=a.customer_id
                AND e.amount<=a.ceiling),0)
        BEGIN SELECT raise(ABORT,'Invoice requires confirmed payment or posted approved credit before release'); END""")
    if db.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Customer credit migration failed integrity check")
    db.exec_driver_sql("PRAGMA user_version=20")
