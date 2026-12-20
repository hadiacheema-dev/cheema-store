"""Branch snapshot preparation, authenticated client and background delivery."""
import argparse
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from getpass import getpass
import json
from os import environ
from pathlib import Path
from random import uniform
import re
import sqlite3
import ssl
from threading import Event, Lock, Thread
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

from accounting import pk_date
from backup_manager import BackupError, BackupManager, recovery_required
from central_sync import utc
from database import SCHEMA_VERSION, make_engine
from financial_reports import BranchReport
from inventory_costing import rounded_ratio
from migration_v21 import CAPTURES, JOURNAL_SOURCES, branch_expression, identity_lookup, payload_expression
from sync_protocol import ANCHORS, MAX_BODY, PROTOCOL, Catalogue, Snapshot, canonical, check_url, fingerprint


class SyncError(Exception):
    def __init__(self, code, status=None):
        self.code=code
        self.status=status
        super().__init__(code)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class Transport:
    def __init__(self, url, token, device_id, timeout=8):
        self.url=check_url(url)
        self.token=token
        self.device_id=device_id
        self.timeout=timeout
        self.lease=None
        self.opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=ssl.create_default_context()))

    def request(self,path,data=None,method=None):
        headers={'Authorization':'Bearer '+self.token,'X-Sync-Device':self.device_id,'X-Sync-Protocol':PROTOCOL}
        if self.lease:
            headers['X-Sync-Lease']=self.lease
        raw=None if data is None else canonical(data)
        if raw is not None:
            if len(raw)>MAX_BODY:
                raise SyncError('REQUEST_TOO_LARGE',413)
            headers['Content-Type']='application/json'
        try:
            with self.opener.open(Request(self.url+path,data=raw,headers=headers,method=method),timeout=self.timeout) as response:
                result=response.read(MAX_BODY+1)
                if len(result)>MAX_BODY:
                    raise SyncError('INVALID_SERVER_RESPONSE')
                return json.loads(result)
        except HTTPError as error:
            with error:
                try:
                    code=json.loads(error.read(2048)).get('detail')
                except (ValueError,AttributeError):
                    code=None
                safe=code if isinstance(code,str) and re.fullmatch(r'[A-Z_]{1,60}',code) else 'SERVER_REJECTED_REQUEST'
                raise SyncError(safe,error.code) from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise SyncError('CONNECTION_UNAVAILABLE') from None

    def claim(self):
        result=self.request('/lease',method='POST')
        self.lease=result['lease']

    def release(self):
        if self.lease:
            try:
                self.request('/lease',method='DELETE')
            except SyncError:
                pass
            self.lease=None


