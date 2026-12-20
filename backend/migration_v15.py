"""Append-only financial operations and their verification events."""

def migrate_version_15(db):
    for statement in (
        """CREATE TABLE finance_events(
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
            kind TEXT NOT NULL CHECK(kind IN ('TRANSFER','CAPITAL','WITHDRAWAL','INVENTORY_WITHDRAWAL',
                'CUSTOMER_REFUND','SUPPLIER_REFUND','SUPPLIER_CREDIT','REVERSAL','BALANCE_CHECK')),
            actor_id INTEGER NOT NULL REFERENCES employees(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            amount INTEGER NOT NULL CHECK(typeof(amount)='integer' AND amount>=0),
            source_account INTEGER REFERENCES receiving_accounts(id), destination_account INTEGER REFERENCES receiving_accounts(id),
            customer_payment INTEGER REFERENCES sale_payments(id), source_purchase INTEGER REFERENCES purchases(id),
            destination_purchase INTEGER REFERENCES purchases(id), original_event INTEGER UNIQUE REFERENCES finance_events(id),
            stock_movement INTEGER UNIQUE REFERENCES stock_movements(id),
            reference TEXT, reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 200),
            initial_status TEXT NOT NULL CHECK(initial_status IN ('REQUESTED','PENDING_VERIFICATION','CONFIRMED'))
        )""",
        """CREATE TABLE finance_decisions(
            id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES finance_events(id),
            actor_id INTEGER NOT NULL REFERENCES employees(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            status TEXT NOT NULL CHECK(status IN ('PENDING_VERIFICATION','CONFIRMED','REJECTED')),
            reference TEXT, reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 200),
            UNIQUE(event_id,status)
        )""",
        """CREATE TABLE finance_references(
            branch_id INTEGER NOT NULL REFERENCES branches(id), account_id INTEGER NOT NULL REFERENCES receiving_accounts(id),
            direction TEXT NOT NULL CHECK(direction IN ('IN','OUT')), reference_key TEXT NOT NULL,
            event_id INTEGER NOT NULL REFERENCES finance_events(id),
            PRIMARY KEY(branch_id,account_id,direction,reference_key)
        ) WITHOUT ROWID""",
        """CREATE VIEW finance_status AS SELECT f.*, coalesce(
            (SELECT status FROM finance_decisions d WHERE d.event_id=f.id ORDER BY d.id DESC LIMIT 1),f.initial_status) status
            FROM finance_events f""",
        "CREATE INDEX finance_branch_history ON finance_events(branch_id,id)",
        "CREATE INDEX finance_customer_payment ON finance_events(customer_payment)",
        "CREATE INDEX finance_supplier_source ON finance_events(source_purchase)",
        "CREATE INDEX finance_supplier_destination ON finance_events(destination_purchase)",
        """CREATE TRIGGER finance_scope_guard BEFORE INSERT ON finance_events
            WHEN (NEW.source_account IS NOT NULL AND NOT EXISTS(SELECT 1 FROM receiving_accounts
                WHERE id=NEW.source_account AND branch_id=NEW.branch_id))
              OR (NEW.destination_account IS NOT NULL AND NOT EXISTS(SELECT 1 FROM receiving_accounts
                WHERE id=NEW.destination_account AND branch_id=NEW.branch_id))
              OR (NEW.customer_payment IS NOT NULL AND NOT EXISTS(SELECT 1 FROM sale_payments
                WHERE id=NEW.customer_payment AND branch_id=NEW.branch_id))
              OR (NEW.source_purchase IS NOT NULL AND NOT EXISTS(SELECT 1 FROM purchases
                WHERE id=NEW.source_purchase AND branch_id=NEW.branch_id))
              OR (NEW.destination_purchase IS NOT NULL AND NOT EXISTS(SELECT 1 FROM purchases
                WHERE id=NEW.destination_purchase AND branch_id=NEW.branch_id))
              OR (NEW.stock_movement IS NOT NULL AND NOT EXISTS(SELECT 1 FROM stock_movements
                WHERE id=NEW.stock_movement AND branch_id=NEW.branch_id))
              OR (NEW.original_event IS NOT NULL AND NOT EXISTS(SELECT 1 FROM finance_events
                WHERE id=NEW.original_event AND branch_id=NEW.branch_id))
            BEGIN SELECT raise(ABORT,'Financial records must use the same branch'); END""",
        """CREATE TRIGGER finance_decision_transition BEFORE INSERT ON finance_decisions
            WHEN NOT EXISTS(SELECT 1 FROM finance_status f WHERE f.id=NEW.event_id AND
              ((f.status='REQUESTED' AND NEW.status IN ('PENDING_VERIFICATION','REJECTED')) OR
               (f.status='PENDING_VERIFICATION' AND NEW.status IN ('CONFIRMED','REJECTED'))))
            BEGIN SELECT raise(ABORT,'Invalid financial verification transition'); END""",
        """CREATE TRIGGER finance_release_guard BEFORE INSERT ON sale_releases
            WHEN EXISTS(SELECT 1 FROM finance_status f JOIN sale_payments p ON p.id=f.customer_payment
                WHERE p.sale_id=NEW.sale_id AND f.status IN ('REQUESTED','PENDING_VERIFICATION'))
              OR (SELECT s.total FROM sales s WHERE s.id=NEW.sale_id) >
                (SELECT coalesce(sum(p.amount),0) FROM sale_payments p LEFT JOIN payment_decisions d ON d.payment_id=p.id
                 WHERE p.sale_id=NEW.sale_id AND coalesce(d.status,p.status) IN ('VERIFIED','RECEIVED')) -
                (SELECT coalesce(sum(f.amount),0) FROM finance_status f JOIN sale_payments p ON p.id=f.customer_payment
                 WHERE p.sale_id=NEW.sale_id AND f.status='CONFIRMED')
            BEGIN SELECT raise(ABORT,'Refund conflicts with goods release'); END""",
    ):
        db.exec_driver_sql(statement)
    for table,predicate in (
        ("finance_events","id=NEW.id OR original_event=NEW.original_event OR stock_movement=NEW.stock_movement"),
        ("finance_decisions","id=NEW.id OR (event_id=NEW.event_id AND status=NEW.status)"),
        ("finance_references","branch_id=NEW.branch_id AND account_id=NEW.account_id AND direction=NEW.direction AND reference_key=NEW.reference_key"),
    ):
        for verb in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_{verb.lower()} BEFORE {verb} ON {table}
                BEGIN SELECT raise(ABORT,'Financial history is immutable'); END""")
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {predicate})
            BEGIN SELECT raise(ABORT,'Financial history cannot be replaced'); END""")
    from accounting import account
    for branch, in db.exec_driver_sql("SELECT id FROM branches").all():
        for code in ("FUNDS_CLEARING","SALES_REFUNDS"):
            account(db,branch,code)
    if db.exec_driver_sql("PRAGMA integrity_check").all()!=[("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Funds migration failed integrity checks")
    db.exec_driver_sql("PRAGMA user_version=15")
