"""Private central receiver. Its SQLite database contains projections, never local business tables."""
from collections import defaultdict, deque
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import ipaddress
import json
from os import environ
from pathlib import Path
import secrets
import sqlite3
from threading import Lock
from time import monotonic, time

from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError

from central_owner import owner_origins, owner_schema, register_owner_routes
from branding import ExportBranding, NAME
from request_limits import RequestBodyLimit, declared_too_large
from sync_protocol import (ANCHORS, BRANCHES, CONTROLS, MAX_BODY, PROTOCOL, Catalogue, Group, Identity,
                           Snapshot, Upload, amount, branch_identity, canonical, fingerprint, verify_controls, verify_record)
from transfer_protocol import check_transition, parse as parse_transfer, summarize as summarize_transfer


DDL = '''
CREATE TABLE IF NOT EXISTS central_meta(environment TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS devices(device_id TEXT PRIMARY KEY,branch TEXT NOT NULL,installation_id TEXT NOT NULL UNIQUE,
 token_hash TEXT NOT NULL,registered_at TEXT NOT NULL,revoked_at TEXT,last_contact TEXT,lease TEXT,lease_until INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS single_branch_writer ON devices(branch) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS baseline_approvals(branch TEXT PRIMARY KEY,digest TEXT NOT NULL,approved_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS baselines(branch TEXT PRIMARY KEY,device_id TEXT NOT NULL,digest TEXT NOT NULL,
 watermark INTEGER NOT NULL,committed_at TEXT NOT NULL,source_controls TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entities(entity_id TEXT PRIMARY KEY,branch TEXT NOT NULL,kind TEXT NOT NULL,revision INTEGER NOT NULL,
 record TEXT);
CREATE TABLE IF NOT EXISTS accepted_events(event_id TEXT PRIMARY KEY,branch TEXT NOT NULL,device_id TEXT NOT NULL,
 sequence INTEGER NOT NULL,digest TEXT NOT NULL,body TEXT NOT NULL,accepted_at TEXT NOT NULL,UNIQUE(device_id,sequence));
CREATE TABLE IF NOT EXISTS accepted_groups(group_id TEXT PRIMARY KEY,branch TEXT NOT NULL,device_id TEXT NOT NULL,
 digest TEXT NOT NULL,committed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS balances(branch TEXT NOT NULL,code TEXT NOT NULL,amount TEXT NOT NULL,PRIMARY KEY(branch,code));
CREATE TABLE IF NOT EXISTS inventory_quantities(branch TEXT NOT NULL,product_id TEXT NOT NULL,quantity INTEGER NOT NULL,
 PRIMARY KEY(branch,product_id));
CREATE TABLE IF NOT EXISTS conflicts(id INTEGER PRIMARY KEY,branch TEXT NOT NULL,event_id TEXT,entity_id TEXT,reason TEXT NOT NULL,
 incoming TEXT,central TEXT,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS resolutions(id INTEGER PRIMARY KEY,conflict_id INTEGER NOT NULL REFERENCES conflicts(id),
 result TEXT NOT NULL,note TEXT NOT NULL,created_at TEXT NOT NULL,actor TEXT NOT NULL DEFAULT 'central_owner');
CREATE TABLE IF NOT EXISTS catalogue(cursor INTEGER PRIMARY KEY AUTOINCREMENT,branch TEXT NOT NULL,product_id TEXT NOT NULL,
 version INTEGER NOT NULL,body TEXT NOT NULL,UNIQUE(branch,product_id,version));
CREATE TABLE IF NOT EXISTS barcode_claims(barcode TEXT PRIMARY KEY,product_id TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS catalogue_results(cursor INTEGER PRIMARY KEY REFERENCES catalogue(cursor), result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reconciliation(branch TEXT PRIMARY KEY,source TEXT NOT NULL,central TEXT NOT NULL,recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS central_transfer_events(cursor INTEGER PRIMARY KEY AUTOINCREMENT,event_key TEXT NOT NULL UNIQUE,
 transfer_id TEXT NOT NULL,branch TEXT NOT NULL,source TEXT NOT NULL,destination TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS central_transfer_order ON central_transfer_events(transfer_id,cursor);
'''


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')


def text(value):
    return canonical(value).decode('utf-8')


def deny(status, reason):
    raise HTTPException(status,reason)


def credential_hash(secret):
    return sha256(secret.encode()).hexdigest()


def flag(db, branch, reason, record=None, previous=None, event_id=None, entity_id=None):
    db.execute('INSERT INTO conflicts(branch,event_id,entity_id,reason,incoming,central,created_at) VALUES(?,?,?,?,?,?,?)',
               (branch,event_id,entity_id,reason,text(record) if record is not None else None,previous,utc()))


