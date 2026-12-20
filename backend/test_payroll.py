import unittest

import test_finance
from accounting import pk_date


class PayrollTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_finance.FundsTests.setUp
    request = test_finance.FundsTests.request
    key = test_finance.FundsTests.key
    cash = test_finance.FundsTests.cash
    wallet = test_finance.FundsTests.wallet
    balance = test_finance.FundsTests.balance

    async def send(self,url,**data):
        status,result=await self.request("POST",url,self.key(reason="Approved fixture",**data))
        self.assertEqual(status,200,result)
        return result["id"]

    async def employee(self,kind="HOURLY",rate="60",**kwargs):
        identity = await self.send("/employment",name="Fixture operator",joined=pk_date(),**kwargs)
        await self.send(f"/employment/{identity}/terms",effective=pk_date(),designation="Operator",status="ACTIVE",
                        kind=kind,rate=rate,preference="CASH",scheduled_minutes=480,overtime_percent=150,
                        paid_weekly_holiday=True,policy_confirmed=True)
        return identity

    async def test_monthly_without_attendance_and_late_attendance_invalidates_draft(self):
        from calendar import monthrange
        from datetime import date
        from fractions import Fraction
        from inventory_costing import rounded_ratio
        profile=await self.employee("MONTHLY","31000")
        draft=await self.send("/payroll",profile_id=profile,start=pk_date(),end=pk_date())
        today=date.fromisoformat(pk_date())
        value=Fraction(3100000,monthrange(today.year,today.month)[1])
        result=(await self.request("GET","/payroll"))[1]["runs"][0]
        self.assertEqual(result["basic"],rounded_ratio(value.numerator,value.denominator))
        await self.send(f"/payroll/{draft}/transition",action="SUBMIT")
        await self.send(f"/payroll/{draft}/transition",action="APPROVE")
        self.assertEqual((await self.request("GET","/payroll"))[1]["runs"][0]["state"],"APPROVED")

    async def test_monthly_new_attendance_invalidates_pending_draft(self):
        profile=await self.employee("MONTHLY","31000")
        draft=await self.send("/payroll",profile_id=profile,start=pk_date(),end=pk_date())
        await self.send(f"/payroll/{draft}/transition",action="SUBMIT")
        await self.send("/attendance",profile_id=profile,day=pk_date(),status="ABSENT",approved=True)
        status,_=await self.request("POST",f"/payroll/{draft}/transition",self.key(action="APPROVE",reason="Fixture"))
        self.assertEqual(status,409)

    async def test_approved_hourly_salary_advance_and_partial_payment(self):
        profile = await self.employee()
        cash = await self.cash()
        wallet = await self.wallet()
        await self.send(f"/employment/{profile}/advances",account_id=cash,amount="20")
        body = self.key(profile_id=profile,start=pk_date(),end=pk_date(),reason="Fixture payroll",bonus="10",
                        allowance="5",deductions="5",recovery="20")
        self.assertEqual((await self.request("POST","/payroll",body))[0],422)
        await self.send("/attendance",profile_id=profile,day=pk_date(),status="PRESENT",minutes=120,overtime=60,approved=True)
        status,draft = await self.request("POST","/payroll",body)
        self.assertEqual(status,200,draft)
        self.assertEqual(await self.request("POST","/payroll",body),(200,draft))
        self.assertEqual((await self.request("POST","/payroll",{**body,"operation_id":self.key()["operation_id"]}))[0],409)
        route = f"/payroll/{draft['id']}"
        await self.send(route+"/transition",action="SUBMIT")
        self.assertEqual((await self.balance())["EXP_SALARIES"],0)
        await self.send(route+"/transition",action="APPROVE")
        summary=(await self.request("GET","/payroll"))[1]["runs"][0]
        self.assertEqual(tuple(summary[x] for x in ("basic","overtime","gross","net","outstanding")),(12000,9000,22500,20000,20000))
        await self.send(route+"/payments",account_id=cash,amount="50")
        digital=await self.send(route+"/payments",account_id=wallet,amount="150",reference="TEST-PAYROLL-1")
        self.assertEqual((await self.balance())["OUTSTANDING_SALARIES"],-15000)
        await self.send(f"/payroll/payments/{digital}/decision",status="CONFIRMED",checked=True)
        result=await self.balance()
        self.assertEqual((result["EXP_SALARIES"],result["OUTSTANDING_SALARIES"],result["EMPLOYEE_ADVANCES"]),(22500,0,0))
        self.assertEqual((await self.request("GET","/payroll"))[1]["runs"][0]["state"],"PAID")
        status, dashboard = await self.request("GET","/owner-dashboard?period=today")
        self.assertEqual(status, 200, dashboard)
        payroll = {row["metric"]: row["value"] for row in dashboard["operations"] if row["section"] == "Payroll"}
        self.assertEqual((payroll["Confirmed salary payments"], payroll["Confirmed employee advances"]), ("20000", "2000"))
        self.assertEqual((await self.request("POST",route+"/transition",self.key(action="REVERSE",reason="Fixture")))[0],409)
        self.assertEqual((await self.request("GET","/payroll?export=csv",cookie=self.cookies["CASHIER"]))[0],403)

    async def test_reversal_and_failed_posting_roll_back(self):
        profile=await self.employee("DAILY","100")
        await self.send("/attendance",profile_id=profile,day=pk_date(),status="HALF_DAY",approved=True)
        draft=await self.send("/payroll",profile_id=profile,start=pk_date(),end=pk_date())
        route=f"/payroll/{draft}/transition"
        await self.send(route,action="SUBMIT")
        with self.engine.begin() as conn:
            conn.exec_driver_sql("""CREATE TRIGGER fixture_salary_failure BEFORE INSERT ON journal_entries
               WHEN NEW.reference_type='PAYROLL_APPROVE' BEGIN SELECT raise(ABORT,'fixture'); END""")
        payload=self.key(action="APPROVE",reason="Fixture")
        with self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.request("POST",route,payload))[0],503)
        self.assertEqual((await self.request("GET","/payroll"))[1]["runs"][0]["state"],"PENDING_APPROVAL")
        with self.engine.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER fixture_salary_failure")
        self.assertEqual((await self.request("POST",route,payload))[0],200)
        self.assertEqual((await self.balance())["EXP_SALARIES"],5000)
        await self.send(route,action="REVERSE")
        self.assertEqual((await self.balance())["EXP_SALARIES"],0)
        self.assertEqual((await self.request("GET","/payroll",cookie=self.cookies["PWD"]))[1]["runs"],[])

    async def test_effective_monthly_rates_and_attendance_only_access(self):
        from calendar import monthrange
        from datetime import date, timedelta
        from fractions import Fraction
        from inventory_costing import rounded_ratio

        today=date.fromisoformat(pk_date())
        yesterday=today-timedelta(days=1)
        profile=await self.send("/employment",name="Fixture monthly worker",joined=str(yesterday))
        common=dict(designation="Operator",status="ACTIVE",kind="MONTHLY",preference="CASH",scheduled_minutes=480,
                    overtime_percent=0,paid_weekly_holiday=True,policy_confirmed=True)
        for day, rate in ((yesterday,"30000"),(today,"60000")):
            await self.send(f"/employment/{profile}/terms",effective=str(day),rate=rate,**common)
            await self.send("/attendance",profile_id=profile,day=str(day),status="PRESENT",minutes=480,approved=True)
        await self.send("/payroll",profile_id=profile,start=str(yesterday),end=str(today))
        value=Fraction(3000000,monthrange(yesterday.year,yesterday.month)[1])+Fraction(6000000,monthrange(today.year,today.month)[1])
        result=(await self.request("GET","/payroll"))[1]["runs"][0]
        self.assertEqual(result["basic"],rounded_ratio(value.numerator,value.denominator))
        with self.engine.begin() as conn:
            conn.exec_driver_sql("""UPDATE employees SET role='BRANCH_MANAGER',grants='["attendance"]' WHERE username='fixture.cashier'""")
        cookie=self.cookies["CASHIER"]
        people=(await self.request("GET","/employment",cookie=cookie))[1]["profiles"]
        self.assertEqual(people,[{"id":profile,"name":"Fixture monthly worker"}])
        self.assertEqual((await self.request("GET","/payroll",cookie=cookie))[0],403)
