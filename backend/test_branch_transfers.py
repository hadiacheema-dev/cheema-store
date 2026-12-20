"""Branch workflows, weighted carrying values, and synchronized transfer evidence."""
import asyncio
import json
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from socket import AF_INET, SOCK_STREAM, socket
from tempfile import TemporaryDirectory
from uuid import uuid4
import secrets
import unittest

from accounting import pk_date
from central_sync import create_app
from sync_worker import Transport, Worker, local_db, local_identity, prepare_snapshot, submit_snapshot, next_group
import test_central_sync
import test_udhaar
import test_pos
import test_products
from backup_manager import (BackupManager, _stage_backup, database_identity,
                            financial_reconciliation, recover_portable_backup,
                            recovery_required, validate_backup)


class TransferTests(unittest.IsolatedAsyncioTestCase):
    fixture=test_udhaar.UdhaarTests
    setUp=fixture.setUp
    request=fixture.request
    add=fixture.add
    product_data=fixture.product_data
    key=fixture.key
    cash=fixture.cash
    post=fixture.post

    def payload(self,**values):
        return self.key(reason='Authorized fixture transfer',**values)

    async def call(self,path,values,branch='PF'):
        code,data=await self.request('POST',path,values,cookie=self.cookies[branch])
        self.assertEqual(code,200,data)
        return data

    async def draft(self,**data):
        result=await self.call('/branch-transfers',self.payload(destination='PWD',**data))
        return result['id']

    def endpoint(self,transfer):
        return f'/branch-transfers/{transfer}/actions'

    async def step(self,transfer,action,branch='PF',**kwargs):
        return await self.call(self.endpoint(transfer),self.payload(action=action,**kwargs),branch)

    async def item_at_pwd(self, product):
        await self.call(f"/inventory/{product['id']}",{'purchase_price':'50','selling_price':'90','stock_quantity':'1','minimum_stock':'0','product_type':product['product_type']},'PWD')

    def state(self,transfer):
        from branch_transfers import records,serialize
        with self.engine.connect() as db:
            return serialize(db,records(db,transfer))

    def balances(self,branch):
        with self.engine.connect() as db:
            rows=db.exec_driver_sql('SELECT code,amount FROM general_ledger WHERE branch_id=?',(branch,)).all()
        return {code:sum(int(value) for key,value in rows if key==code) for code,_ in rows}

    async def test_verified_backup_preserves_pending_transfer_history(self):
        product = await self.add()
        transfer = await self.draft(kind='STOCK', lines=[{'product_id': product['id'], 'quantity': '1', 'unit': 'kg'}])
        await self.step(transfer, 'SUBMIT')
        with TemporaryDirectory(prefix='cheema-transfer-backup-') as temp:
            root = Path(temp)
            manager = BackupManager(Path(self.engine.url.database), control_root=root / 'control',
                                    primary_directory=root / 'backups')
            key = manager.setup_encryption(username='fixture.pf', password=test_products.TEST_PASSWORD)
            manager.confirm_recovery_key(key['recovery_key'])
            backup = manager.create_backup()
            self.assertTrue(manager.rehearse_restore(backup['backup_id'])['status'] == 'SUCCESS')
            manifest = validate_backup(backup['path'], control_root=manager.control_root)
            snapshot_path = root / 'staged-transfer.db'
            _stage_backup(backup['path'], snapshot_path, manifest, control_root=manager.control_root)
            with closing(sqlite3.connect(snapshot_path)) as snapshot:
                actions = [json.loads(row[0])['action'] for row in snapshot.execute(
                    'SELECT payload FROM transfer_events WHERE transfer_id=? ORDER BY id', (transfer,))]
            self.assertEqual(actions, ['DRAFT', 'SUBMIT'])

    async def test_replacement_recovery_preserves_financial_and_pending_state(self):
        product = await self.add()
        receivable = await self.post('/udhaar/customers', **test_udhaar.UdhaarTests.profile(
            self, name='Recovery receivable', phone='03001230001'))
        await self.post(f'/udhaar/customers/{receivable}/opening', amount='100',
                        effective_date=pk_date(), due_date=pk_date())
        deposit_customer = await self.post('/udhaar/customers', **test_udhaar.UdhaarTests.profile(
            self, name='Recovery deposit', phone='03001230002'))
        await self.post(f'/udhaar/customers/{deposit_customer}/opening', amount='100',
                        effective_date=pk_date(), due_date=pk_date())
        cash = await self.cash()
        status, _ = await self.request(
            'POST', f'/udhaar/customers/{deposit_customer}/repayments',
            self.key(payment=test_udhaar.UdhaarTests.cash_payment(self, cash, '150'),
                     allow_deposit=True, reason='Recovery deposit fixture'))
        self.assertEqual(status, 200)

        supplier = await self.call('/suppliers', self.payload(
            name='Recovery fixture supplier', branch_ids=[1]))
        status, purchase = await self.request('POST', '/purchases/drafts', self.key(
            supplier_id=supplier['id'], invoice='RECOVERY-PURCHASE', purchase_date=pk_date(),
            discount='0', freight='0',
            lines=[{'product_id': product['id'], 'quantity': '2', 'unit': 'kg', 'unit_cost': '75'}]))
        self.assertEqual(status, 200, purchase)
        status, _ = await self.request(
            'POST', f"/purchases/drafts/{purchase['id']}/receive", self.key())
        self.assertEqual(status, 200)

        profile = await self.post('/employment', name='Recovery payroll worker', joined=pk_date())
        await self.post(f'/employment/{profile}/terms', effective=pk_date(), designation='Operator',
                        status='ACTIVE', kind='DAILY', rate='100', preference='CASH',
                        scheduled_minutes=480, overtime_percent=150, paid_weekly_holiday=True,
                        policy_confirmed=True)
        await self.post('/attendance', profile_id=profile, day=pk_date(), status='PRESENT', approved=True)
        status, payroll = await self.request('POST', '/payroll', self.key(
            profile_id=profile, start=pk_date(), end=pk_date(), reason='Recovery payroll fixture'))
        self.assertEqual(status, 200, payroll)
        for action in ('SUBMIT', 'APPROVE'):
            await self.post(f"/payroll/{payroll['id']}/transition", action=action)

        stock_transfer = await self.draft(
            kind='STOCK', lines=[{'product_id': product['id'], 'quantity': '1', 'unit': 'kg'}])
        for action in ('SUBMIT', 'APPROVE', 'DISPATCH'):
            await self.step(stock_transfer, action)
        await self.post('/funds/equity/CAPITAL', account_id=cash, amount='500')
        funds_transfer = await self.draft(
            kind='FUNDS', amount='100', source_account=cash, destination_method='CASH')
        for action in ('SUBMIT', 'APPROVE'):
            await self.step(funds_transfer, action)
        await self.step(funds_transfer, 'DISPATCH', confirmed=True, reference='RECOVERY-FUNDS')

        attachment = b'isolated replacement recovery attachment'
        with self.engine.begin() as db:
            account_id = db.exec_driver_sql(
                'SELECT id FROM receiving_accounts WHERE branch_id=1 ORDER BY id LIMIT 1').scalar_one()
            owner_id = db.exec_driver_sql(
                "SELECT id FROM employees WHERE username='fixture.pf'").scalar_one()
            db.exec_driver_sql("""INSERT INTO closing_statements(branch_id,account_id,day,actor_id,reference,
                actual,expected,last_entry,reason,mime,attachment)
                VALUES(1,?,'2026-01-01',?,'RECOVERY-ATTACHMENT',1,'{}',0,'Recovery fixture',
                'application/pdf',?)""", (account_id, owner_id, attachment))

        with TemporaryDirectory(prefix='cheema-portfolio-recovery-') as temp:
            root = Path(temp)
            manager = BackupManager(Path(self.engine.url.database), control_root=root / 'control',
                                    primary_directory=root / 'backups')
            key = manager.setup_encryption(username='fixture.pf', password=test_products.TEST_PASSWORD)
            manager.confirm_recovery_key(key['recovery_key'])
            backup = manager.create_backup()
            self.assertTrue(backup['financial_reconciliation']['matches'])
            self.assertEqual(backup['attachment_checksums'][0]['sha256'], sha256(attachment).hexdigest())

            def state(path):
                with closing(sqlite3.connect(path)) as db:
                    db.row_factory = sqlite3.Row
                    ledger = {row['code']: int(row['amount']) for row in db.execute(
                        'SELECT code,sum(amount) amount FROM general_ledger WHERE branch_id=1 GROUP BY code')}
                    inventory = tuple(db.execute("""SELECT i.stock_quantity,c.carrying
                        FROM branch_inventory i JOIN inventory_costs c ON c.inventory_id=i.id
                        WHERE i.branch_id=1 AND i.product_id=?""", (product['id'],)).fetchone())
                    actions = {}
                    for transfer in (stock_transfer, funds_transfer):
                        actions[transfer] = [json.loads(row[0])['action'] for row in db.execute(
                            'SELECT payload FROM transfer_events WHERE transfer_id=? ORDER BY id', (transfer,))]
                    installation = tuple(db.execute(
                        'SELECT installation_id,device_id FROM sync_installation WHERE singleton=1').fetchone())
                    pending = db.execute("""SELECT count(*) FROM sync_delivery
                        WHERE status='PENDING'""").fetchone()[0]
                    outbox = db.execute('SELECT count(*) FROM sync_outbox').fetchone()[0]
                    journals = db.execute('SELECT count(*) FROM journal_entries').fetchone()[0]
                    restored_attachment = db.execute("""SELECT attachment FROM closing_statements
                        WHERE reference='RECOVERY-ATTACHMENT'""").fetchone()[0]
                    return ledger, inventory, actions, installation, pending, outbox, journals, restored_attachment

            original_state = state(self.engine.url.database)
            for account in ('CUSTOMER_RECEIVABLES', 'CUSTOMER_DEPOSITS', 'SUPPLIER_PAYABLE',
                            'OUTSTANDING_SALARIES', 'INTERBRANCH_STOCK_TRANSIT',
                            'INTERBRANCH_FUNDS_TRANSIT'):
                self.assertNotEqual(original_state[0].get(account, 0), 0, account)
            self.assertGreater(original_state[4], 0)
            self.assertGreater(original_state[5], 0)
            self.assertGreater(original_state[6], 0)
            self.assertEqual(original_state[2][stock_transfer][-1], 'DISPATCH')
            self.assertEqual(original_state[2][funds_transfer][-1], 'DISPATCH')
            self.assertTrue(financial_reconciliation(
                self.engine.url.database, manager.identity)['matches'])

            target = root / 'replacement' / 'recovered.db'
            result = recover_portable_backup(
                backup['path'], target, recovery_key=key['recovery_key'],
                expected_identity=manager.identity['database_identity'],
                expected_branch=manager.identity['branch'],
                expected_environment=manager.identity['environment'],
                username='fixture.pf', password=test_products.TEST_PASSWORD,
                confirmation=f"RECOVER {manager.identity['database_identity']} TO {target.name}",
                control_root=root / 'replacement-control')
            self.assertEqual(result['status'], 'RESTORED_RECOVERY_REQUIRED')
            self.assertTrue(recovery_required(target))
            self.assertEqual(state(target), original_state)
            self.assertTrue(financial_reconciliation(target, database_identity(target))['matches'])
            self.assertTrue(BackupManager(target, control_root=root / 'replacement-control')
                            .encryption_status()['ready'])

    async def test_multi_item_weighted_receipt_dispute_return_and_consolidation(self):
        first=await self.add()
        second=await self.add(name='Fixture Bran',barcode='TRANSFER-BRAN')
        supplier=await self.call('/suppliers',{'name':'Transfer Fixture Supplier','branch_ids':[1]})
        purchase=await self.call('/purchases/drafts',self.key(supplier_id=supplier['id'],invoice='TEST-WAC',purchase_date=pk_date(),
            discount='0',freight='0',lines=[{'product_id':first['id'],'quantity':'5','unit':'kg','unit_cost':'100'}]))
        await self.call(f"/purchases/drafts/{purchase['id']}/receive",self.key())
        for item in (first,second):
            await self.item_at_pwd(item)
        transfer=await self.draft(kind='STOCK',lines=[{'product_id':first['id'],'quantity':'2000','unit':'gram'},
                                                      {'product_id':second['id'],'quantity':'1','unit':'kg'}])
        route=self.endpoint(transfer)
        self.assertEqual((await self.request('POST',route,self.payload(action='DISPATCH')))[0],409)
        self.assertEqual((await self.request('POST',route,self.payload(action='SUBMIT'),cookie=self.cookies['CASHIER']))[0],403)
        self.assertEqual((await self.request('POST',route,self.payload(action='SUBMIT'),cookie=self.cookies['GT']))[0],403)
        await self.step(transfer,'SUBMIT')
        await self.step(transfer,'APPROVE')
        dispatch=self.payload(action='DISPATCH')
        result=await self.call(route,dispatch)
        self.assertEqual(await self.call(route,dispatch),result)
        self.assertEqual((await self.request('POST',route,self.payload(action='DISPATCH')))[0],409)
        self.assertEqual((await self.request('POST',route,self.payload(action='CANCEL')))[0],409)
        sent=self.state(transfer)['events'][-1]['data']['lines']
        self.assertEqual([line['paisa'] for line in sent],['18000','8000'])
        first_line,second_line=(line['product'] for line in sent)
        receipt=self.payload(action='RECEIVE',lines=[{'product':first_line,'quantity':'1','damaged':'1','unit':'kg'}])
        self.assertEqual(await self.call(route,receipt,'PWD'),await self.call(route,receipt,'PWD'))
        self.assertEqual(self.state(transfer)['state'],'DISPUTED')
        self.assertEqual(self.balances(1)['INTERBRANCH_STOCK_TRANSIT'],17000)
        with self.engine.connect() as db:
            stock=db.exec_driver_sql('''SELECT i.stock_quantity,c.carrying,i.selling_price FROM branch_inventory i JOIN inventory_costs c
              ON c.inventory_id=i.id WHERE i.branch_id=2 AND i.product_id=?''',(first['id'],)).one()
            self.assertEqual(tuple(stock),(2000,'14000000',9000))
        await self.step(transfer,'RECEIVE','PWD',lines=[{'product':second_line,'quantity':'1','unit':'kg'}])
        authorized=await self.step(transfer,'RETURN','PWD',lines=[{'product':first_line,'quantity':'1','unit':'kg'}])
        await self.step(transfer,'RESTOCK',return_event=authorized['event_id'])
        self.assertEqual(self.state(transfer)['state'],'RECEIVED')
        self.assertEqual(self.balances(1)['INTERBRANCH_STOCK_TRANSIT'],0)
        self.assertEqual(self.balances(1)['INTERBRANCH_DUE_FROM'],17000)
        self.assertEqual(self.balances(2)['INTERBRANCH_DUE_TO'],-17000)
        self.assertNotIn('SALES',self.balances(1))
        with self.engine.begin() as db:
            db.exec_driver_sql("INSERT INTO employee_branches SELECT id,2 FROM employees WHERE username='fixture.pf'")
        code,report=await self.request('GET','/financial-reports/balance-sheet?consolidated=true')
        self.assertEqual(code,200,report)
        self.assertEqual(report['summary']['eliminated_internal_transfers'],'17000')
        self.assertEqual(report['summary']['sheet_difference'],'0')
        code,export=await self.request('GET','/branch-transfers?export=csv&branch_filter=PWD')
        self.assertEqual(code,200)
        self.assertIn(transfer,export)

    async def test_wallet_transfer_and_missing_stock_remain_separate_from_income(self):
        wallets = [await self.call('/payments/accounts', {'method':'JAZZCASH','name':'Fixture wallet'}, code)
                   for code in ('PF','PWD')]
        source, target = [item['id'] for item in wallets]
        opening = await self.post('/funds/equity/CAPITAL',account_id=source,amount='100',reference='WALLET-OPEN-100')
        await self.post(f'/funds/events/{opening}/decision',status='CONFIRMED',checked=True)
        transfer = await self.draft(kind='FUNDS',amount='25',source_account=source,destination_method='JAZZCASH')
        for action in ('SUBMIT','APPROVE'):
            await self.step(transfer, action)
        await self.step(transfer,'DISPATCH',confirmed=True,reference='WALLET-SEND-25')
        await self.step(transfer,'RECEIVE','PWD',amount='25',destination_account=target,
                        confirmed=True,reference='WALLET-RECEIVE-25')
        self.assertEqual(self.balances(2)[f'FUNDS:{target}'],2500)
        self.assertEqual(self.balances(1)['INTERBRANCH_FUNDS_TRANSIT'],0)
        product = await self.add(stock_quantity='4')
        await self.item_at_pwd(product)
        transfer = await self.draft(kind='STOCK',lines=[{'product_id':product['id'],'quantity':'2','unit':'kg'}])
        for action in ('SUBMIT','APPROVE','DISPATCH'):
            await self.step(transfer,action)
        line = self.state(transfer)['events'][-1]['data']['lines'][0]
        await self.step(transfer,'RECEIVE','PWD',lines=[{'product':line['product'],'quantity':'1','missing':'1','unit':'kg'}])
        self.assertEqual(self.state(transfer)['state'],'DISPUTED')
        self.assertGreater(self.balances(1)['INTERBRANCH_STOCK_TRANSIT'],0)
        for branch in (1,2):
            self.assertFalse(self.balances(branch).get('SALES'))

    async def test_partial_funds_loss_and_duplicate_reference(self):
        cash=await self.cash()
        pwd_cash=(await self.request('GET','/payments/accounts',cookie=self.cookies['PWD']))[1][0]['id']
        await self.post('/funds/equity/CAPITAL',account_id=cash,amount='500')
        transfer=await self.draft(kind='FUNDS',amount='100',source_account=cash,destination_method='CASH')
        for action in ('SUBMIT','APPROVE'):
            await self.step(transfer,action)
        await self.step(transfer,'DISPATCH',confirmed=True,reference='FIX-OUT-1')
        await self.step(transfer,'RECEIVE','PWD',amount='40',destination_account=pwd_cash,confirmed=True,reference='FIX-IN-1')
        self.assertEqual(self.state(transfer)['state'],'PARTIALLY_RECEIVED')
        self.assertEqual((await self.request('POST',self.endpoint(transfer),self.payload(action='RECEIVE',amount='40',
            destination_account=pwd_cash,confirmed=True,reference='FIX-IN-1'),cookie=self.cookies['PWD']))[0],409)
        await self.step(transfer,'DISPUTE','PWD',discrepancy='60')
        self.assertEqual(self.state(transfer)['state'],'DISPUTED')
        self.assertEqual(self.balances(1)['INTERBRANCH_FUNDS_TRANSIT'],6000)
        await self.step(transfer,'LOSS','PWD',amount='60')
        self.assertEqual(self.state(transfer)['state'],'RECEIVED')
        self.assertEqual(self.balances(1)['INTERBRANCH_FUNDS_TRANSIT'],0)
        self.assertEqual(self.balances(1)['INTERBRANCH_LOSS'],6000)
        self.assertEqual(self.balances(2)[f'FUNDS:{pwd_cash}'],4000)
        self.assertNotIn('OTHER_INCOME',self.balances(2))

    async def test_atomic_dispatch_concurrent_sale_and_nonposting_observation(self):
        product=await self.add(stock_quantity='1')
        cash=await self.cash()
        transfer=await self.draft(kind='STOCK',lines=[{'product_id':product['id'],'quantity':'1','unit':'kg'}])
        for action in ('SUBMIT','APPROVE'):
            await self.step(transfer,action)
        await self.call('/branch-transfers/observations',self.payload(transfer_id=uuid4().hex,detail='Saw an unverified parcel'),'PWD')
        self.assertFalse(self.balances(2))
        with self.engine.begin() as db:
            db.exec_driver_sql("""CREATE TRIGGER reject_transfer_fixture BEFORE INSERT ON journal_entries
                WHEN NEW.reference_type='BRANCH_TRANSFER_DISPATCH' BEGIN SELECT raise(ABORT,'fixture rollback'); END""")
            queued=db.exec_driver_sql('SELECT count(*) FROM sync_outbox').scalar_one()
        with self.assertLogs('uvicorn.error'):
            self.assertEqual((await self.request('POST',self.endpoint(transfer),self.payload(action='DISPATCH')))[0],503)
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql('SELECT count(*) FROM sync_outbox').scalar_one(),queued)
            self.assertEqual(db.exec_driver_sql('SELECT stock_quantity FROM branch_inventory WHERE product_id=?',(product['id'],)).scalar_one(),1000)
            db.exec_driver_sql('DROP TRIGGER reject_transfer_fixture')
        sale=self.key(items=[test_pos.POSTests.line(product,'1')],payments=[{'method':'CASH','account_id':cash,'amount':'100','cash_received':'100'}])
        replies=await asyncio.gather(self.request('POST',self.endpoint(transfer),self.payload(action='DISPATCH')),
                                     self.request('POST','/pos/sales',sale,cookie=self.cookies['CASHIER']))
        self.assertCountEqual([status for status,_ in replies],[200,409])


