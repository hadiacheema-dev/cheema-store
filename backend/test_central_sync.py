"""Three-branch loopback simulation using disposable SQLite databases."""
from contextlib import closing, contextmanager
import asyncio
import json
from copy import deepcopy
from pathlib import Path
from os import environ
from socket import AF_INET, SOCK_STREAM, socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep, time
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4
import secrets

import uvicorn

import database
from accounting import pk_date
from auth import digest
from central_sync import create_app
from main import app
from migrate import upgrade
from sync_protocol import fingerprint
from sync_worker import SyncError, Transport, Worker, local_db, local_identity, next_group, prepare_snapshot, submit_snapshot
from synchronization import bind_installation
import test_products


@contextmanager
def listener(app, address=None):
    with socket(AF_INET,SOCK_STREAM) as sock:
        import socket as sockets
        sock.setsockopt(sockets.SOL_SOCKET,sockets.SO_REUSEADDR,1)
        sock.bind(address or ('127.0.0.1',0))
        server=uvicorn.Server(uvicorn.Config(app,log_level='critical',access_log=False))
        thread=Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
        addr=sock.getsockname()
        thread.start()
        try:
            deadline=monotonic()+10
            while not server.started and thread.is_alive() and monotonic()<deadline:
                sleep(.02)
            if not server.started:
                raise RuntimeError('Cannot start isolated central server')
            yield addr
        finally:
            server.should_exit=True
            thread.join(timeout=10)


def _serve_branch(ready):
    # The child owns the ephemeral port continuously. Publish it only after
    # listen(), so a Windows readiness probe cannot connect back to itself.
    class BranchServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                port = self.servers[0].sockets[0].getsockname()[1]
                pending = ready.with_suffix(".tmp")
                pending.write_text(str(port), encoding="ascii")
                pending.replace(ready)

    BranchServer(uvicorn.Config("main:app", host="127.0.0.1", port=0,
                                log_level="critical", access_log=False)).run()


@contextmanager
def branch_process(path, central_url, credential):
    ready = Path(path).with_name(uuid4().hex + ".ready")
    settings={**environ,'UTILITY_STORE_DB_PATH':str(path),'UTILITY_SYNC_URL':central_url,
              'UTILITY_SYNC_DEVICE_TOKEN':credential,'UTILITY_SYNC_INTERVAL':'2'}
    settings.pop('UTILITY_SYNC_ADMIN_TOKEN',None)
    entry = 'import sys, pathlib, test_central_sync as t; t._serve_branch(pathlib.Path(sys.argv[1]))'
    with subprocess.Popen([sys.executable,'-B','-c',entry,str(ready)],
                          cwd=Path(__file__).parent,env=settings,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) as process:
        try:
            started=monotonic()
            deadline=started+60  # Allow cold Windows imports under full suite load.
            while not ready.exists():
                if process.poll() is not None or monotonic() >= deadline:
                    raise RuntimeError(f'Branch listener failed after {monotonic()-started:.1f}s '
                                       f'(exit={process.poll()})')
                sleep(.05)
            url = f'http://127.0.0.1:{int(ready.read_text(encoding="ascii"))}'
            while True:
                try:
                    with urlopen(url+'/system/mode',timeout=.5) as response:
                        if json.load(response)['demo_mode']:
                            break
                        raise RuntimeError('Isolated branch did not report demo mode')
                except (URLError,TimeoutError) as error:
                    if process.poll() is not None or monotonic()>=deadline:
                        raise RuntimeError(f'Branch startup failed after {monotonic()-started:.1f}s '
                                           f'(exit={process.poll()}, probe={type(error).__name__})') from None
                    sleep(.05)
            yield url
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
            ready.unlink(missing_ok=True)


def branch_http(url, cookie, endpoint, payload=None):
    raw=None if payload is None else json.dumps(payload).encode()
    with urlopen(Request(url+endpoint,data=raw,headers={'Cookie':cookie,'Content-Type':'application/json'}),timeout=10) as response:
        return json.load(response)


