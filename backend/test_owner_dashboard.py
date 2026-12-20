"""Owner dashboard recognition, reporting cutoffs and export tests."""
import csv
from datetime import date, timedelta
import io
import unittest

from accounting import pk_date, post
from owner_dashboard import date_range
import test_udhaar


class OwnerDashboardTests(unittest.IsolatedAsyncioTestCase):
    fixture = test_udhaar.UdhaarTests
    setUp = fixture.setUp
    request = fixture.request
    add = fixture.add
    product_data = fixture.product_data
    key = fixture.key
    post = fixture.post
    cash = fixture.cash
    wallet = fixture.wallet
    profile = fixture.profile
    customer = fixture.customer
    cash_payment = fixture.cash_payment
    checkout = fixture.checkout

    async def dashboard(self, filters='?period=today'):
        status, result = await self.request('GET', '/owner-dashboard' + filters)
        self.assertEqual(status, 200, result)
        return result

    def test_pakistan_period_boundaries(self):
        today = date(2024, 3, 1)
        expected = {
            'today': (today, today), 'yesterday': (date(2024, 2, 29), date(2024, 2, 29)),
            'week': (date(2024, 2, 26), today), 'month': (today, today),
            'previous-month': (date(2024, 2, 1), date(2024, 2, 29)), 'year': (date(2024, 1, 1), today),
        }
        for period, bounds in expected.items():
            with self.subTest(period=period):
                self.assertEqual(date_range(period, None, None, today), bounds)

    async def test_recognition_rankings_receipts_and_closing(self):
        customer = await self.customer()
        item = await self.add()
        cash, wallet = await self.cash(), await self.wallet()
        await self.post('/closing/open', account_id=cash, day=pk_date(), verified=True, actual='0')
        body = self.checkout(item, customer, [self.cash_payment(cash, '25')])
        status, sale = await self.request('POST', '/pos/sales', body)
        self.assertEqual(status, 200, sale)
        payment = {'method': 'JAZZCASH', 'account_id': wallet, 'amount': '15', 'transaction_reference': 'OWNER-DASH-1'}
        claim = await self.post(f'/udhaar/customers/{customer}/repayments', payment=payment)
        summary = (await self.dashboard())['summary']
        self.assertEqual((summary['confirmed_receipts'], summary['digital_receipts'], summary['receivables']), ('2500', '0', '7500'))
        await self.post(f'/udhaar/repayments/{claim}/decision', decision='CONFIRMED')
        with self.engine.begin() as db:
            post(db, 1, 'FIXTURE', 1, 'Branch production loss', None,
                 [('CHAKKI_ABNORMAL_LOSS', 400), ('INVENTORY', -400)])
            post(db, 1, 'FIXTURE', 2, 'Accrued salary', None,
                 [('EXP_SALARIES', 250), ('OUTSTANDING_SALARIES', -250)])
        result = await self.dashboard()
        expected = {'recognized_revenue': '10000', 'cogs': '8400', 'gross_profit': '1600',
                    'operating_expenses': '250', 'salary_expense': '250', 'production_expense': '400', 'net_profit': '1350',
                    'confirmed_receipts': '4000', 'cash_receipts': '2500', 'digital_receipts': '1500', 'credit_sales': '7500',
                    'funds': '4000', 'receivables': '6000', 'outstanding_salaries': '250'}
        self.assertEqual({k: result['summary'][k] for k in expected}, expected)
        self.assertEqual(result['branch_rows'][0]['registers'][0]['state'], 'OPEN')
        product, = result['products']
        self.assertEqual((product['quantity_micro'], product['revenue'], product['gross_profit']), ('1000000', '10000', '2000'))
        for rows in result['trend'].values():
            self.assertEqual((rows[0]['recognized_revenue'], rows[0]['digital_receipts']), ('10000', '1500'))
        status, exported = await self.request('GET', '/owner-dashboard?period=today&export=csv')
        self.assertEqual(status, 200)
        rows = list(csv.reader(io.StringIO(exported.lstrip('\ufeff'))))
        self.assertIn(['recognized_revenue', '100.00', ''], rows)
        self.assertTrue(any(row[-3:] == ['1.000000', '100.00', '20.00'] for row in rows))

    async def test_branch_scope_and_previous_equivalent_period(self):
        today = date.fromisoformat(pk_date())
        yesterday = today - timedelta(days=1)
        with self.engine.begin() as db:
            post(db, 1, 'FIXTURE', 1, 'Past revenue', None, [('SALES', -1200), ('CUSTOMER_RECEIVABLES', 1200)], yesterday.isoformat())
            post(db, 2, 'FIXTURE', 2, 'Assigned elsewhere', None, [('SERVICES', -500), ('CUSTOMER_RECEIVABLES', 500)], today.isoformat())
        result = await self.dashboard('?consolidated=true&period=today')
        self.assertEqual([branch['id'] for branch in result['branches']], [1])
        self.assertEqual(result['summary']['receivables'], '1200')
        self.assertEqual(result['previous']['summary']['recognized_revenue'], '1200')
        self.assertEqual(result['previous']['start'], yesterday.isoformat())
        self.assertEqual((await self.request('GET', '/owner-dashboard?branch_id=2'))[0], 403)
        self.assertEqual((await self.request('GET', '/owner-dashboard?export=csv', cookie=self.cookies['CASHIER']))[0], 403)
        self.assertEqual((await self.request('GET', f'/owner-dashboard?period=custom&start={today}&end={yesterday}'))[0], 422)
        with self.engine.begin() as db:
            db.exec_driver_sql("""INSERT INTO employee_branches SELECT id,2 FROM employees WHERE username='fixture.pf'""")
        both = await self.dashboard('?consolidated=true&period=today')
        self.assertEqual([branch['id'] for branch in both['branches']], [1, 2])
        self.assertEqual(both['summary']['recognized_revenue'], '500')
        historical = await self.dashboard('?consolidated=true&period=yesterday')
        self.assertEqual(historical['summary']['recognized_revenue'], '1200')
        self.assertEqual(historical['summary']['receivables'], '1200')

