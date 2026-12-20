"""Expense register schema and configurable category defaults."""

DEFAULTS = (
    ("Employee meals","ملازمین کا کھانا","EXP_MEALS"), ("Tea and refreshments","چائے اور تواضع","EXP_MEALS"),
    ("Electricity","بجلی","EXP_ELECTRICITY"), ("Water","پانی","EXP_WATER"), ("Shop rent","دکان کا کرایہ","EXP_RENT"),
    ("Transport and delivery","آمدورفت اور ترسیل","EXP_TRANSPORT"),
    ("Machinery maintenance","مشینری کی دیکھ بھال","EXP_MAINTENANCE"),
    ("Equipment repairs","آلات کی مرمت","EXP_MAINTENANCE"), ("Packaging materials","پیکنگ کا سامان","EXP_PACKAGING"),
    ("Cleaning supplies","صفائی کا سامان","EXP_MISC"), ("Internet and telephone","انٹرنیٹ اور ٹیلیفون","EXP_TELECOM"),
    ("Stationery","دفتری سامان","EXP_MISC"), ("Miscellaneous expenses","متفرق اخراجات","EXP_MISC"),
)


def migrate_version_16(db):
    for statement in (
        """CREATE TABLE expense_categories(id INTEGER PRIMARY KEY,name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            urdu TEXT NOT NULL,account_code TEXT NOT NULL,active INTEGER NOT NULL CHECK(active IN(0,1)))""",
        """CREATE TABLE expense_policies(employee_id INTEGER REFERENCES employees(id),branch_id INTEGER REFERENCES branches(id),
            limit_amount INTEGER,require_approval INTEGER NOT NULL,require_receipt INTEGER NOT NULL,
            PRIMARY KEY(employee_id,branch_id)) WITHOUT ROWID""",
        """CREATE TABLE expenses(id INTEGER PRIMARY KEY,branch_id INTEGER NOT NULL REFERENCES branches(id),
            category_id INTEGER NOT NULL REFERENCES expense_categories(id),category_name TEXT NOT NULL,category_urdu TEXT NOT NULL,
            account_code TEXT NOT NULL,amount INTEGER NOT NULL CHECK(typeof(amount)='integer' AND amount>0),
            account_id INTEGER NOT NULL REFERENCES receiving_accounts(id),method TEXT NOT NULL,
            description TEXT NOT NULL,notes TEXT,reference TEXT,actor_id INTEGER NOT NULL REFERENCES employees(id),
            employee_name TEXT NOT NULL,initial_approval TEXT NOT NULL,initial_payment TEXT NOT NULL,
            classification TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE expense_payment_references(account_id INTEGER REFERENCES receiving_accounts(id),
            reference_key TEXT NOT NULL,expense_id INTEGER NOT NULL REFERENCES expenses(id),
            PRIMARY KEY(account_id,reference_key)) WITHOUT ROWID""",
        """CREATE TABLE expense_receipts(expense_id INTEGER PRIMARY KEY REFERENCES expenses(id),mime TEXT NOT NULL,body BLOB NOT NULL
            CHECK(length(body) BETWEEN 1 AND 4194304))""",
        """CREATE TABLE expense_events(id INTEGER PRIMARY KEY,expense_id INTEGER NOT NULL REFERENCES expenses(id),
            actor_id INTEGER NOT NULL REFERENCES employees(id),action TEXT NOT NULL,reason TEXT NOT NULL,
            reference TEXT,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        "CREATE INDEX expense_branch_idx ON expenses(branch_id,id)",
        "CREATE INDEX expense_events_idx ON expense_events(expense_id,id)",
        "CREATE UNIQUE INDEX expense_one_correction ON expense_events(expense_id) WHERE action='CORRECT'",
    ):
        db.exec_driver_sql(statement)
    for table in ("expenses","expense_receipts","expense_events"):
        key = "expense_id" if table=="expense_receipts" else "id"
        for verb in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_{verb.lower()} BEFORE {verb} ON {table}
                BEGIN SELECT raise(ABORT,'Expense history is append-only'); END""")
        condition = f"{key}=NEW.{key}"
        if table=="expense_events":
            condition += " OR (expense_id=NEW.expense_id AND action='CORRECT' AND NEW.action='CORRECT')"
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {condition})
            BEGIN SELECT raise(ABORT,'Expense history is append-only'); END""")
    for name, urdu, code in DEFAULTS:
        db.exec_driver_sql("INSERT INTO expense_categories(name,urdu,account_code,active) VALUES (?,?,?,1)",(name,urdu,code))
    for verb in ("UPDATE","DELETE"):
        db.exec_driver_sql(f"""CREATE TRIGGER expense_references_no_{verb.lower()} BEFORE {verb} ON expense_payment_references
            BEGIN SELECT raise(ABORT,'Expense references are immutable'); END""")
    db.exec_driver_sql("""CREATE TRIGGER expense_references_no_replace BEFORE INSERT ON expense_payment_references
        WHEN EXISTS(SELECT 1 FROM expense_payment_references WHERE account_id=NEW.account_id AND reference_key=NEW.reference_key)
        BEGIN SELECT raise(ABORT,'Expense references are immutable'); END""")
    from accounting import account
    for branch, in db.exec_driver_sql("SELECT id FROM branches").all():
        for code in ("EXP_WATER","EXPENSE_PAYABLE","EXPENSE_REVIEW","CAPITAL_ASSETS"):
            account(db,branch,code)
    if db.exec_driver_sql("PRAGMA integrity_check").all()!=[("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Expense migration integrity check failed")
    db.exec_driver_sql("PRAGMA user_version=16")