def branch_fixture(path, branch):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('''CREATE TABLE products(id INTEGER PRIMARY KEY,name TEXT NOT NULL,category TEXT NOT NULL,
            barcode TEXT UNIQUE,unit TEXT NOT NULL,purchase_price NUMERIC NOT NULL,selling_price NUMERIC NOT NULL,
            stock_quantity NUMERIC NOT NULL,minimum_stock NUMERIC NOT NULL)''')
    test_products.upgrade_test_database(path,target_version=20)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f'PRAGMA application_id={database.DEMO_APPLICATION_ID}')
        branch_id=db.execute('SELECT id FROM branches WHERE branch_code=?',(branch,)).fetchone()[0]
        employee=db.execute("INSERT INTO employees(username,full_name,password_hash,role,active) VALUES(?,?,?,'OWNER',1)",
                            ('test.owner','Fixture Owner',test_products.TEST_HASH)).lastrowid
        db.execute('INSERT INTO employee_branches VALUES(?,?)',(employee,branch_id))
        session=secrets.token_urlsafe(24)
        db.execute('INSERT INTO employee_sessions VALUES(?,?,?)',(digest(session),employee,int(time())+3600))
        cash=db.execute("INSERT INTO receiving_accounts(branch_id,name,method) VALUES(?,'Fixture Register','CASH')",(branch_id,)).lastrowid
    test_products.upgrade_test_database(path)
    bind_installation(path,branch)
    return f'cheema_session_{digest(str(path))[:14]}={session}',cash