def apply_journal(db, branch, record):
    for line in record.payload['lines']:
        code = line['code']
        prior = db.execute('SELECT amount FROM balances WHERE branch=? AND code=?',(branch,code)).fetchone()
        value = (int(prior[0]) if prior else 0) + amount(line['amount'])
        db.execute('INSERT INTO balances VALUES(?,?,?) ON CONFLICT(branch,code) DO UPDATE SET amount=excluded.amount',
                   (branch,code,str(value)))


def apply_stock(db, branch, record):
    product=record.dependencies['product_id']
    payload=record.payload
    previous,change,result=(payload[key] for key in ('previous_quantity','quantity_change','resulting_quantity'))
    current=db.execute('SELECT quantity FROM inventory_quantities WHERE branch=? AND product_id=?',(branch,product)).fetchone()
    if not product or any(type(value) is not int for value in (previous,change,result)) or result<0 or previous+change!=result:
        raise ValueError('INVALID_STOCK_MOVEMENT')
    if current and current[0]!=previous:
        raise ValueError('STOCK_CHAIN_MISMATCH')
    db.execute('INSERT INTO inventory_quantities VALUES(?,?,?) ON CONFLICT(branch,product_id) DO UPDATE SET quantity=excluded.quantity',
               (branch,product,result))


def add_anchor(db, branch, anchor):
    if anchor.kind not in ANCHORS:
        raise ValueError('UNSUPPORTED_ANCHOR')
    prior = db.execute('SELECT branch,kind FROM entities WHERE entity_id=?',(anchor.entity_id,)).fetchone()
    if prior and tuple(prior)!=(branch,anchor.kind):
        raise ValueError('ANCHOR_IDENTITY_CONFLICT')
    if not prior:
        db.execute('INSERT INTO entities VALUES(?,?,?,0,NULL)',(anchor.entity_id,branch,anchor.kind))


def dependencies(db, branch, record):
    ids = set(record.dependencies.values()) - {None}
    if record.event_type == 'JOURNAL_POSTED':
        ids.update(line['account_id'] for line in record.payload['lines'])
    for entity_id in ids:
        if not db.execute('SELECT 1 FROM entities WHERE entity_id=? AND branch=?',(entity_id,branch)).fetchone():
            raise ValueError('UNRESOLVED_DEPENDENCY')


def save_projection(db, branch, record, revision):
    stored = db.execute('SELECT branch,kind,revision FROM entities WHERE entity_id=?',(record.entity_id,)).fetchone()
    if stored:
        if (stored['branch'],stored['kind']) != (branch,record.event_type) or record.event_type not in {'FUNDS_ACCOUNT','CREDIT_ACCOUNT'}:
            raise ValueError('IMMUTABLE_ENTITY_CONFLICT')
        if revision != stored['revision']+1:
            raise ValueError('ENTITY_REVISION_CONFLICT')
        db.execute('UPDATE entities SET revision=?,record=? WHERE entity_id=?',(revision,text(record.model_dump()),record.entity_id))
    else:
        if revision != 1:
            raise ValueError('MISSING_ENTITY_REVISION')
        db.execute('INSERT INTO entities VALUES(?,?,?,?,?)',(record.entity_id,branch,record.event_type,revision,text(record.model_dump())))
    if record.event_type == 'JOURNAL_POSTED':
        apply_journal(db,branch,record)
    elif record.event_type == 'STOCK_MOVEMENT':
        apply_stock(db,branch,record)
    elif record.event_type == 'BRANCH_TRANSFER':
        apply_transfer(db,branch,record)


def apply_transfer(db,branch,record):
    event=parse_transfer(record.payload)
    history=[(item['event_key'],parse_transfer(json.loads(item['payload']))) for item in db.execute(
        'SELECT event_key,payload FROM central_transfer_events WHERE transfer_id=? ORDER BY cursor',(event.transfer_id,))]
    check_transition(history,record.entity_id,event,branch)
    db.execute('INSERT INTO central_transfer_events(event_key,transfer_id,branch,source,destination,created_at,payload) VALUES(?,?,?,?,?,?,?)',
               (record.entity_id,event.transfer_id,branch,event.source,event.destination,getattr(record,'created_at',None) or utc(),text(record.payload)))


