"""Owner-only, read-only reporting over the central synchronization projections."""
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
import csv
import io
import ipaddress
import json
from os import environ
from pathlib import Path
import re
import secrets
import sqlite3
from time import time
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from sync_protocol import BRANCHES, MAX_BODY
from transfer_protocol import parse as parse_transfer, summarize as summarize_transfer


OWNER_COOKIE = "cheema_central_owner"
SESSION_SECONDS = 8 * 60 * 60
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_FAILURES = 5
FRESH_SECONDS = 2 * 60
STALE_SECONDS = 15 * 60
PAKISTAN = ZoneInfo("Asia/Karachi")
OWNER_HASHER = PasswordHasher(type=Type.ID)
OWNER_DUMMY_HASH = OWNER_HASHER.hash(secrets.token_urlsafe(32))
METHOD_KEYS = {"CASH": "cash", "JAZZCASH": "jazzcash", "EASYPAISA": "easypaisa", "BANK_TRANSFER": "bank"}
COST_CODES = {"COGS", "CHAKKI_PRODUCTION_COST", "CHAKKI_ABNORMAL_LOSS", "GRINDING_DIRECT", "INVENTORY_VARIANCE"}
REVENUE_CODES = {"SALES", "SERVICES", "OTHER_INCOME", "CASH_VARIANCE_INCOME"}
FINANCIAL_FIELDS = (
    "total_sales", "merchandise_sales", "chakki_service_revenue", "sales_returns", "cogs",
    "gross_profit", "operating_expenses", "salary_expense", "net_profit",
    "confirmed_cash_receipts", "confirmed_jazzcash_receipts", "confirmed_easypaisa_receipts",
    "confirmed_bank_receipts", "pending_digital_verification", "cash_balance", "jazzcash_balance",
    "easypaisa_balance", "bank_balance", "receivables", "supplier_payables", "salary_liabilities",
    "pending_supplier_payment_amount",
    "customer_deposits", "owner_contributions", "owner_withdrawals", "stock_in_transit",
    "funds_in_transit", "due_from_branches", "due_to_branches",
)

OWNER_DDL = """
CREATE TABLE IF NOT EXISTS central_owner_accounts(
 username TEXT PRIMARY KEY,password_hash TEXT NOT NULL,created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS central_owner_sessions(
 token_hash TEXT PRIMARY KEY,username TEXT NOT NULL REFERENCES central_owner_accounts(username),
 created_at INTEGER NOT NULL,expires_at INTEGER NOT NULL,last_seen INTEGER NOT NULL,revoked_at INTEGER);
CREATE INDEX IF NOT EXISTS central_owner_session_expiry ON central_owner_sessions(expires_at);
CREATE TABLE IF NOT EXISTS central_owner_login_limits(
 client_hash TEXT NOT NULL,username_hash TEXT NOT NULL,window_started INTEGER NOT NULL,
 failures INTEGER NOT NULL,blocked_until INTEGER NOT NULL,PRIMARY KEY(client_hash,username_hash));
CREATE TABLE IF NOT EXISTS central_owner_audit(
 id INTEGER PRIMARY KEY,username TEXT NOT NULL,action TEXT NOT NULL,client_hash TEXT NOT NULL,occurred_at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS central_owner_audit_no_update BEFORE UPDATE ON central_owner_audit
 BEGIN SELECT raise(ABORT,'Owner audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS central_owner_audit_no_delete BEFORE DELETE ON central_owner_audit
 BEGIN SELECT raise(ABORT,'Owner audit is append-only'); END;
CREATE TABLE IF NOT EXISTS central_branch_status(
 branch TEXT PRIMARY KEY,report TEXT,received_at TEXT,last_successful_sync TEXT,last_data_coverage TEXT,
 status_sequence INTEGER NOT NULL DEFAULT 0,connection_state TEXT NOT NULL DEFAULT 'unknown',
 connection_observed_at TEXT);
"""

