"""Employment and payroll history."""
def migrate_version_17(db):
    for statement in (
        """CREATE TABLE employment_profiles(id INTEGER PRIMARY KEY,login_id INTEGER UNIQUE REFERENCES employees(id),
         name TEXT NOT NULL,phone TEXT,joined TEXT NOT NULL,emergency TEXT,notes TEXT)""",
        """CREATE TABLE employment_terms(id INTEGER PRIMARY KEY,profile_id INTEGER NOT NULL REFERENCES employment_profiles(id),
         branch_id INTEGER NOT NULL REFERENCES branches(id),effective TEXT NOT NULL,designation TEXT NOT NULL,
         status TEXT NOT NULL,kind TEXT NOT NULL,rate INTEGER NOT NULL CHECK(rate>0),preference TEXT NOT NULL,
         scheduled_minutes INTEGER NOT NULL CHECK(scheduled_minutes>0),overtime_percent INTEGER NOT NULL CHECK(overtime_percent>=0),
         paid_weekly_holiday INTEGER NOT NULL CHECK(paid_weekly_holiday IN (0,1)),
         actor_id INTEGER NOT NULL REFERENCES employees(id),UNIQUE(profile_id,effective))""",
        """CREATE TABLE attendance_days(id INTEGER PRIMARY KEY,profile_id INTEGER NOT NULL REFERENCES employment_profiles(id),
         branch_id INTEGER NOT NULL REFERENCES branches(id),day TEXT NOT NULL,UNIQUE(profile_id,day))""",
        """CREATE TABLE attendance_events(id INTEGER PRIMARY KEY,day_id INTEGER NOT NULL REFERENCES attendance_days(id),
         status TEXT NOT NULL,minutes INTEGER NOT NULL,overtime INTEGER NOT NULL,approved INTEGER NOT NULL,
         reason TEXT NOT NULL,actor_id INTEGER NOT NULL REFERENCES employees(id),created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE payroll_runs(id INTEGER PRIMARY KEY,profile_id INTEGER NOT NULL REFERENCES employment_profiles(id),
         branch_id INTEGER NOT NULL REFERENCES branches(id),start_day TEXT NOT NULL,end_day TEXT NOT NULL,
         basic INTEGER NOT NULL,overtime INTEGER NOT NULL,bonus INTEGER NOT NULL,allowance INTEGER NOT NULL,
         deductions INTEGER NOT NULL,recovery INTEGER NOT NULL,gross INTEGER NOT NULL,net INTEGER NOT NULL,
         snapshot TEXT NOT NULL CHECK(json_valid(snapshot)),replaces INTEGER REFERENCES payroll_runs(id),actor_id INTEGER NOT NULL REFERENCES employees(id),
         created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE payroll_events(id INTEGER PRIMARY KEY,run_id INTEGER NOT NULL REFERENCES payroll_runs(id),
         action TEXT NOT NULL,reason TEXT NOT NULL,actor_id INTEGER NOT NULL REFERENCES employees(id),
         created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,UNIQUE(run_id,action))""",
        """CREATE TABLE payroll_disbursements(id INTEGER PRIMARY KEY,profile_id INTEGER NOT NULL REFERENCES employment_profiles(id),
         run_id INTEGER REFERENCES payroll_runs(id),branch_id INTEGER NOT NULL REFERENCES branches(id),
         account_id INTEGER NOT NULL REFERENCES receiving_accounts(id),amount INTEGER NOT NULL CHECK(amount>0),
         reference TEXT,actor_id INTEGER NOT NULL REFERENCES employees(id),created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
         status TEXT NOT NULL,UNIQUE(account_id,reference))""",
        """CREATE TABLE payroll_payment_decisions(payment_id INTEGER PRIMARY KEY REFERENCES payroll_disbursements(id),
         status TEXT NOT NULL,reason TEXT NOT NULL,actor_id INTEGER NOT NULL REFERENCES employees(id),
         created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
    ):
        db.exec_driver_sql(statement)
    predicates = {
        "employment_terms":"id=NEW.id OR (profile_id=NEW.profile_id AND effective=NEW.effective)",
        "attendance_days":"id=NEW.id OR (profile_id=NEW.profile_id AND day=NEW.day)",
        "attendance_events":"id=NEW.id","payroll_runs":"id=NEW.id",
        "payroll_events":"id=NEW.id OR (run_id=NEW.run_id AND action=NEW.action)",
        "payroll_disbursements":"id=NEW.id OR (account_id=NEW.account_id AND reference=NEW.reference)",
        "payroll_payment_decisions":"payment_id=NEW.payment_id",
    }
    for table, predicate in predicates.items():
        for verb in ("UPDATE","DELETE"):
            db.exec_driver_sql(f"""CREATE TRIGGER {table}_immutable_{verb.lower()} BEFORE {verb} ON {table}
                BEGIN SELECT raise(ABORT,'Employment history is append-only'); END""")
        db.exec_driver_sql(f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {predicate})
            BEGIN SELECT raise(ABORT,'Employment history cannot be replaced'); END""")
    from accounting import account
    for branch, in db.exec_driver_sql("SELECT id FROM branches").all():
        for code in ("EMPLOYEE_ADVANCES","PAYROLL_DEDUCTIONS"):
            account(db,branch,code)
    if db.exec_driver_sql("PRAGMA integrity_check").all()!=[("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Payroll migration failed integrity check")
    db.exec_driver_sql("PRAGMA user_version=17")
