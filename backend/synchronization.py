"""Read-only synchronization status and local installation provisioning."""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, Request, Response

from auth import account_branches, authorize
from api_errors import ApiError
from database import SCHEMA_VERSION, make_engine
import sync_worker


def bind_installation(path: Path, branch_code: str):
    if not path.is_file():
        raise ValueError('Choose an existing database.')
    engine = make_engine(path.resolve())
    try:
        with engine.begin() as db:
            db.exec_driver_sql('BEGIN IMMEDIATE')
            if db.exec_driver_sql('PRAGMA user_version').scalar_one() != SCHEMA_VERSION:
                raise ValueError('Upgrade the selected database first.')
            target = db.exec_driver_sql('''SELECT b.id,s.global_id FROM branches b JOIN sync_branches s ON s.local_id=b.id
                WHERE b.branch_code=? AND b.is_active=1''', (branch_code,)).first()
            if target is None:
                raise ValueError('Choose an active branch registered in this database.')
            current = db.exec_driver_sql('SELECT branch_id FROM sync_installation WHERE singleton=1').scalar_one()
            if current == target.id:
                return False
            if current is not None:
                raise ValueError('This installation is already bound to a branch.')
            if db.exec_driver_sql('SELECT 1 FROM sync_outbox WHERE branch_id!=? LIMIT 1',(target.global_id,)).first():
                raise ValueError('This database has captured events for other branches. Keep it as a shared installation.')
            db.exec_driver_sql('UPDATE sync_installation SET branch_id=? WHERE singleton=1',(target.id,))
            return True
    finally:
        engine.dispose()


def register_synchronization(app, require_schema, current_employee):
    def owner(db):
        actor = authorize(db, 'financial_reports')
        if actor['role'] != 'OWNER':
            raise ApiError(403, 'Permission denied', 'permission_denied', 'Synchronization requires an owner account.')
        return actor

    @app.get('/synchronization/status')
    def sync_status(response: Response, _employee=Depends(current_employee), db=Depends(require_schema)):
        actor = owner(db)
        conn = db.connection()
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql('BEGIN')
        installation = conn.exec_driver_sql('''SELECT installation_id,device_id,branch_id,demo,created_at
            FROM sync_installation WHERE singleton=1''').mappings().one()
        branches = []
        state = dict(conn.exec_driver_sql('SELECT * FROM sync_transport_state').mappings().one())
        for branch in account_branches(conn,actor['id']):
            identity = conn.exec_driver_sql('SELECT global_id FROM sync_branches WHERE local_id=?',(branch['id'],)).scalar_one()
            counts = dict.fromkeys(('PENDING','FAILED','CONFLICT','ACKNOWLEDGED'),0)
            last = None
            for delivery_status, count, timestamp in conn.exec_driver_sql('''SELECT d.status,count(*),max(d.acknowledged_at)
                FROM sync_outbox o JOIN sync_delivery d ON d.sequence=o.sequence
                WHERE o.branch_id=? GROUP BY d.status''',(identity,)):
                counts[delivery_status] = count
                if delivery_status == 'ACKNOWLEDGED':
                    last = timestamp
            oldest = conn.exec_driver_sql('''SELECT min(o.created_at) FROM sync_outbox o JOIN sync_delivery d USING(sequence)
                WHERE o.branch_id=? AND d.status!='ACKNOWLEDGED' ''',(identity,)).scalar_one()
            issues = [dict(item) for item in conn.exec_driver_sql('''SELECT o.event_id,o.entity_id,d.status,d.last_error,d.retry_count
                FROM sync_outbox o JOIN sync_delivery d USING(sequence) WHERE o.branch_id=? AND d.status IN ('CONFLICT','FAILED')
                ORDER BY o.sequence LIMIT 50''',(identity,)).mappings()]
            branches.append({'name':branch['name'],'code':branch['branch_code'],'global_id':identity,
                             'events':counts,'last_successful_sync':last or (state['bootstrap_at'] if branch['id']==installation['branch_id'] else None),
                             'oldest_unsynchronized':oldest,'issues':issues})
        if not branches:
            raise ApiError(403, 'Permission denied', 'branch_unavailable', 'No active branch is assigned to your account.')
        response.headers['Cache-Control'] = 'private, no-store'
        active = sync_worker.runtime is not None
        recent = state['last_contact'] and datetime.fromisoformat(state['last_contact']) >= datetime.now(timezone.utc)-timedelta(seconds=90)
        return {'installation_id':installation['installation_id'],'device_id':installation['device_id'],
                'branch_bound':installation['branch_id'] is not None,'demo':bool(installation['demo']),
                'local_database':'AVAILABLE','schema_version':SCHEMA_VERSION,
                'transport':('ONLINE' if state['online'] and recent else 'OFFLINE') if active else 'NOT_CONFIGURED',
                'bootstrap':'COMPLETE' if state['bootstrap_id'] else 'REQUIRED','retry_at':state['retry_at'],
                'last_error':state['error'],'branches':branches}

    @app.post('/synchronization/run')
    @app.post('/synchronization/retry')
    def request_sync(request: Request, _employee=Depends(current_employee), db=Depends(require_schema)):
        actor = owner(db)
        if not sync_worker.runtime:
            raise ApiError(409,'Transport unavailable','sync_not_configured','Configure synchronization on the branch server first.')
        conn=db.connection()
        branch=conn.exec_driver_sql('SELECT branch_id FROM sync_installation').scalar_one()
        if branch not in {item['id'] for item in account_branches(conn,actor['id'])}:
            raise ApiError(403,'Permission denied','permission_denied','This branch is outside your assigned scope.')
        if request.url.path.endswith('/retry'):
            conn.exec_driver_sql("""UPDATE sync_delivery SET status='PENDING',last_error=NULL WHERE status='FAILED'
                AND sequence IN (SELECT o.sequence FROM sync_outbox o JOIN sync_branches b ON b.global_id=o.branch_id WHERE b.local_id=?)""",(branch,))
        db.commit()
        sync_worker.runtime.signal.set()
        return {'scheduled':True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Bind an existing local installation to its authoritative branch.')
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--branch', choices=('PF','PWD','GT'), required=True)
    args = parser.parse_args()
    try:
        changed = bind_installation(args.database,args.branch)
    except ValueError as error:
        parser.exit(1,f'{error}\n')
    print(f'Installation bound to {args.branch}.' if changed else f'Installation is already bound to {args.branch}.')
