"""Partial purchase receipts and an immutable double-entry journal."""


def migrate_version_13(db):
    statements = (
        """CREATE TABLE partial_purchase_receipts(
            purchase_id INTEGER PRIMARY KEY REFERENCES purchases(id),
            original_draft_id INTEGER NOT NULL REFERENCES purchase_drafts(id), final INTEGER NOT NULL CHECK(final IN (0,1)))""",
        "CREATE INDEX partial_receipts_original ON partial_purchase_receipts(original_draft_id)",
        "CREATE UNIQUE INDEX partial_receipts_final ON partial_purchase_receipts(original_draft_id) WHERE final=1",
        """CREATE TABLE ledger_accounts(
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id), code TEXT NOT NULL,
            name TEXT NOT NULL, category TEXT NOT NULL CHECK(category IN ('ASSET','LIABILITY','EQUITY','REVENUE','EXPENSE')),
            UNIQUE(branch_id,code), UNIQUE(id,branch_id))""",
        """CREATE TABLE journal_entries(
            id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id),
            reference_type TEXT NOT NULL, reference_id TEXT NOT NULL, description TEXT NOT NULL,
            actor_id INTEGER REFERENCES employees(id), business_date TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(branch_id,reference_type,reference_id), UNIQUE(id,branch_id))""",
        """CREATE TABLE journal_lines(
            entry_id INTEGER NOT NULL, branch_id INTEGER NOT NULL, line INTEGER NOT NULL,
            account_id INTEGER NOT NULL, amount TEXT NOT NULL CHECK(
                (length(amount) BETWEEN 1 AND 24 AND amount NOT GLOB '*[^0-9]*' AND substr(amount,1,1)!='0')
                OR (length(amount) BETWEEN 2 AND 25 AND substr(amount,1,1)='-' AND substr(amount,2) NOT GLOB '*[^0-9]*'
                    AND substr(amount,2,1)!='0')),
            PRIMARY KEY(entry_id,line),
            FOREIGN KEY(entry_id,branch_id) REFERENCES journal_entries(id,branch_id),
            FOREIGN KEY(account_id,branch_id) REFERENCES ledger_accounts(id,branch_id)) WITHOUT ROWID""",
        """CREATE TABLE journal_postings(entry_id INTEGER PRIMARY KEY REFERENCES journal_entries(id))""",
        """CREATE VIEW journal_amount_parts AS
            SELECT entry_id,
                CASE WHEN substr(amount,1,1)='-' THEN -1 ELSE 1 END *
                    cast(substr(ltrim(amount,'-'),-12) AS INTEGER) low,
                CASE WHEN substr(amount,1,1)='-' THEN -1 ELSE 1 END *
                    cast(substr(ltrim(amount,'-'),1,max(0,length(ltrim(amount,'-'))-12)) AS INTEGER) high
            FROM journal_lines""",
        """CREATE TRIGGER journal_post_validate BEFORE INSERT ON journal_postings
            WHEN NOT EXISTS(SELECT 1 FROM journal_amount_parts WHERE entry_id=NEW.entry_id
                GROUP BY entry_id HAVING count(*)>=2 AND sum(low)%1000000000000=0 AND sum(high)=-sum(low)/1000000000000)
            BEGIN SELECT raise(ABORT,'Journal entry must balance'); END""",
        """CREATE TRIGGER journal_line_after_post BEFORE INSERT ON journal_lines
            WHEN EXISTS(SELECT 1 FROM journal_postings WHERE entry_id=NEW.entry_id)
            BEGIN SELECT raise(ABORT,'Posted journal cannot change'); END""",
        "CREATE INDEX journal_branch_date ON journal_entries(branch_id,business_date,id)",
        "CREATE INDEX journal_line_account ON journal_lines(account_id,entry_id)",
        """CREATE VIEW general_ledger AS SELECT e.id entry_id,e.branch_id,e.reference_type,e.reference_id,
            e.business_date,e.description,e.actor_id,l.line,l.account_id,a.code,a.category,l.amount
            FROM journal_postings p JOIN journal_entries e ON e.id=p.entry_id
            JOIN journal_lines l ON l.entry_id=e.id JOIN ledger_accounts a ON a.id=l.account_id""",
    )
    for statement in statements:
        db.exec_driver_sql(statement)
    for table,predicate in (
        ("partial_purchase_receipts","purchase_id=NEW.purchase_id OR (NEW.final=1 AND final=1 AND original_draft_id=NEW.original_draft_id)"),
        ("ledger_accounts","id=NEW.id OR (branch_id=NEW.branch_id AND code=NEW.code)"),
        ("journal_entries","id=NEW.id OR (branch_id=NEW.branch_id AND reference_type=NEW.reference_type AND reference_id=NEW.reference_id)"),
        ("journal_lines","entry_id=NEW.entry_id AND line=NEW.line"),
        ("journal_postings","entry_id=NEW.entry_id"),
    ):
        for verb in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_{verb.lower()} BEFORE {verb} ON {table}
                BEGIN SELECT raise(ABORT,'Financial history is immutable'); END""")
        # Account creation checks existence before inserting. Other unique conflicts preserve the original posting.
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {predicate})
            BEGIN SELECT raise(ABORT,'Financial history cannot be replaced'); END""")
    from accounting import initialize_ledger
    initialize_ledger(db)
    if db.exec_driver_sql("PRAGMA integrity_check").all()!=[("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Accounting migration integrity check failed")
    db.exec_driver_sql("PRAGMA user_version=13")
