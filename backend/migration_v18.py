"""Immutable register closing and digital statement observations."""

def migrate_version_18(db):
    for statement in (
        """CREATE TABLE closing_assignments(account_id INTEGER REFERENCES receiving_accounts(id),
            employee_id INTEGER REFERENCES employees(id), PRIMARY KEY(account_id,employee_id)) WITHOUT ROWID""",
        """CREATE TABLE register_sessions(id INTEGER PRIMARY KEY,branch_id INTEGER NOT NULL REFERENCES branches(id),
            account_id INTEGER NOT NULL REFERENCES receiving_accounts(id), day TEXT NOT NULL,
            employee_id INTEGER NOT NULL REFERENCES employees(id), opened_by INTEGER NOT NULL REFERENCES employees(id),
            opening INTEGER NOT NULL,opening_basis TEXT NOT NULL,opening_note TEXT NOT NULL,anchor INTEGER NOT NULL,
            opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(account_id,day))""",
        """CREATE TABLE closing_events(id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES register_sessions(id),
            actor_id INTEGER NOT NULL REFERENCES employees(id),state TEXT NOT NULL CHECK(state IN('SUBMITTED','UNDER_REVIEW','APPROVED','REOPENED')),
            reason TEXT NOT NULL, snapshot_id INTEGER REFERENCES closing_counts(id),created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE closing_counts(id INTEGER PRIMARY KEY,session_id INTEGER NOT NULL REFERENCES register_sessions(id),
            actor_id INTEGER NOT NULL REFERENCES employees(id), expected TEXT NOT NULL,actual INTEGER NOT NULL,
            difference TEXT NOT NULL,last_entry INTEGER NOT NULL, denominations TEXT NOT NULL CHECK(json_valid(denominations)),
            movements TEXT NOT NULL CHECK(json_valid(movements)), reason TEXT NOT NULL,evidence TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE closing_resolutions(count_id INTEGER PRIMARY KEY REFERENCES closing_counts(id),
            actor_id INTEGER NOT NULL REFERENCES employees(id),classification TEXT NOT NULL,reason TEXT NOT NULL,
            evidence TEXT, journal_id INTEGER UNIQUE REFERENCES journal_entries(id),created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE closing_statements(id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
            account_id INTEGER NOT NULL REFERENCES receiving_accounts(id),day TEXT NOT NULL,
            actor_id INTEGER NOT NULL REFERENCES employees(id),reference TEXT NOT NULL, actual INTEGER NOT NULL,
            expected TEXT NOT NULL, last_entry INTEGER NOT NULL, reason TEXT NOT NULL,mime TEXT, attachment BLOB,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK(attachment IS NULL OR length(attachment) BETWEEN 1 AND 4194304))""",
        "CREATE INDEX closing_events_session ON closing_events(session_id,id)",
        "CREATE INDEX closing_counts_session ON closing_counts(session_id,id)",
        "CREATE INDEX closing_statements_day ON closing_statements(account_id,day,id)",
        """CREATE VIEW closing_current AS SELECT s.*,
              coalesce((SELECT state FROM closing_events e WHERE e.session_id=s.id ORDER BY id DESC LIMIT 1),'OPEN') state
            FROM register_sessions s""",
        """CREATE TRIGGER closing_approved_register_guard BEFORE INSERT ON journal_postings
            WHEN EXISTS(SELECT 1 FROM journal_entries e JOIN journal_lines l ON l.entry_id=e.id
               JOIN ledger_accounts a ON a.id=l.account_id JOIN closing_current s
               ON s.branch_id=e.branch_id AND s.day=e.business_date AND a.code='FUNDS:'||s.account_id
               WHERE e.id=NEW.entry_id AND s.state='APPROVED' AND NOT (
                   e.reference_type='CLOSING_VARIANCE' AND EXISTS(
                     SELECT 1 FROM closing_counts c JOIN closing_events v ON v.snapshot_id=c.id AND v.state='APPROVED'
                     WHERE c.session_id=s.id AND CAST(c.id AS TEXT)=e.reference_id)))
            BEGIN SELECT raise(ABORT,'Reopen the approved cash closing before posting'); END""",
    ):
        db.exec_driver_sql(statement)
    for table,key,extra in (
        ("register_sessions","id"," OR (account_id=NEW.account_id AND day=NEW.day)"),
        ("closing_counts","id",""),("closing_events","id",""),("closing_statements","id",""),
        ("closing_resolutions","count_id"," OR journal_id=NEW.journal_id"),
    ):
        for verb in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_{verb.lower()} BEFORE {verb} ON {table}
                BEGIN SELECT raise(ABORT,'Closing history is append-only'); END""")
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {key}=NEW.{key}{extra})
            BEGIN SELECT raise(ABORT,'Closing history cannot be replaced'); END""")
    from accounting import account
    for branch, in db.exec_driver_sql("SELECT id FROM branches").all():
        for code in ("CASH_VARIANCE_EXPENSE","CASH_VARIANCE_INCOME"):
            account(db,branch,code)
    if db.exec_driver_sql("PRAGMA integrity_check").all()!=[("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Closing migration failed integrity check")
    db.exec_driver_sql("PRAGMA user_version=18")
