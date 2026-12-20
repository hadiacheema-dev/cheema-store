"""Chakki production costing and customer-grain custody."""
from decimal import Decimal
import csv
import io
import json
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from accounting import carrying_paisa, pk_date, post
from api_errors import ApiError
from auth import activity, authorize, permissions
from financial_reports import csv_value
from inventory_costing import costing, remove_cost, rounded_ratio, save_cost
from payments import Allocation, is_held, payment_rows, payment_state, validate_allocations, write_allocations
from pos import release_goods
from purchases import movement, perform, row, stock
from udhaar import approved_remainder

Text = Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=200)]
Kg = Annotated[Decimal,Field(gt=0,le=999999999,decimal_places=3)]
Loss = Annotated[Decimal,Field(ge=0,le=999999999,decimal_places=3)]


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    reason: Text


class Weight(BaseModel):
    product_id: int = Field(gt=0)
    kg: Kg


class Recipe(Operation):
    name: Text
    inputs: list[int] = Field(min_length=1,max_length=20)
    outputs: list[int] = Field(min_length=1,max_length=20)
    byproducts: list[int] = Field(default_factory=list,max_length=20)
    minimum_yield: int = Field(ge=0,le=100)
    maximum_yield: int = Field(ge=0,le=100)
    tolerance: Loss
    method: Literal["WEIGHT"]


class Batch(Operation):
    recipe_id: int


class Start(Operation):
    inputs: list[Weight] = Field(min_length=1,max_length=20)


class Cost(BaseModel):
    journal_id: int = Field(gt=0)
    account: Text
    amount: Decimal = Field(gt=0,max_digits=12,decimal_places=2)


class Complete(Operation):
    outputs: list[Weight] = Field(min_length=1,max_length=20)
    normal_loss: Loss = Decimal(0)
    abnormal_loss: Loss = Decimal(0)
    exception: str = Field(default="",max_length=200)
    costs: list[Cost] = Field(default_factory=list,max_length=30)
    costs_complete: bool = False


class Grinding(Operation):
    product_id: int
    grain: Text
    kg: Kg
    customer: str = Field(default="",max_length=100)
    phone: str = Field(default="",max_length=60)
    expected: datetime | None = None


class Custody(Operation):
    action: Literal["PROCESSING","READY","COLLECTED","CANCELLED"]
    output: Kg | None = None
    returned: Kg | None = None


class OrderPayment(Operation):
    payments: list[Allocation] = Field(min_length=1,max_length=20)


class ServiceCost(Operation):
    costs: list[Cost] = Field(default_factory=list,max_length=30)
    costs_complete: bool = False


def fail(message,status=422):
    raise ApiError(status,"Chakki request refused","chakki_error",message)


def grams(value):
    return int(value.scaleb(3))


def selected(db,table,branch,id):
    item = row(db,f"SELECT * FROM {table} WHERE branch_id=? AND id=?",(branch,id))
    if item is None:
        fail("This record is unavailable at the selected branch.",404)
    return item


def kilograms(db,branch,product):
    item = stock(db,branch,product)
    if item["unit"]!="kg":
        fail("Use active merchandise stocked in kilograms.")
    return item


def event(db,table,column,id):
    return row(db,f"SELECT * FROM {table} WHERE {column}=? ORDER BY id DESC LIMIT 1",(id,))


