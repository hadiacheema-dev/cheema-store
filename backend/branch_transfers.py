"""Branch-owned stock and funds transfers. Amounts are integer paisa or milli-paisa."""
from datetime import date, timedelta
from decimal import Decimal
import csv
import io
import json
from typing import Annotated, Literal
from uuid import UUID, NAMESPACE_URL, uuid5

from fastapi import Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from accounting import pk_date, post
from api_errors import ApiError
from auth import account_branches, activity, authorize, permissions
from finance import ensure_funds, funds, funds_code
from inventory_costing import costing, remove_cost, rounded_ratio, save_cost
from measurements import MAX_QUANTITY, convert_quantity
from sync_protocol import fingerprint
from transfer_protocol import (Branch, CLAIMS, DESTINATION, Method, TransferWire, WireLine, allocated,
                               check_transition, parse, summarize, totals)

Reason = Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=200)]
Money = Annotated[Decimal,Field(ge=0,max_digits=12,decimal_places=2)]
Quantity = Annotated[Decimal,Field(ge=0,le=MAX_QUANTITY,decimal_places=3)]


class Body(BaseModel):
    model_config=ConfigDict(extra='forbid')
    operation_id: UUID
    reason: Reason


class DraftLine(BaseModel):
    product_id: int = Field(gt=0)
    quantity: Quantity
    unit: str = Field(max_length=12)


class Draft(Body):
    destination: Branch
    kind: Literal['STOCK','FUNDS']
    lines: list[DraftLine] = Field(default_factory=list,max_length=100)
    amount: Money = Decimal(0)
    source_account: int | None = None
    destination_method: Method | None = None
    independent: bool = False
    due: date | None = None
    transport: str = Field(default='',max_length=200)
    notes: str = Field(default='',max_length=200)


class Claim(BaseModel):
    product: UUID
    quantity: Quantity = Decimal(0)
    missing: Quantity = Decimal(0)
    damaged: Quantity = Decimal(0)
    incorrect: Quantity = Decimal(0)
    unit: str = Field(max_length=12)


class Change(Body):
    action: Literal['SUBMIT','APPROVE','CANCEL','DISPATCH','RECEIVE','DISPUTE','LOSS','RETURN','RESTOCK','RESOLVE']
    lines: list[Claim] = Field(default_factory=list,max_length=100)
    amount: Money = Decimal(0)
    discrepancy: Money = Decimal(0)
    destination_account: int | None = None
    confirmed: bool = False
    reference: Reason | None = None
    return_event: UUID | None = None
    transport_expense: int | None = Field(default=None,gt=0)


class Pair(Body):
    product: UUID
    local_product: int = Field(gt=0)


class Observation(Body):
    transfer_id: UUID
    detail: Reason


def error(message,status=409):
    raise ApiError(status,'Branch transfer refused','transfer_error',message)


def cents(value):
    return int(value.scaleb(2))


def row(db, sql, args=()):
    return db.exec_driver_sql(sql,args).mappings().first()


def records(db, transfer):
    return db.exec_driver_sql('SELECT * FROM transfer_events WHERE transfer_id=? ORDER BY id',(transfer,)).mappings().all()


def timeline(rows):
    return [(item['event_key'],parse(json.loads(item['payload']))) for item in rows]


def branch_id(db, code):
    info=row(db,'SELECT id FROM branches WHERE branch_code=? AND is_active=1',(code,))
    if not info:
        error('Choose an active branch.',404)
    return info['id']


def wire(draft,action,**values):
    return TransferWire(transfer_id=draft.transfer_id,source=draft.source,destination=draft.destination,
                        action=action,kind=draft.kind,**values)


def append(db,event,key,branch,actor,reason,request_hash,detail=None,*,origin='LOCAL',stamp=None):
    db.exec_driver_sql('''INSERT INTO transfer_events(event_key,transfer_id,branch_id,origin,employee_id,created_at,
        payload,local_detail,reason,request_hash) VALUES(?,?,?,?,?,coalesce(?,CURRENT_TIMESTAMP),?,?,?,?)''',
        (key,event.transfer_id,branch,origin,actor,stamp,json.dumps(event.model_dump(),ensure_ascii=False),
         json.dumps(detail or {},ensure_ascii=False),reason,request_hash))
    return key


