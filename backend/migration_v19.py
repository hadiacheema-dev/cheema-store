"""Append-only production and customer custody records."""
def migrate_version_19(db):
    for ddl in (
        """CREATE TABLE chakki_recipes(id INTEGER PRIMARY KEY,branch_id INTEGER NOT NULL REFERENCES branches(id),
            name TEXT NOT NULL, specification TEXT NOT NULL CHECK(json_valid(specification)),
            actor_id INTEGER NOT NULL REFERENCES employees(id),created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE chakki_batches(id INTEGER PRIMARY KEY,branch_id INTEGER NOT NULL REFERENCES branches(id),
            recipe_id INTEGER NOT NULL REFERENCES chakki_recipes(id), actor_id INTEGER NOT NULL REFERENCES employees(id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, note TEXT NOT NULL)""",
        """CREATE TABLE chakki_batch_events(id INTEGER PRIMARY KEY,batch_id INTEGER NOT NULL REFERENCES chakki_batches(id),
            action TEXT NOT NULL CHECK(action IN ('START','MEASURE','COMPLETE','CORRECT')), actor_id INTEGER NOT NULL REFERENCES employees(id),
            data TEXT NOT NULL CHECK(json_valid(data)), reason TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(batch_id,action))""",
        """CREATE TABLE grinding_orders(id INTEGER PRIMARY KEY,branch_id INTEGER NOT NULL REFERENCES branches(id),
            sale_id INTEGER NOT NULL UNIQUE REFERENCES sales(id), actor_id INTEGER NOT NULL REFERENCES employees(id),
            customer TEXT,phone TEXT,grain TEXT NOT NULL,input INTEGER NOT NULL CHECK(input>0), expected TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE grinding_events(id INTEGER PRIMARY KEY,order_id INTEGER NOT NULL REFERENCES grinding_orders(id),
            action TEXT NOT NULL CHECK(action IN ('PROCESSING','READY','COLLECTED','CANCELLED')),
            actor_id INTEGER NOT NULL REFERENCES employees(id), output INTEGER,returned INTEGER,reason TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(order_id,action))""",
        """CREATE TABLE chakki_cost_allocations(id INTEGER PRIMARY KEY,entry_id INTEGER NOT NULL REFERENCES journal_entries(id),
            code TEXT NOT NULL, amount INTEGER NOT NULL CHECK(amount>0), batch_id INTEGER REFERENCES chakki_batches(id),
            order_id INTEGER REFERENCES grinding_orders(id),CHECK((batch_id IS NULL)<>(order_id IS NULL)))""",
        "CREATE INDEX chakki_allocations_source ON chakki_cost_allocations(entry_id,code)",
        "CREATE INDEX chakki_batches_branch ON chakki_batches(branch_id,id)",
        "CREATE INDEX grinding_orders_branch ON grinding_orders(branch_id,id)",
    ):
        db.exec_driver_sql(ddl)
    for table,key in (
        ("chakki_recipes","id=NEW.id"),("chakki_batches","id=NEW.id"),
        ("chakki_batch_events","id=NEW.id OR (batch_id=NEW.batch_id AND action=NEW.action)"),
        ("grinding_orders","id=NEW.id OR sale_id=NEW.sale_id"),
        ("grinding_events","id=NEW.id OR (order_id=NEW.order_id AND action=NEW.action)"),
        ("chakki_cost_allocations","id=NEW.id"),
    ):
        for verb in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_{verb.lower()} BEFORE {verb} ON {table}
                BEGIN SELECT raise(ABORT,'Chakki history is append-only'); END""")
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {key})
            BEGIN SELECT raise(ABORT,'Chakki history is append-only'); END""")
    from accounting import account
    for branch, in db.exec_driver_sql("SELECT id FROM branches").all():
        for code in ("CHAKKI_WIP","CHAKKI_ABNORMAL_LOSS","GRINDING_DIRECT"):
            account(db,branch,code)
    if db.exec_driver_sql("PRAGMA integrity_check").all()!=[("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Chakki migration failed integrity check")
    db.exec_driver_sql("PRAGMA user_version=19")