class CentralSyncTests(IsolatedAsyncioTestCase):
    request=test_products.ProductValidationTests.request
    app=app

    async def branch_api(self,path,cookie,method,endpoint,payload=None):
        engine=database.make_engine(path)
        def open_fixture():
            with database.SessionLocal(bind=engine) as db:
                yield db
        try:
            with patch.dict(app.dependency_overrides,{database.get_db:open_fixture}):
                response=await self.request(method,endpoint,payload,cookie=cookie)
                self.assertEqual(response[0],200,response)
                return response[1]
        finally:
            engine.dispose()

    async def sale(self,branch,amount='100'):
        path,cookie,cash,product=branch
        return await self.branch_api(path,cookie,'POST','/pos/sales',{'operation_id':str(uuid4()),
            'items':[{'product_id':product['id'],'quantity':'1','unit':'kg','expected_price':'100.00'}],
            'payments':[{'method':'CASH','account_id':cash,'amount':amount,'cash_received':amount}]})

    def drain(self,path,worker):
        for _ in range(40):
            worker.cycle()
            if next_group(path) is None:
                return
        self.fail('Branch outbox did not drain')

    async def test_three_branches_bootstrap_offline_restart_and_exact_replay(self):
        with TemporaryDirectory(prefix='cheema-sync-test-') as temp:
            root=Path(temp)
            admin_token=secrets.token_urlsafe(40)
            central_db=root/'central.db'
            receiver=create_app(central_db,'demo',admin_token)
            fixtures={}
            workers={}
            credentials={}
            with listener(receiver) as address:
                url=f'http://127.0.0.1:{address[1]}'
                admin=Transport(url,admin_token,'')
                for key in ('PF','PWD','GT'):
                    path=root/(key+'.db')
                    cookie,cash=branch_fixture(path,key)
                    product=await self.branch_api(path,cookie,'POST','/products',{'name':'Fixture Flour','category':'Chakki','unit':'kg',
                        'barcode':'FIX-'+key,'purchase_price':'70','selling_price':'100','stock_quantity':'8','minimum_stock':'1'})
                    fixture=(path,cookie,cash,product)
                    fixtures[key]=fixture
                    await self.sale(fixture)
                    with local_db(path) as db:
                        identity,_,_=local_identity(db)
                    snapshot=prepare_snapshot(path)
                    self.assertTrue(snapshot['manifest']['records'])
                    self.assertNotIn('password',str(snapshot))
                    enrollment=admin.request('/admin/devices',identity)
                    credentials[key]=(enrollment['credential'],identity['device_id'])
                    transport=Transport(url,*credentials[key])
                    if key=='PF':
                        with self.assertRaisesRegex(SyncError,'AUTHORITATIVE_DEVICE_ALREADY_REGISTERED'):
                            admin.request('/admin/devices',{**identity,'device_id':uuid4().hex,'installation_id':uuid4().hex})
                        with self.assertRaisesRegex(SyncError,'INVALID_DEVICE'):
                            Transport(url,secrets.token_urlsafe(40),identity['device_id']).claim()
                        with self.assertRaisesRegex(SyncError,'BASELINE_APPROVAL_REQUIRED'):
                            submit_snapshot(path,transport,snapshot)
                        with self.assertRaisesRegex(SyncError,'WRITER_LEASE_ACTIVE'):
                            Transport(url,*credentials[key]).claim()
                    admin.request(f"/admin/bootstrap/{key}/{snapshot['sha256']}",method='POST')
                    await self.sale(fixture)  # Committed after the manifest watermark and before import.
                    self.assertEqual(submit_snapshot(path,transport,snapshot),submit_snapshot(path,transport,snapshot))
                    worker=Worker(path,transport)
                    self.drain(path,worker)
                    workers[key]=worker
                initial=admin.request('/admin/report')
                self.assertEqual([row['records']['SALE'] for row in initial['branches']],[2,2,2])
                self.assertEqual(initial['consolidated_accounts']['SALES'],'-60000')
                with closing(sqlite3.connect(central_db)) as db:
                    reports={row[0]:json.loads(row[1]) for row in db.execute(
                        'SELECT branch,report FROM central_branch_status')}
                self.assertEqual(set(reports),{'PF','PWD','GT'})
                for report in reports.values():
                    self.assertEqual(report['schema_version'],23)
                    self.assertEqual(report['pending_events'],0)
                    self.assertEqual(report['failed_events'],0)
                for row in initial['branches']:
                    self.assertEqual(row['inventory_quantities'],{next(iter(row['inventory_quantities'])):6000})
                    self.assertEqual(row['reconciliation']['source'],row['reconciliation']['central'])
                path,cookie,_,product=fixtures['PF']

                async def write(endpoint, **values):
                    return await self.branch_api(path,cookie,'POST',endpoint,
                        {'operation_id':str(uuid4()),'reason':'Isolated reconciliation fixture',**values})

                debtor=await write('/udhaar/customers',name='Fixture customer',phone='03000000011',terms_days=10,credit_limit='500')
                await self.branch_api(path,cookie,'POST','/pos/sales',{'operation_id':str(uuid4()),
                    'items':[{'product_id':product['id'],'quantity':'1','unit':'kg','expected_price':'100.00'}],
                    'payments':[],'credit':{'customer_id':debtor['id']}})
                supplier=await self.branch_api(path,cookie,'POST','/suppliers',{'name':'Fixture supplier','branch_ids':[1]})
                draft=await self.branch_api(path,cookie,'POST','/purchases/drafts',{'operation_id':str(uuid4()),
                    'supplier_id':supplier['id'],'invoice':'SYNC-FIXTURE','purchase_date':pk_date(),'discount':'0','freight':'0',
                    'lines':[{'product_id':product['id'],'quantity':'1','unit':'kg','unit_cost':'70'}]})
                await self.branch_api(path,cookie,'POST',f"/purchases/drafts/{draft['id']}/receive",{'operation_id':str(uuid4())})
                employee=await write('/employment',name='Fixture worker',joined=pk_date())
                person=employee['id']
                await write(f'/employment/{person}/terms',effective=pk_date(),designation='Operator',status='ACTIVE',
                    kind='HOURLY',rate='60',preference='CASH',scheduled_minutes=480,overtime_percent=150,
                    paid_weekly_holiday=True,policy_confirmed=True)
                await write('/attendance',profile_id=person,day=pk_date(),status='PRESENT',minutes=60,approved=True)
                run=await write('/payroll',profile_id=person,start=pk_date(),end=pk_date())
                for action in ('SUBMIT','APPROVE'):
                    await write(f"/payroll/{run['id']}/transition",action=action)
                self.drain(path,workers['PF'])
                reconciled=admin.request('/admin/report')['branches'][0]['reconciliation']
                self.assertEqual(reconciled['source'],reconciled['central'])
                self.assertEqual(json.loads(reconciled['central']),
                    {'inventory':'42000','payroll':'-6000','receivables':'10000','suppliers':'-7000'})
                for worker in workers.values():
                    worker.transport.release()

            gt=fixtures['GT']
            path,cookie,cash,product=gt
            with branch_process(path,url,credentials['GT'][0]) as offline:
                sale=branch_http(offline,cookie,'/pos/sales',{'operation_id':str(uuid4()),
                    'items':[{'product_id':product['id'],'quantity':'1','unit':'kg','expected_price':'100.00'}],
                    'payments':[{'method':'CASH','account_id':cash,'amount':'100','cash_received':'100'}]})
            with branch_process(path,url,credentials['GT'][0]) as restarted:
                self.assertEqual(branch_http(restarted,cookie,f"/pos/sales/{sale['id']}")['id'],sale['id'])
            interrupted_group=next_group(gt[0])
            self.assertGreater(len(interrupted_group['group']['events']),3)
            workers['GT'].tick()  # Central is disconnected.
            self.assertIsNotNone(next_group(gt[0]))
            with local_db(gt[0]) as db:
                self.assertGreater(db.execute('SELECT failures FROM sync_transport_state').fetchone()[0],0)
            with listener(create_app(central_db,'demo',admin_token),address):
                fresh=Transport(url,*credentials['GT'])
                fresh.claim()
                first, concurrent=await asyncio.gather(*(asyncio.to_thread(fresh.request,'/events',interrupted_group) for _ in range(2)))
                self.assertEqual(first,concurrent)  # Deliberately drop both local acknowledgments.
                fresh.release()
                replacement=Worker(gt[0],Transport(url,*credentials['GT']))
                self.drain(gt[0],replacement)
                self.assertEqual(first,replacement.transport.request('/events',interrupted_group))
                changed=deepcopy(interrupted_group)
                for event in changed['group']['events']:
                    if event['event_type']=='SALE':
                        event['payload']['total']+=1
                changed['sha256']=fingerprint(changed['group'])
                with self.assertRaisesRegex(SyncError,'EVENT_ID_REUSE'):
                    replacement.transport.request('/events',changed)
                conflicts=admin.request('/admin/conflicts')
                self.assertEqual(conflicts[0]['reason'],'EVENT_ID_REUSE')
                admin.request(f"/admin/conflicts/{conflicts[0]['id']}",{'result':'SOURCE_CORRECTION_REQUIRED','note':'Review against the source invoice.'})
                self.assertTrue(admin.request('/admin/conflicts')[0]['history'])
                after=admin.request('/admin/report')
                self.assertEqual([row['records']['SALE'] for row in after['branches']],[3,2,3])
                self.assertEqual(after['consolidated_accounts']['SALES'],'-80000')
                self.assertEqual(after['branches'][-1]['reconciliation']['source'],after['branches'][-1]['reconciliation']['central'])
                catalogue_id=next(iter(after['branches'][-1]['inventory_quantities']))
                admin.request('/admin/catalogue',{'branch':'GT','product_id':catalogue_id,'version':1,
                    'expected_barcode':'FIX-GT','barcode':'NEW-GT'})
                replacement.cycle()
                with local_db(gt[0]) as db:
                    self.assertEqual(db.execute('SELECT barcode FROM products').fetchone()[0],'NEW-GT')
                    self.assertEqual(db.execute('SELECT stock_quantity FROM branch_inventory').fetchone()[0],5000)
                admin.request(f'/admin/devices/{credentials["GT"][1]}/revoke',method='POST')
                with self.assertRaisesRegex(SyncError,'INVALID_DEVICE'):
                    replacement.transport.claim()
                with closing(sqlite3.connect(central_db)) as central_db_read:
                    for code, (branch_path, *_) in fixtures.items():
                        with local_db(branch_path) as source:
                            expected_events={row[0] for row in source.execute('SELECT event_id FROM sync_outbox')}
                            self.assertFalse(source.execute("SELECT 1 FROM sync_delivery WHERE status!='ACKNOWLEDGED'").fetchone())
                        accepted=[row[0] for row in central_db_read.execute('SELECT event_id FROM accepted_events WHERE branch=?',(code,))]
                        self.assertCountEqual(accepted,expected_events)

    async def test_dependency_scope_and_transactional_rejection(self):
        with TemporaryDirectory(prefix='sync-group-test-') as temp:
            root=Path(temp)
            path=root/'PF.db'
            cookie,cash=branch_fixture(path,'PF')
            admin_token=secrets.token_urlsafe(40)
            db_path=root/'central.db'
            with listener(create_app(db_path,'demo',admin_token)) as address:
                url=f'http://127.0.0.1:{address[1]}'
                admin=Transport(url,admin_token,'')
                baseline=prepare_snapshot(path)
                identity=baseline['manifest']['identity']
                token=admin.request('/admin/devices',identity)['credential']
                transport=Transport(url,token,identity['device_id'])
                admin.request(f"/admin/bootstrap/PF/{baseline['sha256']}",method='POST')
                submit_snapshot(path,transport,baseline)
                product=await self.branch_api(path,cookie,'POST','/products',{'name':'Fixture Flour','category':'Chakki','unit':'kg',
                    'barcode':'FIX-OFF','purchase_price':'70','selling_price':'100','stock_quantity':'8','minimum_stock':'1'})
                worker=Worker(path,transport)
                self.drain(path,worker)
                await self.sale((path,cookie,cash,product))
                valid=next_group(path)
                invalid=deepcopy(valid)
                line=next(row for row in invalid['group']['events'] if row['event_type']=='SALE_LINE')
                line['dependencies']['sale_id']=uuid4().hex
                invalid['sha256']=fingerprint(invalid['group'])
                with self.assertRaisesRegex(SyncError,'UNRESOLVED_DEPENDENCY'):
                    transport.request('/events',invalid)
                unresolved=admin.request('/admin/conflicts')[0]
                self.assertNotIn('SALE',admin.request('/admin/report')['branches'][0]['records'])
                unbalanced=deepcopy(valid)
                journal=next(e for e in unbalanced['group']['events'] if e['event_type']=='JOURNAL_POSTED')
                journal['payload']['lines'][0]['amount']='1'
                unbalanced['sha256']=fingerprint(unbalanced['group'])
                with self.assertRaisesRegex(SyncError,'UNBALANCED_JOURNAL'):
                    transport.request('/events',unbalanced)
                other=deepcopy(valid)
                other['group']['events'][0]['branch_id']=uuid4().hex
                other['sha256']=fingerprint(other['group'])
                with self.assertRaisesRegex(SyncError,'EVENT_SCOPE_MISMATCH'):
                    transport.request('/events',other)
                with local_db(path,write=True) as branch_db:
                    branch_db.execute("UPDATE sync_delivery SET status='CONFLICT' WHERE status='PENDING'")
                admin.request(f"/admin/conflicts/{unresolved['id']}",{'result':'RETRY_APPROVED','note':'Retry the unchanged source group.'})
                self.drain(path,worker)
                self.assertEqual(admin.request('/admin/report')['branches'][0]['records']['SALE'],1)
                await self.sale((path,cookie,cash,product))
                out_of_order=next_group(path)
                out_of_order['group']['events'][0]['sequence']+=1
                out_of_order['sha256']=fingerprint(out_of_order['group'])
                with self.assertRaisesRegex(SyncError,'STALE_OR_UNORDERED_SEQUENCE'):
                    transport.request('/events',out_of_order)
                self.assertEqual(admin.request('/admin/report')['branches'][0]['records']['SALE'],1)