def assign_costs(db,branch,costs,*,batch=None,order=None):
    allocations = []
    for item in costs:
        amount = int(item.amount.scaleb(2))
        ref = row(db,"""SELECT g.amount FROM general_ledger g LEFT JOIN expense_events ev
            ON g.reference_type='EXPENSE_EVENT' AND CAST(ev.id AS TEXT)=g.reference_id
            WHERE g.entry_id=? AND g.branch_id=? AND g.code=? AND
            ((g.code IN ('EXP_ELECTRICITY','EXP_PACKAGING','EXP_MISC','EXP_MAINTENANCE','EXP_TRANSPORT')
              AND (g.reference_type IN ('EXPENSE_RECOGNIZED','EXPENSE_CASH') OR ev.action='APPROVE')
              AND NOT EXISTS(SELECT 1 FROM expense_events c WHERE c.action='CORRECT' AND c.expense_id=
                CASE WHEN ev.id IS NULL THEN CAST(g.reference_id AS INTEGER) ELSE ev.expense_id END))
              OR (g.code='EXP_SALARIES' AND g.reference_type='PAYROLL_APPROVE' AND NOT EXISTS(SELECT 1 FROM payroll_events z
                     WHERE z.run_id=CAST(g.reference_id AS INTEGER) AND z.action='REVERSE')))""",(item.journal_id,branch,item.account))
        used = db.exec_driver_sql("""SELECT coalesce(sum(a.amount),0) FROM chakki_cost_allocations a
            WHERE a.entry_id=? AND a.code=? AND (a.batch_id IS NULL OR NOT EXISTS
            (SELECT 1 FROM chakki_batch_events e WHERE e.batch_id=a.batch_id AND e.action='CORRECT'))""",
            (item.journal_id,item.account)).scalar_one()
        if not ref or int(ref["amount"])<used+amount:
            fail("Select a supported posted expense or payroll journal with enough unallocated cost.",409)
        db.exec_driver_sql("INSERT INTO chakki_cost_allocations(entry_id,code,amount,batch_id,order_id) VALUES (?,?,?,?,?)",
                           (item.journal_id,item.account,amount,batch,order))
        allocations.append((item.account,-amount))
    return allocations


