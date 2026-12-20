"""Version 9 adds local employee accounts and append-only activity audit."""
def migrate_version_9(db):
    statements = (
        """CREATE TABLE employees (
            id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, full_name TEXT NOT NULL,
            password_hash TEXT NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
            role TEXT NOT NULL CHECK (role IN ('OWNER','BRANCH_MANAGER','CASHIER','CHAKKI_WORKER')),
            phone TEXT, active INTEGER NOT NULL CHECK (active IN (0,1)),
            grants TEXT NOT NULL DEFAULT '[]', created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME, must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0,1))
        )""",
        """CREATE TABLE employee_branches (
            employee_id INTEGER NOT NULL REFERENCES employees(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            PRIMARY KEY (employee_id,branch_id)
        )""",
        """CREATE TABLE employee_sessions (
            token_hash TEXT PRIMARY KEY NOT NULL, employee_id INTEGER NOT NULL REFERENCES employees(id),
            expires_at INTEGER NOT NULL
        )""",
        "CREATE INDEX ix_employee_sessions_actor ON employee_sessions(employee_id)",
        """CREATE TABLE employee_login_limits (
            bucket TEXT PRIMARY KEY NOT NULL, count INTEGER NOT NULL, reset_at INTEGER NOT NULL
        )""",
        """CREATE TABLE employee_activity (
            id INTEGER PRIMARY KEY, employee_id INTEGER REFERENCES employees(id),
            branch_id INTEGER REFERENCES branches(id), action TEXT NOT NULL, record TEXT,
            before_values TEXT, after_values TEXT, operation_id TEXT NOT NULL,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "CREATE INDEX ix_activity_branch ON employee_activity(branch_id,id)",
        """CREATE TRIGGER activity_no_update BEFORE UPDATE ON employee_activity
            BEGIN SELECT RAISE(ABORT,'Activity is append-only'); END""",
        """CREATE TRIGGER activity_no_delete BEFORE DELETE ON employee_activity
            BEGIN SELECT RAISE(ABORT,'Activity is append-only'); END""",
        """CREATE TRIGGER activity_no_replace BEFORE INSERT ON employee_activity
            WHEN EXISTS (SELECT 1 FROM employee_activity WHERE id=NEW.id)
            BEGIN SELECT RAISE(ABORT,'Activity is append-only'); END""",
        """CREATE TRIGGER last_owner_required BEFORE UPDATE OF role,active ON employees
            WHEN OLD.role='OWNER' AND OLD.active=1 AND (NEW.role!='OWNER' OR NEW.active!=1)
              AND NOT EXISTS (SELECT 1 FROM employees WHERE role='OWNER' AND active=1 AND id!=OLD.id)
            BEGIN SELECT RAISE(ABORT,'Keep at least one active owner'); END""",
        """CREATE TRIGGER employee_no_delete BEFORE DELETE ON employees
            BEGIN SELECT RAISE(ABORT,'Deactivate employees instead'); END""",
        """CREATE TRIGGER employee_no_replace BEFORE INSERT ON employees
            WHEN EXISTS (SELECT 1 FROM employees WHERE id=NEW.id OR username=NEW.username)
            BEGIN SELECT RAISE(ABORT,'Employee ID or username already exists'); END""",
    )
    for statement in statements:
        db.exec_driver_sql(statement)
    db.exec_driver_sql("ALTER TABLE branch_inventory ADD COLUMN opened_by INTEGER REFERENCES employees(id)")
    db.exec_driver_sql("DROP TRIGGER branch_inventory_log_opening")
    db.exec_driver_sql("""CREATE TRIGGER branch_inventory_log_opening AFTER INSERT ON branch_inventory
        WHEN (SELECT product_type FROM products WHERE id=NEW.product_id) != 'SERVICE'
        BEGIN INSERT INTO stock_movements
            (product_id, branch_id, movement_type, previous_quantity, quantity_change, resulting_quantity, unit, reason, operation_id, actor_id)
            SELECT id, NEW.branch_id, 'OPENING_STOCK', 0, NEW.stock_quantity, NEW.stock_quantity, unit,
                   'Opening stock on branch setup', 'opening:' || NEW.branch_id || ':' || NEW.product_id, NEW.opened_by
            FROM products WHERE id=NEW.product_id;
        END""")
    if db.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)] or db.exec_driver_sql("PRAGMA foreign_key_check").all():
        raise ValueError("Authentication migration integrity verification failed")
    db.exec_driver_sql("PRAGMA user_version = 9")