def verify_transfer_group(group):
    expected=defaultdict(int)
    actual=defaultdict(int)
    for event in group.events:
        if event.event_type=='BRANCH_TRANSFER':
            transfer=parse_transfer(event.payload)
            value=int(transfer.funds)+sum(int(item.paisa) for item in transfer.lines)
            transit='INTERBRANCH_STOCK_TRANSIT' if transfer.kind=='STOCK' else 'INTERBRANCH_FUNDS_TRANSIT'
            if transfer.action in {'DISPATCH','CLEAR','RESTOCK'}:
                kind='RETURN' if transfer.action=='RESTOCK' else transfer.action
                expected[(kind,transit)]+=value if kind=='DISPATCH' else -value
            elif transfer.action=='RECEIVE':
                expected[('RECEIVE','INTERBRANCH_DUE_TO')]-=value
        elif event.event_type=='JOURNAL_POSTED':
            reference=event.payload['reference_type']
            if reference.startswith('BRANCH_TRANSFER_'):
                kind=reference.removeprefix('BRANCH_TRANSFER_')
                for line in event.payload['lines']:
                    if line['code'] in {'INTERBRANCH_STOCK_TRANSIT','INTERBRANCH_FUNDS_TRANSIT','INTERBRANCH_DUE_TO'}:
                        actual[(kind,line['code'])]+=int(line['amount'])
                    if line['code'] in {'SALES','SERVICES','OTHER_INCOME','OWNER_WITHDRAWALS'}:
                        raise ValueError('INVALID_TRANSFER_JOURNAL_ACCOUNT')
    if {key:value for key,value in expected.items() if value}!={key:value for key,value in actual.items() if value}:
        raise ValueError('TRANSFER_JOURNAL_GROUP_MISMATCH')


def reconcile(db, branch, controls):
    if controls is None:
        return
    actual = {}
    for label, code in CONTROLS.items():
        row = db.execute('SELECT amount FROM balances WHERE branch=? AND code=?',(branch,code)).fetchone()
        actual[label] = row[0] if row else '0'
    previous = db.execute('SELECT source,central FROM reconciliation WHERE branch=?',(branch,)).fetchone()
    if controls != actual and (not previous or tuple(previous)!=(text(controls),text(actual))):
        flag(db,branch,'CONTROL_TOTAL_MISMATCH',controls,text(actual))
    db.execute('INSERT INTO reconciliation VALUES(?,?,?,?) ON CONFLICT(branch) DO UPDATE SET '
               'source=excluded.source,central=excluded.central,recorded_at=excluded.recorded_at',
               (branch,text(controls),text(actual),utc()))


