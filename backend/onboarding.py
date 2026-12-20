"""Branch owner review. Only catalogue approval changes operational records."""
import csv
import io
import json
import re
import sqlite3
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
from typing import Literal

from fastapi import Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from accounting import pk_date
from api_errors import ApiError
from auth import GRANTS, ROLES, activity, authorize
from import_catalogue import (CSV_FIELDS, CatalogueRow, catalogue_digest, check_overlaps,
                              normalize_name, validate_row, verified_snapshot, write_catalogue)

# Blank forms contain no payroll, contacts, business estimates or passwords.
SHEETS = {
    "business": "business_name business_name_urdu address contact",
    "branch": "branch_name location device_label",
    "catalogue": " ".join(CSV_FIELDS),
    "inventory": "product_ref barcode unit counted_quantity purchase_price carrying_value minimum_stock verified_on reference",
    "employees": "employee_ref name role permissions start_date salary_type salary_amount attendance_required outstanding_salary employee_advance verified_on reference",
    "accounts": "account_ref account_name method",
    "balances": "account_type account_or_party_ref amount verified_on reference",
    "customers": "customer_ref name contact outstanding_balance credit_limit payment_terms verified_on reference",
    "suppliers": "supplier_ref name contact outstanding_balance payment_terms verified_on reference",
    "chakki": "policy_ref activity wheat_input_kg wheat_cost_per_kg flour_product flour_kg chokar_kg other_output other_kg normal_loss_kg abnormal_loss_kg electricity_cost labor_cost packaging_cost grinding_rate_per_kg costing_policy verified_on reference",
    "hardware": "",
    "backup": "",
}
FIELDS = {key: ["branch", *value.split()] if value else [] for key, value in SHEETS.items()}
DEBITS = {"CASH", "JAZZCASH", "EASYPAISA", "BANK_TRANSFER", "CUSTOMER_RECEIVABLES",
          "EMPLOYEE_ADVANCES", "INVENTORY"}
CREDITS = {"SUPPLIER_PAYABLE", "OUTSTANDING_SALARIES", "CUSTOMER_DEPOSITS"}
MONEY = set("amount salary_amount outstanding_salary employee_advance outstanding_balance credit_limit purchase_price carrying_value wheat_cost_per_kg electricity_cost labor_cost packaging_cost grinding_rate_per_kg".split())
QUANTITIES = set("counted_quantity minimum_stock wheat_input_kg flour_kg chokar_kg other_kg normal_loss_kg abnormal_loss_kg".split())
OPTIONAL = {"contact","permissions","barcode","other_output"}


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section: str
    branch: str
    action: Literal["headers","preview","verify","approve","reopen"]
    text: str = Field(default="", max_length=2_000_000)
    delimiter: Literal[",",";","\t"] = ","
    mapping: dict[str, str] = Field(default_factory=dict)
    digest: str = ""
    verified_on: str = ""
    reference: str = Field(default="", max_length=100)
    confirmed: bool = False


def stop(message, status=422):
    raise ApiError(status, "Setup review", "setup_review", message)


def valid_day(value):
    try:
        return date.fromisoformat(value).isoformat() == value and value <= pk_date()
    except ValueError:
        return False


def read_sheet(body):
    fields = FIELDS[body.section]
    if not fields:
        return [], []
    if "\x00" in body.text or "\ufffd" in body.text or body.text.startswith("PK\x03"):
        stop("Use UTF-8 CSV text. / یو ٹی ایف ۸ سی ایس وی فائل منتخب کریں۔")
    reader = csv.reader(io.StringIO(body.text.lstrip("\ufeff"), newline=""), delimiter=body.delimiter, strict=True)
    try:
        headers = [h.strip() for h in next(reader, [])]
        normalized = [h.casefold() for h in headers]
        if (not headers or not all(headers) or len(headers)>80 or max(map(len,headers))>128
                or len(set(normalized)) != len(headers)):
            stop("Use unique column headings. / ہر کالم کا الگ نام لکھیں۔")
        if body.action == "headers":
            return headers, []
        names = [body.mapping.get(field, field) for field in fields]
        used = [name for name in names if name]
        if len(used)!=len(set(used)) or any(name not in headers for name in used):
            stop("Check mapping. Use each source column once. / کالم دوبارہ چیک کریں۔")
        rows = []
        for cells in reader:
            if not cells:
                continue
            if len(rows)>=250 or len(cells)!=len(headers) or any(len(cell)>300 for cell in cells):
                stop("Use up to 250 rows, matching columns and short cells. / قطاریں اور کالم چیک کریں۔")
            source = dict(zip(headers,cells))
            values = {field:source.get(name,"").strip() for field,name in zip(fields,names)}
            rows.append((reader.line_num,values))
        if not rows:
            stop("No records. / کوئی ریکارڈ نہیں۔")
        return headers,rows
    except csv.Error:
        stop("Invalid CSV quoting. / فائل کی ساخت درست نہیں۔")


