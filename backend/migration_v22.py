"""Branch transport progress and transaction grouping. Existing events stay immutable."""


def migrate_version_22(db):
    for statement in (
        """CREATE TABLE sync_capture_context(singleton INTEGER PRIMARY KEY CHECK(singleton=1),group_id TEXT NOT NULL)""",
        """CREATE TABLE sync_event_groups(sequence INTEGER PRIMARY KEY REFERENCES sync_outbox(sequence),group_id TEXT NOT NULL)""",
        "CREATE INDEX sync_event_group_sequence ON sync_event_groups(group_id,sequence)",
        """CREATE TRIGGER sync_assign_group AFTER INSERT ON sync_outbox BEGIN
            INSERT INTO sync_event_groups VALUES(NEW.sequence,coalesce((SELECT group_id FROM sync_capture_context),NEW.event_id)); END""",
        """CREATE TABLE sync_transport_state(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            bootstrap_id TEXT, bootstrap_at TEXT, cursor INTEGER NOT NULL DEFAULT 0, last_contact TEXT, online INTEGER NOT NULL DEFAULT 0,
            retry_at TEXT, failures INTEGER NOT NULL DEFAULT 0, error TEXT)""",
        "INSERT INTO sync_transport_state(singleton) VALUES(1)",
        "CREATE TABLE sync_retry_approvals(id INTEGER PRIMARY KEY)",
        """CREATE TABLE sync_catalogue_results(cursor INTEGER PRIMARY KEY, product_id TEXT NOT NULL, version INTEGER NOT NULL,
            result TEXT NOT NULL CHECK(result IN ('APPLIED','CONFLICT')), reason TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
    ):
        db.exec_driver_sql(statement)
    if db.exec_driver_sql('PRAGMA foreign_key_check').all() or db.exec_driver_sql('PRAGMA integrity_check').all()!= [('ok',)]:
        raise ValueError('Transport migration integrity check failed')
    db.exec_driver_sql('PRAGMA user_version=22')
