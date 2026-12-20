"""Central owner authentication, coverage, accounting and transfer report tests."""
from contextlib import closing
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory
from time import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from argon2 import PasswordHasher, Type

from central_sync import create_app, utc
from central_owner import OWNER_COOKIE, OWNER_HASHER
from accounting import pk_date
from sync_protocol import BRANCHES
from test_central_sync import listener


ORIGIN = "http://127.0.0.1:5173"
OWNER = "central.owner"
PASSWORD = "a-private-fixture-password"


def _record(kind, payload, dependencies=None, entity_id=None):
    return {
        "entity_id": entity_id or uuid4().hex, "event_type": kind, "dependencies": dependencies or {}, "payload": payload,
    }


def _status_report():
    today = date.fromisoformat(pk_date())
    return {
        "schema_version": 23, "last_event_sequence": 0,
        "first_business_date": (today - timedelta(days=60)).isoformat(),
        "last_business_date": today.isoformat(), "pending_events": 0, "failed_events": 0,
        "inventory": [{
            "product_id": "c" * 32, "name": "Fixture Flour", "category": "Flour", "unit": "kg",
            "quantity_micro": 1000, "minimum_micro": 1000, "carrying_paisa": 1500,
        }],
        "catalogue": [{
            "product_id": "c" * 32, "name": "Fixture Flour", "category": "Flour",
            "product_type": "GOODS", "unit": "kg",
        }],
        "accounts": [
            {"account_id": "a" * 32, "code": "FUNDS:1", "category": "ASSET", "method": "CASH"},
            {"account_id": "d" * 32, "code": "SALES", "category": "REVENUE", "method": None},
            {"account_id": "e" * 32, "code": "SERVICES", "category": "REVENUE", "method": None},
            {"account_id": "f" * 32, "code": "COGS", "category": "EXPENSE", "method": None},
            {"account_id": "1" * 32, "code": "INVENTORY", "category": "ASSET", "method": None},
            {"account_id": "2" * 32, "code": "CUSTOMER_RECEIVABLES", "category": "ASSET", "method": None},
            {"account_id": "3" * 32, "code": "CUSTOMER_DEPOSITS", "category": "LIABILITY", "method": None},
            {"account_id": "4" * 32, "code": "INTERBRANCH_STOCK_TRANSIT", "category": "ASSET", "method": None},
            {"account_id": "5" * 32, "code": "OPENING", "category": "EQUITY", "method": None},
        ],
        "attention": [{"section": "Attention", "metric": "Digital customer payments to review", "value": "0", "unit": "count"}],
        "daily_closing": {
            "day": today.isoformat(), "state": "APPROVED", "unclosed_business_days": 0,
            "cash_shortage_paisa": 0, "cash_surplus_paisa": 0,
        },
        "recent_stock_activity": [],
    }


class CentralOwnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="central-owner-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "central.db"
        self.admin_token = secrets.token_urlsafe(40)
        self.app = create_app(self.database, "demo", self.admin_token, web_origins=[ORIGIN])
        self._seed_report()
        self._seed_owner()

    def _seed_owner(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO central_owner_accounts VALUES(?,?,?,?)",
                       (OWNER, OWNER_HASHER.hash(PASSWORD), int(time()), int(time())))

    def _seed_report(self):
        current_date = date.fromisoformat(pk_date())
        today = current_date.isoformat()
        first = (current_date - timedelta(days=60)).isoformat()
        status = _status_report()
        reports = [
            _record("JOURNAL_POSTED", {"business_date": first, "reference_type": "OPENING",
                "lines": [{"account_id": "1" * 32, "code": "INVENTORY", "amount": "6000"},
                          {"account_id": "5" * 32, "code": "OPENING", "amount": "-6000"}]}),
            _record("JOURNAL_POSTED", {"business_date": today, "reference_type": "SALE_RELEASE",
                "lines": [{"account_id": "3" * 32, "code": "CUSTOMER_DEPOSITS", "amount": "2000"},
                          {"account_id": "2" * 32, "code": "CUSTOMER_RECEIVABLES", "amount": "8000"},
                          {"account_id": "d" * 32, "code": "SALES", "amount": "-9000"},
                          {"account_id": "e" * 32, "code": "SERVICES", "amount": "-1000"},
                          {"account_id": "f" * 32, "code": "COGS", "amount": "4000"},
                          {"account_id": "1" * 32, "code": "INVENTORY", "amount": "-4000"}]},
                {"source_id": "b" * 32}),
            _record("JOURNAL_POSTED", {"business_date": today, "reference_type": "CUSTOMER_PAYMENT",
                "lines": [{"account_id": "a" * 32, "code": "FUNDS:1", "amount": "2000"},
                          {"account_id": "3" * 32, "code": "CUSTOMER_DEPOSITS", "amount": "-2000"}]}),
            _record("JOURNAL_POSTED", {"business_date": today, "reference_type": "BRANCH_TRANSFER",
                "lines": [{"account_id": "4" * 32, "code": "INTERBRANCH_STOCK_TRANSIT", "amount": "500"},
                          {"account_id": "1" * 32, "code": "INVENTORY", "amount": "-500"}]}),
            _record("SALE_LINE", {"unit": "kg", "quantity_micro": 1000, "selling_price": 10000, "line_total": 10000},
                    {"sale_id": "b" * 32, "product_id": "c" * 32}, "7" * 32),
            _record("FULFILLMENT_COST", {"quantity": 1000, "carrying_cost": 4000},
                    {"item_id": "7" * 32}),
        ]
        stamp = utc()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO baselines VALUES(?,?,?,?,?,?)",
                       ("PF", "9" * 32, "0" * 64, 0, stamp, "{}"))
            db.execute("""INSERT INTO devices(device_id,branch,installation_id,token_hash,registered_at,
                last_contact,lease,lease_until) VALUES(?,?,?,?,?,?,?,?)""",
                ("9" * 32, "PF", "8" * 32, "unused", stamp, stamp, "leased", int(time()) + 90))
            db.execute("""INSERT INTO central_branch_status(branch,report,received_at,last_successful_sync,
                last_data_coverage,status_sequence,connection_state,connection_observed_at)
                VALUES(?,?,?,?,?,?,'online',?)""",
                ("PF", json.dumps(status), stamp, stamp, today, 0, stamp))
            db.execute("INSERT INTO reconciliation VALUES(?,?,?,?)",
                       ("PF", json.dumps({"inventory": "1500"}), json.dumps({"inventory": "1500"}), stamp))
            for record in reports:
                db.execute("INSERT INTO entities(entity_id,branch,kind,revision,record) VALUES(?,?,?,1,?)",
                           (record["entity_id"], "PF", record["event_type"], json.dumps(record)))

    def request(self, base, path, *, method="GET", body=None, cookie=None, origin=ORIGIN, headers=None):
        request_headers = {"Origin": origin} if origin is not None else {}
        if headers:
            request_headers.update(headers)
        if cookie:
            request_headers["Cookie"] = cookie
        raw = json.dumps(body).encode() if body is not None else None
        if raw is not None:
            request_headers["Content-Type"] = "application/json"
        request = Request(base + path, data=raw, headers=request_headers, method=method)
        try:
            with urlopen(request, timeout=10) as response:
                content = response.read().decode()
                try:
                    content = json.loads(content)
                except ValueError:
                    pass
                return response.status, content, response.headers
        except HTTPError as error:
            content = error.read().decode()
            try:
                content = json.loads(content)
            except ValueError:
                pass
            return error.code, content, error.headers

    def test_owner_auth_is_separate_rate_limited_expiring_and_revocable(self):
        with listener(self.app) as address:
            base = f"http://127.0.0.1:{address[1]}"
            status, _, _ = self.request(base, "/owner/auth/me", origin=ORIGIN)
            self.assertEqual(status, 401)
            status, payload, headers = self.request(base, "/owner/auth/login", method="POST",
                body={"username": OWNER, "password": PASSWORD})
            self.assertEqual(status, 200, payload)
            self.assertEqual(headers["Access-Control-Allow-Origin"], ORIGIN)
            cookie = headers["Set-Cookie"].split(";", 1)[0]
            self.assertTrue(cookie.startswith(OWNER_COOKIE + "="))
            status, session, _ = self.request(base, "/owner/auth/me", cookie=cookie)
            self.assertEqual(status, 200)
            self.assertEqual(session["username"], OWNER)
            self.assertNotIn("token", str(session))

            status, _, _ = self.request(base, "/owner/dashboard?branch=PF&period=today", cookie=cookie)
            self.assertEqual(status, 200)
            status, _, _ = self.request(base, "/owner/auth/logout", method="POST", cookie=cookie)
            self.assertEqual(status, 200)
            status, _, _ = self.request(base, "/owner/auth/me", cookie=cookie)
            self.assertEqual(status, 401)

            status, _, headers = self.request(base, "/owner/auth/login", method="POST",
                body={"username": OWNER, "password": PASSWORD})
            self.assertEqual(status, 200)
            expiring_cookie = headers["Set-Cookie"].split(";", 1)[0]
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("UPDATE central_owner_sessions SET expires_at=? WHERE token_hash=?",
                           (int(time()) - 1, sha256(expiring_cookie.split("=", 1)[1].encode()).hexdigest()))
            status, _, _ = self.request(base, "/owner/auth/me", cookie=expiring_cookie)
            self.assertEqual(status, 401)

            for _ in range(5):
                status, _, _ = self.request(base, "/owner/auth/login", method="POST",
                    body={"username": OWNER, "password": "incorrect-password"})
                self.assertEqual(status, 401)
            status, _, _ = self.request(base, "/owner/auth/login", method="POST",
                body={"username": OWNER, "password": PASSWORD})
            self.assertEqual(status, 429)

        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM central_owner_audit WHERE action='LOGIN_FAILED'").fetchone()[0], 5)
            self.assertEqual(db.execute("SELECT count(*) FROM central_owner_sessions WHERE revoked_at IS NOT NULL").fetchone()[0], 1)

    def test_owner_dashboard_period_totals_transfers_and_incomplete_coverage(self):
        transfer_id = "9" * 32
        line = {"product": "c" * 32, "unit": "kg", "quantity": 1000, "label": "Fixture Flour",
                "milli": "500", "paisa": "0"}
        with closing(sqlite3.connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            for index, action in enumerate(("DRAFT", "SUBMIT", "APPROVE", "DISPATCH"), 1):
                payload = {"transfer_id": transfer_id, "source": "PF", "destination": "PWD",
                           "kind": "STOCK", "action": action, "lines": [line]}
                db.execute("""INSERT INTO central_transfer_events
                    (event_key,transfer_id,branch,source,destination,created_at,payload)
                    VALUES(?,?,?,?,?,?,?)""",
                    (f"{index:032x}", transfer_id, "PF", "PF", "PWD", utc(), json.dumps(payload)))
            db.commit()
            from central_owner import build_dashboard
            result = build_dashboard(db, "all", "today", None, None)
        self.assertEqual(result["summary"]["total_sales"], "10000")
        self.assertEqual(result["summary"]["merchandise_sales"], "9000")
        self.assertEqual(result["summary"]["chakki_service_revenue"], "1000")
        self.assertEqual(result["summary"]["cogs"], "4000")
        self.assertEqual(result["summary"]["gross_profit"], "6000")
        self.assertEqual(result["summary"]["net_profit"], "6000")
        self.assertEqual(result["summary"]["confirmed_cash_receipts"], "2000")
        self.assertEqual(result["summary"]["cash_balance"], "2000")
        self.assertEqual(result["summary"]["receivables"], "8000")
        self.assertEqual(result["summary"]["customer_deposits"], "0")
        self.assertEqual(result["summary"]["stock_in_transit"], "500")
        self.assertEqual(result["transfers"][0]["status"], "DISPATCHED")
        self.assertEqual(result["transfers"][0]["remaining_quantity_lines"], 1)
        self.assertEqual(result["summary"]["total_sales"], "10000")
        self.assertEqual(result["summary"]["net_profit"], "6000")
        self.assertIn("Transfers awaiting receipt", [item["metric"] for item in result["attention"]])
        self.assertEqual(result["branches"][0]["inventory"]["reconciliation"], "match")
        self.assertEqual(result["branches"][0]["best_selling"][0]["gross_profit_paisa"], "6000")
        self.assertFalse(result["coverage"]["complete"])
        self.assertEqual(result["coverage"]["excluded_branches"], ["PWD", "GT"])
        self.assertEqual(result["summary"]["total_sales"], "10000")
        self.assertIn("Internal branch transfers", result["financial_notes"][2])

    def test_wire_accounts_and_operational_metrics(self):
        from central_owner import build_dashboard
        with closing(sqlite3.connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            status = _status_report()
            status["daily_closing"].update(cash_shortage_paisa=400, cash_surplus_paisa=200)
            status["attention"] += [
                {"section":"Attention","metric":"Pending digital verification","value":"800","unit":"paisa"},
                {"section":"Production","metric":"Customer grinding orders collected","value":"3","unit":"count"}]
            def post(kind, lines, day=pk_date()):
                record = _record("JOURNAL_POSTED", {"business_date":day, "reference_type":kind,
                    "lines":[{"account_id":i,"code":c,"amount":str(n)} for i,c,n in lines]})
                db.execute("INSERT INTO entities(entity_id,branch,kind,revision,record) VALUES(?,?,?,?,?)",
                           (record["entity_id"],"PF","JOURNAL_POSTED",1,json.dumps(record)))
            for n, method in enumerate(("JAZZCASH","EASYPAISA","BANK_TRANSFER"), 2):
                key = uuid4().hex
                status["accounts"].append({"account_id":key,"code":f"FUNDS:{n}","category":"ASSET","method":method})
                post("CUSTOMER_PAYMENT", [(key,"FUNDS",100*n),("3"*32,"CUSTOMER_DEPOSITS",-100*n)])
            post("PAYROLL", [(uuid4().hex,"EXP_SALARIES",7500),(uuid4().hex,"OUTSTANDING_SALARIES",-7500)])
            post("EXPENSE", [(uuid4().hex,"EXP_RENT",500),(uuid4().hex,"SUPPLIER_PAYABLE",-500)])
            post("SALE_RELEASE", [("2"*32,"CUSTOMER_RECEIVABLES",1200),("d"*32,"SALES",-1200)],
                 (date.fromisoformat(pk_date())-timedelta(days=1)).isoformat())
            db.execute("UPDATE central_branch_status SET report=?", (json.dumps(status),))
            data = build_dashboard(db,"PF","today",None,None)
            self.assertTrue(data["previous"]["comparable"])
            self.assertEqual(data["previous"]["summary"]["total_sales"],"1200")
            for field, expected in dict(confirmed_jazzcash_receipts=200,confirmed_easypaisa_receipts=300,
                    confirmed_bank_receipts=400,jazzcash_balance=200,easypaisa_balance=300,bank_balance=400,
                    salary_expense=7500,operating_expenses=8000,net_profit=-2000,customer_deposits=900,
                    salary_liabilities=7500,supplier_payables=500,pending_digital_verification=800).items():
                self.assertEqual(data["summary"][field],str(expected),field)
            self.assertEqual(data["branches"][0]["production"][0]["value"],3)
            alerts = {a["metric"]:a["value"] for a in data["attention"]}
            self.assertEqual(alerts["Cash shortages at closing"],"400")
            self.assertEqual(alerts["Cash surpluses at closing"],"200")
            status["accounts"].pop()
            db.execute("UPDATE central_branch_status SET report=?", (json.dumps(status),))
            missing = build_dashboard(db,"PF","today",None,None)
            self.assertFalse(missing["coverage"]["complete"])
            self.assertIsNone(missing["summary"]["bank_balance"])

    def test_one_two_three_offline_and_missing_history(self):
        from central_owner import build_dashboard
        with closing(sqlite3.connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            for branch in ("PWD","GT"):
                key = uuid4().hex
                stamp = utc()
                db.execute("INSERT INTO baselines VALUES(?,?,?,?,?,?)",(branch,key,uuid4().hex*2,0,stamp,"{}"))
                db.execute("""INSERT INTO devices(device_id,branch,installation_id,token_hash,registered_at,
                    last_contact,lease,lease_until) VALUES(?,?,?,?,?,?,?,?)""",
                    (key,branch,uuid4().hex,uuid4().hex,stamp,stamp,uuid4().hex,int(time())+90))
                db.execute("""INSERT INTO central_branch_status SELECT ?,report,received_at,last_successful_sync,
                    last_data_coverage,status_sequence,connection_state,connection_observed_at
                    FROM central_branch_status WHERE branch='PF'""",(branch,))
                db.execute("""INSERT INTO entities(entity_id,branch,kind,revision,record)
                    SELECT lower(hex(randomblob(16))),?,kind,revision,record FROM entities WHERE branch='PF'""",(branch,))
            self.assertTrue(build_dashboard(db,"all","today",None,None)["coverage"]["complete"])
            for branch, expected in zip(("GT","PWD","PF"),("20000","10000",None)):
                db.execute("UPDATE devices SET lease=NULL WHERE branch=?", (branch,))
                db.execute("UPDATE central_branch_status SET received_at=?,connection_state='offline' WHERE branch=?",
                           ("2001-01-01T00:00:00Z",branch))
                data = build_dashboard(db,"all","today",None,None)
                self.assertFalse(data["coverage"]["complete"])
                self.assertEqual(data["summary"]["total_sales"],expected)
                self.assertIsNone(data["previous"]["summary"]["total_sales"])
            data = build_dashboard(db,"PF","custom","2001-01-01","2001-01-02")
            self.assertIsNone(data["summary"]["total_sales"])

    def test_owner_csv_and_filters(self):
        with listener(self.app) as address:
            base = f"http://127.0.0.1:{address[1]}"
            _, _, headers = self.request(base,"/owner/auth/login",method="POST",body={"username":OWNER,"password":PASSWORD})
            cookie = headers["Set-Cookie"].split(";",1)[0]
            path = f"/owner/dashboard.csv?branch=PF&period=custom&start={pk_date()}&end={pk_date()}"
            self.assertEqual(self.request(base,path)[0],401)
            code, csv, headers = self.request(base,path,cookie=cookie)
            self.assertEqual(code,200)
            self.assertIn("total_sales,10000",csv)
            self.assertIn("no-store",headers["Cache-Control"])
            self.assertNotIn(PASSWORD,csv)
            self.assertEqual(self.request(base,"/owner/dashboard?branch=PWD",cookie=cookie)[1]["summary"]["total_sales"],None)
            self.assertEqual(self.request(base,"/owner/dashboard?branch=UNKNOWN",cookie=cookie)[0],422)

    def test_stale_current_branch_is_excluded_without_zero_totals(self):
        from central_owner import build_dashboard
        with closing(sqlite3.connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            report = build_dashboard(db, "PF", "today", None, None, now=time() + 3600)
            self.assertFalse(report["coverage"]["complete"])
            self.assertEqual(report["coverage"]["excluded_branches"], ["PF"])
            self.assertIsNone(report["summary"]["total_sales"])
            self.assertIsNone(report["branches"][0]["inventory"])
            db.execute("UPDATE central_branch_status SET last_data_coverage=NULL")
            self.assertFalse(build_dashboard(db, "PF", "today", None, None)["coverage"]["complete"])

    def test_owner_cors_preflight_and_credentials_do_not_accept_sync_admin_token(self):
        with listener(self.app) as address:
            base = f"http://127.0.0.1:{address[1]}"
            request = Request(base + "/owner/auth/login", headers={
                "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            }, method="OPTIONS")
            with urlopen(request, timeout=10) as response:
                self.assertEqual(response.headers["Access-Control-Allow-Origin"], ORIGIN)
                self.assertIn("POST", response.headers["Access-Control-Allow-Methods"])
            status, _, _ = self.request(base, "/owner/auth/me",
                headers={"Authorization": "Bearer " + self.admin_token})
            self.assertEqual(status, 401)
            status, _, _ = self.request(base, "/owner/auth/login", method="POST",
                body={"username": OWNER, "password": PASSWORD}, origin="https://attacker.example")
            self.assertEqual(status, 403)

    def test_owner_mutations_require_an_allowed_origin_even_with_a_valid_session(self):
        with listener(self.app) as address:
            base = f"http://127.0.0.1:{address[1]}"
            status, _, headers = self.request(base, "/owner/auth/login", method="POST",
                body={"username": OWNER, "password": PASSWORD})
            self.assertEqual(status, 200)
            cookie = headers["Set-Cookie"].split(";", 1)[0]

            status, _, _ = self.request(base, "/owner/backups", method="POST", cookie=cookie,
                origin="https://attacker.example")
            self.assertEqual(status, 403)
            status, _, _ = self.request(base, "/owner/backups", method="POST", cookie=cookie,
                origin=None)
            self.assertEqual(status, 403)

            status, _, _ = self.request(base, "/owner/backups/settings", method="PUT", cookie=cookie,
                origin=ORIGIN, body={"unexpected": True})
            self.assertEqual(status, 422)
            for endpoint, method, size in (
                ("/owner/backups/settings", "PUT", 16_384),
                ("/owner/backups/encryption/confirm", "POST", 4096),
            ):
                with self.subTest(endpoint=endpoint):
                    status, _, _ = self.request(base, endpoint, method=method, cookie=cookie,
                        body={"padding": "x" * size})
                    self.assertEqual(status, 413)


if __name__ == "__main__":
    unittest.main()