def allowed_replay(db,key,branch,actor,digest):
    existing=row(db,'SELECT transfer_id,branch_id,employee_id,request_hash FROM transfer_events WHERE event_key=?',(key,))
    if not existing:
        return None
    if (existing['branch_id'],existing['employee_id'],existing['request_hash'])!=(branch,actor,digest):
        error('This operation identifier was already used.')
    return existing['transfer_id']


def quantity(value,unit,base):
    try:
        exact=convert_quantity(value,unit,base,base).scaleb(3)
        if exact!=exact.to_integral_value():
            error('Quantity exceeds branch stock precision.',422)
        return int(exact)
    except ValueError as invalid:
        error(str(invalid),422)


def merchandise(db,branch,product=None,global_id=None):
    item=row(db,'''SELECT i.id,i.product_id,i.stock_quantity,i.purchase_price,p.name,p.unit,p.product_type,p.pack_size,p.pack_unit,
        g.global_id FROM branch_inventory i JOIN products p ON p.id=i.product_id JOIN sync_entities g
        ON g.entity_type='products' AND g.local_id=p.id WHERE i.branch_id=? AND i.archived_at IS NULL AND p.product_type!='SERVICE'
        AND (i.product_id=? OR g.global_id=?)''',(branch,product,global_id))
    if not item:
        error('This merchandise is unavailable in the selected branch.',404)
    return item


def packing(item):
    return f"{item['product_type']}:{item['pack_size'] or ''}:{item['pack_unit'] or ''}"


def paired(db,branch,line):
    mapped=row(db,'SELECT product_id FROM transfer_products WHERE branch_id=? AND source_product=?',(branch,line.product))
    item=merchandise(db,branch,product=mapped['product_id'] if mapped else None,global_id=None if mapped else line.product)
    if item['unit']!=line.unit or packing(item)!=line.packing:
        error('Destination catalogue units or packaging differ. Review the product pairing.')
    return item