@contextmanager
def local_db(path, *, write=False):
    uri=Path(path).resolve().as_uri()+('?mode=rw' if write else '?mode=ro')
    with closing(sqlite3.connect(uri,uri=True,timeout=5)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        with db:
            yield db


def local_identity(db):
    if db.execute('PRAGMA user_version').fetchone()[0]!=SCHEMA_VERSION:
        raise SyncError('BRANCH_SCHEMA_UNSUPPORTED')
    row=db.execute('''SELECT i.installation_id,i.device_id,i.demo,i.branch_id,b.branch_code,s.global_id FROM sync_installation i
        LEFT JOIN branches b ON b.id=i.branch_id LEFT JOIN sync_branches s ON s.local_id=b.id''').fetchone()
    if not row or row['branch_id'] is None:
        raise SyncError('BRANCH_BINDING_REQUIRED')
    return {'installation_id':row['installation_id'],'device_id':row['device_id'],'branch':row['branch_code'],
            'environment':'demo' if row['demo'] else 'original'},row['branch_id'],row['global_id']


def wire_event(row):
    keys=('event_id','event_type','entity_id','revision','branch_id','installation_id','device_id','schema_version','created_at','sequence')
    return {**{key:row[key] for key in keys},'dependencies':json.loads(row['dependencies']),'payload':json.loads(row['payload'])}


def source_controls(connection, branch):
    today=pk_date()
    report=BranchReport(connection,{'id':branch,'name':str(branch)},'0001-01-01',today,today,'dashboard')
    report.statements()
    report.supplier_obligations()
    report.inventory('dashboard')
    receivables=connection.exec_driver_sql('SELECT amount FROM credit_entries WHERE branch_id=?',(branch,))
    due=connection.exec_driver_sql('''SELECT r.net FROM payroll_runs r WHERE r.branch_id=? AND (SELECT action FROM payroll_events e
        WHERE e.run_id=r.id ORDER BY e.id DESC LIMIT 1)='APPROVE' ''',(branch,))
    paid=connection.exec_driver_sql('''SELECT d.amount FROM payroll_disbursements d LEFT JOIN payroll_payment_decisions p ON p.payment_id=d.id
        WHERE d.branch_id=? AND d.run_id IS NOT NULL AND coalesce(p.status,d.status)='CONFIRMED' ''',(branch,))
    return {'inventory':str(report.totals['inventory_expected']),'suppliers':str(-report.totals['supplier_expected']),
            'receivables':str(sum(row[0] for row in receivables)),'payroll':str(sum(row[0] for row in paid)-sum(row[0] for row in due))}


class ReadConnection:
    """Small adapter for reporting SQL on the same SQLite snapshot as the outbox."""
    def __init__(self, db):
        self.db=db

    def exec_driver_sql(self, statement, args=()):
        return ReadResult(self.db.execute(statement,args))


class ReadResult:
    def __init__(self,cursor):
        self.cursor=cursor

    def __iter__(self):
        return iter(self.cursor)

    def all(self):
        return [AttributeRow(dict(row)) for row in self.cursor]

    def mappings(self):
        return self

    def first(self):
        return self.cursor.fetchone()

    def one(self):
        return self.cursor.fetchone()

    def scalar_one(self):
        return self.cursor.fetchone()[0]


class AttributeRow(dict):
    __getattr__ = dict.__getitem__


def owner_status_report(path):
    """Build bounded, allowlisted telemetry from one read-only local database snapshot."""
    from owner_dashboard import closing_at
    from owner_operations import owner_operations

    today = pk_date()
    start = (date.fromisoformat(today) - timedelta(days=30)).isoformat()
    with local_db(path) as db:
        identity, branch_id, _ = local_identity(db)
        first_day, last_day = db.execute(
            "SELECT min(business_date),max(business_date) FROM general_ledger WHERE branch_id=?", (branch_id,)
        ).fetchone()
        last_sequence = db.execute("SELECT coalesce(max(sequence),0) FROM sync_outbox").fetchone()[0]
        pending_events = db.execute("SELECT count(*) FROM sync_delivery WHERE status!='ACKNOWLEDGED'").fetchone()[0]
        failed_events = db.execute("SELECT count(*) FROM sync_delivery WHERE status IN ('FAILED','CONFLICT')").fetchone()[0]
        catalogue = [{
            "product_id": row["global_id"], "name": row["name"], "category": row["category"],
            "product_type": row["product_type"], "unit": row["unit"],
        } for row in db.execute("""SELECT m.global_id,p.name,p.category,p.product_type,p.unit
            FROM products p JOIN sync_entities m ON m.entity_type='products' AND m.local_id=p.id
            ORDER BY p.id""")]
        inventory = [{
            "product_id": row["global_id"], "name": row["name"], "category": row["category"],
            "unit": row["unit"], "quantity_micro": row["stock_quantity"], "minimum_micro": row["minimum_stock"],
            "carrying_paisa": rounded_ratio(int(row["carrying"]), 1000),
        } for row in db.execute("""SELECT m.global_id,p.name,p.category,p.unit,i.stock_quantity,i.minimum_stock,c.carrying
            FROM branch_inventory i JOIN products p ON p.id=i.product_id
            JOIN inventory_costs c ON c.inventory_id=i.id
            JOIN sync_entities m ON m.entity_type='products' AND m.local_id=p.id
            WHERE i.branch_id=? AND i.archived_at IS NULL ORDER BY p.name,p.id""", (branch_id,))]
        accounts = [{
            "account_id": row["global_id"], "code": row["code"], "category": row["category"], "method": row["method"],
        } for row in db.execute("""SELECT m.global_id,a.code,a.category,r.method
            FROM ledger_accounts a JOIN sync_entities m ON m.entity_type='ledger_accounts' AND m.local_id=a.id
            LEFT JOIN receiving_accounts r ON a.code='FUNDS:'||r.id AND r.branch_id=a.branch_id
            WHERE a.branch_id=? ORDER BY a.code""", (branch_id,))]
        recent_stock = [{
            "date": row["business_date"], "product_id": row["global_id"], "movement_type": row["movement_type"],
            "quantity_change": row["quantity_change"], "unit": row["unit"],
        } for row in db.execute("""SELECT date(s.created_at,'+5 hours') business_date,m.global_id,s.movement_type,
                s.quantity_change,s.unit FROM stock_movements s
            JOIN sync_entities m ON m.entity_type='products' AND m.local_id=s.product_id
            WHERE s.branch_id=? ORDER BY s.id DESC LIMIT 20""", (branch_id,))]
        register_rows = closing_at(ReadConnection(db), branch_id, today, today)
        closing_states = [{
            "day": row["day"], "state": row["state"], "pending_approval": row["state"] != "APPROVED",
            "difference": row["difference"],
        } for row in db.execute("""SELECT s.day,
                coalesce((SELECT e.state FROM closing_events e WHERE e.session_id=s.id ORDER BY e.id DESC LIMIT 1),'OPEN') state,
                coalesce((SELECT c.difference FROM closing_events e JOIN closing_counts c ON c.id=e.snapshot_id
                    WHERE e.session_id=s.id ORDER BY e.id DESC LIMIT 1),'0') difference
            FROM register_sessions s JOIN receiving_accounts a ON a.id=s.account_id
            WHERE s.branch_id=? AND a.method='CASH' AND s.day>=? ORDER BY s.day DESC""",
            (branch_id, start))]
        latest_closing = closing_states[0] if closing_states else {"day": None, "state": "NOT_OPENED"}
        shortages = 0
        surpluses = 0
        for item in closing_states:
            difference = int(item["difference"])
            shortages += max(0, -difference)
            surpluses += max(0, difference)
        operational_metrics = owner_operations(ReadConnection(db), branch_id, start, today, today, register_rows)
        pending_digital_amount = db.execute("""SELECT coalesce(sum(amount),0) FROM sale_payments p
            WHERE p.branch_id=? AND p.status='PENDING_VERIFICATION' AND NOT EXISTS(
                SELECT 1 FROM payment_decisions d WHERE d.payment_id=p.id)""", (branch_id,)).fetchone()[0]
        pending_digital_amount += db.execute("""SELECT coalesce(sum(amount),0) FROM credit_receipts r
            WHERE r.branch_id=? AND r.method!='CASH' AND NOT EXISTS(
                SELECT 1 FROM credit_receipt_decisions d WHERE d.receipt_id=r.id)""", (branch_id,)).fetchone()[0]
        pending_supplier_rows = db.execute("""SELECT count(*),coalesce(sum(p.amount),0) FROM supplier_payments p
            JOIN purchases purchase ON purchase.id=p.purchase_id
            WHERE purchase.branch_id=? AND p.method!='CASH' AND NOT EXISTS(
                SELECT 1 FROM supplier_payment_decisions d WHERE d.payment_id=p.id)""", (branch_id,)).fetchone()
        operational_metrics.append({
            "section": "Attention", "metric": "Pending digital verification",
            "value": str(pending_digital_amount), "unit": "paisa",
        })
        operational_metrics.extend((
            {"section": "Attention", "metric": "Supplier payments awaiting verification",
             "value": str(pending_supplier_rows[0]), "unit": "count"},
            {"section": "Attention", "metric": "Pending supplier payment amount",
             "value": str(pending_supplier_rows[1]), "unit": "paisa"},
        ))
        try:
            backup_status = BackupManager(path).status()
            last_backup = backup_status["last_successful_backup"]
            last_failure = backup_status["last_failed_backup"]
            last_rehearsal = backup_status["latest_recovery_rehearsal"]
            backup_health = {
                "status_available": True,
                "last_successful_at": last_backup["created_at"] if last_backup else None,
                "no_successful_backup": last_backup is None,
                "overdue": backup_status["overdue"],
                "failure_after_last_success": bool(last_failure and (
                    not last_backup or last_failure["created_at"] > last_backup["created_at"])),
                "secondary_unavailable": bool(backup_status["secondary_destination"]
                                               and not backup_status["secondary_available"]),
                "insufficient_storage": backup_status["insufficient_storage"],
                "recovery_rehearsal_failed": bool(last_rehearsal and last_rehearsal["status"] == "FAILED"),
                "corrupted_backup": bool(backup_status["corrupted_backups"]),
            }
        except (BackupError, sqlite3.Error, OSError):
            backup_health = {
                "status_available": False, "last_successful_at": None, "no_successful_backup": False,
                "overdue": False, "failure_after_last_success": False, "secondary_unavailable": False,
                "insufficient_storage": False,
                "recovery_rehearsal_failed": False, "corrupted_backup": False,
            }
        return {
            "schema_version": SCHEMA_VERSION, "last_event_sequence": last_sequence,
            "first_business_date": first_day, "last_business_date": last_day,
            "pending_events": pending_events, "failed_events": failed_events,
            "inventory": inventory, "catalogue": catalogue, "accounts": accounts,
            "attention": operational_metrics,
            "daily_closing": {
                "day": latest_closing["day"], "state": latest_closing["state"],
                "unclosed_business_days": len({item["day"] for item in closing_states if item["pending_approval"]}),
                "cash_shortage_paisa": shortages, "cash_surplus_paisa": surpluses,
            },
            "recent_stock_activity": recent_stock,
            "backup_health": backup_health,
        }


def anchors_for(db, records, branch):
    ids=set()
    for record in records:
        ids.update(set(record['dependencies'].values())-{None})
        if record['event_type']=='JOURNAL_POSTED':
            ids.update(line['account_id'] for line in record['payload']['lines'])
    result=[]
    for identifier in sorted(ids):
        row=db.execute('SELECT entity_type FROM sync_entities WHERE global_id=? AND (branch_id=? OR branch_id IS NULL)',(identifier,branch)).fetchone()
        if row and row['entity_type'] in ANCHORS:
            result.append({'entity_id':identifier,'kind':row['entity_type']})
    return result


def historical_records(db,branch):
    records=[]
    for spec in CAPTURES:
        if not spec.event:
            continue
        pairs=','.join(f"'{col}',{identity_lookup(kind,f's.{col}')}" for col,kind in spec.links)
        if spec.table=='journal_postings':
            kinds=' '.join(f"WHEN '{kind}' THEN '{table}'" for kind,table in JOURNAL_SOURCES.items())
            pairs=f"""'source_id',(SELECT m.global_id FROM journal_entries j JOIN sync_entities m
                ON m.entity_type=(CASE j.reference_type {kinds} END) AND m.branch_id=j.branch_id
                AND cast(m.local_id AS text)=j.reference_id WHERE j.id=s.entry_id)"""
        filter_audit=" AND s.action NOT GLOB 'EMPLOYEE_*' AND s.action NOT GLOB '*LOGIN*' AND s.action NOT GLOB '*PASSWORD*' AND s.action NOT GLOB '*SESSION*'" if spec.table=='employee_activity' else ''
        payload_sql=payload_expression(spec).replace('NEW.','s.')
        for row in db.execute(f'''SELECT m.global_id, json_object({pairs}), {payload_sql} FROM {spec.table} s
            JOIN sync_entities m ON m.entity_type=? AND m.local_id=s.{spec.key} WHERE m.branch_id=?{filter_audit}
            ORDER BY m.local_id''',(spec.table,branch)):
            records.append({'entity_id':row[0],'event_type':spec.event,'dependencies':json.loads(row[1]),'payload':json.loads(row[2])})
    records.extend({'entity_id':row['event_key'],'event_type':'BRANCH_TRANSFER','dependencies':{},'payload':json.loads(row['payload'])}
                   for row in db.execute("SELECT event_key,payload FROM transfer_events WHERE origin='LOCAL' AND branch_id=? ORDER BY id",(branch,)))
    return records


def prepare_snapshot(path):
    with local_db(path) as db:
        identity,branch,global_id=local_identity(db)
        if [tuple(row) for row in db.execute('PRAGMA quick_check')]!=[('ok',)] or db.execute('PRAGMA foreign_key_check').fetchone():
            raise SyncError('LOCAL_INTEGRITY_CHECK_FAILED')
        watermark=db.execute('SELECT coalesce(max(sequence),0) FROM sync_outbox').fetchone()[0]
        events=[wire_event(row) for row in db.execute('SELECT * FROM sync_outbox WHERE branch_id=? AND sequence<=? ORDER BY sequence',(global_id,watermark))]
        records=historical_records(db,branch)
        anchors={anchor['entity_id']:anchor for anchor in anchors_for(db,[*records,*events],branch)}
        for row in db.execute("SELECT global_id FROM sync_entities WHERE entity_type='products' ORDER BY global_id"):
            anchors.setdefault(row[0],{'entity_id':row[0],'kind':'products'})
        manifest={'identity':identity,'watermark':watermark,'events':events,'records':records,
                  'anchors':list(anchors.values()),'reconciliation':source_controls(ReadConnection(db),branch)}
        result={'manifest':manifest,'sha256':fingerprint(manifest)}
        Snapshot.model_validate(result)
        return result


def submit_snapshot(path,transport,snapshot):
    with local_db(path) as db:
        identity,_,global_id=local_identity(db)
        if identity!=snapshot['manifest']['identity'] or snapshot['sha256']!=fingerprint(snapshot['manifest']):
            raise SyncError('LOCAL_MANIFEST_MISMATCH')
    transport.claim()
    ack=transport.request('/bootstrap',snapshot)
    watermark=snapshot['manifest']['watermark']
    if ack.get('digest')!=snapshot['sha256'] or ack.get('watermark')!=watermark or not ack.get('committed_at'):
        raise SyncError('INVALID_BASELINE_ACKNOWLEDGMENT')
    with local_db(path,write=True) as db:
        db.execute('''UPDATE sync_delivery SET status='ACKNOWLEDGED',acknowledged_at=?,last_error=NULL
            WHERE sequence IN(SELECT sequence FROM sync_outbox WHERE branch_id=? AND sequence<=?)''',
            (ack['committed_at'],global_id,watermark))
        db.execute('UPDATE sync_transport_state SET bootstrap_id=?,bootstrap_at=?,online=1,last_contact=?,retry_at=NULL,failures=0,error=NULL WHERE singleton=1',
                   (ack['digest'],ack['committed_at'],utc()))
    return ack


def next_group(path):
    with local_db(path) as db:
        _,branch,global_id=local_identity(db)
        first=db.execute('''SELECT o.sequence,o.event_id,g.group_id,d.status FROM sync_outbox o JOIN sync_delivery d USING(sequence)
            LEFT JOIN sync_event_groups g USING(sequence) WHERE o.branch_id=? AND d.status!='ACKNOWLEDGED' ORDER BY o.sequence LIMIT 1''',(global_id,)).fetchone()
        if not first or first['status']=='CONFLICT':
            return None
        identifier=first['group_id'] or first['event_id']
        if first['group_id']:
            rows=db.execute('''SELECT o.* FROM sync_outbox o JOIN sync_event_groups g USING(sequence)
                WHERE o.branch_id=? AND g.group_id=? ORDER BY o.sequence''',(global_id,identifier)).fetchall()
        else:
            rows=db.execute('SELECT * FROM sync_outbox WHERE sequence=?',(first['sequence'],)).fetchall()
        events=[wire_event(row) for row in rows]
        group={'group_id':identifier,'events':events,'anchors':anchors_for(db,events,branch)}
        latest=db.execute('SELECT max(sequence) FROM sync_outbox WHERE branch_id=?',(global_id,)).fetchone()[0]
        controls=source_controls(ReadConnection(db),branch) if events[-1]['sequence']==latest else None
        return {'group':group,'sha256':fingerprint(group),'reconciliation':controls}


def apply_update(path, update):
    cursor=update['cursor']
    config=Catalogue.model_validate({key:value for key,value in update.items() if key!='cursor'})
    with local_db(path,write=True) as db:
        identity,_,_=local_identity(db)
        if config.branch!=identity['branch']:
            raise SyncError('CATALOGUE_SCOPE_MISMATCH')
        found=db.execute('SELECT result FROM sync_catalogue_results WHERE cursor=?',(cursor,)).fetchone()
        if found:
            return found['result']
        product=db.execute('''SELECT p.id,p.barcode FROM products p JOIN sync_entities m ON m.local_id=p.id
            WHERE m.entity_type='products' AND m.global_id=?''',(config.product_id,)).fetchone()
        version=db.execute('SELECT coalesce(max(version),0) FROM sync_catalogue_results WHERE product_id=?',(config.product_id,)).fetchone()[0]
        reason=None
        if not product or product['barcode']!=config.expected_barcode or config.version!=version+1:
            reason='LOCAL_CATALOGUE_VERSION_MISMATCH'
        else:
            try:
                db.execute('UPDATE products SET barcode=? WHERE id=?',(config.barcode,product['id']))
            except sqlite3.IntegrityError:
                reason='LOCAL_BARCODE_CONFLICT'
        result='CONFLICT' if reason else 'APPLIED'
        db.execute('INSERT INTO sync_catalogue_results(cursor,product_id,version,result,reason) VALUES(?,?,?,?,?)',
                   (cursor,config.product_id,config.version,result,reason))
        return result


class Worker:
    def __init__(self,path,transport,interval=20):
        self.path=path
        self.transport=transport
        self.interval=min(60,max(2,interval))
        self.stop=Event()
        self.signal=Event()
        self.lock=Lock()
        self.thread=None

    def start(self):
        self.thread=Thread(target=self.run,daemon=True,name='branch-sync')
        self.thread.start()

    def close(self):
        self.stop.set()
        self.signal.set()
        if self.thread:
            self.thread.join(timeout=self.transport.timeout+2)

    def run(self):
        try:
            delay=0
            with local_db(self.path) as db:
                retry=db.execute('SELECT retry_at FROM sync_transport_state').fetchone()[0]
                if retry:
                    delay=max(0,(datetime.fromisoformat(retry)-datetime.now(timezone.utc)).total_seconds())
            while not self.stop.is_set():
                self.signal.wait(delay)
                self.signal.clear()
                if not self.stop.is_set():
                    delay=self.tick()
        finally:
            self.transport.release()

    def tick(self):
        with self.lock:
            try:
                return self.cycle()
            except (SyncError,sqlite3.Error,KeyError,ValueError,TypeError) as error:
                code=error.code if isinstance(error,SyncError) else 'LOCAL_SYNC_ERROR'
                online=isinstance(error,SyncError) and error.status is not None
                try:
                    with local_db(self.path,write=True) as db:
                        failures=db.execute('SELECT failures FROM sync_transport_state').fetchone()[0]+1
                        delay=min(300,self.interval*2**min(failures,8))*uniform(.75,1.25)
                        next_try=(datetime.now(timezone.utc)+timedelta(seconds=delay)).isoformat(timespec='seconds')
                        db.execute('UPDATE sync_transport_state SET online=?,retry_at=?,failures=?,error=? WHERE singleton=1',
                                   (int(online),next_try,failures,code))
                    return delay
                except sqlite3.Error:
                    return self.interval

    def cycle(self):
        if recovery_required(self.path):
            raise SyncError('RECOVERY_REQUIRED',503)
        with local_db(self.path) as db:
            identity,_,_=local_identity(db)
            state=dict(db.execute('SELECT * FROM sync_transport_state').fetchone())
        self.transport.claim()
        central=self.transport.request('/device')
        if any(central[key]!=value for key,value in identity.items()):
            raise SyncError('CENTRAL_IDENTITY_MISMATCH',409)
        if not central['bootstrap'] or state['bootstrap_id']!=central['bootstrap']['digest']:
            raise SyncError('BASELINE_REQUIRED',409)
        with local_db(self.path) as db:
            after=db.execute('SELECT coalesce(max(id),0) FROM sync_retry_approvals').fetchone()[0]
            blocked=db.execute("SELECT 1 FROM sync_delivery WHERE status='CONFLICT' LIMIT 1").fetchone()
        if blocked:
            for approval in self.transport.request(f'/retry-approvals?after={after}'):
                with local_db(self.path,write=True) as db:
                    db.execute('INSERT OR IGNORE INTO sync_retry_approvals VALUES(?)',(approval['id'],))
                    db.execute('''UPDATE sync_delivery SET status='PENDING' WHERE status='CONFLICT' AND sequence IN (
                        SELECT o.sequence FROM sync_outbox o LEFT JOIN sync_event_groups g USING(sequence)
                        WHERE o.event_id=? OR g.group_id=(SELECT g2.group_id FROM sync_event_groups g2 JOIN sync_outbox o2 USING(sequence)
                        WHERE o2.event_id=?))''',(approval['event_id'],approval['event_id']))
        data=next_group(self.path)
        if data:
            try:
                reply=self.transport.request('/events',data)
                group=data['group']
                events=group['events']
                if reply.get('group_id')!=group['group_id'] or reply.get('acknowledged')!=[row['event_id'] for row in events] or not reply.get('committed_at'):
                    raise SyncError('INVALID_EVENT_ACKNOWLEDGMENT')
                with local_db(self.path,write=True) as db:
                    db.executemany('UPDATE sync_delivery SET status=\'ACKNOWLEDGED\',acknowledged_at=?,last_error=NULL WHERE sequence=?',
                                   [(reply['committed_at'],e['sequence']) for e in events])
            except SyncError as error:
                if error.code not in {'WRITER_LEASE_REQUIRED','BASELINE_REQUIRED','INVALID_DEVICE','RATE_LIMITED'}:
                    state_name='CONFLICT' if error.status in {403,409} else 'FAILED'
                    with local_db(self.path,write=True) as db:
                        db.executemany('UPDATE sync_delivery SET status=?,retry_count=retry_count+1,last_error=? WHERE sequence=? AND status!=\'ACKNOWLEDGED\'',
                                       [(state_name,error.code,e['sequence']) for e in data['group']['events']])
                raise
        for update in self.transport.request(f"/updates?after={state['cursor']}")['updates']:
            cursor=update['cursor']
            result=apply_update(self.path,update)
            self.transport.request(f'/updates/{cursor}/result',{'result':result})
            with local_db(self.path,write=True) as db:
                db.execute('UPDATE sync_transport_state SET cursor=max(cursor,?) WHERE singleton=1',(cursor,))
        self.receive_transfers()
        with local_db(self.path,write=True) as db:
            db.execute('UPDATE sync_transport_state SET last_contact=?,online=1,failures=0,error=NULL,retry_at=NULL WHERE singleton=1',(utc(),))
        telemetry = owner_status_report(self.path)
        if self.transport.request('/status',telemetry).get('accepted') is not True:
            raise SyncError('INVALID_STATUS_ACKNOWLEDGMENT')
        return .2 if data else self.interval

    def receive_transfers(self):
        from branch_transfers import apply_central_transfer
        from uuid import uuid4
        with local_db(self.path) as db:
            cursor=db.execute('SELECT cursor FROM transfer_cursor').fetchone()[0]
        messages=self.transport.request(f'/branch-transfers?after={cursor}')['transfers']
        if not messages:
            return
        engine=make_engine(Path(self.path))
        try:
            for message in messages:
                with engine.begin() as db:
                    db.exec_driver_sql('BEGIN IMMEDIATE')
                    db.exec_driver_sql('INSERT INTO sync_capture_context VALUES (1,?)',(uuid4().hex,))
                    db.info['sync_capture_group']=True
                    apply_central_transfer(db,message)
        finally:
            engine.dispose()


runtime=None


def launch(path):
    global runtime
    url=environ.get('UTILITY_SYNC_URL')
    token=environ.get('UTILITY_SYNC_DEVICE_TOKEN')
    if not url or not token:
        return
    try:
        with local_db(path) as db:
            identity,_,_=local_identity(db)
        transport=Transport(url,token,identity['device_id'])
        runtime=Worker(path,transport,int(environ.get('UTILITY_SYNC_INTERVAL','20')))
        runtime.start()
    except (SyncError,ValueError,sqlite3.Error):
        runtime=None


def shutdown():
    global runtime
    if runtime:
        runtime.close()
        runtime=None


def cli():
    parser=argparse.ArgumentParser(description='Prepare or submit an owner-approved branch baseline.')
    parser.add_argument('action',choices=('prepare','submit','identity'))
    parser.add_argument('--database',required=True,type=Path)
    parser.add_argument('--snapshot',type=Path)
    args=parser.parse_args()
    try:
        with local_db(args.database) as db:
            identity,_,_=local_identity(db)
        if args.action=='identity':
            print(json.dumps(identity))
            return
        if args.snapshot is None:
            parser.error('--snapshot is required for prepare and submit')
        if args.action=='prepare':
            snapshot=prepare_snapshot(args.database)
            with args.snapshot.open('xb') as output:
                output.write(canonical(snapshot))
            print(json.dumps({'sha256':snapshot['sha256'],'watermark':snapshot['manifest']['watermark']}))
        else:
            with args.snapshot.open('rb') as source:
                snapshot=Snapshot.model_validate_json(source.read(MAX_BODY+1)).model_dump()
            transport=Transport(environ['UTILITY_SYNC_URL'],environ.get('UTILITY_SYNC_DEVICE_TOKEN') or getpass('Device credential: '),identity['device_id'])
            try:
                ack=submit_snapshot(args.database,transport,snapshot)
                print(json.dumps(ack))
            finally:
                transport.release()
    except (SyncError,ValueError,KeyError,OSError,sqlite3.Error) as error:
        parser.exit(1,f'Synchronization command failed ({error.code if isinstance(error,SyncError) else type(error).__name__}).\n')


if __name__=='__main__':
    cli()