def worksheet_errors(section, v):
    errors = []
    optional = OPTIONAL.copy()
    if section == "chakki":
        if v["activity"] == "CUSTOMER_GRINDING":
            for field in FIELDS[section]:
                if field not in {"branch","policy_ref","activity","grinding_rate_per_kg","costing_policy","verified_on","reference"}:
                    optional.add(field)
                    if v[field]:
                        errors.append("Keep customer wheat separate / گاہک کی گندم الگ رکھیں")
        elif v["activity"] == "PRODUCTION":
            optional.add("grinding_rate_per_kg")
        else:
            errors.append("activity: PRODUCTION / CUSTOMER_GRINDING")
    for key,value in v.items():
        if not value:
            if key not in optional:
                errors.append(key + ": missing / خالی ہے")
        elif key in MONEY | QUANTITIES:
            pattern = r"[0-9]{1,9}(?:\.[0-9]{1,3})?" if key in QUANTITIES else r"[0-9]{1,10}(?:\.[0-9]{1,2})?"
            if not re.fullmatch(pattern,value):
                errors.append(key + ": invalid amount / غلط رقم یا مقدار")
        elif key in ("start_date","verified_on") and not valid_day(value):
            errors.append(key + ": YYYY-MM-DD / تاریخ چیک کریں")
    if section=="employees":
        if v["role"] not in ROLES or v["salary_type"] not in ("MONTHLY","DAILY","HOURLY") or v["attendance_required"] not in ("YES","NO"):
            errors.append("Check role, pay type and attendance / ملازم کی تفصیل چیک کریں")
        allowed = {"BRANCH_MANAGER":GRANTS,"CASHIER":{"expense_entry","own_payslips","closing_submit"},
                   "CHAKKI_WORKER":{"own_payslips"}}.get(v["role"],set())
        if set(v["permissions"].split()) - allowed:
            errors.append("Permission outside role / غیر مجاز اختیار")
    if section=="accounts" and v["method"] not in ("CASH","JAZZCASH","EASYPAISA","BANK_TRANSFER"):
        errors.append("Check method / اکاؤنٹ کی قسم چیک کریں")
    if section=="balances" and v["account_type"] not in DEBITS | CREDITS:
        errors.append("Use an opening account only / صرف ابتدائی کھاتہ")
    if section=="inventory":
        if v["unit"] not in ("kg","litre","piece","bottle","packet"):
            errors.append("Invalid stock unit / غلط اکائی")
        elif not errors and v["unit"] not in ("kg","litre") and any(Decimal(v[k])%1 for k in ("counted_quantity","minimum_stock")):
            errors.append("Whole packs only / پورے پیکٹ لکھیں")
        if not errors:
            value = (Decimal(v["counted_quantity"])*Decimal(v["purchase_price"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if value != Decimal(v["carrying_value"]):
                errors.append("Reconcile count × cost with carrying value / مالیت چیک کریں")
    if section=="chakki" and not errors and v["activity"]=="PRODUCTION":
        output = sum(Decimal(v[key]) for key in QUANTITIES if key.endswith("_kg") and key!="wheat_input_kg")
        if output != Decimal(v["wheat_input_kg"]) or not output or (Decimal(v["other_kg"]) and not v["other_output"]):
            errors.append("Outputs plus losses must equal wheat input / پیداوار اور نقصان کا مجموعہ چیک کریں")
    return list(dict.fromkeys(errors))


def progress(db, branch):
    rows = db.connection().exec_driver_sql("""SELECT record,after_values FROM employee_activity
        WHERE id IN (SELECT max(id) FROM employee_activity WHERE action='SETUP_REVIEW'
        AND branch_id=? GROUP BY record)""",(branch,)).all()
    result = {}
    for key,data in rows:
        result[key] = json.loads(data)
    return result


def register_onboarding(app, branch_scope, require_schema):
    @app.get("/setup/state")
    def state(response: Response, branch=Depends(branch_scope), db=Depends(require_schema)):
        authorize(db,"import")
        response.headers["Cache-Control"]="private, no-store"
        return {"branch":branch.branch_code,"label":branch.name,"fields":FIELDS,"progress":progress(db,branch.id)}

    @app.post("/setup/review")
    def review(body: Review, response: Response, branch=Depends(branch_scope), db=Depends(require_schema)):
        actor = authorize(db,"import")
        response.headers["Cache-Control"]="private, no-store"
        key = body.section
        if key not in SHEETS or body.branch != branch.branch_code:
            stop("Check the selected branch. / شاخ چیک کریں۔",403)
        prior = progress(db,branch.id).get(key,{})
        if body.action=="reopen":
            activity(db,"SETUP_REVIEW",key,branch.id,after={"status":"incomplete"})
            db.commit()
            return {"outcome":"incomplete"}
        headers, records = read_sheet(body)
        if body.action=="headers":
            return {"headers":headers}
        digest = sha256(json.dumps([body.branch,key,[v for _,v in records]],sort_keys=True).encode()).hexdigest()
        report = []
        seen = set()
        products = []
        for line,v in records:
            errors = []
            if v["branch"]!=body.branch:
                errors.append("Wrong branch / غلط شاخ")
            if key=="catalogue":
                row = CatalogueRow(line,{k:v[k] for k in CSV_FIELDS},errors)
                validate_row(row)
                products.append(row)
            else:
                errors.extend(worksheet_errors(key,v))
                identity = normalize_name(v[FIELDS[key][1]])
                if key=="balances":
                    identity += ":" + normalize_name(v["account_or_party_ref"])
                if identity in seen or (seen and key in ("business","branch")):
                    errors.append("Duplicate reference / حوالہ دہرایا گیا")
                seen.add(identity)
            report.append({"line":line,"values":v,"errors":errors})
        receipt = None
        raw = db.connection().connection.driver_connection
        if products:
            content = catalogue_digest(products)
            receipt = raw.execute("SELECT product_count FROM catalogue_imports WHERE branch_id=? AND content_hash=?",
                                  (branch.id,content)).fetchone()
            if not receipt:
                original = raw.row_factory
                try:
                    raw.row_factory = sqlite3.Row
                    check_overlaps(raw,branch.id,products)
                finally:
                    raw.row_factory = original
            for item,row in zip(report,products):
                item["errors"].extend(row.overlaps)
                if row.missing:
                    item["errors"].append("Missing / نامکمل: "+", ".join(row.missing))
                if row.values["verification_status"]!="VERIFIED":
                    item["errors"].append("Verification pending / تصدیق باقی ہے")
                if row.product is None and not row.errors:
                    item["errors"].append("Invalid product / غلط پراڈکٹ")
                if row.errors:
                    item["errors"].append("Correct this row before import / درآمد سے پہلے قطار درست کریں")
        valid = not any(item["errors"] for item in report)
        result = {"digest":digest,"rows":report,"valid":valid,"outcome":"preview"}
        if key=="balances" and valid:
            if len({v["verified_on"] for _,v in records})>1:
                stop("Use a single cutover date. / ایک تاریخ منتخب کریں۔")
            debit = sum(Decimal(v["amount"]) for _,v in records if v["account_type"] in DEBITS)
            credit = sum(Decimal(v["amount"]) for _,v in records if v["account_type"] in CREDITS)
            result["proposal"] = {"assets":str(debit),"liabilities":str(credit),
                                  "opening_credit":str(max(0,debit-credit)),"opening_debit":str(max(0,credit-debit)),
                                  "balanced_total":str(max(debit,credit))}
        if receipt and valid:
            return {**result,"outcome":"already_applied"}
        if body.action=="preview":
            return result
        if not valid or body.digest!=digest or not body.confirmed:
            stop("Preview and confirm the exact sheet first. / پہلے فائل چیک کریں۔",409)
        if not valid_day(body.verified_on) or not body.reference.strip():
            stop("Verification date and supporting reference required. / تاریخ اور حوالہ درج کریں۔")
        if any(v.get("verified_on","") > body.verified_on for _,v in records):
            stop("Review cannot precede the evidence date. / تاریخ چیک کریں۔")
        evidence = {"digest":digest,"verified_on":body.verified_on,"reference":body.reference.strip(),"count":len(records)}
        status = "verified"
        if body.action=="approve":
            if prior.get("status")!="verified" or any(prior.get(k)!=val for k,val in evidence.items()):
                stop("Verify these details first. / پہلے تصدیق کریں۔",409)
            status = "approved"
            if products:
                try:
                    backup = verified_snapshot(Path(db.get_bind().url.database))
                    write_catalogue(raw,branch.id,actor["id"],products,content,backup)
                except ValueError:
                    stop("Verified backup required. Check Backup and Recovery. / تصدیق شدہ بیک اپ ضروری ہے۔",409)
                except sqlite3.Error:
                    db.rollback()
                    stop("Import rolled back. No rows applied. / کوئی قطار محفوظ نہیں ہوئی۔",409)
                evidence["backup_id"] = backup
                result["backup_id"] = backup
        activity(db,"SETUP_REVIEW",key,branch.id,after={**evidence,"status":status})
        db.commit()
        return {**result,"outcome":"applied" if products and status=="approved" else status}