def move(db,branch,item,change,key,actor,transfer):
    before=item['stock_quantity']
    if not 0<=before+change<=999999999999:
        error('This transfer exceeds the available stock or storage quantity limit.')
    db.exec_driver_sql('''INSERT INTO stock_movements(product_id,branch_id,movement_type,previous_quantity,quantity_change,
        resulting_quantity,unit,reason,transaction_reference,actor_id,operation_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
        (item['product_id'],branch,'TRANSFER_IN' if change>0 else 'TRANSFER_OUT',before,change,before+change,item['unit'],
         'Inter-branch transfer',transfer,actor,f"{key}:{item['product_id']}:{change}"))


def account_uuid(db,account):
    return db.exec_driver_sql("SELECT global_id FROM sync_entities WHERE entity_type='receiving_accounts' AND local_id=?",(account,)).scalar_one()


def reserve_receipt(db,branch,account,reference,key):
    normalized=' '.join(reference.casefold().split())
    for table in ('transfer_receipt_references','sale_payments','credit_receipts','finance_references'):
        condition=" AND direction='IN'" if table=='finance_references' else ''
        if row(db,f'SELECT 1 FROM {table} WHERE account_id=? AND reference_key=?{condition}',(account,normalized)):
            error('This receiving account reference is already recorded.')
    db.exec_driver_sql('INSERT INTO transfer_receipt_references VALUES(?,?,?,?)',(branch,account,normalized,key))


def receive_cost(db,branch,event,key,actor,*,returned=False):
    posted=agreed=0
    products=set()
    for line in event.lines:
        if not line.quantity:
            continue
        item=merchandise(db,branch,global_id=line.product) if returned else paired(db,branch,line)
        if item['product_id'] in products:
            error('Separate shipment lines must use distinct destination products.')
        products.add(item['product_id'])
        before,latest=costing(db,item['id'],item['stock_quantity'],item['purchase_price'])
        after=before+int(line.milli)
        move(db,branch,item,line.quantity,key,actor,event.transfer_id)
        save_cost(db,item['id'],after,latest)
        posted+=rounded_ratio(after,1000)-rounded_ratio(before,1000)
        agreed+=int(line.paisa)
    return posted,agreed


def transit(kind):
    return 'INTERBRANCH_STOCK_TRANSIT' if kind=='STOCK' else 'INTERBRANCH_FUNDS_TRANSIT'


def agreed_value(event):
    return sum(int(line.paisa) for line in event.lines) if event.kind=='STOCK' else int(event.funds)


def settle(db,branch,original,key,actor=None):
    clear_key=uuid5(NAMESPACE_URL,'cheema-transfer-clear:'+key).hex
    if row(db,'SELECT id FROM transfer_events WHERE event_key=?',(clear_key,)):
        return
    history=timeline(records(db,original.transfer_id))
    clear=wire(original,'CLEAR',reference=key,lines=original.lines,funds=original.funds)
    check_transition(history,clear_key,clear,original.source)
    append(db,clear,clear_key,branch,actor,'Cleared against receiving branch evidence',fingerprint(clear.model_dump()))
    code='INTERBRANCH_LOSS' if original.action=='LOSS' else 'INTERBRANCH_DUE_FROM'
    value=agreed_value(original)
    post(db,branch,'BRANCH_TRANSFER_CLEAR',key,'Inter-branch clearance',actor,[(code,value),(transit(original.kind),-value)])


def apply_central_transfer(db,message):
    """Persist one authenticated counterpart event and acknowledge the inbox atomically."""
    cursor=message['cursor']
    if cursor<=db.exec_driver_sql('SELECT cursor FROM transfer_cursor').scalar_one():
        return
    event=parse(message['payload'])
    key=UUID(hex=message['event_key']).hex
    writer=message['branch']
    own=row(db,'SELECT b.branch_code,b.id FROM sync_installation s JOIN branches b ON b.id=s.branch_id')
    if not own or own['branch_code'] not in {event.source,event.destination} or writer==own['branch_code']:
        error('Transfer inbox is outside the installation scope.')
    if not row(db,'SELECT 1 FROM transfer_events WHERE event_key=?',(key,)):
        history=timeline(records(db,event.transfer_id))
        check_transition(history,key,event,writer)
        append(db,event,key,branch_id(db,writer),None,'Authenticated counterpart record',None,origin='CENTRAL',stamp=message['created_at'])
        if event.action in {'RECEIVE','LOSS'} and own['branch_code']==event.source:
            settle(db,own['id'],event,key)
    db.exec_driver_sql('UPDATE transfer_cursor SET cursor=? WHERE singleton=1',(cursor,))


def dispatch_transfer(db,selected,actor,key,draft,detail,body):
    if draft.kind=='STOCK':
        lines=[]
        for item in draft.lines:
            stock=merchandise(db,selected,global_id=item.product)
            before=stock['stock_quantity']
            if item.quantity>before:
                error(f"Insufficient stock for {item.label}.")
            carrying,_=costing(db,stock['id'],before,stock['purchase_price'])
            removed=remove_cost(db,stock['id'],before,item.quantity,stock['purchase_price'])
            delta=rounded_ratio(carrying,1000)-rounded_ratio(carrying-removed,1000)
            move(db,selected,stock,-item.quantity,key,actor,draft.transfer_id)
            lines.append(item.model_copy(update={'milli':str(removed),'paisa':str(delta)}))
        event=wire(draft,'DISPATCH',lines=lines)
        source_code='INVENTORY'
    else:
        if not body.confirmed or not body.reference:
            error('Confirm outgoing funds and enter the transfer reference.',422)
        account=funds(db,selected,detail['source_account'])
        if account['method']!=draft.source_method:
            error('The sending account no longer matches its approved method.')
        reference=' '.join(body.reference.casefold().split())
        if row(db,'''SELECT 1 FROM transfer_dispatch_references WHERE branch_id=? AND account_id=? AND reference_key=?''',
               (selected,account['id'],reference)):
            error('This sending account reference is already recorded.')
        # References from the existing funds, payroll and supplier payment workflows also reserve outgoing transactions.
        for table in ('finance_references','expense_payment_references','supplier_payments'):
            condition=" AND direction='OUT'" if table=='finance_references' else ''
            if row(db,f'SELECT 1 FROM {table} WHERE account_id=? AND reference_key=?{condition}',(account['id'],reference)):
                error('This outgoing reference is already in use.')
        if row(db,'SELECT 1 FROM payroll_disbursements WHERE account_id=? AND reference=?',(account['id'],reference)):
            error('This outgoing reference is already in use.')
        ensure_funds(db,selected,account['id'],int(draft.funds))
        db.exec_driver_sql('INSERT INTO transfer_dispatch_references VALUES(?,?,?,?)',(selected,account['id'],reference,key))
        event=wire(draft,'DISPATCH',funds=draft.funds,source_method=draft.source_method,destination_method=draft.destination_method,
                   account=account_uuid(db,account['id']))
        source_code=funds_code(account['id'])
    value=agreed_value(event)
    post(db,selected,'BRANCH_TRANSFER_DISPATCH',key,'Inter-branch dispatch',actor,[(transit(event.kind),value),(source_code,-value)])
    return event


def claim_transfer(db,selected,actor,key,history,body):
    dispatch,used,_=totals(history)
    if not dispatch:
        error('Wait for an authenticated dispatch. You can record a non-posting observation.',409)
    draft=history[0][1]
    dispatch_key=next(k for k,e in history if e.action=='DISPATCH')
    if body.action=='RESOLVE':
        return wire(draft,'RESOLVE',reference=dispatch_key)
    if draft.kind=='STOCK':
        lookup={line.product:line for line in dispatch.lines}
        lines=[]
        for value in body.lines:
            line=lookup.get(value.product.hex)
            if not line:
                error('This product is outside the dispatch.',422)
            fields={name:quantity(getattr(value,name),value.unit,line.unit) for name in ('quantity','missing','damaged','incorrect')}
            lines.append(line.model_copy(update=fields))
        if len({line.product for line in lines})!=len(lines):
            error('Enter each product once.',422)
        try:
            event=wire(draft,body.action,reference=dispatch_key,lines=allocated(dispatch,used,lines))
        except ValueError as invalid:
            error(str(invalid))
    else:
        account=None
        if body.action=='RECEIVE':
            if not body.confirmed or not body.destination_account or not body.reference:
                error('Confirm the actual amount and enter the receiving account and reference.',422)
            account=funds(db,selected,body.destination_account)
            if account['method']!=dispatch.destination_method:
                error('Select a receiving account with the approved method.',422)
            reserve_receipt(db,selected,account['id'],body.reference,key)
        event=wire(draft,body.action,reference=dispatch_key,funds=str(cents(body.amount)),discrepancy=str(cents(body.discrepancy)),
                   account=account_uuid(db,account['id']) if account else None,destination_method=account['method'] if account else None)
    try:
        check_transition(history,key,event,draft.destination)
    except ValueError as invalid:
        error(str(invalid))
    if body.action=='RECEIVE':
        if event.kind=='STOCK':
            delta,value=receive_cost(db,selected,event,key,actor)
            additions=[('INVENTORY',delta),('INTERBRANCH_ROUNDING',value-delta)]
        else:
            value=int(event.funds)
            additions=[(funds_code(body.destination_account),value)]
        post(db,selected,'BRANCH_TRANSFER_RECEIVE',key,'Inter-branch receipt',actor,[*additions,('INTERBRANCH_DUE_TO',-value)])
    return event


def serialize(db,rows):
    history=timeline(rows)
    draft=history[0][1]
    state,remaining,amount=summarize(history)
    events=[]
    for item,(key,event) in zip(rows,history):
        employee=row(db,'SELECT full_name FROM employees WHERE id=?',(item['employee_id'],)) if item['employee_id'] else None
        events.append({'event_id':key,'action':event.action,'created_at':item['created_at'],'reason':item['reason'],
                       'employee':employee['full_name'] if employee else None,'employee_id':item['employee_id'],
                       'detail':json.loads(item['local_detail']),'data':event.model_dump()})
    dispatched=next((event for _,event in history if event.action=='DISPATCH'),None)
    settled={item.reference for _,item in history if item.action in {'CLEAR','RESTOCK'}}
    pending_value=agreed_value(dispatched) if dispatched else 0
    for key,item in history:
        if key in settled and item.action in CLAIMS:
            pending_value-=agreed_value(item)
    return {'id':draft.transfer_id,'source':draft.source,'destination':draft.destination,'kind':draft.kind,'state':state,
            'due':draft.due,'overdue':bool(draft.due and draft.due<pk_date() and state not in {'RECEIVED','CANCELLED'}),
            'remaining':remaining,'remaining_funds':str(amount),'transit_value':str(pending_value),'events':events}


def register_transfers(app,scope,require_schema):
    def operator(db,grant=None):
        actor=authorize(db,'browse')
        available=permissions(actor)
        if not available.intersection({'transfer_dispatch','transfer_receive'}) or grant and grant not in available:
            error('This action requires an explicit transfer permission.',403)
        return actor

    @app.get('/branch-transfers')
    def listing(branch_filter: Branch | None=None, status: str | None=None, product: str | None=None,
                employee: int | None=None, start: date | None=None, end: date | None=None,
                export: Literal['csv'] | None=None, selected=Depends(scope),db=Depends(require_schema)):
        actor=operator(db)
        if start and end and start>end:
            error('Enter an ordered date range.',422)
        conn=db.connection()
        choices=account_branches(conn,actor['id'])
        allowed={choice['branch_code'] for choice in choices}
        view=allowed if actor['role']=='OWNER' else {selected.branch_code}
        if branch_filter and branch_filter not in view:
            error('This transfer branch is outside your assigned scope.',403)
        items=[]
        identifiers=conn.exec_driver_sql('''SELECT transfer_id,min(id) first_id FROM transfer_events GROUP BY transfer_id
            ORDER BY first_id DESC''').all()
        for transfer,_ in identifiers:
            rows=records(conn,transfer)
            history=timeline(rows)
            draft=history[0][1]
            branches={draft.source,draft.destination}
            if not branches.intersection(view) or branch_filter and branch_filter not in branches:
                continue
            if employee and not any(item['employee_id']==employee for item in rows):
                continue
            if product and not any(product.casefold() in line.label.casefold() or product==line.product for line in draft.lines):
                continue
            day=conn.exec_driver_sql("SELECT date(?,'+5 hours')",(rows[0]['created_at'],)).scalar_one()
            if start and day<start.isoformat() or end and day>end.isoformat():
                continue
            item=serialize(conn,rows)
            if not status or status==item['state'] or status=='OVERDUE' and item['overdue']:
                items.append(item)
        products=[dict(item) for item in conn.exec_driver_sql('''SELECT i.product_id,p.name,p.unit FROM branch_inventory i
           JOIN products p ON p.id=i.product_id WHERE i.branch_id=? AND i.archived_at IS NULL AND p.product_type!='SERVICE' ORDER BY p.name''',(selected.id,)).mappings()]
        accounts=[dict(item) for item in conn.exec_driver_sql('''SELECT id,name,method FROM receiving_accounts
            WHERE branch_id=? AND active=1 ORDER BY name''',(selected.id,)).mappings()]
        observations=[dict(item) for item in conn.exec_driver_sql('''SELECT id,transfer_id,created_at,reason,detail FROM transfer_observations
            WHERE branch_id=? ORDER BY created_at DESC,id LIMIT 100''',(selected.id,)).mappings()]
        if export:
            stream=io.StringIO()
            writer=csv.writer(stream)
            writer.writerow(['Transfer ID','Source','Destination','Kind','Status','Due date','In transit (PKR)','Overdue'])
            for item in items:
                writer.writerow([item['id'],item['source'],item['destination'],item['kind'],item['state'],item['due'],
                                 str(Decimal(item['transit_value']).scaleb(-2)),item['overdue']])
            writer.writerow([])
            writer.writerow(['Transfer ID','Event ID','Action','Recorded (UTC)','Product','Unit','Quantity','Missing','Damaged','Incorrect','Funds (PKR)'])
            for item in items:
                for event in item['events']:
                    data=event['data']
                    base=[item['id'],event['event_id'],event['action'],event['created_at']]
                    for line in data['lines'] or [None]:
                        if line:
                            label=line['label']
                            if label.lstrip().startswith(('=','+','-','@')):
                                label="'"+label
                            writer.writerow([*base,label,line['unit'],*(str(Decimal(line[k]).scaleb(-3)) for k in ('quantity','missing','damaged','incorrect')),''])
                        else:
                            writer.writerow([*base,'','','','','','',str(Decimal(data['funds']).scaleb(-2))])
            return Response('\ufeff'+stream.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="branch-transfers.csv"','Cache-Control':'private, no-store'})
        return {'items':items,'observation_records':observations,'products':products,'accounts':accounts,'branch':selected.branch_code,
                'branches':[dict(item) for item in conn.exec_driver_sql('SELECT branch_code,name FROM branches WHERE is_active=1 ORDER BY id').mappings()]}

    @app.post('/branch-transfers')
    def draft_transfer(body: Draft,selected=Depends(scope),db=Depends(require_schema)):
        actor=operator(db,'transfer_dispatch')
        conn=db.connection()
        key=body.operation_id.hex
        digest=fingerprint(body.model_dump(mode='json'))
        prior=allowed_replay(conn,key,selected.id,actor['id'],digest)
        if prior:
            return {'id':prior}
        branch_id(conn,body.destination)
        lines=[]
        for line in body.lines:
            item=merchandise(conn,selected.id,product=line.product_id)
            lines.append(WireLine(product=item['global_id'],unit=item['unit'],quantity=quantity(line.quantity,line.unit,item['unit']),
                                  label=item['name'],packing=packing(item)))
        account=funds(conn,selected.id,body.source_account) if body.kind=='FUNDS' and body.source_account else None
        event=TransferWire(transfer_id=key,source=selected.branch_code,destination=body.destination,kind=body.kind,action='DRAFT',
            lines=lines,funds=str(cents(body.amount)),source_method=account['method'] if account else None,destination_method=body.destination_method,
            due=(body.due or (date.fromisoformat(pk_date())+timedelta(days=3))).isoformat())
        try:
            parse(event.model_dump())
            check_transition([],key,event,selected.branch_code)
        except ValueError as invalid:
            error(str(invalid),422)
        append(conn,event,key,selected.id,actor['id'],body.reason,digest,{'independent':body.independent,
            'transport':body.transport,'notes':body.notes,'source_account':body.source_account})
        db.commit()
        return {'id':key}

    @app.post('/branch-transfers/observations')
    def observation(body: Observation,selected=Depends(scope),db=Depends(require_schema)):
        actor=operator(db,'transfer_receive')
        conn=db.connection()
        key=body.operation_id.hex
        prior=row(conn,'SELECT * FROM transfer_observations WHERE id=?',(key,))
        values=(selected.id,body.transfer_id.hex,actor['id'],body.reason,body.detail)
        if prior and tuple(prior[k] for k in ('branch_id','transfer_id','employee_id','reason','detail'))!=values:
            error('This operation identifier was already used.')
        if not prior:
            conn.exec_driver_sql('INSERT INTO transfer_observations(id,branch_id,transfer_id,employee_id,reason,detail) VALUES(?,?,?,?,?,?)',(key,*values))
            activity(db,'TRANSFER_OBSERVATION',body.transfer_id.hex,selected.id,operation=key)
        db.commit()
        return {'id':key,'posted':False}

    @app.post('/branch-transfers/{transfer}/pair')
    def pair_product(transfer: UUID,body: Pair,selected=Depends(scope),db=Depends(require_schema)):
        actor=operator(db,'transfer_receive')
        if actor['role']!='OWNER':
            error('Only an owner can authorize catalogue pairings.',403)
        conn=db.connection()
        history=timeline(records(conn,transfer.hex))
        if not history or history[0][1].destination!=selected.branch_code:
            error('This dispatch is unavailable to the receiving branch.',404)
        dispatch,_,_=totals(history)
        line=next((line for line in dispatch.lines if line.product==body.product.hex),None) if dispatch else None
        item=merchandise(conn,selected.id,product=body.local_product)
        if not line or item['unit']!=line.unit or packing(item)!=line.packing:
            error('Use a matching item with the same units and packaging.',422)
        existing=row(conn,'SELECT product_id FROM transfer_products WHERE branch_id=? AND source_product=?',(selected.id,line.product))
        if existing and existing['product_id']!=item['product_id']:
            error('The product already has a confirmed pairing.')
        if not existing:
            conn.exec_driver_sql('INSERT INTO transfer_products VALUES(?,?,?)',(selected.id,line.product,item['product_id']))
            activity(db,'TRANSFER_PRODUCT_PAIRED',line.product,selected.id,after={'reason':body.reason,'product_id':item['product_id']},operation=body.operation_id.hex)
        db.commit()
        return {'paired':True}

    @app.post('/branch-transfers/{transfer}/actions')
    def transfer_action(transfer: UUID,body: Change,selected=Depends(scope),db=Depends(require_schema)):
        grant='transfer_receive' if body.action in DESTINATION else 'transfer_dispatch'
        actor=operator(db,grant)
        if body.action in {'APPROVE','CANCEL','LOSS','RETURN','RESTOCK','RESOLVE'} and actor['role']!='OWNER':
            error('This approval or resolution requires an owner.',403)
        conn=db.connection()
        key=body.operation_id.hex
        digest=fingerprint({'transfer':transfer.hex,'body':body.model_dump(mode='json')})
        prior=allowed_replay(conn,key,selected.id,actor['id'],digest)
        if prior:
            return {'id':prior,'event_id':key}
        rows=records(conn,transfer.hex)
        if not rows:
            error('No authenticated transfer is available. Save a non-posting observation if needed.',404)
        history=timeline(rows)
        draft=history[0][1]
        expected=draft.destination if body.action in DESTINATION else draft.source
        if selected.branch_code!=expected:
            error('This action belongs to the other branch.',403)
        detail=json.loads(rows[0]['local_detail'])
        if detail.get('independent'):
            if body.action=='APPROVE' and rows[0]['employee_id']==actor['id']:
                error('A separate owner must approve this draft.',403)
            sender=next((item for item,(_,value) in zip(rows,history) if value.action=='DISPATCH'),None)
            if body.action=='RECEIVE' and sender and sender['employee_id']==actor['id']:
                error('A different employee must confirm receipt.',403)
        if body.action=='DISPATCH':
            if body.transport_expense:
                from expenses import state as expense_state
                expense=row(conn,'SELECT * FROM expenses WHERE id=? AND branch_id=?',(body.transport_expense,selected.id))
                if not expense or expense['account_code']!='EXP_TRANSPORT' or expense_state(conn,expense)[0]!='APPROVED':
                    error('Choose an approved transport expense from the sending branch.',422)
            event=dispatch_transfer(conn,selected.id,actor['id'],key,draft,detail,body)
        elif body.action in DESTINATION:
            event=claim_transfer(conn,selected.id,actor['id'],key,history,body)
        elif body.action=='RESTOCK':
            reference=body.return_event.hex if body.return_event else None
            original=next((item for identifier,item in history if identifier==reference and item.action=='RETURN'),None)
            if not original:
                error('Choose an authorized return.')
            event=wire(draft,'RESTOCK',reference=reference,lines=original.lines,funds=original.funds)
            try:
                check_transition(history,key,event,expected)
            except ValueError as invalid:
                error(str(invalid))
            if draft.kind=='STOCK':
                delta,value=receive_cost(conn,selected.id,event,key,actor['id'],returned=True)
                entries=[('INVENTORY',delta),('INTERBRANCH_ROUNDING',value-delta)]
            else:
                if not body.confirmed or not body.reference:
                    error('Confirm the funds returned to the source account and enter a reference.',422)
                value=int(event.funds)
                funds(conn,selected.id,detail['source_account'])
                reserve_receipt(conn,selected.id,detail['source_account'],body.reference,key)
                entries=[(funds_code(detail['source_account']),value)]
            post(conn,selected.id,'BRANCH_TRANSFER_RETURN',key,'Inter-branch return received',actor['id'],[*entries,(transit(draft.kind),-value)])
        else:
            event=wire(draft,body.action)
        try:
            parse(event.model_dump())
            check_transition(history,key,event,expected)
        except ValueError as invalid:
            error(str(invalid))
        append(conn,event,key,selected.id,actor['id'],body.reason,digest,{'reference':body.reference,
            'destination_account':body.destination_account,'transport_expense':body.transport_expense})
        bound=conn.exec_driver_sql('SELECT branch_id FROM sync_installation').scalar_one()
        if bound is None and event.action in {'RECEIVE','LOSS'}:
            settle(conn,branch_id(conn,draft.source),event,key)
        db.commit()
        return {'id':transfer.hex,'event_id':key}