class NetworkTransferTests(unittest.IsolatedAsyncioTestCase):
    request=test_central_sync.CentralSyncTests.request
    app=test_central_sync.app
    branch_api=test_central_sync.CentralSyncTests.branch_api

    async def test_three_branches_authoritative_dispatch_and_receipt(self):
        with TemporaryDirectory(prefix='transfer-sync-test-') as temp:
            root=Path(temp)
            token=secrets.token_urlsafe(40)
            central=create_app(root/'central.db','demo',token)
            with test_central_sync.listener(central) as address:
                url=f'http://127.0.0.1:{address[1]}'
                admin=Transport(url,token,'')
                paths={}
                workers={}
                for code in ('PF','PWD','GT'):
                    path=root/(code+'.db')
                    cookie,cash=test_central_sync.branch_fixture(path,code)
                    product=await self.branch_api(path,cookie,'POST','/products',{'name':'Fixture Flour','category':'Chakki','unit':'kg',
                        'barcode':'TRANS-'+code,'purchase_price':'70','selling_price':'100','stock_quantity':'8','minimum_stock':'1'})
                    with local_db(path) as db:
                        identity,_,_=local_identity(db)
                    snapshot=prepare_snapshot(path)
                    secret=admin.request('/admin/devices',identity)['credential']
                    transport=Transport(url,secret,identity['device_id'])
                    admin.request(f"/admin/bootstrap/{code}/{snapshot['sha256']}",method='POST')
                    submit_snapshot(path,transport,snapshot)
                    paths[code]=(path,cookie,product)
                    workers[code]=Worker(path,transport)
                async def call(code,endpoint,**payload):
                    path,cookie,_=paths[code]
                    return await self.branch_api(path,cookie,'POST',endpoint,{'operation_id':str(uuid4()),'reason':'Fixture transfer',**payload})
                created=await call('PF','/branch-transfers',kind='STOCK',destination='PWD',
                    lines=[{'product_id':paths['PF'][2]['id'],'quantity':'2','unit':'kg'}])
                identifier=created['id']
                endpoint=f'/branch-transfers/{identifier}/actions'
                for action in ('SUBMIT','APPROVE','DISPATCH'):
                    await call('PF',endpoint,action=action)
                before=await call('PWD','/branch-transfers/observations',transfer_id=identifier,detail='Parcel seen during offline test')
                self.assertFalse(before['posted'])
                with local_db(paths['PWD'][0]) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM transfer_events').fetchone()[0],0)
                    self.assertEqual(db.execute('SELECT stock_quantity FROM branch_inventory').fetchone()[0],8000)
                while next_group(paths['PF'][0]):
                    workers['PF'].cycle()
                workers['PWD'].cycle()
                workers['GT'].cycle()
                with local_db(paths['GT'][0]) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM transfer_events').fetchone()[0],0)
                with local_db(paths['PWD'][0]) as db:
                    payload=db.execute("SELECT payload FROM transfer_events WHERE json_extract(payload,'$.action')='DISPATCH'").fetchone()[0]
                    import json
                    source_product=json.loads(payload)['lines'][0]['product']
                await call('PWD',f'/branch-transfers/{identifier}/pair',product=source_product,local_product=paths['PWD'][2]['id'])
                await call('PWD',endpoint,action='RECEIVE',lines=[{'product':source_product,'quantity':'2','unit':'kg'}])
                transport=workers['PWD'].transport
                acknowledged=next_group(paths['PWD'][0])
                first=transport.request('/events',acknowledged)
                transport.release()
                resumed=Worker(paths['PWD'][0],Transport(url,transport.token,transport.device_id))
                workers['PWD']=resumed
                while next_group(paths['PWD'][0]):
                    resumed.cycle()
                self.assertEqual(first,resumed.transport.request('/events',acknowledged))
                workers['PF'].cycle()
                while next_group(paths['PF'][0]):
                    workers['PF'].cycle()
                report=admin.request('/admin/report')
                self.assertEqual(report['eliminated_internal_transfers'],'14000')
                self.assertEqual(report['consolidated_accounts']['INTERBRANCH_STOCK_TRANSIT'],'0')
                self.assertEqual(report['consolidated_accounts']['INVENTORY'],'168000')
                self.assertFalse(report['consolidated_accounts'].get('SALES'))
                self.assertEqual(report['consolidated_accounts']['INTERBRANCH_DUE_FROM'],'0')
                self.assertEqual(report['consolidated_accounts']['INTERBRANCH_DUE_TO'],'0')
                accounts={}
                for code in ('GT','PF'):
                    with local_db(paths[code][0]) as db:
                        accounts[code]=db.execute('SELECT id FROM receiving_accounts').fetchone()[0]
                await call('GT','/funds/equity/CAPITAL',account_id=accounts['GT'],amount='100')
                outgoing=await call('GT','/branch-transfers',kind='FUNDS',destination='PF',amount='50',
                                    source_account=accounts['GT'],destination_method='CASH')
                route=f"/branch-transfers/{outgoing['id']}/actions"
                for action in ('SUBMIT','APPROVE','DISPATCH'):
                    confirmation={'confirmed':True,'reference':'GT-SEND-50'} if action=='DISPATCH' else {}
                    await call('GT',route,action=action,**confirmation)
                original=workers['GT'].transport
                original.release()
                with socket(AF_INET,SOCK_STREAM) as probe:
                    probe.bind(('127.0.0.1',0))
                    offline=Worker(paths['GT'][0],Transport(f'http://127.0.0.1:{probe.getsockname()[1]}',
                                                              original.token,original.device_id,timeout=.25))
                    offline.tick()
                self.assertIsNotNone(next_group(paths['GT'][0]))
                workers['GT']=Worker(paths['GT'][0],Transport(url,original.token,original.device_id))
                while next_group(paths['GT'][0]):
                    workers['GT'].cycle()
                workers['PF'].cycle()
                await call('PF',route,action='RECEIVE',amount='20',destination_account=accounts['PF'],confirmed=True,reference='PF-IN-20')
                while next_group(paths['PF'][0]):
                    workers['PF'].cycle()
                workers['GT'].cycle()
                while next_group(paths['GT'][0]):
                    workers['GT'].cycle()
                self.assertEqual(admin.request('/admin/report')['consolidated_accounts']['INTERBRANCH_FUNDS_TRANSIT'],'3000')
                await call('PF',route,action='RECEIVE',amount='30',destination_account=accounts['PF'],confirmed=True,reference='PF-IN-30')
                while next_group(paths['PF'][0]):
                    workers['PF'].cycle()
                workers['GT'].cycle()
                while next_group(paths['GT'][0]):
                    workers['GT'].cycle()
                report=admin.request('/admin/report')
                self.assertEqual(report['eliminated_internal_transfers'],'19000')
                self.assertEqual(report['consolidated_accounts']['INTERBRANCH_FUNDS_TRANSIT'],'0')
                self.assertEqual(report['consolidated_accounts']['FUNDS'],'10000')
                for worker in workers.values():
                    worker.transport.release()