AnnotatedId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
AnnotatedCode = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9_:]{1,80}$")]
AnnotatedName = Annotated[str, StringConstraints(min_length=1, max_length=150)]
AnnotatedDate = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d\d-\d\d$")]
AnnotatedIntegerText = Annotated[str, StringConstraints(pattern=r"^-?\d{1,20}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AccountStatus(StrictModel):
    account_id: AnnotatedId = Field()
    code: AnnotatedCode = Field()
    category: Literal["ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"]
    method: Literal["CASH", "JAZZCASH", "EASYPAISA", "BANK_TRANSFER"] | None


class ProductStatus(StrictModel):
    product_id: AnnotatedId = Field()
    name: AnnotatedName = Field()
    category: AnnotatedName = Field()
    product_type: AnnotatedName = Field()
    unit: AnnotatedName = Field()


class InventoryStatus(StrictModel):
    product_id: AnnotatedId = Field()
    name: AnnotatedName = Field()
    category: AnnotatedName = Field()
    unit: AnnotatedName = Field()
    quantity_micro: int = Field(ge=0, le=999_999_999_999)
    minimum_micro: int = Field(ge=0, le=999_999_999_999)
    carrying_paisa: int = Field(ge=0, le=9_223_372_036_854_775_807)


class OwnerMetric(StrictModel):
    section: Literal["Attention", "Inventory", "Payroll", "Production"]
    metric: AnnotatedName = Field()
    value: AnnotatedIntegerText | None
    unit: Literal["count", "paisa", "grams"]


class StockActivity(StrictModel):
    date: AnnotatedDate = Field()
    product_id: AnnotatedId = Field()
    movement_type: AnnotatedCode = Field()
    quantity_change: int
    unit: AnnotatedName = Field()


class DailyClosing(StrictModel):
    day: AnnotatedDate | None
    state: Literal["OPEN", "SUBMITTED", "UNDER_REVIEW", "APPROVED", "REOPENED", "NOT_OPENED"] | None
    unclosed_business_days: int = Field(ge=0, le=100_000)
    cash_shortage_paisa: int = Field(ge=0, le=9_223_372_036_854_775_807)
    cash_surplus_paisa: int = Field(ge=0, le=9_223_372_036_854_775_807)


class BackupHealth(StrictModel):
    status_available: bool = True
    last_successful_at: str | None
    no_successful_backup: bool
    overdue: bool
    failure_after_last_success: bool
    secondary_unavailable: bool
    insufficient_storage: bool = False
    recovery_rehearsal_failed: bool
    corrupted_backup: bool = False


class OwnerStatusReport(StrictModel):
    schema_version: Literal[23]
    last_event_sequence: int = Field(ge=0, le=9_223_372_036_854_775_807)
    first_business_date: AnnotatedDate | None
    last_business_date: AnnotatedDate | None
    pending_events: int = Field(ge=0, le=100_000_000)
    failed_events: int = Field(ge=0, le=100_000_000)
    inventory: list[InventoryStatus] = Field(max_length=100_000)
    catalogue: list[ProductStatus] = Field(max_length=100_000)
    accounts: list[AccountStatus] = Field(max_length=10_000)
    attention: list[OwnerMetric] = Field(max_length=1000)
    daily_closing: DailyClosing
    recent_stock_activity: list[StockActivity] = Field(max_length=100)
    backup_health: BackupHealth | None = None


def owner_schema(path: Path):
    if not path.exists():
        raise ValueError("Central database does not exist.")
    uri = path.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "central_meta" not in tables:
            raise ValueError("Owner authentication requires the isolated central database.")
        db.executescript(OWNER_DDL)
        db.commit()


def owner_origins(configured=None):
    raw = environ.get("UTILITY_CENTRAL_OWNER_WEB_ORIGINS", "") if configured is None else ",".join(configured)
    origins = set()
    for candidate in raw.split(","):
        candidate = candidate.strip()
        if not candidate:
            continue
        parts = urlsplit(candidate)
        try:
            local = parts.hostname == "localhost" or ipaddress.ip_address(parts.hostname).is_loopback
        except (ValueError, TypeError):
            local = False
        if (parts.scheme not in {"https", "http"} or not parts.netloc or parts.username or parts.password
                or parts.path not in {"", "/"} or parts.query or parts.fragment or "*" in candidate
                or (parts.scheme != "https" and not local)):
            raise ValueError("Configure exact HTTPS owner web origins; HTTP is allowed only on loopback.")
        origins.add(f"{parts.scheme}://{parts.netloc}")
    return sorted(origins)


def _client_hash(request):
    host = request.client.host if request.client else "unknown"
    return sha256(host.encode("utf-8")).hexdigest()


def _audit(db, username, action, client_hash):
    db.execute("INSERT INTO central_owner_audit(username,action,client_hash,occurred_at) VALUES(?,?,?,?)",
               (username[:48], action, client_hash, datetime.now(timezone.utc).isoformat(timespec="seconds")))


def _parse_period(period, start, end):
    today = datetime.now(PAKISTAN).date()
    if period != "custom" and (start is not None or end is not None):
        raise ValueError("INVALID_DATE_RANGE")
    if period == "today":
        first = last = today
    elif period == "yesterday":
        first = last = today - timedelta(days=1)
    elif period == "week":
        last = today
        first = today - timedelta(days=today.weekday())
    elif period == "month":
        last = today
        first = today.replace(day=1)
    elif period == "custom":
        try:
            first = date.fromisoformat(start or "")
            last = date.fromisoformat(end or "")
        except ValueError:
            raise ValueError("INVALID_DATE_RANGE") from None
        if first.isoformat() != start or last.isoformat() != end or first > last or last > today:
            raise ValueError("INVALID_DATE_RANGE")
    else:
        raise ValueError("INVALID_PERIOD")
    days = (last - first).days + 1
    if first.toordinal() <= days:
        raise ValueError("INVALID_DATE_RANGE")
    previous_end = first - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)
    return first, last, previous_start, previous_end, today


def _json_records(db, branch, kinds=None):
    if kinds:
        placeholders = ",".join("?" for _ in kinds)
        rows = db.execute(f"SELECT kind,record FROM entities WHERE branch=? AND record IS NOT NULL AND kind IN ({placeholders})",
                          (branch, *kinds))
    else:
        rows = db.execute("SELECT kind,record FROM entities WHERE branch=? AND record IS NOT NULL", (branch,))
    return [(row["kind"], json.loads(row["record"])) for row in rows]


def _financial(records, report, start, end, today):
    journals = [record for kind, record in records if kind == "JOURNAL_POSTED"]
    activity = defaultdict(int)
    balances = defaultdict(int)
    recent_dates = []
    account_methods = {account["account_id"]: account["method"] for account in report["accounts"]}
    # Wire journals normalize FUNDS:<local id> to FUNDS. Only the global
    # account identity distinguishes wallets, bank accounts and registers.
    account_codes = {a["account_id"]: a["code"] for a in report["accounts"]}
    account_mapping_available = bool(report["accounts"])
    for record in journals:
        payload = record["payload"]
        business_day = payload["business_date"]
        if business_day <= end.isoformat():
            for line in payload["lines"]:
                code = line["code"]
                if code == "FUNDS" or code.startswith("FUNDS:"):
                    code = account_codes.get(line["account_id"])
                    if not code or account_methods.get(line["account_id"]) not in METHOD_KEYS:
                        account_mapping_available = False
                        continue
                balances[code] += int(line["amount"])
        if start.isoformat() <= business_day <= end.isoformat():
            recent_dates.append(business_day)
            for line in payload["lines"]:
                activity[line["code"]] += int(line["amount"])

    merchandise = -activity["SALES"]
    service = -activity["SERVICES"]
    refunds = activity["SALES_REFUNDS"]
    total_sales = merchandise + service
    cogs = sum(activity[code] for code in COST_CODES)
    cost_accounts = set(COST_CODES)
    expense_codes = {code for code, amount in activity.items()
                     if amount and code not in cost_accounts and code.startswith("EXP_")}
    # Nonstandard expense accounts are included using the locally reported chart category.
    expense_categories = {item["code"]: item["category"] for item in report["accounts"]}
    expense_codes.update(code for code, amount in activity.items()
                         if amount and expense_categories.get(code) == "EXPENSE" and code not in cost_accounts)
    operating_expenses = sum(activity[code] for code in expense_codes)
    other_income = -activity["OTHER_INCOME"] - activity["CASH_VARIANCE_INCOME"]
    gross_profit = total_sales - refunds - cogs
    net_profit = gross_profit + other_income - operating_expenses
    receipts = defaultdict(int)
    for record in journals:
        payload = record["payload"]
        if not start.isoformat() <= payload["business_date"] <= end.isoformat():
            continue
        if payload["reference_type"] not in {"CUSTOMER_PAYMENT", "UDHAAR_RECEIPT"}:
            continue
        for line in payload["lines"]:
            if (line["code"] == "FUNDS" or line["code"].startswith("FUNDS:")) and int(line["amount"]) > 0:
                method = account_methods.get(line["account_id"])
                if method in METHOD_KEYS:
                    receipts[method] += int(line["amount"])

    fund_balances = defaultdict(int)
    recorded_accounts = []
    method_labels = {"CASH": "Cash", "JAZZCASH": "JazzCash", "EASYPAISA": "EasyPaisa", "BANK_TRANSFER": "Bank"}
    for account in report["accounts"]:
        method = account["method"]
        if method in METHOD_KEYS and account["code"].startswith("FUNDS:"):
            fund_balances[method] += balances[account["code"]]
        recorded_accounts.append({
            "account": method_labels.get(method, account["code"]),
            "category": account["category"], "method": method,
            "balance_paisa": balances[account["code"]],
        })
    metrics = {
        "total_sales": total_sales, "merchandise_sales": merchandise, "chakki_service_revenue": service,
        "sales_returns": refunds, "cogs": cogs, "gross_profit": gross_profit,
        "operating_expenses": operating_expenses, "salary_expense": activity["EXP_SALARIES"],
        "net_profit": net_profit, "confirmed_cash_receipts": receipts["CASH"],
        "confirmed_jazzcash_receipts": receipts["JAZZCASH"],
        "confirmed_easypaisa_receipts": receipts["EASYPAISA"],
        "confirmed_bank_receipts": receipts["BANK_TRANSFER"],
        "cash_balance": fund_balances["CASH"], "jazzcash_balance": fund_balances["JAZZCASH"],
        "easypaisa_balance": fund_balances["EASYPAISA"], "bank_balance": fund_balances["BANK_TRANSFER"],
        "receivables": balances["CUSTOMER_RECEIVABLES"], "supplier_payables": -balances["SUPPLIER_PAYABLE"],
        "salary_liabilities": -balances["OUTSTANDING_SALARIES"], "customer_deposits": -balances["CUSTOMER_DEPOSITS"],
        "owner_contributions": -activity["OWNER_CAPITAL"], "owner_withdrawals": activity["OWNER_WITHDRAWALS"],
        "stock_in_transit": balances["INTERBRANCH_STOCK_TRANSIT"],
        "funds_in_transit": balances["INTERBRANCH_FUNDS_TRANSIT"] + balances["FUNDS_CLEARING"],
        "due_from_branches": balances["INTERBRANCH_DUE_FROM"], "due_to_branches": -balances["INTERBRANCH_DUE_TO"],
        "inventory_carrying": balances["INVENTORY"],
        "activity_days": len(set(recent_dates)), "last_business_date": max(recent_dates, default=None),
        "receipts": dict(receipts), "account_mapping_available": account_mapping_available,
        "cash_actual_verified": False,
        "recorded_account_balances": recorded_accounts if account_mapping_available else None,
    }
    return metrics


def _sync_state(db, branch, branch_name, report, baseline, now):
    device = db.execute("SELECT revoked_at,lease,lease_until FROM devices WHERE branch=? AND revoked_at IS NULL", (branch,)).fetchone()
    status_row = db.execute("SELECT * FROM central_branch_status WHERE branch=?", (branch,)).fetchone()
    status_report = json.loads(status_row["report"]) if status_row and status_row["report"] else None
    received_at = status_row["received_at"] if status_row else None
    try:
        received_epoch = datetime.fromisoformat(received_at.replace("Z", "+00:00")).timestamp() if received_at else None
    except (ValueError, AttributeError):
        received_epoch = None
    age = max(0, int(now - received_epoch)) if received_epoch else None
    if not baseline:
        freshness = "unknown"
    elif age is None:
        freshness = "unknown"
    elif age <= FRESH_SECONDS:
        freshness = "fresh"
    elif age <= STALE_SECONDS:
        freshness = "delayed"
    else:
        freshness = "stale"
    if device and device["lease"] and device["lease_until"] and device["lease_until"] > now:
        connection = "online"
    elif status_row and status_row["connection_state"] == "offline":
        connection = "offline"
    else:
        connection = "unknown"
    pending = status_report["pending_events"] if status_report else None
    failed = status_report["failed_events"] if status_report else None
    conflict_count = db.execute("""SELECT count(*) FROM conflicts c WHERE c.branch=? AND NOT EXISTS(
        SELECT 1 FROM resolutions r WHERE r.conflict_id=c.id AND r.result='SOURCE_CORRECTION_RECORDED')""",
        (branch,)).fetchone()[0]
    reconciliation = db.execute("SELECT source,central,recorded_at FROM reconciliation WHERE branch=?", (branch,)).fetchone()
    reconciliation_result = None
    if reconciliation:
        source = json.loads(reconciliation["source"])
        central = json.loads(reconciliation["central"])
        reconciliation_result = {
            "matches": source == central, "source": source, "central": central,
            "recorded_at": reconciliation["recorded_at"],
        }
    warnings = []
    if not baseline:
        warnings.append("No synchronized baseline is available.")
    if status_report is None:
        warnings.append("Branch telemetry has not been received.")
    if pending:
        warnings.append("The branch reports pending synchronization events.")
    if failed:
        warnings.append("The branch reports failed synchronization events.")
    if conflict_count:
        warnings.append("Synchronization conflicts require review.")
    if freshness in {"delayed", "stale"}:
        warnings.append("Branch telemetry is not current.")
    if status_report and status_report.get("last_business_date") is None:
        warnings.append("No confirmed business-date coverage is reported.")
    return {
        "id": branch, "name": branch_name, "connection": connection, "freshness": freshness,
        "telemetry_received_at": received_at, "last_successful_sync": status_row["last_successful_sync"] if status_row else None,
        "last_data_coverage": status_row["last_data_coverage"] if status_row else None,
        "pending_events": pending, "failed_events": failed, "unresolved_conflicts": conflict_count if baseline else None,
        "last_daily_closing": status_report.get("daily_closing") if status_report else None,
        "data_age_seconds": age, "available": bool(baseline), "warnings": warnings,
        "reconciliation": reconciliation_result,
        "status_report": status_report,
    }


def _transfers(db, branches):
    groups = defaultdict(list)
    for row in db.execute("SELECT event_key,transfer_id,branch,payload,created_at FROM central_transfer_events ORDER BY cursor"):
        event = parse_transfer(json.loads(row["payload"]))
        if event.source in branches or event.destination in branches:
            groups[event.transfer_id].append((row["event_key"], event, row["created_at"]))
    items = []
    for transfer_id, history in groups.items():
        state, remaining, funds = summarize_transfer([(key, event) for key, event, _ in history])
        latest = history[-1][1]
        items.append({
            "transfer_id": transfer_id, "source": latest.source, "destination": latest.destination,
            "kind": latest.kind, "status": state, "last_updated": history[-1][2],
            "remaining_quantity_lines": sum(value > 0 for value in remaining.values()),
            "funds_remaining_paisa": funds,
        })
    items.sort(key=lambda item: item["last_updated"], reverse=True)
    return items


def _branch_dashboard(db, branch, start, end, today, now):
    branch_name = BRANCHES[branch]
    baseline = db.execute("SELECT * FROM baselines WHERE branch=?", (branch,)).fetchone()
    sync = _sync_state(db, branch, branch_name, None, baseline, now)
    records = _json_records(db, branch)
    status = sync["status_report"]
    # Historical projections remain useful during outages. Today's figures
    # require current telemetry so missing activity cannot look like zero sales.
    first_day = status.get("first_business_date") if status else None
    sync["history_start"] = first_day
    if not first_day or first_day > start.isoformat():
        sync["warnings"].append("Ledger history does not cover the full requested period.")
    if (not baseline or not first_day or not sync["last_data_coverage"]
            or first_day > end.isoformat() or (end >= today and sync["freshness"] != "fresh")):
        return {key: value for key, value in sync.items() if key != "status_report"} | {
            "available": False,
            "financial": None, "inventory": None, "best_selling": None, "slow_moving": None,
            "recent_purchases": None, "recent_stock_activity": None, "production": None, "attention": None,
            "backup_health": (status.get("backup_health") if status else None),
        }

    metrics = _financial(records, status or {"accounts": []}, start, end, today)
    if not metrics["account_mapping_available"]:
        sync["warnings"].append("Fund account mapping is incomplete.")
        for key in ("cash_balance", "jazzcash_balance", "easypaisa_balance", "bank_balance",
                    "confirmed_cash_receipts", "confirmed_jazzcash_receipts",
                    "confirmed_easypaisa_receipts", "confirmed_bank_receipts"):
            metrics[key] = None
    attention = ([{**item, "value": int(item["value"]) if item["value"] is not None else None}
                  for item in status["attention"]] if status else None)
    if attention is not None:
        pending_digital = next((int(item["value"]) for item in attention
                                if item["metric"] == "Pending digital verification" and item["value"] is not None), None)
        metrics["pending_digital_verification"] = pending_digital
        pending_supplier = next((int(item["value"]) for item in attention
                                 if item["metric"] == "Pending supplier payment amount" and item["value"] is not None), None)
        metrics["pending_supplier_payment_amount"] = pending_supplier
    else:
        metrics["pending_digital_verification"] = None
        metrics["pending_supplier_payment_amount"] = None

    inventory = status.get("inventory") if status else None
    inventory_summary = None
    if inventory is not None:
        items = inventory
        carrying = sum(item["carrying_paisa"] for item in items)
        ledger_value = metrics["inventory_carrying"]
        inventory_summary = {
            "items": items, "item_count": len(items),
            "carrying_paisa": carrying, "ledger_carrying_paisa": ledger_value,
            "reconciliation": ("unknown" if ledger_value is None or end.isoformat() != today.isoformat() or not status
                               or status.get("pending_events") else "match" if carrying == ledger_value else "mismatch"),
            "low_stock": [item for item in items if 0 < item["quantity_micro"] <= item["minimum_micro"]],
            "out_of_stock": [item for item in items if item["quantity_micro"] == 0],
        }

    catalogue = {item["product_id"]: item for item in (status.get("catalogue", []) if status else [])}
    journals = [record for kind, record in records if kind == "JOURNAL_POSTED"]
    lines_by_sale_item = defaultdict(list)
    sale_items_by_sale = defaultdict(list)
    sale_items = {}
    fulfillment_costs = {}
    purchases = {}
    purchase_lines = defaultdict(list)
    for kind, record in records:
        if kind == "SALE_LINE":
            sale_items[record["entity_id"]] = record
            sale_items_by_sale[record["dependencies"].get("sale_id")].append(record["entity_id"])
        elif kind == "FULFILLMENT_COST":
            fulfillment_costs[record["dependencies"]["item_id"]] = record["payload"]
        elif kind == "PURCHASE":
            purchases[record["entity_id"]] = record
        elif kind == "PURCHASE_LINE":
            purchase_lines[record["dependencies"]["purchase_id"]].append(record)
    for journal in journals:
        if journal["payload"]["reference_type"] != "SALE_RELEASE":
            continue
        sale_id = journal["dependencies"].get("source_id")
        sale_day = journal["payload"]["business_date"]
        if not sale_id or not start.isoformat() <= sale_day <= end.isoformat():
            continue
        for item_id in sale_items_by_sale.get(sale_id, []):
            lines_by_sale_item[item_id].append((sale_day, sale_items[item_id]))

    best = defaultdict(lambda: {"quantity_micro": 0, "revenue_paisa": 0, "carrying_cost_paisa": 0, "cost_known": True})
    for item_id, entries in lines_by_sale_item.items():
        item = sale_items[item_id]
        product_id = item["dependencies"]["product_id"]
        product = catalogue.get(product_id, {})
        target = best[product_id]
        target["name"] = product.get("name", "Unknown product")
        target["unit"] = item["payload"]["unit"]
        target["quantity_micro"] += item["payload"]["quantity_micro"]
        target["revenue_paisa"] += item["payload"]["line_total"]
        cost = fulfillment_costs.get(item_id)
        if cost:
            target["carrying_cost_paisa"] += int(cost["carrying_cost"])
        else:
            target["cost_known"] = False
    best_rows = []
    for product_id, item in best.items():
        item["product_id"] = product_id
        item["gross_profit_paisa"] = (item["revenue_paisa"] - item["carrying_cost_paisa"]
                                      if item["cost_known"] else None)
        item.pop("carrying_cost_paisa")
        item.pop("cost_known")
        best_rows.append(item)
    best_rows.sort(key=lambda item: item["revenue_paisa"], reverse=True)

    slow_moving = None
    earliest = status.get("first_business_date") if status else None
    threshold = today - timedelta(days=30)
    if inventory is not None and earliest and earliest <= threshold.isoformat():
        last_sale = {}
        for journal in journals:
            if journal["payload"]["reference_type"] != "SALE_RELEASE":
                continue
            sale_id = journal["dependencies"].get("source_id")
            for item_id in sale_items_by_sale.get(sale_id, []):
                product_id = sale_items[item_id]["dependencies"]["product_id"]
                last_sale[product_id] = max(last_sale.get(product_id, ""), journal["payload"]["business_date"])
        slow_moving = [item for item in inventory if item["quantity_micro"] > 0
                       and last_sale.get(item["product_id"], "") < threshold.isoformat()]

    recent_purchases = []
    for purchase_id, record in purchases.items():
        purchase_day = record["payload"].get("purchase_date")
        if purchase_day and start.isoformat() <= purchase_day <= end.isoformat():
            lines = []
            for line in purchase_lines[purchase_id]:
                product = catalogue.get(line["dependencies"]["product_id"], {})
                lines.append({"product": product.get("name", "Unknown product"),
                              "quantity_micro": line["payload"].get("quantity", 0),
                              "unit": line["payload"].get("unit")})
            recent_purchases.append({"date": purchase_day, "total_paisa": record["payload"]["total"], "lines": lines})
    recent_purchases.sort(key=lambda item: item["date"], reverse=True)

    recent_stock = status.get("recent_stock_activity") if status else None
    production = None
    if attention is not None:
        production = [item for item in attention if item["section"] == "Production"]
    return {
        **{key: value for key, value in sync.items() if key != "status_report"},
        "financial": metrics, "inventory": inventory_summary, "best_selling": best_rows[:10],
        "slow_moving": slow_moving, "recent_purchases": recent_purchases[:10],
        "recent_stock_activity": recent_stock, "production": production, "attention": attention,
        "backup_health": status.get("backup_health") if status else None,
    }


def _sum_metrics(branch_rows):
    available = [row["financial"] for row in branch_rows if row["financial"] is not None]
    if not available:
        return {**{key: None for key in (*FINANCIAL_FIELDS, "inventory_carrying")}, "cash_actual_verified": False}
    result = {}
    for key in (*FINANCIAL_FIELDS, "inventory_carrying"):
        values = [item[key] for item in available]
        result[key] = None if any(value is None for value in values) else sum(values)
    result["cash_actual_verified"] = False
    return result


def _string_amount(value):
    return str(value) if type(value) is int else value


def _public_branch(row):
    financial = row["financial"]
    if financial:
        row["financial"] = {
            **financial,
            **{key: _string_amount(financial.get(key)) for key in (*FINANCIAL_FIELDS, "inventory_carrying")},
            "receipts": {key: str(value) for key, value in financial["receipts"].items()},
            "recorded_account_balances": ([
                {**item, "balance_paisa": _string_amount(item["balance_paisa"])}
                for item in financial["recorded_account_balances"]
            ] if financial["recorded_account_balances"] is not None else None),
        }
    inventory = row["inventory"]
    if inventory:
        inventory["carrying_paisa"] = _string_amount(inventory["carrying_paisa"])
        inventory["ledger_carrying_paisa"] = _string_amount(inventory["ledger_carrying_paisa"])
        for item in inventory["items"]:
            item["carrying_paisa"] = _string_amount(item["carrying_paisa"])
        for item in inventory["low_stock"] + inventory["out_of_stock"]:
            item["carrying_paisa"] = _string_amount(item["carrying_paisa"])
    for item in row["best_selling"] or []:
        item["revenue_paisa"] = _string_amount(item["revenue_paisa"])
        item["gross_profit_paisa"] = _string_amount(item["gross_profit_paisa"])
    for item in row["recent_purchases"] or []:
        item["total_paisa"] = _string_amount(item["total_paisa"])
    for item in row["attention"] or []:
        if item["unit"] == "paisa":
            item["value"] = _string_amount(item["value"])
    for item in row["production"] or []:
        if item["unit"] == "paisa":
            item["value"] = _string_amount(item["value"])
    return row


def build_dashboard(db, branch, period, start_value, end_value, now=None):
    first, last, previous_start, previous_end, today = _parse_period(period, start_value, end_value)
    branches = list(BRANCHES) if branch == "all" else [branch]
    if not branches or any(code not in BRANCHES for code in branches):
        raise ValueError("INVALID_BRANCH")
    clock = time() if now is None else now
    current_rows = [_branch_dashboard(db, code, first, last, today, clock) for code in branches]
    previous_rows = [_branch_dashboard(db, code, previous_start, previous_end, today, clock) for code in branches]
    transfers = _transfers(db, set(branches))
    excluded = [row["id"] for row in current_rows if not row["available"]]
    stale = [row["id"] for row in current_rows if row["freshness"] in {"delayed", "stale", "unknown"}]
    pending = [row["id"] for row in current_rows if row["pending_events"] not in (None, 0)]
    failed = [row["id"] for row in current_rows if row["failed_events"] not in (None, 0)]
    conflicted = [row["id"] for row in current_rows if row["unresolved_conflicts"] not in (None, 0)]
    attention = []
    transfer_attention = {
        "Transfers awaiting approval", "Transfers awaiting receipt",
        "Partially received transfers", "Unresolved transfer discrepancies",
        "Pending digital verification", "Pending supplier payment amount",
        "Registers awaiting closing approval",
    }
    for row in current_rows:
        if row["attention"] is None:
            continue
        attention.extend({"branch": row["id"], **item} for item in row["attention"]
                         if item["section"] == "Attention" and item["metric"] not in transfer_attention)
    for row in current_rows:
        if row["failed_events"]:
            attention.append({"branch": row["id"], "section": "Attention", "metric": "Synchronization failures",
                              "value": row["failed_events"], "unit": "count"})
        if row["freshness"] in {"delayed", "stale"}:
            attention.append({"branch": row["id"], "section": "Attention", "metric": "Stale branch data",
                              "value": row["data_age_seconds"], "unit": "count"})
        if row["unresolved_conflicts"]:
            attention.append({"branch": row["id"], "section": "Attention", "metric": "Unresolved synchronization conflicts",
                              "value": row["unresolved_conflicts"], "unit": "count"})
        backup = row.get("backup_health") if row["freshness"] == "fresh" else None
        if backup and not backup["status_available"]:
            attention.append({"branch": row["id"], "section": "Attention",
                              "metric": "Branch backup health unavailable", "value": 1, "unit": "count"})
        elif backup:
            if backup["no_successful_backup"]:
                attention.append({"branch": row["id"], "section": "Attention",
                                  "metric": "No successful database backup", "value": 1, "unit": "count"})
            elif backup["overdue"]:
                attention.append({"branch": row["id"], "section": "Attention",
                                  "metric": "Branch database backup overdue", "value": 1, "unit": "count"})
            if backup["failure_after_last_success"]:
                attention.append({"branch": row["id"], "section": "Attention",
                                  "metric": "Branch database backup failed", "value": 1, "unit": "count"})
            if backup["secondary_unavailable"]:
                attention.append({"branch": row["id"], "section": "Attention",
                                  "metric": "Secondary backup destination unavailable", "value": 1, "unit": "count"})
            if backup["insufficient_storage"]:
                attention.append({"branch": row["id"], "section": "Attention",
                                  "metric": "Insufficient branch backup storage", "value": 1, "unit": "count"})
            if backup["recovery_rehearsal_failed"]:
                attention.append({"branch": row["id"], "section": "Attention",
                                  "metric": "Backup recovery rehearsal failed", "value": 1, "unit": "count"})
            if backup["corrupted_backup"]:
                attention.append({"branch": row["id"], "section": "Attention",
                                  "metric": "Corrupted database backup", "value": 1, "unit": "count"})
        closing = row["last_daily_closing"]
        if closing:
            if closing["unclosed_business_days"]:
                attention.append({"branch": row["id"], "section": "Attention", "metric": "Unclosed business-day registers",
                                  "value": closing["unclosed_business_days"], "unit": "count"})
            if closing["cash_shortage_paisa"]:
                attention.append({"branch": row["id"], "section": "Attention", "metric": "Cash shortages at closing",
                                  "value": closing["cash_shortage_paisa"], "unit": "paisa"})
            if closing["cash_surplus_paisa"]:
                attention.append({"branch": row["id"], "section": "Attention", "metric": "Cash surpluses at closing",
                                  "value": closing["cash_surplus_paisa"], "unit": "paisa"})
        financial = row["financial"]
        if financial and financial["supplier_payables"] > 0:
            attention.append({"branch": row["id"], "section": "Attention", "metric": "Recorded supplier payables",
                              "value": financial["supplier_payables"], "unit": "paisa"})
        if financial and financial["salary_liabilities"] > 0:
            attention.append({"branch": row["id"], "section": "Attention", "metric": "Unpaid employee salaries",
                              "value": financial["salary_liabilities"], "unit": "paisa"})
    for status, label in (("PENDING_APPROVAL", "Transfers awaiting approval"),
                          ("DISPATCHED", "Transfers awaiting receipt"),
                          ("PARTIALLY_RECEIVED", "Partially received transfers"),
                          ("DISPUTED", "Unresolved transfer discrepancies")):
        count = sum(item["status"] == status for item in transfers)
        if count:
            attention.append({"branch": "selected", "section": "Attention", "metric": label, "value": count, "unit": "count"})

    partial = any(row["available"] and row["history_start"] > first.isoformat() for row in current_rows)
    disconnected = [row["id"] for row in current_rows if row["connection"] != "online"]
    mismatched = [row["id"] for row in current_rows if row["reconciliation"] and not row["reconciliation"]["matches"]]
    unmapped = any(row["financial"] and not row["financial"]["account_mapping_available"] for row in current_rows)
    complete = not (excluded or stale or pending or failed or conflicted or partial or disconnected or mismatched or unmapped)
    warnings = []
    if excluded:
        warnings.append("Branches without a baseline, covered dates or required telemetry are excluded from totals.")
    if disconnected:
        warnings.append("No active connection confirmed for " + ", ".join(disconnected) + ".")
    if mismatched:
        warnings.append("Reconciliation mismatch for " + ", ".join(mismatched) + ".")
    if stale:
        warnings.append("Some selected branches have missing or stale telemetry; totals may exclude unsynchronized activity.")
    if pending:
        warnings.append("Some selected branches report pending events; consolidated totals may be incomplete.")
    if failed:
        warnings.append("Some selected branches report failed synchronization events.")
    if conflicted:
        warnings.append("Some selected branches have unresolved synchronization conflicts.")
    for row in current_rows:
        warnings.extend(f"{row['id']}: {message}" for message in row["warnings"])
    summary = _sum_metrics(current_rows)
    comparable = complete and all(row["available"] and row["history_start"] <= previous_start.isoformat()
                                  for row in previous_rows)
    previous_summary = _sum_metrics(previous_rows if comparable else [])
    for values in (summary, previous_summary):
        for key in (*FINANCIAL_FIELDS, "inventory_carrying"):
            values[key] = _string_amount(values[key])
    for item in attention:
        if item["unit"] == "paisa":
            item["value"] = _string_amount(item["value"])
    for item in transfers:
        item["funds_remaining_paisa"] = _string_amount(item["funds_remaining_paisa"])
    current_rows = [_public_branch(row) for row in current_rows]
    return {
        "branch": branch, "period": period, "start": first.isoformat(), "end": last.isoformat(),
        "previous": {"start": previous_start.isoformat(), "end": previous_end.isoformat(),
                     "comparable": comparable, "summary": previous_summary},
        "summary": summary, "branches": current_rows, "transfers": transfers,
        "attention": attention, "coverage": {
            "complete": complete, "included_branches": [row["id"] for row in current_rows if row["available"]],
            "excluded_branches": excluded, "stale_branches": stale, "pending_sync_branches": pending,
            "failed_sync_branches": failed, "conflicted_branches": conflicted,
            "last_synchronization": {row["id"]: row["last_successful_sync"] for row in current_rows},
            "warnings": list(dict.fromkeys(warnings)),
        },
        "financial_notes": [
            "Profit is accrual-based and is not the same as cash flow.",
            "Funds and account balances are synchronized ledger records, not independently verified bank or wallet balances.",
            "Internal branch transfers and clearing accounts are excluded from sales revenue and profit.",
        ],
        "generated_at": datetime.now(PAKISTAN).isoformat(timespec="seconds"),
    }


def _csv_report(data):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Cheema Atta Chakki & Store - Central Owner Report"])
    writer.writerow(["Selected branch filter", data["branch"]])
    writer.writerow(["Included branches", ", ".join(data["coverage"]["included_branches"]) or "none"])
    writer.writerow(["Excluded branches", ", ".join(data["coverage"]["excluded_branches"]) or "none"])
    writer.writerow(["Period", data["start"], data["end"], "Pakistan business dates"])
    writer.writerow(["Coverage complete", "yes" if data["coverage"]["complete"] else "no"])
    writer.writerow([])
    writer.writerow(["Branch", "Available", "Connection", "Freshness", "Last successful sync",
                     "Last confirmed data coverage", "Pending events", "Failed events", "Unresolved conflicts"])
    for branch in data["branches"]:
        writer.writerow([branch["id"], "yes" if branch["available"] else "no", branch["connection"],
                         branch["freshness"], branch["last_successful_sync"] or "unknown",
                         branch["last_data_coverage"] or "unknown",
                         "" if branch["pending_events"] is None else branch["pending_events"],
                         "" if branch["failed_events"] is None else branch["failed_events"],
                         "" if branch["unresolved_conflicts"] is None else branch["unresolved_conflicts"]])
    for warning in data["coverage"]["warnings"]:
        writer.writerow(["Coverage warning", warning])
    writer.writerow([])
    writer.writerow(["Metric", "Value (paisa)"])
    for key in (*FINANCIAL_FIELDS, "inventory_carrying"):
        writer.writerow([key, "" if data["summary"].get(key) is None else data["summary"][key]])
    writer.writerow([])
    writer.writerow(["Branch", "Recorded account", "Category", "Balance (paisa)"])
    for branch in data["branches"]:
        financial = branch["financial"]
        if not financial or financial["recorded_account_balances"] is None:
            writer.writerow([branch["id"], "not reported", "", ""])
            continue
        for account in financial["recorded_account_balances"]:
            writer.writerow([branch["id"], account["account"], account["category"], account["balance_paisa"]])
    writer.writerow([])
    writer.writerow(["Branch", "Product", "Unit", "Quantity micro", "Minimum micro", "Carrying value (paisa)"])
    for branch in data["branches"]:
        inventory = branch["inventory"]
        if not inventory:
            writer.writerow([branch["id"], "not reported", "", "", "", ""])
            continue
        for item in inventory["items"]:
            writer.writerow([branch["id"], item["name"], item["unit"], item["quantity_micro"],
                             item["minimum_micro"], item["carrying_paisa"]])
    writer.writerow([])
    writer.writerow(["Transfer", "Kind", "Source", "Destination", "Status", "Remaining quantity lines", "Funds remaining (paisa)"])
    for item in data["transfers"]:
        writer.writerow([item["transfer_id"], item["kind"], item["source"], item["destination"], item["status"],
                         item["remaining_quantity_lines"], item["funds_remaining_paisa"]])
    writer.writerow([])
    writer.writerow(["Branch", "Attention item", "Value", "Unit"])
    for item in data["attention"]:
        writer.writerow([item["branch"], item["metric"], item["value"], item["unit"]])
    writer.writerow(["Recorded account balances verified externally", "no"])
    writer.writerow(["Internal transfers counted as revenue/profit", "no"])
    return "\ufeff" + output.getvalue()


def register_owner_routes(app: FastAPI, path: Path, transaction, origins, device):
    if origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=origins, allow_credentials=True,
            allow_methods=["GET", "POST", "PUT"], allow_headers=["content-type"], expose_headers=["X-Cheema-Training"],
        )

    async def read_body(request, limit):
        chunks = bytearray()
        async for chunk in request.stream():
            if len(chunks) + len(chunk) > limit:
                raise HTTPException(413, "OWNER_REQUEST_TOO_LARGE")
            chunks.extend(chunk)
        return chunks

    async def read_json(request):
        chunks = await read_body(request, 8192)
        try:
            parsed = json.loads(chunks)
        except (ValueError, TypeError, RecursionError):
            raise ValueError("INVALID_OWNER_REQUEST") from None
        if not isinstance(parsed, dict) or set(parsed) != {"username", "password"}:
            raise ValueError("INVALID_OWNER_REQUEST")
        username, password = parsed["username"], parsed["password"]
        if (not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9._-]{3,48}", username)
                or not isinstance(password, str) or not 1 <= len(password) <= 1024):
            raise ValueError("INVALID_OWNER_REQUEST")
        return username.lower(), password

    def origin_allowed(request):
        origin = request.headers.get("origin")
        if not origin or origin not in origins:
            raise ValueError("OWNER_ORIGIN_REQUIRED")

    def session_user(db, request):
        token = request.cookies.get(OWNER_COOKIE, "")
        if not 32 <= len(token) <= 128:
            return None
        row = db.execute("""SELECT s.username,s.expires_at FROM central_owner_sessions s
            JOIN central_owner_accounts a ON a.username=s.username
            WHERE s.token_hash=? AND s.revoked_at IS NULL AND s.expires_at>?""",
            (sha256(token.encode()).hexdigest(), int(time()))).fetchone()
        return dict(row) if row else None

    def request_is_loopback(request):
        try:
            return ipaddress.ip_address(request.url.hostname).is_loopback
        except (ValueError, TypeError):
            return request.url.hostname == "localhost"

    def unauthorized():
        from fastapi import HTTPException
        raise HTTPException(401, "OWNER_AUTHENTICATION_REQUIRED")

    def set_cookie(response, request, token):
        response.set_cookie(OWNER_COOKIE, token, max_age=SESSION_SECONDS, path="/owner", httponly=True,
                           secure=not request_is_loopback(request),
                           samesite="strict" if request_is_loopback(request) else "none")

    @app.post("/owner/auth/login")
    async def owner_login(request: Request, response: Response):
        from fastapi import HTTPException
        try:
            origin_allowed(request)
            username, password = await read_json(request)
        except ValueError as error:
            raise HTTPException(403 if str(error) == "OWNER_ORIGIN_REQUIRED" else 422, str(error)) from None
        client = _client_hash(request)
        user_hash = sha256(username.encode()).hexdigest()
        now = int(time())
        rate_limited = False
        with transaction() as db:
            limit = db.execute("SELECT * FROM central_owner_login_limits WHERE client_hash=? AND username_hash=?",
                               (client, user_hash)).fetchone()
            if limit and limit["blocked_until"] > now:
                _audit(db, username, "LOGIN_RATE_LIMITED", client)
                rate_limited = True
            account = None if rate_limited else db.execute(
                "SELECT password_hash FROM central_owner_accounts WHERE username=?", (username,)).fetchone()
            stored_hash = account["password_hash"] if account else OWNER_DUMMY_HASH
        if rate_limited:
            raise HTTPException(429, "LOGIN_RATE_LIMITED")
        try:
            verified = OWNER_HASHER.verify(stored_hash, password)
        except (VerificationError, ValueError):
            verified = False
        rate_limited = False
        invalid = False
        token = None
        expires = None
        with transaction() as db:
            current = db.execute("SELECT password_hash FROM central_owner_accounts WHERE username=?", (username,)).fetchone()
            unchanged = current and compare_digest(current["password_hash"], stored_hash)
            limit = db.execute("SELECT * FROM central_owner_login_limits WHERE client_hash=? AND username_hash=?",
                               (client, user_hash)).fetchone()
            if limit and limit["blocked_until"] > now:
                _audit(db, username, "LOGIN_RATE_LIMITED", client)
                rate_limited = True
            elif verified and unchanged:
                token = secrets.token_urlsafe(32)
                expires = now + SESSION_SECONDS
                db.execute("DELETE FROM central_owner_login_limits WHERE client_hash=? AND username_hash=?",
                           (client, user_hash))
                db.execute("INSERT INTO central_owner_sessions(token_hash,username,created_at,expires_at,last_seen) VALUES(?,?,?,?,?)",
                           (sha256(token.encode()).hexdigest(), username, now, expires, now))
                _audit(db, username, "LOGIN_SUCCEEDED", client)
            else:
                invalid = True
                if limit and now - limit["window_started"] < LOGIN_WINDOW_SECONDS:
                    started, failures = limit["window_started"], limit["failures"] + 1
                else:
                    started, failures = now, 1
                blocked = now + LOGIN_WINDOW_SECONDS if failures >= LOGIN_MAX_FAILURES else 0
                db.execute("""INSERT INTO central_owner_login_limits VALUES(?,?,?,?,?)
                    ON CONFLICT(client_hash,username_hash) DO UPDATE SET window_started=excluded.window_started,
                    failures=excluded.failures,blocked_until=excluded.blocked_until""",
                    (client, user_hash, started, failures, blocked))
                _audit(db, username, "LOGIN_FAILED", client)
        if rate_limited:
            raise HTTPException(429, "LOGIN_RATE_LIMITED")
        if invalid:
            raise HTTPException(401, "INVALID_OWNER_CREDENTIALS")
        set_cookie(response, request, token)
        return {"username": username, "expires_at": expires}

    @app.get("/owner/auth/me")
    def owner_me(request: Request):
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            user = session_user(db, request)
        if not user:
            unauthorized()
        return {"username": user["username"], "expires_at": user["expires_at"]}

    @app.post("/owner/auth/logout")
    def owner_logout(request: Request, response: Response):
        from fastapi import HTTPException
        try:
            origin_allowed(request)
        except ValueError as error:
            raise HTTPException(403, str(error)) from None
        token = request.cookies.get(OWNER_COOKIE, "")
        if len(token) >= 32:
            with transaction() as db:
                user = session_user(db, request)
                db.execute("UPDATE central_owner_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                           (int(time()), sha256(token.encode()).hexdigest()))
                _audit(db, user["username"] if user else "unknown", "LOGOUT", _client_hash(request))
        loopback = request_is_loopback(request)
        response.delete_cookie(OWNER_COOKIE, path="/owner", httponly=True, secure=not loopback,
                               samesite="strict" if loopback else "none")
        return {"logged_out": True}

    def authorize_backup_request(request):
        with transaction() as db:
            if not session_user(db, request):
                unauthorized()

    def central_backup_attention(result):
        from backup_manager import BackupError, BackupManager
        try:
            health = BackupManager(path).status(verify_files=True)
            last = health["last_successful_backup"]
            failure = health["last_failed_backup"]
            if not last:
                result.append({"branch": "CENTRAL", "section": "Attention",
                               "metric": "No successful central backup", "value": 1, "unit": "count"})
            elif health["overdue"]:
                result.append({"branch": "CENTRAL", "section": "Attention",
                               "metric": "Central backup overdue", "value": 1, "unit": "count"})
            if not health["encryption"]["ready"]:
                result.append({"branch": "CENTRAL", "section": "Attention",
                               "metric": "Central backup encryption or recovery key unavailable",
                               "value": 1, "unit": "count"})
            if failure and (not last or failure["created_at"] > last["created_at"]):
                result.append({"branch": "CENTRAL", "section": "Attention",
                               "metric": "Central backup failed", "value": 1, "unit": "count"})
            if health["secondary_backup_problem"]:
                result.append({"branch": "CENTRAL", "section": "Attention",
                               "metric": "Central secondary backup unavailable", "value": 1, "unit": "count"})
            if health["insufficient_storage"]:
                result.append({"branch": "CENTRAL", "section": "Attention",
                               "metric": "Insufficient central backup storage", "value": 1, "unit": "count"})
            rehearsal = health["latest_recovery_rehearsal"]
            if rehearsal and rehearsal["status"] == "FAILED":
                result.append({"branch": "CENTRAL", "section": "Attention",
                               "metric": "Central recovery rehearsal failed", "value": 1, "unit": "count"})
            if health["corrupted_backups"]:
                result.append({"branch": "CENTRAL", "section": "Attention",
                               "metric": "Corrupted central backup", "value": 1, "unit": "count"})
        except BackupError:
            result.append({"branch": "CENTRAL", "section": "Attention",
                           "metric": "Central backup health unavailable", "value": 1, "unit": "count"})

    @app.get("/owner/backups")
    def owner_backup_status(request: Request):
        from backup_manager import BackupError, BackupManager
        authorize_backup_request(request)
        try:
            return BackupManager(path).status(verify_files=True)
        except BackupError:
            raise HTTPException(503, "BACKUP_STATUS_UNAVAILABLE") from None

    @app.put("/owner/backups/settings")
    async def owner_backup_settings(request: Request):
        from backup_manager import BackupError, BackupManager
        from backup_routes import BackupSettingsInput
        authorize_backup_request(request)
        try:
            raw = await read_body(request, 16_384)
            settings = BackupSettingsInput.model_validate_json(raw)
            return BackupManager(path).update_settings(**settings.model_dump())
        except (BackupError, ValueError, ValidationError):
            raise HTTPException(422, "INVALID_BACKUP_SETTINGS") from None

    @app.post("/owner/backups")
    def owner_create_backup(request: Request):
        from backup_manager import BackupError, BackupManager
        authorize_backup_request(request)
        try:
            return BackupManager(path).create_backup()
        except BackupError:
            raise HTTPException(503, "BACKUP_OPERATION_FAILED") from None

    @app.post("/owner/backups/encryption/setup")
    async def owner_setup_backup_encryption(request: Request):
        from backup_manager import BackupError, BackupManager
        from backup_routes import EncryptionSetupInput
        authorize_backup_request(request)
        try:
            raw = await read_body(request, 4096)
            credentials = EncryptionSetupInput.model_validate_json(raw)
            result = BackupManager(path).setup_encryption(
                username=credentials.username, password=credentials.password)
            return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
        except (BackupError, ValueError, ValidationError):
            raise HTTPException(503, "BACKUP_ENCRYPTION_SETUP_FAILED") from None

    @app.post("/owner/backups/encryption/confirm")
    async def owner_confirm_backup_encryption(request: Request):
        from backup_manager import BackupError, BackupManager
        from backup_routes import RecoveryKeyInput
        authorize_backup_request(request)
        try:
            raw = await read_body(request, 4096)
            key = RecoveryKeyInput.model_validate_json(raw)
            result = BackupManager(path).confirm_recovery_key(key.recovery_key)
            return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
        except (BackupError, ValueError, ValidationError):
            raise HTTPException(503, "BACKUP_ENCRYPTION_CONFIRMATION_FAILED") from None

    @app.post("/owner/backups/encryption/reset")
    async def owner_reset_backup_encryption(request: Request):
        from backup_manager import BackupError, BackupManager
        from backup_routes import EncryptionSetupInput
        authorize_backup_request(request)
        try:
            raw = await read_body(request, 4096)
            credentials = EncryptionSetupInput.model_validate_json(raw)
            return BackupManager(path).reset_pending_encryption(
                username=credentials.username, password=credentials.password)
        except (BackupError, ValueError, ValidationError):
            raise HTTPException(503, "BACKUP_ENCRYPTION_RESET_FAILED") from None

    @app.post("/owner/backups/encryption/import")
    async def owner_import_backup_encryption_key(request: Request):
        from backup_manager import BackupError, BackupManager
        from backup_routes import RecoveryKeyImportInput
        authorize_backup_request(request)
        try:
            raw = await read_body(request, 4096)
            key = RecoveryKeyImportInput.model_validate_json(raw)
            result = BackupManager(path).import_recovery_key(
                key.backup_id, key.recovery_key, username=key.username, password=key.password)
            return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
        except (BackupError, ValueError, ValidationError):
            raise HTTPException(503, "BACKUP_ENCRYPTION_IMPORT_FAILED") from None

    @app.post("/owner/backups/{backup_id}/rehearse")
    def owner_rehearse_backup(request: Request, backup_id: str):
        from backup_manager import BackupError, BackupManager
        authorize_backup_request(request)
        if not re.fullmatch(r"[0-9a-f]{32}", backup_id):
            raise HTTPException(404, "BACKUP_NOT_FOUND")
        try:
            return BackupManager(path).rehearse_restore(backup_id)
        except BackupError:
            raise HTTPException(503, "RECOVERY_REHEARSAL_FAILED") from None

    @app.get("/owner/dashboard")
    def owner_dashboard(request: Request, branch: str = "all", period: str = "today",
                        start: str | None = None, end: str | None = None):
        from fastapi import HTTPException
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            if not session_user(db, request):
                unauthorized()
            try:
                result = build_dashboard(db, branch, period, start, end)
            except ValueError as error:
                code = str(error)
                raise HTTPException(422, code if re.fullmatch(r"[A-Z_]{1,60}", code) else "INVALID_REPORT_FILTER") from None
        central_backup_attention(result["attention"])
        return result

    @app.get("/owner/dashboard.csv")
    def owner_dashboard_csv(request: Request, branch: str = "all", period: str = "today",
                            start: str | None = None, end: str | None = None):
        from fastapi import HTTPException
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            if not session_user(db, request):
                unauthorized()
            try:
                result = build_dashboard(db, branch, period, start, end)
            except ValueError as error:
                code = str(error)
                raise HTTPException(422, code if re.fullmatch(r"[A-Z_]{1,60}", code) else "INVALID_REPORT_FILTER") from None
        central_backup_attention(result["attention"])
        safe_branch = re.sub(r"[^A-Za-z0-9_-]", "", branch)[:16] or "selected"
        return PlainTextResponse(_csv_report(result), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="owner-report-{safe_branch}-{result["end"]}.csv"'})

    @app.post("/status")
    async def receive_status(request: Request):
        from fastapi import HTTPException
        from sync_protocol import PROTOCOL
        if request.headers.get("x-sync-protocol") != PROTOCOL:
            raise HTTPException(426, "UNSUPPORTED_PROTOCOL")
        token = request.headers.get("authorization", "")
        device_id = request.headers.get("x-sync-device", "")
        lease = request.headers.get("x-sync-lease", "")
        if not token.startswith("Bearer ") or len(token) > 260:
            raise HTTPException(401, "INVALID_DEVICE")
        try:
            chunks = bytearray()
            async for chunk in request.stream():
                if len(chunks) + len(chunk) > MAX_BODY:
                    raise ValueError
                chunks.extend(chunk)
            report = OwnerStatusReport.model_validate_json(chunks)
        except (ValueError, ValidationError, RecursionError):
            raise HTTPException(422, "INVALID_STATUS_REPORT") from None
        try:
            if report.first_business_date:
                date.fromisoformat(report.first_business_date)
            if report.last_business_date:
                date.fromisoformat(report.last_business_date)
            if report.first_business_date and report.last_business_date and report.first_business_date > report.last_business_date:
                raise ValueError
            if len({item.product_id for item in report.inventory}) != len(report.inventory):
                raise ValueError
            if len({item.product_id for item in report.catalogue}) != len(report.catalogue):
                raise ValueError
            if len({item.account_id for item in report.accounts}) != len(report.accounts):
                raise ValueError
            mapped_funds = [item.account_id for item in report.accounts if item.method]
            if len(set(mapped_funds)) != len(mapped_funds):
                raise ValueError
        except ValueError:
            raise HTTPException(422, "INVALID_STATUS_REPORT") from None
        with transaction() as db:
            branch_record = device(request, db)
            branch = branch_record["branch"]
            if not db.execute("SELECT 1 FROM baselines WHERE branch=?", (branch,)).fetchone():
                raise HTTPException(409, "BASELINE_REQUIRED")
            previous = db.execute("SELECT status_sequence FROM central_branch_status WHERE branch=?", (branch,)).fetchone()
            if previous and report.last_event_sequence < previous["status_sequence"]:
                raise HTTPException(409, "STALE_STATUS_REPORT")
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            db.execute("""INSERT INTO central_branch_status(branch,report,received_at,last_data_coverage,
                status_sequence,connection_state,connection_observed_at) VALUES(?,?,?,?,?,'online',?)
                ON CONFLICT(branch) DO UPDATE SET report=excluded.report,received_at=excluded.received_at,
                last_data_coverage=excluded.last_data_coverage,status_sequence=excluded.status_sequence,
                connection_state='online',connection_observed_at=excluded.connection_observed_at""",
                (branch, report.model_dump_json(), stamp, report.last_business_date, report.last_event_sequence, stamp))
        return {"accepted": True, "received_at": stamp}

    return app
