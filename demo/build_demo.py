"""Build a fictional demo store by running the app's own services day by day, up to today.

    python demo/build_demo.py            30 days of trading
    python demo/build_demo.py --days 60  a longer history

It writes demo/data/store.db and prints a random password for the owner and the cashier. Every sale, expense and
person is invented.
"""
import argparse, asyncio, json, os, random, secrets, sqlite3, sys, time
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

parser = argparse.ArgumentParser(description="Build the demo store")
parser.add_argument("--days", type=int, default=30, choices=range(3, 366), metavar="3-365")
parser.add_argument("--until", metavar="YYYY-MM-DDTHH:MM", help="last moment of trading, Pakistan time (default: now)")
parser.add_argument("--replace", action="store_true", help="replace an existing demo store")
options = parser.parse_args()

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "demo" / "data"
WORK.mkdir(exist_ok=True)
FINAL, TARGET = WORK / "store.db", WORK / "building.db"
if FINAL.exists() and not options.replace:
    sys.exit("demo/data/store.db already exists. Use --replace to build a new one.")
TARGET.unlink(missing_ok=True)
PAKISTAN = timezone(timedelta(hours=5))
NOW = datetime.fromisoformat(options.until).replace(tzinfo=PAKISTAN) if options.until else datetime.now(PAKISTAN)
TODAY = NOW.date()
FIRST = TODAY - timedelta(days=options.days)
RISE_DAY = FIRST + timedelta(days=options.days // 2)
OPEN_MINUTES = (NOW.hour - 9) * 60 + NOW.minute - 5      # how long the shop has been open today
LAST = TODAY if OPEN_MINUTES >= 30 else TODAY - timedelta(days=1)
os.environ.update(UTILITY_STORE_DB_PATH=str(TARGET), UTILITY_BACKUP_CONTROL_DIR=str(WORK / "control"),
                  UTILITY_BACKUP_DIRECTORY=str(WORK / "backups"), UTILITY_SYNC_URL="", UTILITY_SYNC_DEVICE_TOKEN="")
sys.path.insert(0, str(ROOT / "backend"))
rnd = random.Random(2026)
DAY, MINUTE = FIRST, 0            # minutes after 04:00 UTC = 9 am in Pakistan


def moment():
    last = 14 * 60 if DAY < TODAY else max(0, OPEN_MINUTES)
    return datetime.combine(DAY, datetime.min.time(), timezone.utc) + timedelta(hours=4, minutes=min(MINUTE, last))


def stamp():
    return moment().strftime("%Y-%m-%d %H:%M:%S")


from sqlalchemy import event
from sqlalchemy.engine import Engine


@event.listens_for(Engine, "connect")
def clock(db, _):
    db.create_function("current_timestamp", 0, stamp)
    db.execute("PRAGMA synchronous=OFF")


from migrate import VERSION_1_DDL
from test_products import upgrade_test_database
from database import DEMO_APPLICATION_ID
with closing(sqlite3.connect(TARGET)) as db, db:
    for statement in VERSION_1_DDL:
        db.execute(statement)
    db.execute("PRAGMA user_version=1")
    db.execute(f"PRAGMA application_id={DEMO_APPLICATION_ID}")
    db.executemany("INSERT INTO branches(branch_code,name,is_active,created_at) VALUES (?,?,1,?)",
                   [(c, n, stamp()) for c, n in [("PF", "Police Foundation"), ("PWD", "PWD"), ("GT", "Ghori Town")]])
upgrade_test_database(TARGET)
import database
from main import app
import auth, payments
from auth import digest


class HistoricalDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return moment().astimezone(tz) if tz else moment().replace(tzinfo=None)


for module in list(sys.modules.values()):
    if getattr(module, "__file__", "") and Path(module.__file__).parent == ROOT / "backend":
        if hasattr(module, "pk_date"):
            module.pk_date = lambda: DAY.isoformat()
        if getattr(module, "datetime", None) is datetime:
            module.datetime = HistoricalDateTime
payments.pk_today = lambda: DAY
auth.utc_now = stamp

tokens = {"owner": secrets.token_urlsafe(32), "cashier": secrets.token_urlsafe(32)}
passwords = {who: f"{secrets.randbelow(900000) + 100000}" for who in tokens}
catalogue = json.loads((ROOT / "demo" / "products.json").read_text(encoding="utf-8"))
inventory = {p["id"]: p for p in catalogue}
with closing(sqlite3.connect(TARGET)) as db, db:
    for number, (who, name, role) in enumerate((("owner", "Dildar Cheema", "OWNER"), ("cashier", "Muhammad Usman", "CASHIER")), 1):
        db.execute("INSERT INTO employees(id,username,full_name,password_hash,role,active,grants) VALUES (?,?,?,?,?,1,'[]')",
                   (number, "demo." + who, name, auth.HASHER.hash(passwords[who]), role))
        db.executemany("INSERT INTO employee_branches(employee_id,branch_id) VALUES (?,?)", [(number, b) for b in ((1, 2, 3) if who == "owner" else (1,))])
        db.execute("INSERT INTO employee_sessions VALUES (?,?,?)", (digest(tokens[who]), number, int(time.time()) + 86400))
    db.executemany("INSERT INTO receiving_accounts(id,branch_id,name,method,identifier_last4,active) VALUES (?,?,?,?,?,1)",
                   [((b - 1) * 4 + n, b, name, method, last4) for b in (1, 2, 3) for n, (name, method, last4) in enumerate((
                       ("Main Cash Register", "CASH", None), ("JazzCash Collections", "JAZZCASH", "DJ01"),
                       ("EasyPaisa Collections", "EASYPAISA", "DE01"), ("Business Bank Account", "BANK_TRANSFER", "DB01")), 1)])
byid = {p["id"]: p for p in catalogue}

jar = {w: "cheema_session_" + digest(str(TARGET))[:14] + "=" + t for w, t in tokens.items()}
cookie, branch, calls = jar["owner"], 1, 0
codes = {1: "PF", 2: "PWD", 3: "GT"}
accounts = {b: [(b - 1) * 4 + i for i in (1, 2, 3, 4)] for b in (1, 2, 3)}
prices, suppliers, customers, profiles, recipes = {}, {}, {}, {}, {}
async def call(path, body=None, method=None):
    global calls
    path,_,query = path.partition("?")
    messages=[]
    async def receive():
        return {"type":"http.request","body":json.dumps(body).encode()}
    async def send(message):
        messages.append(message)
    await app({"type":"http","method":method or ("GET" if body is None else "POST"),
               "path":path,"query_string":query.encode(),
               "headers":[(b"content-type",b"application/json"),(b"cookie",cookie.encode()),
                          (b"x-branch-id",str(branch).encode())],
               "client":("127.0.0.1",12345)},receive,send)
    result=json.loads(b"".join(m.get("body",b"") for m in messages))
    status=messages[0]["status"]
    if status != 200:
        raise RuntimeError((DAY.isoformat(),branch,path,status,result))
    calls+=1
    return result


async def write(path, **values):
    if path.startswith(("/employment","/attendance","/payroll","/udhaar","/chakki")):
        values.setdefault("reason","Branch source documents and quantities checked")
    return await call(path, {"operation_id":str(uuid4()),**values})


def cash(amount, method=0, reference=None):
    item={"method":["CASH","JAZZCASH","EASYPAISA","BANK_TRANSFER"][method],
          "account_id":accounts[branch][method],"amount":str(amount)}
    if method==0:
        item["cash_received"]=str(amount)
    else:
        item["transaction_reference"]=reference or uuid4().hex
    return item


def line(i,q):
    return {"product_id":i,"quantity":str(q),"unit":prices[branch][i]["unit"],
            "expected_price":prices[branch][i]["selling_price"]}


async def expense(category,amount,description):
    result=await write("/expenses",category_id=category,account_id=accounts[branch][0],
                       amount=str(amount),description=description,state="PAID_CASH")
    with database.engine.connect() as db:
        row=db.exec_driver_sql("SELECT id FROM journal_entries WHERE reference_type='EXPENSE_CASH' AND reference_id=?",
                               (str(result["id"]),)).scalar()
    return row


async def production():
    e=await expense(3,180,"Mill electricity allocation")
    assert e
    b=await write("/chakki/batches",recipe_id=recipes[branch],reason="Wheat milling shift")
    path=f"/chakki/batches/{b['id']}"
    await write(path+"/start",inputs=[{"product_id":1,"kg":"30"}],reason="Store wheat issued to mill")
    out=[{"product_id":2,"kg":"27"},{"product_id":10,"kg":"2"}]
    await write(path+"/measure",outputs=out,normal_loss="1",reason="Actual yield weighed")
    await write(path+"/complete",outputs=out,normal_loss="1",costs=[{"journal_id":e,"account":"EXP_ELECTRICITY","amount":"180"}],
                costs_complete=True,reason="Yield and allocated electricity verified")


async def transfer(source,dest,kind,complete):
    global branch
    branch=source
    vals={"destination":codes[dest],"kind":kind,"due":(DAY+timedelta(days=2)).isoformat(),
          "reason":"Scheduled replenishment" if kind=="STOCK" else "Branch cash float"}
    if kind=="STOCK":
        vals["lines"]=[{"product_id":2,"quantity":"10","unit":"kg"}]
    else:
        vals.update(amount="3000",source_account=accounts[source][0],destination_method="CASH")
    t=await write("/branch-transfers",**vals)
    path=f"/branch-transfers/{t['id']}/actions"
    for action in ("SUBMIT","APPROVE","DISPATCH"):
        await write(path,action=action,reason="Transfer checked",**({"confirmed":True,"reference":f"TR-{DAY}-{source}-{dest}"} if kind=="FUNDS" and action=="DISPATCH" else {}))
    if complete:
        branch=dest
        if kind=="FUNDS":
            await write(path,action="RECEIVE",amount="3000",destination_account=accounts[dest][0],confirmed=True,
                        reference=f"RCV-{DAY}-{source}-{dest}",reason="Cash independently counted")
        else:
            items=(await call("/branch-transfers"))["items"]
            item=next(x for x in items if x["id"]==t["id"])
            key=next(e for e in item["events"] if e["action"]=="DISPATCH")["data"]["lines"][0]["product"]
            await write(path,action="RECEIVE",lines=[{"product":key,"quantity":"10","unit":"kg"}],reason="Goods independently counted")


# What a normal shelf holds: (full shelf, how much is first bought)
SPICY = {24: 2, 26: 2, 28: 2, 29: 2, 36: 2, 37: 2}


def shelf(p):
    i = p["id"]
    if p["product_type"] == "SERVICE":
        return 0
    if i in (1, 2): return 700
    if i in (11, 12): return 260
    if 3 <= i <= 10: return 90
    if 13 <= i <= 20: return 110
    if 21 <= i <= 47: return SPICY.get(i, 8)
    if 48 <= i <= 59: return 48
    if i in (60, 62, 64): return 60
    if i in (61, 63): return 24
    if i in (65, 66): return 90
    if i == 67: return 12
    if 68 <= i <= 72: return 14
    if i in (73, 74): return 18
    if i == 75: return 260
    return {76: 50, 77: 40, 78: 90}.get(i, 20)


GROUPS = [(2, [5, 10, 10, 20], 34), (11, [1, 2, 5], 16), (12, [1, 2, 5], 14), (75, [1, 2, 5], 26), (3, [2, 5], 6), (8, [1, 2], 5),
          (9, [1, 2], 5), (4, [.5, 1], 8), (14, [1, 2], 10), (15, [1, 2], 12), (16, [1, 2], 10), (17, [.5, 1], 5), (18, [1, 2], 8),
          (19, [1], 4), (20, [.5, 1], 3), (13, [2, 5], 5), (60, [1, 2], 13), (61, [1], 7), (62, [1, 2], 6), (64, [1, 2], 8), (65, [1, 2], 10),
          (66, [1], 7), (67, [.25, .5], 4), (73, [.1, .25, .5], 14), (74, [.05, .1], 2), (78, [1, 2], 7), (76, [.5, 1], 5), (77, [.5, 1], 3),
          (6, [2, 5], 4), (7, [1, 2], 2), (5, [1, 2], 3), (10, [5], 3), (79, [.25, .5], 4), (80, [.25, .5], 3), (81, [.25], 2), (82, [.25], 2),
          (68, [.1, .25], 5), (69, [.1, .25], 3), (70, [.1, .25], 4), (71, [.1], 3), (72, [.1, .25], 3), (87, [.05, .1], 3)]
GROUPS += [(i, [.025, .05, .1, .25] if SPICY.get(i) is None else [.01, .025, .05], 3) for i in range(21, 48)]
GROUPS += [(i, [1, 1, 2], 3) for i in range(48, 60)]
WEIGHTS = [g[2] for g in GROUPS]
left = {b: {} for b in (1, 2, 3)}


def season(day):
    return 1.0 + (.12 if day.day <= 7 else 0) + (.08 if day.weekday() >= 5 else 0)


def basket(big=1.0):
    chosen = {}
    for pid, sizes, _ in rnd.choices(GROUPS, WEIGHTS, k=rnd.choice([2, 3, 4, 5, 5, 6, 7, 8])):
        q = Decimal(str(rnd.choice(sizes)))
        if left[branch].get(pid, 0) - q > Decimal("0.5") and pid not in chosen:
            chosen[pid] = q
    if not chosen:
        chosen[2] = Decimal(5)
    for pid, q in chosen.items():
        left[branch][pid] -= q
    return [line(pid, format(q, "f")) for pid, q in chosen.items()]


async def sale(items, method=0, credit=None, pending=False):
    global cookie
    cookie = jar["cashier" if branch == 1 else "owner"]
    try:
        total = (await call("/pos/quote", {"items": items}))["total"]
        pay = [] if credit else [cash(total, method)]
        if pay and method == 0 and rnd.random() < .5:
            pay[0]["cash_received"] = str((int(Decimal(total)) // 500 + 1) * 500)
        if pay and method:
            pay[0]["transaction_reference"] = f"{['','JC','EP','BT'][method]}{DAY:%y%m%d}{rnd.randrange(10**7):07}{calls % 1000:03}"
        bill = await write("/pos/sales", items=items, payments=pay, **({"credit": {"customer_id": credit}} if credit else {}))
    finally:
        cookie = jar["owner"]
    if method and not credit and not pending:
        for p in (await call("/payments/verification"))["records"]:
            if p["sale_id"] == bill["id"]:
                await write(f"/payments/{p['id']}/decision", decision="VERIFIED", confirmed=True, reason="Receiving account reference checked")
        await write(f"/payments/invoices/{bill['id']}/release")
    return bill, Decimal(total)


async def grinding(finish=True):
    product, grain, kg = rnd.choice([(83, "Wheat", 20), (83, "Wheat", 25), (83, "Wheat", 40), (84, "Maize", 20)])
    order = await write("/chakki/orders", product_id=product, grain=grain, kg=str(kg),
                        customer=rnd.choice(["Naveed Akhtar", "Bashir Ahmed", "Rukhsana Bibi", "Tariq Mehmood", "Shabana Kausar"]),
                        phone="", reason="Customer-owned grain in labelled bag")
    path, rate = f"/chakki/orders/{order['id']}", Decimal(prices[branch][product]["selling_price"])
    await write(path + "/payments", payments=[cash(rate * kg)])
    if finish:
        out = str(kg - Decimal("0.5"))
        await write(path + "/custody", action="PROCESSING", reason="Grinding started")
        await write(path + "/custody", action="READY", output=out, reason="Actual flour weighed")
        await write(path + "/custody", action="COLLECTED", returned=out, reason="Customer collected labelled bag")


def balance(method):
    with database.engine.connect() as db:
        return Decimal(db.exec_driver_sql("SELECT coalesce(sum(cast(amount as integer)),0) FROM general_ledger WHERE branch_id=? AND code=?",
                                          (branch, f"FUNDS:{accounts[branch][method]}")).scalar_one()) / 100


bills = {b: [] for b in (1, 2, 3)}             # supplier bills still to pay: [purchase, remaining]


async def restock(share=.55):
    stock = {p["id"]: p for p in await call("/products")}
    for n, ids in enumerate(([*range(1, 11), 75, 76, 77, 78], range(11, 21), [*range(21, 75), *range(79, 83), 87])):
        need = [(i, int(shelf(byid[i]) - Decimal(stock[i]["stock_quantity"]))) for i in ids
                if Decimal(stock[i]["stock_quantity"]) < Decimal(shelf(byid[i])) * Decimal(str(share))]
        need = [(i, q) for i, q in need if q >= 1]
        if not need:
            continue
        draft = await write("/purchases/drafts", supplier_id=suppliers[branch][n], invoice=f"{codes[branch]}-{DAY:%y%m%d}-{n+1}",
                            purchase_date=DAY.isoformat(), discount="0", freight=str(rnd.choice([200, 300, 400])),
                            lines=[{"product_id": i, "quantity": str(q), "unit": byid[i]["unit"], "unit_cost": costs[i]} for i, q in need])
        got = await write(f"/purchases/drafts/{draft['id']}/receive")
        owed = sum((Decimal(costs[i]) * q for i, q in need), Decimal(0))
        bills[branch].append([got["id"], owed])
    for p in await call("/products"):
        left[branch][p["id"]] = Decimal(p["stock_quantity"] or 0)


async def settle():
    """Pay the oldest supplier bills from whatever each account can spare."""
    for method, spare in ((3, 60000), (1, 15000), (2, 15000), (0, 90000)):
        can = (balance(method) - spare).quantize(Decimal(1), rounding="ROUND_DOWN")
        while can >= 2000 and bills[branch]:
            purchase, owed = bills[branch][0]
            amount = min(can, owed)
            ref = {} if method == 0 else {"reference": f"SUP-{codes[branch]}-{DAY:%y%m%d}-{rnd.randrange(10**6):06}"}
            paid = await write(f"/purchases/{purchase}/payments", account_id=accounts[branch][method],
                               method=["CASH", "JAZZCASH", "EASYPAISA", "BANK_TRANSFER"][method], amount=str(amount), **ref)
            if method:
                await write(f"/purchases/{purchase}/payments/{paid['id']}/decision", decision="VERIFIED", reason="Outgoing payment matched")
            can -= amount
            if owed == amount:
                bills[branch].pop(0)
            else:
                bills[branch][0][1] = owed - amount


costs = {i: str(Decimal(inventory[i]["purchase_price"]) / 100) for i in byid}
RISES = {2: ".94", 11: ".93", 75: ".9", 60: ".95", 15: ".94", 73: ".92"}      # these were cheaper in the first half
tabs = {b: [] for b in (1, 2, 3)}              # Udhaar bills still open: (customer, sale, total, day)
NAMES = ["Hamza Farooq", "Fatima Zahra", "Sadia Iqbal", "Ahmed Raza", "Nasreen Akhtar", "Khalid Mehmood"]
PEOPLE = {1: ["Ali Raza", "Muhammad Bilal", "Muhammad Usman"], 2: ["Usman Tariq", "Imran Shah", "Hassan Ali"],
          3: ["Faisal Ahmed", "Bilal Hussain", "Kamran Akmal"]}
WAGES = [30000, 31000, 38000]


async def bootstrap():
    global branch
    for branch in (1, 2, 3):
        for p in catalogue:
            o, down = inventory[p["id"]], Decimal(RISES.get(p["id"], "1"))
            fields = dict(product_type=p["product_type"], purchase_price=str((Decimal(o["purchase_price"]) / 100 * down).quantize(Decimal("0.01"))),
                          selling_price=str((Decimal(o["selling_price"]) / 100 * down).quantize(Decimal(1)) if p["id"] in RISES else Decimal(o["selling_price"]) / 100),
                          stock_quantity=str(shelf(p)), minimum_stock=str(int(shelf(p) * .2)))
            if branch == 1:
                named = {k: p[k] for k in ("name", "name_urdu", "category", "barcode", "unit", "brand", "pack_size", "pack_unit")}
                if named["pack_size"] is not None:
                    named["pack_size"] = str(Decimal(named["pack_size"]) / 1000)
                made = await call("/products", {**named, **fields})
                assert made["id"] == p["id"]
            else:
                await call(f"/inventory/{p['id']}", fields)
        for p in await call("/products"):
            costs[p["id"]] = str(p["purchase_price"])
        prices[branch] = {p["id"]: p for p in await call("/products")}
        for a, amount in zip(accounts[branch], ([120000, 25000, 15000, 200000], [90000, 18000, 12000, 140000], [75000, 12000, 8000, 110000])[branch - 1]):
            await write("/accounting/opening-balances", account_code=f"FUNDS:{a}", amount=str(amount),
                        effective_date=DAY.isoformat(), reason="Illustrative owner-verified opening balance")
        suppliers[branch] = [(await call("/suppliers", {"name": f"{n} {codes[branch]}", "branch_ids": [branch]}))["id"]
                             for n in ("Al Madina Grain Traders", "Punjab Rice Mills", "Rehman Karyana Distributors")]
        customers[branch] = [(await write("/udhaar/customers", name=n, phone=f"0300000{branch}{i:03}", terms_days=10, credit_limit="60000",
                                          reason="Household monthly grocery account"))["id"] for i, n in enumerate(NAMES)]
        profiles[branch] = []
        for i, n in enumerate(PEOPLE[branch]):
            p = await write("/employment", name=n, joined=DAY.isoformat(), **({"login_id": 2} if branch == 1 and i == 2 else {}))
            await write(f"/employment/{p['id']}/terms", effective=DAY.isoformat(), designation=["Helper", "Mill operator", "Cashier"][i],
                        status="ACTIVE", kind="MONTHLY", rate=str(WAGES[i]), preference="CASH", scheduled_minutes=480,
                        overtime_percent=150, paid_weekly_holiday=True, policy_confirmed=True)
            profiles[branch].append(p["id"])
        recipes[branch] = (await write("/chakki/recipes", name="Whole wheat atta and bran", inputs=[1], outputs=[2, 10], byproducts=[10],
                                       minimum_yield=70, maximum_yield=100, tolerance="1", method="WEIGHT", reason="Measured mill specification"))["id"]


async def monthly_costs():
    d, m, hot = DAY.day, DAY.month, DAY.month in (5, 6, 7, 8, 9)
    if d == 5: await expense(5, 10000 + (4 - branch) * 2000, "Monthly shop rent")
    if d == 12: await expense(3, (5200 if hot else 3300) + (4 - branch) * 500 + rnd.randrange(0, 600, 10), "Monthly electricity bill")
    if d == 3: await expense(9, 1200 + rnd.randrange(0, 900, 50), "Paper and plastic bags")
    if d == 7: await expense(10, 450 + rnd.randrange(0, 250, 10), "Cleaning supplies")
    if d == 8: await expense(4, 600 + (300 if hot else 0), "Drinking water bottles")
    if d == 9: await expense(11, 1500 + branch * 100, "Internet and telephone bill")
    if d == 18: await expense(12, 250 + rnd.randrange(0, 300, 10), "Receipt rolls and registers")
    if d == 21 and (m + branch) % 3 == 0: await expense(7, 2500 + rnd.randrange(0, 2500, 100), "Chakki stone dressing and service")
    if d == 24 and (m + branch) % 4 == 0: await expense(8, 900 + rnd.randrange(0, 1600, 50), "Weighing scale and fan repair")
    if d == 27: await expense(13, 300 + rnd.randrange(0, 700, 20), "Small shop expenses")


def daily_people():
    for n, person in enumerate(profiles[branch]):
        roll = rnd.random()
        status = "PAID_LEAVE" if roll < .015 else "UNPAID_LEAVE" if roll < .022 else "PRESENT"
        yield person, status


async def payday():
    for n, person in enumerate(profiles[branch]):
        pay = await write("/payroll", profile_id=person, start=max(DAY.replace(day=1), FIRST).isoformat(), end=DAY.isoformat(), reason="Monthly salary review")
        for action in ("SUBMIT", "APPROVE"):
            await write(f"/payroll/{pay['id']}/transition", action=action, reason="Salary calculation approved")
        with database.engine.connect() as db:
            net = Decimal(db.exec_driver_sql("SELECT net FROM payroll_runs WHERE id=?", (pay["id"],)).scalar_one()) / 100
        await write(f"/payroll/{pay['id']}/payments", account_id=accounts[branch][0], amount=str(net), reason="Salary cash handed over")


async def raise_prices():
    now = {p["id"]: p for p in await call("/products")}
    await write("/pricing/updates", reason="New supplier rates", changes=[{
        "product_id": i, "previous_purchase_price": now[i]["purchase_price"], "previous_selling_price": now[i]["selling_price"],
        "purchase_price": str(Decimal(inventory[i]["purchase_price"]) / 100), "selling_price": str(Decimal(inventory[i]["selling_price"]) / 100)}
        for i in RISES])


async def main():
    global DAY, MINUTE, branch
    began = time.time()
    await bootstrap()
    i = 0
    while DAY <= LAST:
        MINUTE, sessions, closing_day = 0, {}, DAY < TODAY
        month_end = (DAY + timedelta(days=1)).day == 1
        for branch in (1, 2, 3):
            if DAY == RISE_DAY:
                await raise_prices()
                for n in RISES: costs[n] = str(Decimal(inventory[n]["purchase_price"]) / 100)
            if closing_day:
                sessions[branch] = (await write("/closing/open", account_id=accounts[branch][0], day=DAY.isoformat(), actual=str(balance(0)),
                                                verified=True, reason="Counted opening cash"))["id"]
            if i % 4 == branch % 4 or i == 0:
                await restock(.75 if season(DAY) > 1.2 else .55)
            listed = await call("/products")
            prices[branch] = {p["id"]: p for p in listed}
            left[branch] = {p["id"]: Decimal(p["stock_quantity"] or 0) for p in listed}
            for person, status in daily_people():
                await write("/attendance", profile_id=person, day=DAY.isoformat(), status=status, minutes=480 if status == "PRESENT" else 0,
                            approved=True, reason="Shift register checked")
        MINUTE = 15
        open_for = 640 if DAY < TODAY else min(640, OPEN_MINUTES - 15)
        plan = []
        for b, normal in ((1, 13), (2, 11), (3, 11)):
            count = max(3, round((normal * season(DAY) + rnd.choice([-2, -1, 0, 0, 1, 2])) * open_for / 640))
            for _ in range(count):
                roll = rnd.random()
                plan.append((b, "credit" if roll < .09 else 1 if roll < .18 else 2 if roll < .25 else 3 if roll < .30 else 0))
            plan.append((b, "meal")); plan.append((b, "costs"))
            if i % 3 == b % 3: plan.append((b, "grind"))
            if i % 7 == b: plan.append((b, "mill"))
            if i % 2 == 0: plan.append((b, "tea"))
            plan.append((b, "collect"))
        rnd.shuffle(plan)
        step = open_for / len(plan)
        for n, (branch, what) in enumerate(plan):
            MINUTE = int(15 + n * step + rnd.random() * step * .9)
            if what == "meal": await expense(1, 420 + rnd.randrange(0, 260, 10), "Lunch for counter and mill staff")
            elif what == "tea": await expense(2, 120 + rnd.randrange(0, 120, 10), "Tea and biscuits")
            elif what == "costs": await monthly_costs()
            elif what == "grind": await grinding()
            elif what == "mill":
                await expense(6, 450 + rnd.randrange(0, 400, 10), "Goods delivery to store")
                await production()
                left[branch][1] -= 30
            elif what == "collect":
                due = [t for t in tabs[branch] if (DAY - t[3]).days >= 8 and not (t[0] == customers[branch][3] and (TODAY - DAY).days <= 28)][:2]
                for t in due:
                    await write(f"/udhaar/customers/{t[0]}/repayments", payment=cash(t[2]), invoice_ids=[with_sale(t[1])])
                    tabs[branch].remove(t)
            elif what == "credit":
                who = rnd.choice(customers[branch])
                if sum(t[2] for t in tabs[branch] if t[0] == who) < 25000:
                    bill, total = await sale(basket(), credit=who)
                    tabs[branch].append((who, bill["id"], total, DAY))
                else: await sale(basket())
            else: await sale(basket(), method=what, pending=DAY == TODAY and what == 2)
        MINUTE = 30 + open_for
        for branch in (1, 2, 3):
            if month_end: await payday()
            if i % 4 == (branch + 1) % 4: await settle()
            if DAY.day == 20 and balance(0) > 60000:
                await write("/funds/equity/WITHDRAWAL", account_id=accounts[branch][0], amount=str(6000 + (3 - branch) * 2000), reason="Owner personal withdrawal")
        if DAY.day == 17:
            done = (TODAY - DAY).days > 5
            await transfer(1, 2, "STOCK", done)
            await transfer(2, 3, "FUNDS", done)
        MINUTE = 720
        if closing_day:
            for branch in (1, 2, 3):
                view = await call(f"/closing?day={DAY}")
                drawer = next(r for b in view["branches"] for r in b["registers"] if r["id"] == accounts[branch][0])
                await write(f"/closing/{sessions[branch]}/counts", actual=str(Decimal(drawer["session"]["expected"]) / 100), reason="Till counted at closing")
                for state in ("UNDER_REVIEW", "APPROVED"):
                    await write(f"/closing/{sessions[branch]}/review", state=state, reason="Receipts and drawer count checked")
        if i % 5 == 0:
            print(f"{DAY}  {i + 1} of {(LAST - FIRST).days + 1} days", flush=True)
        DAY += timedelta(days=1); i += 1
    with database.engine.begin() as db:
        db.exec_driver_sql("DELETE FROM employee_sessions")
    database.engine.dispose()
    os.replace(TARGET, FINAL)
    (WORK / "passwords.txt").write_text("".join(f"demo.{who}: {word}\n" for who, word in passwords.items()), encoding="utf-8")
    print(f"Demo store ready in {time.time() - began:.0f} seconds. Sign in with:")
    for who, word in passwords.items():
        print(f"  demo.{who}  {word}")


def with_sale(sale_id):
    with database.engine.connect() as db:
        return db.exec_driver_sql("SELECT id FROM credit_entries WHERE sale_id=? AND kind='SALE'", (sale_id,)).scalar_one()


asyncio.run(main())
