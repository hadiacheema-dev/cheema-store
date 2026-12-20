"""Synchronization foundation tests. All writes use disposable fixtures."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy.exc import IntegrityError

import migrate
import test_pos
import test_udhaar
import test_products
from synchronization import bind_installation
from test_products import prepare_browser_fixture


class SynchronizationTests(unittest.IsolatedAsyncioTestCase):
    fixture = test_udhaar.UdhaarTests
    request = fixture.request
    add = fixture.add
    product_data = fixture.product_data
    key = fixture.key
    profile = fixture.profile
    checkout = fixture.checkout
    cash = fixture.cash
    cash_payment = fixture.cash_payment
    post = fixture.post

    def setUp(self):
        with patch('test_products.upgrade', side_effect=lambda path: migrate.upgrade(path, target_version=20)):
            self.fixture.setUp(self)
        self.engine.dispose()
        test_products.upgrade_test_database(Path(self.engine.url.database))

    async def test_offline_sale_captures_ordered_dependencies_and_survives_restart(self):
        product = await self.add()
        secret = 'Private fixture phone and notes'
        customer = await self.post('/udhaar/customers', **self.profile(name=secret, notes=secret))
        body = self.checkout(product, customer, [self.cash_payment(await self.cash(), '25')])
        first = await self.request('POST','/pos/sales',body)
        self.assertEqual(first[0],200,first)
        self.assertEqual(await self.request('POST','/pos/sales',body),first)
        db_path = self.engine.url.database
        self.engine.dispose()
        with closing(sqlite3.connect(db_path)) as db, db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT * FROM sync_outbox ORDER BY sequence').fetchall()
            self.assertEqual(len({row['event_id'] for row in rows}),len(rows))
            self.assertEqual(len({row['device_id'] for row in rows}),1)
            kinds = [row['event_type'] for row in rows]
            self.assertEqual(kinds.count('SALE'),1)
            self.assertEqual(kinds.count('FULFILLMENT_COST'),1)
            sale = next(row for row in rows if row['event_type']=='SALE')
            line = next(row for row in rows if row['event_type']=='SALE_LINE')
            self.assertLess(sale['sequence'],line['sequence'])
            self.assertEqual(json.loads(line['dependencies'])['sale_id'],sale['entity_id'])
            posted = [row for row in rows if row['event_type']=='JOURNAL_POSTED'
                      and json.loads(row['payload'])['reference_type']=='SALE_RELEASE']
            self.assertEqual(len(posted),1)
            self.assertEqual(json.loads(posted[0]['dependencies'])['source_id'],sale['entity_id'])
            journal = json.loads(posted[0]['payload'])
            self.assertEqual(sum(int(line['amount']) for line in journal['lines']),0)
            self.assertTrue(all(len(line['account_id'])==32 for line in journal['lines']))
            payload = '\n'.join(row['payload'] for row in rows)
            for excluded in (secret,'03001234567','password','token','reference_key','cashier_name'):
                self.assertNotIn(excluded,payload)
            self.assertEqual(db.execute('SELECT count(*) FROM sync_delivery WHERE status=\'PENDING\'').fetchone()[0],len(rows))
            db.execute("UPDATE sync_delivery SET status='FAILED',retry_count=1,last_error='TRANSPORT_UNAVAILABLE' WHERE sequence=?",(sale['sequence'],))
            db.execute("UPDATE sync_delivery SET status='CONFLICT' WHERE sequence=?",(line['sequence'],))
        code,status = await self.request('GET','/synchronization/status')
        self.assertEqual(code,200,status)
        self.assertEqual(status['transport'],'NOT_CONFIGURED')
        self.assertEqual(len(status['branches']),1)
        self.assertEqual(status['branches'][0]['events']['FAILED'],1)
        self.assertEqual(status['branches'][0]['events']['CONFLICT'],1)
        self.assertIsNone(status['branches'][0]['last_successful_sync'])
        self.assertEqual((await self.request('GET','/synchronization/status',cookie=self.cookies['CASHIER']))[0],403)
        with self.assertRaises(IntegrityError), self.engine.begin() as db:
            db.exec_driver_sql('INSERT OR REPLACE INTO sync_outbox SELECT * FROM sync_outbox WHERE sequence=?',(sale['sequence'],))

    async def test_atomic_rollback_of_business_and_outbox(self):
        product = await self.add()
        cash = await self.cash()
        body = self.key(items=[test_pos.POSTests.line(product,'1')],payments=[self.cash_payment(cash,'100')])
        with self.engine.begin() as db:
            baseline = db.exec_driver_sql('SELECT count(*) FROM sync_outbox').scalar_one()
            db.exec_driver_sql("""CREATE TRIGGER refuse_fixture_release BEFORE INSERT ON journal_postings
                WHEN EXISTS(SELECT 1 FROM journal_entries j WHERE j.id=NEW.entry_id AND j.reference_type='SALE_RELEASE')
                BEGIN SELECT raise(ABORT,'fixture rollback'); END""")
        with self.assertLogs('uvicorn.error'):
            self.assertEqual((await self.request('POST','/pos/sales',body))[0],503)
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql('SELECT count(*) FROM sync_outbox').scalar_one(),baseline)
            self.assertEqual(db.exec_driver_sql('SELECT count(*) FROM sales').scalar_one(),0)
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM sync_entities WHERE entity_type='sales'").scalar_one(),0)
            db.exec_driver_sql('DROP TRIGGER refuse_fixture_release')
        self.assertEqual((await self.request('POST','/pos/sales',body))[0],200)

    async def test_branch_binding_limits_access_and_direct_capture(self):
        path = Path(self.engine.url.database)
        customer = await self.post('/udhaar/customers', **self.profile())
        with self.assertRaisesRegex(IntegrityError,'Invalid synchronization dependency'), self.engine.begin() as db:
            db.exec_driver_sql("""INSERT INTO credit_receipts(branch_id,customer_id,actor_id,account_id,method,amount,invoice_ids,allow_deposit,reason)
                SELECT 1,?,1,a.id,'CASH',100,'[]',0,'Fixture cross-branch link' FROM receiving_accounts a WHERE a.branch_id=2""", (customer,))
        self.assertTrue(bind_installation(path,'PF'))
        self.assertFalse(bind_installation(path,'PF'))
        with self.assertRaises(ValueError):
            bind_installation(path,'PWD')
        self.assertEqual((await self.request('GET','/products',cookie=self.cookies['PWD']))[0],403)
        self.assertEqual((await self.request('GET','/synchronization/status',cookie=self.cookies['PWD']))[0],403)
        with self.assertRaises(IntegrityError), self.engine.begin() as db:
            db.exec_driver_sql("INSERT INTO receiving_accounts(branch_id,name,method) VALUES (2,'Foreign register','CASH')")


class SynchronizationMigrationTests(unittest.TestCase):
    def test_migration_rollback_preservation_and_independent_installations(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            seed = root / 'schema20.db'
            with closing(sqlite3.connect(seed)) as db, db:
                db.execute('''CREATE TABLE products(id INTEGER PRIMARY KEY,name TEXT NOT NULL,category TEXT NOT NULL,
                    barcode TEXT UNIQUE,unit TEXT NOT NULL,purchase_price NUMERIC NOT NULL,selling_price NUMERIC NOT NULL,
                    stock_quantity NUMERIC NOT NULL,minimum_stock NUMERIC NOT NULL)''')
                db.execute("INSERT INTO products VALUES(1,'Fixture flour','Chakki','FIXTURE-001','kg',120,160,25,2)")
            test_products.upgrade_test_database(seed,target_version=20)
            paths = [root / 'first.db',root / 'second.db']
            with closing(sqlite3.connect(seed)) as original:
                expected = original.execute('SELECT * FROM stock_movements').fetchall()
                for path in paths:
                    with closing(sqlite3.connect(path)) as copy:
                        original.backup(copy)
            original_migration = migrate.migrate_version_21
            def interrupted(db):
                original_migration(db)
                raise RuntimeError('fixture migration interruption')
            with patch.object(migrate,'migrate_version_21',interrupted), self.assertRaises(RuntimeError):
                test_products.upgrade_test_database(paths[0])
            with closing(sqlite3.connect(paths[0])) as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (20,))
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_outbox'").fetchall())
            installations, entities, branches = [], [], []
            for path in paths:
                self.assertTrue(test_products.upgrade_test_database(path))
                self.assertFalse(test_products.upgrade_test_database(path))
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute('SELECT * FROM stock_movements').fetchall(),expected)
                    self.assertEqual(db.execute('SELECT count(*) FROM sync_outbox').fetchone(),(0,))
                    installations.append(db.execute('SELECT installation_id,device_id FROM sync_installation').fetchone())
                    entities.append(db.execute("SELECT global_id FROM sync_entities WHERE entity_type='products' AND local_id=1").fetchone())
                    branches.append(db.execute('SELECT global_id FROM sync_branches ORDER BY local_id').fetchall())
            self.assertNotEqual(installations[0][0],installations[1][0])
            self.assertNotEqual(installations[0][1],installations[1][1])
            self.assertNotEqual(entities[0],entities[1])
            self.assertEqual(branches[0],branches[1])
            demo = root / 'demo.db'
            prepare_browser_fixture(demo)
            with closing(sqlite3.connect(demo)) as db:
                self.assertEqual(db.execute('SELECT demo FROM sync_installation').fetchone(),(1,))
                self.assertNotEqual(db.execute('SELECT global_id FROM sync_branches WHERE local_id=1').fetchone(),branches[0][0])