def create_app(path: Path, environment: str, admin_token: str, web_origins=None):
    if environment not in {'demo','original'} or len(admin_token)<32:
        raise ValueError('A dedicated environment and a strong central owner credential are required.')
    path = path.resolve()

    @contextmanager
    def transaction():
        from backup_manager import recovery_required
        if recovery_required(path):
            deny(503, 'RECOVERY_REQUIRED')
        conn=sqlite3.connect(path,timeout=10)
        conn.row_factory=sqlite3.Row
        try:
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('BEGIN IMMEDIATE')
            yield conn
            conn.commit()
        finally:
            conn.close()

    with sqlite3.connect(path) as db:
        try:
            existing={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if existing and 'central_meta' not in existing:
                raise ValueError('Choose a separate central database file.')
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(DDL)
            db.execute('BEGIN IMMEDIATE')
            stored=db.execute('SELECT environment FROM central_meta').fetchone()
            if stored and stored[0]!=environment:
                raise ValueError('Central database environment mismatch.')
            if not stored:
                db.execute('INSERT INTO central_meta VALUES(?)',(environment,))
        finally:
            db.commit()
    db.close()
    owner_schema(path)
    configured_origins = owner_origins(web_origins)

    app=FastAPI(title=NAME,docs_url=None,redoc_url=None,openapi_url=None)
    app.add_middleware(ExportBranding,training=environment=='demo')
    # Inside the protocol/rate checks, before any route (including bodyless routes).
    app.add_middleware(RequestBodyLimit, maximum=MAX_BODY)

    @app.get('/owner/system/mode')
    def owner_system_mode():
        return {'training_environment':environment=='demo'}
    limit=Lock()
    requests={}

    @app.middleware('http')
    async def envelope(request, call_next):
        from fastapi.responses import JSONResponse
        try:
            loopback=ipaddress.ip_address(request.client.host).is_loopback
        except (ValueError,AttributeError):
            loopback=False
        if request.url.scheme!='https' and not loopback:
            return JSONResponse({'detail':'HTTPS_REQUIRED'},status_code=403)
        if not request.url.path.startswith('/owner/') and request.headers.get('x-sync-protocol')!=PROTOCOL:
            return JSONResponse({'detail':'UNSUPPORTED_PROTOCOL'},status_code=426)
        if (request.url.path.startswith('/owner/') and request.method in {'POST','PUT','PATCH','DELETE'}
                and request.headers.get('origin') not in configured_origins):
            return JSONResponse({'detail':'OWNER_ORIGIN_REQUIRED'},status_code=403)
        if declared_too_large(request.scope['headers'], MAX_BODY):
            return JSONResponse({'detail':'REQUEST_TOO_LARGE'},status_code=413)
        clock=monotonic()
        with limit:
            key=request.client.host if request.client else 'unknown'
            if len(requests)>128 and key not in requests:
                for address in list(requests):
                    if requests[address][-1] < clock-60:
                        del requests[address]
                if len(requests)>128:
                    return JSONResponse({'detail':'RATE_LIMITED'},status_code=429)
            queue=requests.setdefault(key,deque())
            while queue and queue[0]<clock-60:
                queue.popleft()
            if len(queue)>=600:
                return JSONResponse({'detail':'RATE_LIMITED'},status_code=429)
            queue.append(clock)
        response=await call_next(request)
        response.headers['Cache-Control']='private, no-store'
        return response

    async def body(request, model=None):
        chunks=bytearray()
        async for chunk in request.stream():
            if len(chunks)+len(chunk)>MAX_BODY:
                deny(413,'REQUEST_TOO_LARGE')
            chunks.extend(chunk)
        try:
            if model:
                return model.model_validate_json(chunks)
            parsed=json.loads(chunks)
            if not isinstance(parsed,dict):
                raise ValueError
            return parsed
        except (ValidationError,ValueError,RecursionError):
            deny(422,'INVALID_REQUEST')

    def bearer(request):
        value=request.headers.get('authorization','')
        if not value.startswith('Bearer ') or len(value)>260:
            deny(401,'INVALID_CREDENTIALS')
        return value[7:]

    def admin(request):
        if not compare_digest(credential_hash(bearer(request)),credential_hash(admin_token)):
            deny(403,'OWNER_REQUIRED')

    def device(request, db, *, lease=True):
        identity=request.headers.get('x-sync-device','')
        record=db.execute('SELECT * FROM devices WHERE device_id=?',(identity,)).fetchone()
        token=credential_hash(bearer(request))
        if not record or record['revoked_at'] or not compare_digest(record['token_hash'],token):
            deny(401,'INVALID_DEVICE')
        if lease and (not record['lease'] or record['lease_until']<=time() or not compare_digest(record['lease'],request.headers.get('x-sync-lease',''))):
            deny(409,'WRITER_LEASE_REQUIRED')
        return record

    def check_event(event, d):
        if (event.branch_id,event.device_id,event.installation_id)!=(branch_identity(environment,d['branch']),d['device_id'],d['installation_id']):
            raise ValueError('EVENT_SCOPE_MISMATCH')
        verify_record(event)

    @app.get('/health')
    def health():
        from backup_manager import recovery_required
        if recovery_required(path):
            deny(503, 'RECOVERY_REQUIRED')
        try:
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
                db.execute('SELECT environment FROM central_meta').fetchone()
        except sqlite3.Error:
            deny(503, 'CENTRAL_UNAVAILABLE')
        return {'service':'cheema-central','protocol':PROTOCOL,'environment':environment}

    @app.post('/admin/devices')
    async def enroll(request: Request):
        admin(request)
        identity=await body(request,Identity)
        if identity.environment!=environment:
            deny(403,'ENVIRONMENT_MISMATCH')
        secret=secrets.token_urlsafe(40)
        try:
            with transaction() as db:
                if db.execute('SELECT 1 FROM baselines WHERE branch=?',(identity.branch,)).fetchone():
                    deny(409,'RECOVER_EXISTING_WRITER')
                db.execute('INSERT INTO devices(device_id,branch,installation_id,token_hash,registered_at) VALUES(?,?,?,?,?)',
                           (identity.device_id,identity.branch,identity.installation_id,credential_hash(secret),utc()))
        except sqlite3.IntegrityError:
            deny(409,'AUTHORITATIVE_DEVICE_ALREADY_REGISTERED')
        return {'device_id':identity.device_id,'credential':secret}

    @app.get('/admin/devices')
    def device_list(request: Request):
        admin(request)
        with transaction() as db:
            return [dict(row) for row in db.execute('SELECT device_id,branch,installation_id,registered_at,revoked_at,last_contact FROM devices ORDER BY branch')]

    @app.post('/admin/devices/{device_id}/{action}')
    def change_device(device_id: str,action: str,request: Request):
        admin(request)
        if action not in {'rotate','revoke','recover'}:
            deny(404,'UNKNOWN_ACTION')
        secret=secrets.token_urlsafe(40)
        try:
            with transaction() as db:
                state='IS NOT NULL' if action=='recover' else 'IS NULL'
                count=db.execute(f'UPDATE devices SET token_hash=?,lease=NULL,lease_until=NULL,revoked_at=? WHERE device_id=? AND revoked_at {state}',
                                 (credential_hash(secret),utc() if action=='revoke' else None,device_id)).rowcount
                if not count:
                    deny(404,'DEVICE_STATE_MISMATCH')
                branch_row=db.execute('SELECT branch FROM devices WHERE device_id=?',(device_id,)).fetchone()
                db.execute("""INSERT INTO central_branch_status(branch,connection_state,connection_observed_at)
                    VALUES(?,'unknown',?) ON CONFLICT(branch) DO UPDATE SET connection_state='unknown',
                    connection_observed_at=excluded.connection_observed_at""",(branch_row['branch'],utc()))
        except sqlite3.IntegrityError:
            deny(409,'AUTHORITATIVE_DEVICE_ALREADY_REGISTERED')
        return {'device_id':device_id,'credential':secret} if action!='revoke' else {'revoked':True}

    @app.post('/lease')
    def acquire(request: Request):
        with transaction() as db:
            d=device(request,db,lease=False)
            supplied=request.headers.get('x-sync-lease','')
            if d['lease'] and d['lease_until']>time() and not compare_digest(d['lease'],supplied):
                deny(409,'WRITER_LEASE_ACTIVE')
            token=d['lease'] if d['lease'] and compare_digest(d['lease'],supplied) else secrets.token_urlsafe(32)
            db.execute('UPDATE devices SET lease=?,lease_until=?,last_contact=? WHERE device_id=?',
                       (token,int(time())+90,utc(),d['device_id']))
            stamp=utc()
            db.execute("""INSERT INTO central_branch_status(branch,connection_state,connection_observed_at)
                VALUES(?,'online',?) ON CONFLICT(branch) DO UPDATE SET connection_state='online',
                connection_observed_at=excluded.connection_observed_at""",(d['branch'],stamp))
        return {'lease':token,'seconds':90}

    @app.delete('/lease')
    def release(request: Request):
        with transaction() as db:
            d=device(request,db)
            stamp=utc()
            db.execute('UPDATE devices SET lease=NULL,lease_until=NULL,last_contact=? WHERE device_id=?',(stamp,d['device_id']))
            db.execute("""INSERT INTO central_branch_status(branch,connection_state,connection_observed_at)
                VALUES(?,'offline',?) ON CONFLICT(branch) DO UPDATE SET connection_state='offline',
                connection_observed_at=excluded.connection_observed_at""",(d['branch'],stamp))
        return {'released':True}

    @app.get('/device')
    def status(request: Request):
        with transaction() as db:
            d=device(request,db)
            base=db.execute('SELECT digest,watermark,committed_at FROM baselines WHERE branch=?',(d['branch'],)).fetchone()
            return {'device_id':d['device_id'],'installation_id':d['installation_id'],'branch':d['branch'],
                    'environment':environment,'last_contact':d['last_contact'],'bootstrap':dict(base) if base else None}

    @app.post('/admin/bootstrap/{branch}/{digest}')
    def approve(branch: str,digest: str,request: Request):
        admin(request)
        if branch not in BRANCHES or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):
            deny(422,'INVALID_MANIFEST_ID')
        with transaction() as db:
            if db.execute('SELECT 1 FROM baselines WHERE branch=?',(branch,)).fetchone():
                deny(409,'BASELINE_ALREADY_COMMITTED')
            db.execute('INSERT INTO baseline_approvals VALUES(?,?,?) ON CONFLICT(branch) DO UPDATE SET digest=excluded.digest,approved_at=excluded.approved_at',
                       (branch,digest,utc()))
        return {'approved':digest}

    @app.post('/bootstrap')
    async def bootstrap(request: Request):
        snapshot=await body(request,Snapshot)
        manifest=snapshot.manifest
        data=manifest.model_dump()
        with transaction() as db:
            d=device(request,db)
            branch=d['branch']
            if fingerprint(data)!=snapshot.sha256:
                deny(422,'MANIFEST_DIGEST_MISMATCH')
            if manifest.identity.model_dump()!={'branch':branch,'environment':environment,'device_id':d['device_id'],'installation_id':d['installation_id']}:
                deny(403,'BASELINE_SCOPE_MISMATCH')
            base=db.execute('SELECT digest,watermark,committed_at FROM baselines WHERE branch=?',(branch,)).fetchone()
            if base:
                if base['digest']!=snapshot.sha256:
                    deny(409,'BASELINE_ALREADY_COMMITTED')
                return dict(base)
            approval=db.execute('SELECT digest FROM baseline_approvals WHERE branch=?',(branch,)).fetchone()
            if not approval or approval[0]!=snapshot.sha256:
                deny(403,'BASELINE_APPROVAL_REQUIRED')
            try:
                verify_controls(manifest.reconciliation)
                revisions={}
                for event in manifest.events:
                    check_event(event,d)
                    if event.sequence>manifest.watermark or event.sequence<1:
                        raise ValueError('INVALID_BOOTSTRAP_WATERMARK')
                    revisions[event.entity_id]=max(event.revision,revisions.get(event.entity_id,1))
                    db.execute('INSERT INTO accepted_events VALUES(?,?,?,?,?,?,?)',(event.event_id,branch,d['device_id'],
                               event.sequence,fingerprint(event.model_dump()),text(event.model_dump()),utc()))
                for anchor in manifest.anchors:
                    add_anchor(db,branch,anchor)
                for record in manifest.records:
                    verify_record(record)
                    db.execute('INSERT INTO entities VALUES(?,?,?,?,?)',(record.entity_id,branch,record.event_type,revisions.get(record.entity_id,1),text(record.model_dump())))
                    if record.event_type=='JOURNAL_POSTED':
                        apply_journal(db,branch,record)
                    elif record.event_type=='STOCK_MOVEMENT':
                        apply_stock(db,branch,record)
                    elif record.event_type=='BRANCH_TRANSFER':
                        apply_transfer(db,branch,record)
                for record in manifest.records:
                    dependencies(db,branch,record)
                for event in manifest.events:
                    dependencies(db,branch,event)
                reconcile(db,branch,manifest.reconciliation)
            except (ValueError,sqlite3.IntegrityError) as error:
                deny(422,str(error) if isinstance(error,ValueError) else 'BASELINE_CONSTRAINT_FAILED')
            stamp=utc()
            db.execute('INSERT INTO baselines VALUES(?,?,?,?,?,?)',(branch,d['device_id'],snapshot.sha256,manifest.watermark,stamp,text(manifest.reconciliation)))
            db.execute("""INSERT INTO central_branch_status(branch,last_successful_sync)
                VALUES(?,?) ON CONFLICT(branch) DO UPDATE SET last_successful_sync=excluded.last_successful_sync""",
                (branch,stamp))
        return {'digest':snapshot.sha256,'watermark':manifest.watermark,'committed_at':stamp}

    @app.post('/events')
    async def upload(request: Request):
        data=await body(request,Upload)
        group=data.group
        try:
            digest=fingerprint(group.model_dump())
        except (ValueError,TypeError):
            deny(422,'INVALID_GROUP_ENCODING')
        if digest!=data.sha256:
            deny(422,'GROUP_DIGEST_MISMATCH')
        rejection=None
        with transaction() as db:
            d=device(request,db)
            branch=d['branch']
            base=db.execute('SELECT device_id,watermark FROM baselines WHERE branch=?',(branch,)).fetchone()
            if not base or base['device_id']!=d['device_id']:
                deny(409,'BASELINE_REQUIRED')
            existing=db.execute('SELECT * FROM accepted_groups WHERE group_id=?',(group.group_id,)).fetchone()
            if existing and (existing['digest'],existing['device_id'])==(data.sha256,d['device_id']):
                stamp=utc()
                db.execute("""INSERT INTO central_branch_status(branch,last_successful_sync)
                    VALUES(?,?) ON CONFLICT(branch) DO UPDATE SET last_successful_sync=excluded.last_successful_sync""",
                    (branch,stamp))
                return {'group_id':group.group_id,'acknowledged':[e.event_id for e in group.events],'committed_at':existing['committed_at']}
            db.execute('SAVEPOINT group_write')
            active=None
            try:
                verify_controls(data.reconciliation)
                if existing:
                    active=group.events[0]
                    for event in group.events:
                        prior=db.execute('SELECT digest FROM accepted_events WHERE event_id=?',(event.event_id,)).fetchone()
                        if prior and prior[0]!=fingerprint(event.model_dump()):
                            active=event
                            raise ValueError('EVENT_ID_REUSE')
                    raise ValueError('GROUP_ID_REUSE')
                for active in group.events:
                    check_event(active,d)
                verify_transfer_group(group)
                for anchor in group.anchors:
                    add_anchor(db,branch,anchor)
                maximum=db.execute('SELECT max(sequence) FROM accepted_events WHERE device_id=?',(d['device_id'],)).fetchone()[0]
                last=max(base['watermark'],maximum or 0)
                for active in group.events:
                    check_event(active,d)
                    model=active.model_dump()
                    event_hash=fingerprint(model)
                    known=db.execute('SELECT digest,device_id FROM accepted_events WHERE event_id=?',(active.event_id,)).fetchone()
                    if known:
                        if tuple(known)!=(event_hash,d['device_id']):
                            raise ValueError('EVENT_ID_REUSE')
                        continue
                    if active.sequence!=last+1:
                        raise ValueError('STALE_OR_UNORDERED_SEQUENCE')
                    dependencies(db,branch,active)
                    save_projection(db,branch,active,active.revision)
                    db.execute('INSERT INTO accepted_events VALUES(?,?,?,?,?,?,?)',(active.event_id,branch,d['device_id'],active.sequence,event_hash,text(model),utc()))
                    last=active.sequence
                stamp=utc()
                db.execute('INSERT INTO accepted_groups VALUES(?,?,?,?,?)',(group.group_id,branch,d['device_id'],data.sha256,stamp))
                reconcile(db,branch,data.reconciliation)
                db.execute("""INSERT INTO central_branch_status(branch,last_successful_sync)
                    VALUES(?,?) ON CONFLICT(branch) DO UPDATE SET last_successful_sync=excluded.last_successful_sync""",
                    (branch,stamp))
                db.execute('RELEASE group_write')
            except (ValueError,sqlite3.IntegrityError) as error:
                db.execute('ROLLBACK TO group_write')
                db.execute('RELEASE group_write')
                rejection=str(error) if isinstance(error,ValueError) else 'CENTRAL_CONSTRAINT_FAILED'
                previous=db.execute('SELECT body FROM accepted_events WHERE event_id=?',(active.event_id,)).fetchone() if active else None
                if not previous and active:
                    previous=db.execute('SELECT record FROM entities WHERE entity_id=?',(active.entity_id,)).fetchone()
                safe=None
                if active:
                    try:
                        check_event(active,d)
                        safe=active.model_dump()
                    except ValueError:
                        pass
                flag(db,branch,rejection,safe,
                     previous[0] if previous and rejection!='EVENT_SCOPE_MISMATCH' else None,
                     active.event_id if active else None,active.entity_id if active else None)
        if rejection:
            deny(403 if rejection=='EVENT_SCOPE_MISMATCH' else 409,rejection)
        return {'group_id':group.group_id,'acknowledged':[item.event_id for item in group.events],'committed_at':stamp}

    @app.get('/admin/report')
    def report(request: Request):
        admin(request)
        with transaction() as db:
            rows=[]
            total=defaultdict(int)
            for branch,name in BRANCHES.items():
                accounts={item['code']:item['amount'] for item in db.execute('SELECT code,amount FROM balances WHERE branch=?',(branch,))}
                for code,value in accounts.items():
                    total[code]+=int(value)
                recon=db.execute('SELECT * FROM reconciliation WHERE branch=?',(branch,)).fetchone()
                counts={row['kind']:row['n'] for row in db.execute('SELECT kind,count(*) n FROM entities WHERE branch=? AND record IS NOT NULL GROUP BY kind',(branch,))}
                base=db.execute('SELECT watermark,committed_at FROM baselines WHERE branch=?',(branch,)).fetchone()
                quantities={item['product_id']:item['quantity'] for item in db.execute(
                    'SELECT product_id,quantity FROM inventory_quantities WHERE branch=?',(branch,))}
                rows.append({'branch':branch,'name':name,'accounts':accounts,'records':counts,'inventory_quantities':quantities,'baseline':dict(base) if base else None,
                             'reconciliation':dict(recon) if recon else None})
            matched=0
            transfer_rows=db.execute('SELECT event_key,payload FROM central_transfer_events ORDER BY cursor').fetchall()
            transfers={item['event_key']:parse_transfer(json.loads(item['payload'])) for item in transfer_rows}
            history=defaultdict(list)
            for key,event in transfers.items():
                history[event.transfer_id].append((key,event))
                receipt=transfers.get(event.reference) if event.action=='CLEAR' else None
                if receipt and receipt.action=='RECEIVE':
                    matched+=int(receipt.funds)+sum(int(line.paisa) for line in receipt.lines)
            if matched:
                total['INTERBRANCH_DUE_FROM']-=matched
                total['INTERBRANCH_DUE_TO']+=matched
            transfer_report=[]
            for identifier,events in history.items():
                draft=events[0][1]
                state,remaining,funds=summarize_transfer(events)
                transfer_report.append({'id':identifier,'source':draft.source,'destination':draft.destination,
                    'kind':draft.kind,'state':state,'due':draft.due,'remaining_quantities':remaining,'remaining_funds':str(funds)})
        return {'environment':environment,'branches':rows,'consolidated_accounts':{code:str(value) for code,value in total.items()},
                'eliminated_internal_transfers':str(matched),'transfers':transfer_report}

    @app.get('/branch-transfers')
    def transfer_feed(request: Request,after: int=0):
        if not 0<=after<2**63:
            deny(422,'INVALID_CURSOR')
        with transaction() as db:
            d=device(request,db)
            branch=d['branch']
            rows=[{**dict(item),'payload':json.loads(item['payload'])} for item in db.execute('''SELECT cursor,event_key,branch,created_at,payload
                FROM central_transfer_events WHERE cursor>? AND branch!=? AND (source=? OR destination=?) ORDER BY cursor LIMIT 100''',
                (after,branch,branch,branch))]
        return {'transfers':rows}

    @app.get('/admin/conflicts')
    def conflicts(request: Request):
        admin(request)
        with transaction() as db:
            return [{**dict(row),'history':[dict(x) for x in db.execute('SELECT * FROM resolutions WHERE conflict_id=? ORDER BY id',(row['id'],))]}
                    for row in db.execute('SELECT * FROM conflicts ORDER BY id DESC LIMIT 100')]

    @app.post('/admin/conflicts/{identifier}')
    async def resolution(identifier: int,request: Request):
        admin(request)
        data=await body(request)
        if (set(data)!={'result','note'} or data['result'] not in ('REVIEWED','SOURCE_CORRECTION_REQUIRED','SOURCE_CORRECTION_RECORDED','RETRY_APPROVED')
                or not isinstance(data['note'],str) or not 1<=len(data['note'].strip())<=300):
            deny(422,'INVALID_RESOLUTION')
        with transaction() as db:
            if not db.execute('SELECT 1 FROM conflicts WHERE id=?',(identifier,)).fetchone():
                deny(404,'CONFLICT_NOT_FOUND')
            db.execute('INSERT INTO resolutions(conflict_id,result,note,created_at) VALUES(?,?,?,?)',(identifier,data['result'],data['note'].strip(),utc()))
        return {'recorded':True}

    @app.get('/retry-approvals')
    def retry_approvals(request: Request, after: int=0):
        if not 0<=after<2**63:
            deny(422,'INVALID_CURSOR')
        with transaction() as db:
            d=device(request,db)
            return [dict(row) for row in db.execute('''SELECT r.id,c.event_id FROM resolutions r JOIN conflicts c ON c.id=r.conflict_id
                WHERE c.branch=? AND r.id>? AND r.result='RETRY_APPROVED' AND c.event_id IS NOT NULL
                AND r.id=(SELECT max(id) FROM resolutions WHERE conflict_id=c.id) ORDER BY r.id LIMIT 100''',(d['branch'],after))]

    @app.post('/admin/catalogue')
    async def catalogue(request: Request):
        admin(request)
        update=await body(request,Catalogue)
        try:
            with transaction() as db:
                entity=db.execute('SELECT kind FROM entities WHERE entity_id=? AND branch=?',(update.product_id,update.branch)).fetchone()
                prior=db.execute('''SELECT c.version,c.body,r.result FROM catalogue c LEFT JOIN catalogue_results r USING(cursor)
                    WHERE c.branch=? AND c.product_id=? ORDER BY c.version DESC LIMIT 1''',
                                 (update.branch,update.product_id)).fetchone()
                if not entity or entity['kind']!='products' or update.version!=(prior['version']+1 if prior else 1):
                    deny(409,'INVALID_CATALOGUE_REVISION')
                if prior and not prior['result']:
                    deny(409,'PREVIOUS_CATALOGUE_UPDATE_PENDING')
                if prior and prior['result']=='APPLIED' and json.loads(prior['body'])['barcode']!=update.expected_barcode:
                    deny(409,'CATALOGUE_EXPECTATION_MISMATCH')
                db.execute('DELETE FROM barcode_claims WHERE product_id=?',(update.product_id,))
                if update.barcode:
                    db.execute('INSERT INTO barcode_claims VALUES(?,?)',(update.barcode,update.product_id))
                cursor=db.execute('INSERT INTO catalogue(branch,product_id,version,body) VALUES(?,?,?,?)',
                                  (update.branch,update.product_id,update.version,text(update.model_dump()))).lastrowid
        except sqlite3.IntegrityError:
            deny(409,'BARCODE_ALREADY_ASSIGNED')
        return {'cursor':cursor}

    @app.get('/updates')
    def updates(request: Request, after: int=0):
        if not 0<=after<2**63:
            deny(422,'INVALID_CURSOR')
        with transaction() as db:
            d=device(request,db)
            rows=[{'cursor':row['cursor'],**json.loads(row['body'])} for row in db.execute(
                'SELECT cursor,body FROM catalogue WHERE branch=? AND cursor>? ORDER BY cursor LIMIT 100',(d['branch'],after))]
        return {'updates':rows}

    @app.post('/updates/{cursor}/result')
    async def update_result(cursor: int,request: Request):
        data=await body(request)
        if set(data)!={'result'} or data['result'] not in ('APPLIED','CONFLICT') or not 0<cursor<2**63:
            deny(422,'INVALID_UPDATE_RESULT')
        with transaction() as db:
            d=device(request,db)
            update=db.execute('SELECT product_id,body FROM catalogue WHERE branch=? AND cursor=?',(d['branch'],cursor)).fetchone()
            if not update:
                deny(404,'UPDATE_NOT_FOUND')
            exists=db.execute('SELECT result FROM catalogue_results WHERE cursor=?',(cursor,)).fetchone()
            if exists and exists[0]!=data['result']:
                deny(409,'UPDATE_RESULT_CHANGED')
            if not exists:
                db.execute('INSERT INTO catalogue_results VALUES(?,?)',(cursor,data['result']))
                if data['result']=='CONFLICT':
                    flag(db,d['branch'],'CATALOGUE_LOCAL_CONFLICT',json.loads(update['body']),entity_id=update['product_id'])
        return {'recorded':True}

    register_owner_routes(app,path,transaction,configured_origins,device)
    return app


def factory():
    from service_credentials import read_systemd_credential
    token = environ.get('UTILITY_SYNC_ADMIN_TOKEN')
    if environ.get('CREDENTIALS_DIRECTORY'):
        token = read_systemd_credential('central-admin', maximum=256).decode('ascii').strip()
    if not token:
        raise ValueError('A central administration credential is required.')
    return create_app(Path(environ['UTILITY_SYNC_CENTRAL_DB']),environ['UTILITY_SYNC_ENVIRONMENT'],token)
