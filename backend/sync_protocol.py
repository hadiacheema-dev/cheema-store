"""Wire format shared by branch workers and the central service."""
from hashlib import sha256
import json
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from migration_v21 import CAPTURES
from transfer_protocol import parse as parse_transfer

PROTOCOL = '1'
MAX_BODY = 16 * 1024 * 1024
BRANCHES = {'PF': 'Police Foundation', 'PWD': 'PWD', 'GT': 'Ghori Town'}
SPECS = {item.event: item for item in CAPTURES if item.event}
ANCHORS = {item.table for item in CAPTURES if not item.event} | {'products','ledger_accounts'}
CONTROLS = {'inventory': 'INVENTORY', 'receivables': 'CUSTOMER_RECEIVABLES',
            'suppliers': 'SUPPLIER_PAYABLE', 'payroll': 'OUTSTANDING_SALARIES'}
ID = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{32}$')]
Digest = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]
Number = Annotated[int, Field(ge=0, le=9223372036854775807)]
Scalar = str | int | None


class Wire(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)


class Identity(Wire):
    device_id: ID
    installation_id: ID
    branch: Literal['PF','PWD','GT']
    environment: Literal['original','demo']


class Anchor(Wire):
    entity_id: ID
    kind: str


class Record(Wire):
    entity_id: ID
    event_type: Annotated[str, StringConstraints(max_length=40)]
    dependencies: dict[str, ID | None]
    payload: dict


class Event(Record):
    event_id: ID
    branch_id: ID
    device_id: ID
    installation_id: ID
    schema_version: Literal[21]
    sequence: Number
    revision: Annotated[int, Field(ge=1, le=2147483647)]
    created_at: Annotated[str, StringConstraints(pattern=r'^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)?$')]


class Group(Wire):
    group_id: ID
    events: Annotated[list[Event], Field(min_length=1,max_length=25000)]
    anchors: Annotated[list[Anchor], Field(default_factory=list,max_length=25000)]


class Baseline(Wire):
    identity: Identity
    watermark: Number
    records: Annotated[list[Record], Field(max_length=100000)]
    anchors: Annotated[list[Anchor], Field(max_length=100000)]
    events: Annotated[list[Event], Field(max_length=100000)]
    reconciliation: dict[str, str]


class Snapshot(Wire):
    manifest: Baseline
    sha256: Digest


class Upload(Wire):
    group: Group
    sha256: Digest
    reconciliation: dict[str,str] | None = None


class Catalogue(Wire):
    branch: Literal['PF','PWD','GT']
    product_id: ID
    version: Annotated[int, Field(ge=1,le=2147483647)]
    expected_barcode: Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9._/-]{1,64}$')] | None
    barcode: Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9._/-]{1,64}$')] | None


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',',':'), allow_nan=False).encode('utf-8')


def fingerprint(value):
    return sha256(canonical(value)).hexdigest()


def branch_identity(environment, branch):
    return uuid5(NAMESPACE_URL, f'urn:cheema-atta-chakki-store:{environment}:branch:{branch}').hex


def check_url(url):
    target = urlsplit(url)
    if (target.scheme not in {'http','https'} or not target.hostname or target.username or target.password
            or target.query or target.fragment or target.path not in {'','/'}):
        raise ValueError('INVALID_SERVER_URL')
    if target.scheme == 'http' and target.hostname not in {'127.0.0.1','::1','localhost'}:
        raise ValueError('HTTPS_REQUIRED')
    return url.rstrip('/')


def amount(value):
    if type(value) is not str or not re.fullmatch(r'-?(0|[1-9][0-9]{0,23})',value):
        raise ValueError('INVALID_AMOUNT')
    return int(value)


def verify_controls(values):
    if values is not None:
        if set(values) != set(CONTROLS):
            raise ValueError('INVALID_CONTROLS')
        for value in values.values():
            amount(value)


def verify_record(record):
    if record.event_type=='BRANCH_TRANSFER':
        if record.dependencies:
            raise ValueError('INVALID_TRANSFER_DEPENDENCIES')
        parse_transfer(record.payload)
        return
    spec = SPECS.get(record.event_type)
    if spec is None:
        raise ValueError('UNKNOWN_EVENT_TYPE')
    dependencies = {'source_id'} if record.event_type == 'JOURNAL_POSTED' else {column for column, _ in spec.links}
    if set(record.dependencies) != dependencies:
        raise ValueError('INVALID_DEPENDENCIES')
    payload = record.payload
    if record.event_type == 'JOURNAL_POSTED':
        if set(payload) != {'business_date','reference_type','lines'} or not isinstance(payload['lines'],list) or not 2<=len(payload['lines'])<=10000:
            raise ValueError('INVALID_JOURNAL')
        if not isinstance(payload['business_date'],str) or not re.fullmatch(r'\d{4}-\d\d-\d\d',payload['business_date']):
            raise ValueError('INVALID_JOURNAL')
        if not isinstance(payload['reference_type'],str) or not re.fullmatch(r'[A-Z0-9_]{1,80}',payload['reference_type']):
            raise ValueError('INVALID_JOURNAL')
        balance = 0
        for line in payload['lines']:
            if not isinstance(line,dict) or set(line)!={'account_id','code','amount'}:
                raise ValueError('INVALID_JOURNAL_LINE')
            if not isinstance(line['account_id'],str) or not re.fullmatch(r'[a-f0-9]{32}',line['account_id']):
                raise ValueError('INVALID_JOURNAL_ACCOUNT')
            if not isinstance(line['code'],str) or not re.fullmatch(r'[A-Z0-9_]{1,80}',line['code']):
                raise ValueError('INVALID_JOURNAL_ACCOUNT')
            balance += amount(line['amount'])
        if balance:
            raise ValueError('UNBALANCED_JOURNAL')
        return
    fields = {'action','cost','normal_loss','abnormal_loss','grams'} if record.event_type=='PRODUCTION_EVENT' else set(spec.fields.split())
    if set(payload)!=fields:
        raise ValueError('INVALID_PAYLOAD_FIELDS')
    for value in payload.values():
        if value is None or type(value) is int and abs(value)<2**63:
            continue
        if isinstance(value,str) and re.fullmatch(r'[a-zA-Z0-9 ._+/-]{1,80}',value):
            continue
        raise ValueError('INVALID_PAYLOAD_VALUE')
