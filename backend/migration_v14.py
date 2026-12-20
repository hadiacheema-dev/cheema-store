"""Complete the chart, record owner opening approvals and freeze reconciliation evidence."""
import json


def migrate_version_14(db):
    for statement in (
        """CREATE TABLE owner_opening_balances (
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
            account_id INTEGER NOT NULL, account_code TEXT NOT NULL, effective_date TEXT NOT NULL, amount TEXT NOT NULL
                CHECK(length(amount) BETWEEN 1 AND 24 AND amount NOT GLOB '*[^0-9]*'),
            reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 300),
            status TEXT NOT NULL CHECK(status IN ('VERIFIED_EXISTING','RECORDED','VERIFIED_ZERO')),
            journal_id INTEGER UNIQUE, actor_id INTEGER NOT NULL REFERENCES employees(id), operation_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(account_id,branch_id) REFERENCES ledger_accounts(id,branch_id),
            FOREIGN KEY(journal_id,branch_id) REFERENCES journal_entries(id,branch_id),
            UNIQUE(branch_id,account_code),
            CHECK((status='RECORDED')=(journal_id IS NOT NULL))
        )""",
        """CREATE TABLE accounting_migration_reconciliation (
            branch_id INTEGER PRIMARY KEY REFERENCES branches(id), report TEXT NOT NULL CHECK(json_valid(report)),
            captured_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TRIGGER owner_opening_validate BEFORE INSERT ON owner_opening_balances
            WHEN NOT EXISTS (SELECT 1 FROM ledger_accounts WHERE id=NEW.account_id AND branch_id=NEW.branch_id AND code=NEW.account_code)
              OR (NEW.journal_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM journal_entries e JOIN journal_postings p ON p.entry_id=e.id
                WHERE e.id=NEW.journal_id AND e.branch_id=NEW.branch_id AND e.reference_type='OWNER_OPENING'
                  AND e.reference_id=NEW.account_code AND e.business_date=NEW.effective_date AND e.actor_id=NEW.actor_id))
            BEGIN SELECT raise(ABORT,'Opening approval must reference its branch account and posted journal'); END""",
    ):
        db.exec_driver_sql(statement)
    for table, predicate in (
        ("owner_opening_balances","id=NEW.id OR operation_id=NEW.operation_id OR journal_id=NEW.journal_id OR (branch_id=NEW.branch_id AND account_code=NEW.account_code)"),
        ("accounting_migration_reconciliation","branch_id=NEW.branch_id"),
    ):
        for action in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_{action.lower()} BEFORE {action} ON {table}
                BEGIN SELECT raise(ABORT,'Opening accounting records are immutable'); END""")
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {predicate})
            BEGIN SELECT raise(ABORT,'Opening accounting records cannot be replaced'); END""")
    from accounting import CHART, account
    from accounting_opening import migration_snapshot
    for branch, in db.exec_driver_sql("SELECT id FROM branches").all():
        for code in CHART:
            account(db,branch,code)
        for funds_id, in db.exec_driver_sql("SELECT id FROM receiving_accounts WHERE branch_id=?",(branch,)).all():
            account(db,branch,f"FUNDS:{funds_id}")
        db.exec_driver_sql("INSERT INTO accounting_migration_reconciliation(branch_id,report) VALUES (?,?)",
                           (branch,json.dumps(migration_snapshot(db,branch))))
    if db.exec_driver_sql("PRAGMA integrity_check").all()!=[("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Opening accounting migration integrity check failed")
    db.exec_driver_sql("PRAGMA user_version=14")
