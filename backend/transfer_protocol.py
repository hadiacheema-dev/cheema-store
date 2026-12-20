"""Authoritative transfer events and deterministic allocation shared by both receivers."""
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from inventory_costing import rounded_ratio

Branch = Literal['PF','PWD','GT']
Method = Literal['CASH','JAZZCASH','EASYPAISA','BANK_TRANSFER']
Identifier = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{32}$')]
Amount = Annotated[str, StringConstraints(pattern=r'^(0|[1-9][0-9]{0,23})$')]
Quantity = Annotated[int, Field(ge=0,le=999999999999)]
SOURCE = {'DRAFT','SUBMIT','APPROVE','CANCEL','DISPATCH','CLEAR','RESTOCK'}
DESTINATION = {'RECEIVE','DISPUTE','LOSS','RETURN','RESOLVE'}
CLAIMS = {'RECEIVE','LOSS','RETURN'}


class WireLine(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    product: Identifier
    unit: Literal['kg','litre','packet','bottle','piece']
    quantity: Quantity
    label: Annotated[str, StringConstraints(min_length=1,max_length=150)]
    packing: Annotated[str, StringConstraints(max_length=80)] = ''
    milli: Amount = '0'
    paisa: Amount = '0'
    missing: Quantity = 0
    damaged: Quantity = 0
    incorrect: Quantity = 0


class TransferWire(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    transfer_id: Identifier
    source: Branch
    destination: Branch
    kind: Literal['STOCK','FUNDS']
    action: Literal['DRAFT','SUBMIT','APPROVE','CANCEL','DISPATCH','RECEIVE','DISPUTE','LOSS','RETURN','CLEAR','RESTOCK','RESOLVE']
    reference: Identifier | None = None
    lines: Annotated[list[WireLine],Field(default_factory=list,max_length=100)]
    funds: Amount = '0'
    discrepancy: Amount = '0'
    source_method: Method | None = None
    destination_method: Method | None = None
    account: Identifier | None = None
    due: Annotated[str,StringConstraints(pattern=r'^\d{4}-\d{2}-\d{2}$')] | None = None


def parse(payload):
    value=TransferWire.model_validate(payload)
    if value.source==value.destination or len({line.product for line in value.lines})!=len(value.lines):
        raise ValueError('INVALID_TRANSFER_SCOPE')
    if value.due:
        date.fromisoformat(value.due)
    return value


def totals(events):
    """Determine outstanding quantities and cents from immutable decisions."""
    dispatch=next((item for _,item in events if item.action=='DISPATCH'),None)
    used={}
    funds=0
    for _,item in events:
        if item.action in CLAIMS:
            funds+=int(item.funds)
            for line in item.lines:
                used[line.product]=used.get(line.product,0)+line.quantity
    return dispatch,used,funds


def allocated(dispatch,used,claims):
    originals={line.product:line for line in dispatch.lines}
    result=[]
    for line in claims:
        source=originals.get(line.product)
        if not source or line.unit!=source.unit:
            raise ValueError('TRANSFER_LINE_MISMATCH')
        previous=used.get(line.product,0)
        end=previous+line.quantity
        if end>source.quantity or line.missing+line.damaged>source.quantity-end:
            raise ValueError('TRANSFER_QUANTITY_EXCEEDED')
        money={field:str(rounded_ratio(int(getattr(source,field))*end,source.quantity)-
                         rounded_ratio(int(getattr(source,field))*previous,source.quantity)) for field in ('milli','paisa')}
        money.update(label=source.label,packing=source.packing)
        result.append(line.model_copy(update=money))
    return result


def check_transition(history,event_id,event,writer):
    if writer!=(event.source if event.action in SOURCE else event.destination):
        raise ValueError('TRANSFER_WRITER_SCOPE')
    if not history:
        if event.action!='DRAFT' or event.transfer_id!=event_id:
            raise ValueError('TRANSFER_DRAFT_REQUIRED')
        if event.kind=='STOCK' and (not event.lines or any(not line.quantity for line in event.lines) or int(event.funds)):
            raise ValueError('INVALID_TRANSFER_LINES')
        if event.kind=='FUNDS' and (event.lines or not int(event.funds) or not event.source_method or not event.destination_method):
            raise ValueError('INVALID_TRANSFER_FUNDS')
        return
    draft=history[0][1]
    if (event.transfer_id,event.source,event.destination,event.kind)!=(draft.transfer_id,draft.source,draft.destination,draft.kind):
        raise ValueError('TRANSFER_IDENTITY_MISMATCH')
    actions={item.action for _,item in history}
    if event.action in {'SUBMIT','APPROVE','CANCEL','DISPATCH'}:
        previous=history[-1][1].action
        allowed={'SUBMIT':{'DRAFT'},'APPROVE':{'SUBMIT'},'CANCEL':{'DRAFT','SUBMIT','APPROVE'},'DISPATCH':{'APPROVE'}}
        if previous not in allowed[event.action]:
            raise ValueError('TRANSFER_STATE_CONFLICT')
        if event.action=='DISPATCH':
            if draft.kind=='STOCK':
                if [(l.product,l.unit,l.quantity) for l in draft.lines]!=[(l.product,l.unit,l.quantity) for l in event.lines]:
                    raise ValueError('DISPATCH_DIFFERS_FROM_APPROVAL')
            elif event.funds!=draft.funds or event.source_method!=draft.source_method or event.destination_method!=draft.destination_method or not event.account:
                raise ValueError('DISPATCH_DIFFERS_FROM_APPROVAL')
        return
    dispatch,used,paid=totals(history)
    if not dispatch:
        raise ValueError('VERIFIED_DISPATCH_REQUIRED')
    if event.action in {'CLEAR','RESTOCK'}:
        expected={'CLEAR':{'RECEIVE','LOSS'},'RESTOCK':{'RETURN'}}[event.action]
        original=next((item for key,item in history if key==event.reference and item.action in expected),None)
        if not original or any(item.action==event.action and item.reference==event.reference for _,item in history):
            raise ValueError('TRANSFER_ALREADY_SETTLED_OR_UNKNOWN')
        if event.lines!=original.lines or event.funds!=original.funds:
            raise ValueError('TRANSFER_SETTLEMENT_MISMATCH')
        return
    dispatch_id=next(key for key,item in history if item.action=='DISPATCH')
    if event.reference!=dispatch_id:
        raise ValueError('TRANSFER_DISPATCH_REFERENCE_MISMATCH')
    if event.action=='RESOLVE':
        state,remaining,funds=summarize(history)
        returns={key for key,item in history if item.action=='RETURN'}-{item.reference for _,item in history if item.action=='RESTOCK'}
        if state!='DISPUTED' or any(remaining.values()) or funds or returns or event.lines or int(event.funds) or int(event.discrepancy):
            raise ValueError('UNRESOLVED_TRANSFER_QUANTITY_OR_VALUE')
        return
    if event.action in {'LOSS','RETURN'} and 'DISPUTE' not in actions and not any(
            int(item.discrepancy) or any(line.missing or line.damaged or line.incorrect for line in item.lines)
            for _,item in history if item.action=='RECEIVE'):
        raise ValueError('TRANSFER_DISPUTE_REQUIRED')
    if event.kind=='STOCK':
        if not event.lines or int(event.funds) or int(event.discrepancy):
            raise ValueError('INVALID_TRANSFER_LINES')
        if event.lines!=allocated(dispatch,used,event.lines):
            raise ValueError('TRANSFER_COST_MISMATCH')
        good=any(line.quantity for line in event.lines)
        differences=any(line.missing or line.damaged or line.incorrect for line in event.lines)
        if (event.action=='DISPUTE' and (good or not differences)) or (event.action!='DISPUTE' and not good):
            raise ValueError('INVALID_TRANSFER_QUANTITIES')
        if event.action in {'LOSS','RETURN'} and differences:
            raise ValueError('INVALID_TRANSFER_RESOLUTION')
    else:
        value=int(event.funds)
        difference=int(event.discrepancy)
        if event.lines or paid+value>int(dispatch.funds):
            raise ValueError('TRANSFER_FUNDS_EXCEEDED')
        if (event.action=='DISPUTE' and (value or not difference)) or (event.action!='DISPUTE' and not value):
            raise ValueError('INVALID_TRANSFER_FUNDS')
        if event.action=='RECEIVE' and (not event.account or event.destination_method!=dispatch.destination_method):
            raise ValueError('TRANSFER_ACCOUNT_MISMATCH')
        if event.action in {'LOSS','RETURN'} and difference:
            raise ValueError('INVALID_TRANSFER_RESOLUTION')


def summarize(history):
    draft=history[0][1]
    dispatch,used,paid=totals(history)
    if not dispatch:
        state={'DRAFT':'DRAFT','SUBMIT':'PENDING_APPROVAL','APPROVE':'APPROVED','CANCEL':'CANCELLED'}[history[-1][1].action]
        return state,{},0
    remaining={line.product:line.quantity-used.get(line.product,0) for line in dispatch.lines}
    funds=int(dispatch.funds)-paid
    settled={item.reference for _,item in history if item.action in {'RESTOCK','CLEAR'}}
    returns=any(item.action=='RETURN' and key not in settled for key,item in history)
    unresolved=any(remaining.values()) or funds>0 or returns
    if not unresolved:
        wrong=False
        resolved_funds=0
        for _,item in history:
            if item.action in CLAIMS:
                resolved_funds+=int(item.funds)
            if item.action=='RESOLVE':
                wrong=False
            elif any(line.incorrect for line in item.lines) or (draft.kind=='FUNDS' and int(item.discrepancy)>int(dispatch.funds)-resolved_funds):
                wrong=True
        if wrong:
            return 'DISPUTED',remaining,funds
        return 'RECEIVED',remaining,funds
    observations=[item for _,item in history if item.action in DESTINATION]
    if returns or any(item.action=='DISPUTE' or int(item.discrepancy) or any(line.missing or line.damaged or line.incorrect for line in item.lines)
                      for item in observations):
        return 'DISPUTED',remaining,funds
    return ('PARTIALLY_RECEIVED' if observations else 'DISPATCHED'),remaining,funds