def register_chakki(app,branch_scope,require_schema):
    def run(session,branch,permission,kind,body,target,write):
        actor=authorize(session,permission)
        def audited(db,key):
            identifier=write(db,actor,key)
            activity(session,"CHAKKI_REASON",identifier,branch,after={"reason":body.reason,"event":kind},operation=key+":reason")
            return identifier
        return perform(session,branch,actor["id"],"CHAKKI_"+kind,body,target,audited)

    @app.post("/chakki/recipes")
    def recipe(body:Recipe,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            if actor["role"]!="OWNER":
                fail("An owner must approve recipe yields and costing.",403)
            if (len(set(body.inputs+body.outputs))!=len(body.inputs)+len(body.outputs)
                or len(set(body.byproducts))!=len(body.byproducts) or not set(body.byproducts)<set(body.outputs)
                or body.minimum_yield>body.maximum_yield or min(body.inputs+body.outputs)<=0):
                fail("Use distinct materials and outputs, at least one primary output, and a valid yield range.")
            for product in body.inputs+body.outputs:
                kilograms(conn,branch.id,product)
            return conn.exec_driver_sql("INSERT INTO chakki_recipes(branch_id,name,specification,actor_id) VALUES (?,?,?,?)",
                (branch.id,body.name,body.model_dump_json(exclude={"operation_id"}),actor["id"])).lastrowid
        return run(db,branch.id,"chakki_review","RECIPE",body,None,write)

    @app.post("/chakki/batches")
    def draft(body:Batch,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            selected(conn,"chakki_recipes",branch.id,body.recipe_id)
            return conn.exec_driver_sql("INSERT INTO chakki_batches(branch_id,recipe_id,actor_id,note) VALUES (?,?,?,?)",
                (branch.id,body.recipe_id,actor["id"],body.reason)).lastrowid
        return run(db,branch.id,"chakki_entry","DRAFT",body,None,write)

    @app.post("/chakki/batches/{id}/start")
    def start(id:int,body:Start,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            batch=selected(conn,"chakki_batches",branch.id,id)
            spec=json.loads(selected(conn,"chakki_recipes",branch.id,batch["recipe_id"])["specification"])
            if event(conn,"chakki_batch_events","batch_id",id):
                fail("This batch has already started.",409)
            if sorted(x.product_id for x in body.inputs)!=sorted(spec["inputs"]):
                fail("Enter every recipe input once.")
            items=[]
            for line in body.inputs:
                item=kilograms(conn,branch.id,line.product_id)
                quantity=grams(line.kg)
                before=item["stock_quantity"]
                if quantity>before:
                    fail("An input exceeds its available stock.",409)
                value=carrying_paisa(conn,item["id"])
                removed=remove_cost(conn,item["id"],before,quantity,item["purchase_price"])
                movement(conn,item,-quantity,"PRODUCTION_INPUT",body.reason,f"CHAKKI-{id}",actor["id"],f"{key}:{line.product_id}")
                items.append({"product":line.product_id,"quantity":quantity,"milli_paisa":str(removed),
                              "paisa":value-carrying_paisa(conn,item["id"]),"before":before})
            total=sum(x["paisa"] for x in items)
            post(conn,branch.id,"CHAKKI_START",id,body.reason,actor["id"],[("INVENTORY",-total),("CHAKKI_WIP",total)])
            conn.exec_driver_sql("INSERT INTO chakki_batch_events(batch_id,action,actor_id,data,reason) VALUES (?,'START',?,?,?)",
                (id,actor["id"],json.dumps(items),body.reason))
            return id
        return run(db,branch.id,"chakki_entry","START",body,id,write)

    @app.post("/chakki/batches/{id}/measure")
    def measure(id:int,body:Complete,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            selected(conn,"chakki_batches",branch.id,id)
            current=event(conn,"chakki_batch_events","batch_id",id)
            if not current or current["action"]!="START" or body.costs or body.costs_complete:
                fail("Record physical measurements once for an in-progress batch.")
            conn.exec_driver_sql("""INSERT INTO chakki_batch_events(batch_id,action,actor_id,data,reason) VALUES (?,'MEASURE',?,?,?)""",
                (id,actor["id"],body.model_dump_json(exclude={"operation_id","costs"}),body.reason))
            return id
        return run(db,branch.id,"chakki_entry","MEASURE",body,id,write)

    @app.post("/chakki/batches/{id}/complete")
    def complete(id:int,body:Complete,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            batch=selected(conn,"chakki_batches",branch.id,id)
            current=event(conn,"chakki_batch_events","batch_id",id)
            if not current or current["action"] not in {"START","MEASURE"}:
                fail("Only an in-progress batch can be completed.",409)
            started=row(conn,"SELECT * FROM chakki_batch_events WHERE batch_id=? AND action='START'",(id,))
            if actor["id"] in {batch["actor_id"],current["actor_id"],started["actor_id"]} and actor["role"]!="OWNER":
                fail("An independent reviewer must approve this batch.",403)
            spec=json.loads(selected(conn,"chakki_recipes",branch.id,batch["recipe_id"])["specification"])
            outputs={x.product_id:grams(x.kg) for x in body.outputs}
            if len(outputs)!=len(body.outputs) or not outputs.keys()<=set(spec["outputs"]) or not outputs.keys()-set(spec["byproducts"]):
                fail("Enter each actual output once, including at least one primary output.")
            input_data=json.loads(started["data"])
            input_grams=sum(x["quantity"] for x in input_data)
            produced=sum(outputs.values())
            normal,abnormal=grams(body.normal_loss),grams(body.abnormal_loss)
            residual=input_grams-produced-normal-abnormal
            main=sum(q for p,q in outputs.items() if p not in spec["byproducts"])
            if residual!=0:
                fail("Account for the full input weight using actual outputs or measured losses.")
            if (abnormal or normal>grams(Decimal(spec["tolerance"])) or
                not spec["minimum_yield"]*input_grams<=100*main<=spec["maximum_yield"]*input_grams) and not body.exception.strip():
                fail("Explain unusual yield or measured loss.")
            wip=sum(x["paisa"] for x in input_data)
            other=assign_costs(conn,branch.id,body.costs,batch=id)
            total=wip-sum(n for _,n in other)
            waste=rounded_ratio(total*abnormal,input_grams)
            value=total-waste
            cumulative=allocated=0
            detail=[]
            for product,qty in outputs.items():
                item=kilograms(conn,branch.id,product)
                old,latest=costing(conn,item["id"],item["stock_quantity"],item["purchase_price"])
                cumulative+=qty
                target=rounded_ratio(value*cumulative,produced)
                added=target-allocated
                allocated=target
                # Whole paisa additions preserve the existing inventory-to-ledger rounding.
                save_cost(conn,item["id"],old+added*1000,latest)
                movement(conn,item,qty,"PRODUCTION_OUTPUT",body.reason,f"CHAKKI-{id}",actor["id"],f"{key}:{product}")
                after=item["stock_quantity"]+qty
                detail.append({"product":product,"quantity":qty,"paisa":added,"byproduct":product in spec["byproducts"],
                               "below_cost":item["selling_price"]*after<old+added*1000})
            post(conn,branch.id,"CHAKKI_COMPLETE",id,body.reason,actor["id"],
                 [("CHAKKI_WIP",-wip),("INVENTORY",value),("CHAKKI_ABNORMAL_LOSS",waste),*other])
            result={"outputs":detail,"normal_loss":normal,"abnormal_loss":abnormal,"exception":body.exception.strip(),
                    "cost":total,"waste":waste,"cost_per_kg":rounded_ratio(value*1000,produced),
                    "yield_percent":str((Decimal(main)*100/input_grams).quantize(Decimal("0.01"))),"costs_complete":body.costs_complete}
            conn.exec_driver_sql("INSERT INTO chakki_batch_events(batch_id,action,actor_id,data,reason) VALUES (?,'COMPLETE',?,?,?)",
                (id,actor["id"],json.dumps(result),body.reason))
            return id
        return run(db,branch.id,"chakki_review","COMPLETE",body,id,write)

    @app.post("/chakki/batches/{id}/correct")
    def correct(id:int,body:Operation,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            if actor["role"]!="OWNER":
                fail("Only owners can authorize production correction.",403)
            selected(conn,"chakki_batches",branch.id,id)
            latest=event(conn,"chakki_batch_events","batch_id",id)
            if not latest or latest["action"]=="CORRECT":
                fail("Only started and uncorrected batches can be unwound.",409)
            reversal=[]
            if latest["action"]=="COMPLETE":
                completion=json.loads(latest["data"])
                for output in completion["outputs"]:
                    item=kilograms(conn,branch.id,output["product"])
                    last=row(conn,"SELECT * FROM stock_movements WHERE branch_id=? AND product_id=? ORDER BY id DESC LIMIT 1",
                             (branch.id,output["product"]))
                    if not last or last["transaction_reference"]!=f"CHAKKI-{id}" or last["movement_type"]!="PRODUCTION_OUTPUT":
                        fail("Output has moved since completion. Use a separately investigated stock correction.",409)
                    carry,rate=costing(conn,item["id"],item["stock_quantity"],item["purchase_price"])
                    restore=output["paisa"]*1000
                    if carry<restore or item["stock_quantity"]<output["quantity"]:
                        fail("Output cost or stock is no longer available for reversal.",409)
                    save_cost(conn,item["id"],carry-restore,rate)
                    movement(conn,item,-output["quantity"],"STOCK_ADJUSTMENT",body.reason,f"CHAKKI-{id}",actor["id"],
                             f"{key}:out:{output['product']}")
                reversal=[(line["code"],-int(line["amount"])) for line in conn.exec_driver_sql(
                    "SELECT code,amount FROM general_ledger WHERE branch_id=? AND reference_type='CHAKKI_COMPLETE' AND reference_id=?",
                    (branch.id,str(id))).mappings()]
            items=json.loads(row(conn,"SELECT data FROM chakki_batch_events WHERE batch_id=? AND action='START'",(id,))["data"])
            delta=0
            for value in items:
                item=kilograms(conn,branch.id,value["product"])
                carry,rate=costing(conn,item["id"],item["stock_quantity"],item["purchase_price"])
                before=carrying_paisa(conn,item["id"])
                save_cost(conn,item["id"],carry+int(value["milli_paisa"]),rate)
                delta+=carrying_paisa(conn,item["id"])-before
                movement(conn,item,value["quantity"],"STOCK_ADJUSTMENT",body.reason,f"CHAKKI-{id}",actor["id"],f"{key}:{value['product']}")
            wip=sum(x["paisa"] for x in items)
            post(conn,branch.id,"CHAKKI_CORRECT",id,body.reason,actor["id"],
                 [("CHAKKI_WIP",-wip),("INVENTORY",delta),("INVENTORY_VARIANCE",wip-delta),*reversal])
            conn.exec_driver_sql("INSERT INTO chakki_batch_events(batch_id,action,actor_id,data,reason) VALUES (?,'CORRECT',?,'{}',?)",(id,actor["id"],body.reason))
            return id
        return run(db,branch.id,"chakki_review","CORRECT",body,id,write)

    @app.post("/chakki/orders")
    def grinding(body:Grinding,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            item=row(conn,"""SELECT i.selling_price,p.* FROM branch_inventory i JOIN products p ON p.id=i.product_id
                WHERE i.branch_id=? AND p.id=? AND i.archived_at IS NULL AND p.product_type='SERVICE' AND p.unit='kg'""",
                (branch.id,body.product_id))
            if not item:
                fail("Select an active per-kilogram grinding service.")
            quantity=grams(body.kg)
            total=rounded_ratio(item["selling_price"]*quantity,1000)
            if not 0<total<=999999999999:
                fail("Service charge is outside the supported range.")
            number=f"{branch.branch_code}-GR-{body.operation_id.hex.upper()}"
            sale_id=conn.exec_driver_sql("""INSERT INTO sales(invoice_number,branch_id,employee_id,branch_name,cashier_name,
                status,total,operation_id,payload_hash) VALUES (?,?,?,?,?,'COMPLETED',?,?,?)""",
                (number,branch.id,actor["id"],branch.name,actor["full_name"],total,key,"grinding-custody")).lastrowid
            conn.exec_driver_sql("""INSERT INTO sale_items(sale_id,product_id,product_name,name_urdu,barcode,unit,
                quantity_micro,selling_price,purchase_cost,line_total) VALUES (?,?,?,?,?,'kg',?,?,NULL,?)""",
                (sale_id,item["id"],item["name"],item["name_urdu"],item["barcode"],quantity*1000,item["selling_price"],total))
            conn.exec_driver_sql("INSERT INTO sale_holds VALUES (?)",(sale_id,))
            return conn.exec_driver_sql("""INSERT INTO grinding_orders(branch_id,sale_id,actor_id,customer,phone,grain,input,expected)
                VALUES (?,?,?,?,?,?,?,?)""",(branch.id,sale_id,actor["id"],body.customer.strip(),body.phone.strip(),
                body.grain,quantity,body.expected.isoformat() if body.expected else None)).lastrowid
        return run(db,branch.id,"chakki_entry","ORDER",body,None,write)

    @app.post("/chakki/orders/{id}/payments")
    def payment(id:int,body:OrderPayment,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            order=selected(conn,"grinding_orders",branch.id,id)
            current=event(conn,"grinding_events","order_id",id)
            if current and current["action"] in {"COLLECTED","CANCELLED"}:
                fail("This custody order is closed.",409)
            sale=selected(conn,"sales",branch.id,order["sale_id"])
            confirmed,pending,_,_=payment_state(payment_rows(conn,sale["id"]),sale["total"])
            values=validate_allocations(conn,branch.id,body.payments,sale["total"]-confirmed-pending,exact=False)
            write_allocations(conn,sale["id"],branch.id,actor["id"],body.operation_id,values)
            return id
        return run(db,branch.id,"pos","PAYMENT",body,id,write)

    @app.post("/chakki/orders/{id}/custody")
    def custody(id:int,body:Custody,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            order=selected(conn,"grinding_orders",branch.id,id)
            current=event(conn,"grinding_events","order_id",id)
            stage=current["action"] if current else "RECEIVED"
            valid={"RECEIVED":{"PROCESSING","CANCELLED"},"PROCESSING":{"READY","CANCELLED"},"READY":{"COLLECTED","CANCELLED"}}
            if body.action not in valid.get(stage,set()):
                fail("That custody transition is unavailable.",409)
            output=grams(body.output) if body.output is not None else None
            returned=grams(body.returned) if body.returned is not None else None
            if body.action=="READY" and (output is None or output>order["input"]):
                fail("Record a positive measured output within the received weight.")
            if body.action=="COLLECTED" and returned!=current["output"]:
                fail("Record return of all measured output.")
            maximum=order["input"] if stage!="READY" else current["output"]
            if body.action=="CANCELLED" and (returned is None or returned>maximum or (stage=="RECEIVED" and returned!=maximum)):
                fail("Document actual returned custody weight and explain any processing loss.")
            sale=selected(conn,"sales",branch.id,order["sale_id"])
            amounts=payment_rows(conn,sale["id"])
            confirmed,pending,_,state=payment_state(amounts,sale["total"])
            if body.action=="CANCELLED" and (confirmed or pending):
                fail("Resolve pending claims and refund confirmed deposits before cancellation.",409)
            if body.action=="COLLECTED":
                if not is_held(conn,sale["id"]):
                    fail("This invoice is already fulfilled.",409)
                approved_remainder(conn,sale)
                if row(conn,"""SELECT 1 FROM finance_status f JOIN sale_payments p ON f.customer_payment=p.id
                    WHERE p.sale_id=? AND f.status IN ('REQUESTED','PENDING_VERIFICATION')""",(sale["id"],)):
                    fail("Resolve the refund before collection.",409)
            conn.exec_driver_sql("INSERT INTO grinding_events(order_id,action,actor_id,output,returned,reason) VALUES (?,?,?,?,?,?)",
                                 (id,body.action,actor["id"],output,returned,body.reason))
            if body.action=="COLLECTED":
                release_goods(conn,sale,actor["id"])
                conn.exec_driver_sql("INSERT INTO sale_releases(sale_id,employee_id,operation_id) VALUES (?,?,?)",(sale["id"],actor["id"],key))
            return id
        return run(db,branch.id,"chakki_entry","CUSTODY",body,id,write)

    @app.post("/chakki/orders/{id}/costs")
    def costs(id:int,body:ServiceCost,branch=Depends(branch_scope),db=Depends(require_schema)):
        def write(conn,actor,key):
            selected(conn,"grinding_orders",branch.id,id)
            current=event(conn,"grinding_events","order_id",id)
            if not current or current["action"] not in {"READY","COLLECTED"}:
                fail("Record service costs after grinding is ready.")
            if not body.costs and not body.costs_complete:
                fail("Enter a posted cost or confirm that all actual costs are included.")
            if body.costs:
                allocations=assign_costs(conn,branch.id,body.costs,order=id)
                post(conn,branch.id,"GRINDING_COST",key,body.reason,actor["id"],
                     [("GRINDING_DIRECT",-sum(n for _,n in allocations)),*allocations])
            activity(db,"GRINDING_COST_STATUS",id,branch.id,
                     after={"complete":body.costs_complete},operation=key+":cost-status")
            return id
        return run(db,branch.id,"chakki_review","SERVICE_COST",body,id,write)

    @app.get("/chakki")
    def dashboard(start:date|None=None,end:date|None=None,product:int|None=None,employee:int|None=None,
                  export:Literal["csv"]|None=None,branch=Depends(branch_scope),db=Depends(require_schema)):
        actor=authorize(db,"browse")
        grants=permissions(actor)
        review="chakki_review" in grants
        if not review and (not grants.intersection({"chakki_entry","pos"}) or export):
            authorize(db,"chakki_review")
        conn=db.connection()
        args=(branch.id,str(start or date.min),str(end or date.max),employee,employee)
        today={"raw":0,"finished":0,"byproducts":0,"loss":0}
        batches=[]
        for item in conn.exec_driver_sql("""SELECT b.*,r.specification FROM chakki_batches b
            JOIN chakki_recipes r ON r.id=b.recipe_id WHERE b.branch_id=? AND date(b.created_at,'+5 hours') BETWEEN ? AND ?
            AND (? IS NULL OR b.actor_id=?) ORDER BY b.id DESC""",args).mappings():
            spec=json.loads(item["specification"])
            if (not review and "chakki_entry" not in grants) or (product and product not in spec["inputs"]+spec["outputs"]):
                continue
            record={**item,"specification":spec,"state":"DRAFT"}
            for e in conn.exec_driver_sql("SELECT * FROM chakki_batch_events WHERE batch_id=? ORDER BY id",(item["id"],)).mappings():
                record["state"]={"START":"IN_PROGRESS","MEASURE":"IN_PROGRESS","COMPLETE":"COMPLETED","CORRECT":"CORRECTED"}[e["action"]]
                result=json.loads(e["data"])
                if local_day(e["created_at"])==pk_date():
                    if e["action"]=="START":
                        today["raw"]+=sum(line["quantity"] for line in result)
                    if e["action"]=="COMPLETE":
                        today["finished"]+=sum(line["quantity"] for line in result["outputs"] if not line["byproduct"])
                        today["byproducts"]+=sum(line["quantity"] for line in result["outputs"] if line["byproduct"])
                        today["loss"]+=result["normal_loss"]+result["abnormal_loss"]
                if not review:
                    if e["action"]=="START":
                        result=[{k:x[k] for k in ("product","quantity")} for x in result]
                    elif e["action"]=="COMPLETE":
                        result={"outputs":[{k:x[k] for k in ("product","quantity","byproduct")} for x in result["outputs"]],
                                **{k:result[k] for k in ("normal_loss","abnormal_loss","yield_percent")}}
                action=e["action"].lower()
                record[action]=result
                record[f"{action}_event"]={k:e[k] for k in ("actor_id","created_at","reason")}
            batches.append(record)
        orders=[]
        cost_status={}
        if review:
            cost_status={record:json.loads(values)["complete"] for record,values in conn.exec_driver_sql(
                """SELECT record,after_values FROM employee_activity
                WHERE branch_id=? AND action='GRINDING_COST_STATUS' ORDER BY id""",(branch.id,))}
        for item in conn.exec_driver_sql("""SELECT g.*,s.invoice_number,s.total,i.product_id,i.selling_price FROM grinding_orders g
            JOIN sales s ON s.id=g.sale_id JOIN sale_items i ON i.sale_id=s.id
            WHERE g.branch_id=? AND date(g.created_at,'+5 hours') BETWEEN ? AND ? AND (? IS NULL OR g.actor_id=?)
            AND (? IS NULL OR i.product_id=?) ORDER BY g.id DESC""",(*args,product,product)).mappings():
            current=event(conn,"grinding_events","order_id",item["id"])
            ready=row(conn,"SELECT output FROM grinding_events WHERE order_id=? AND action='READY'",(item["id"],))
            confirmed,pending,due,state=payment_state(payment_rows(conn,item["sale_id"]),item["total"])
            order={**item,"state":current["action"] if current else "RECEIVED","payment_status":state,"pending":pending,
                   "confirmed":confirmed,"due":due,"output":ready["output"] if ready else None,
                   "returned":current["returned"] if current else None}
            credit=row(conn,"SELECT ceiling FROM credit_authorizations WHERE sale_id=?",(item["sale_id"],))
            receivable=row(conn,"""SELECT i.amount,i.amount+coalesce((SELECT sum(e.amount) FROM credit_entries e
                WHERE e.invoice_id=i.id),0) balance FROM credit_entries i WHERE i.sale_id=?""",(item["sale_id"],))
            order["credit_authorized"]=bool(credit)
            if receivable:
                order.update(due=receivable["balance"],payment_status="ON_CREDIT" if receivable["balance"] else "SETTLED")
            if review:
                order["costs_complete"]=cost_status.get(str(item["id"]),False)
                order["direct_cost"]=conn.exec_driver_sql("SELECT coalesce(sum(amount),0) FROM chakki_cost_allocations WHERE order_id=?",(item["id"],)).scalar_one()
                order["recognized_revenue"]=(confirmed+(receivable["amount"] if receivable else 0)) if order["state"]=="COLLECTED" else 0
                order["provisional_profit"]=order["recognized_revenue"]-order["direct_cost"]
            orders.append(order)
        if export:
            out=io.StringIO()
            writer=csv.writer(out)
            writer.writerow(["Type","ID","Pakistan business date","State","Input kg","Output kg","Cost PKR","Revenue PKR"])
            for b in batches:
                done=b.get("complete",{})
                writer.writerow(["Batch",b["id"],local_day(b["created_at"]),b["state"],
                    csv_value("quantity",sum(x["quantity"] for x in b.get("start",[]))),
                    csv_value("quantity",sum(x["quantity"] for x in done.get("outputs",[]))),csv_value("amount",done.get("cost")),""])
            for o in orders:
                writer.writerow(["Grinding",o["id"],local_day(o["created_at"]),o["state"],csv_value("quantity",o["input"]),
                    csv_value("quantity",o["output"]),csv_value("amount",o["direct_cost"]),csv_value("amount",o["recognized_revenue"])])
            return Response("\ufeff"+out.getvalue(),media_type="text/csv",headers={"Content-Disposition":'attachment; filename="chakki.csv"',"Cache-Control":"private, no-store"})
        return {"branch":branch.name,"today":today,"batches":batches,"orders":orders,
                "recipes":[{**r,"specification":json.loads(r["specification"])} for r in conn.exec_driver_sql(
                    "SELECT * FROM chakki_recipes WHERE branch_id=? ORDER BY id DESC",(branch.id,)).mappings()],
                "accounts":[dict(r) for r in conn.exec_driver_sql("SELECT id,name,method FROM receiving_accounts WHERE branch_id=? AND active=1",(branch.id,)).mappings()]
                    if "pos" in grants else []}


def local_day(timestamp):
    from datetime import timedelta
    return (datetime.fromisoformat(timestamp)+timedelta(hours=5)).date().isoformat()
