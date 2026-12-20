"""Local employee sessions, permissions and activity records."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from os import environ
import re
from secrets import token_urlsafe
from time import time
from typing import Literal
from uuid import uuid4

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError
from fastapi import Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from api_errors import ApiError

ROLES = ("OWNER", "BRANCH_MANAGER", "CASHIER", "CHAKKI_WORKER")
GRANTS = {"inventory", "prices", "stock", "archive", "pos", "verify_payments", "purchase_entry", "goods_receipt", "supplier_payments", "purchase_returns", "funds_management", "financial_reports", "expense_entry", "expense_review", "attendance", "payroll", "own_payslips", "closing_submit", "closing_review", "chakki_entry", "chakki_review"}
GRANTS.add("credit_manage")
GRANTS.update({"transfer_dispatch", "transfer_receive"})
OWNER_PERMISSIONS = GRANTS | {"browse", "financial", "employees", "audit", "import", "stock_history", "payment_accounts", "suppliers", "accounting", "expense_admin", "employment_admin"}
# Cost prices, profit, account balances and salaries belong to the owner. Staff never
# receive these, even when an older account record still lists the permission.
OWNER_ONLY = {"prices", "financial_reports", "funds_management", "payroll"}
SESSION_SECONDS = 8 * 3600
HASHER = PasswordHasher(type=Type.ID)
DUMMY_HASH = HASHER.hash(token_urlsafe(32))
ORIGINS = {
    f"http://{host}:{port}" for host in ("127.0.0.1", "localhost") for port in (5173, 5174)
} | set(environ.get("UTILITY_STORE_WEB_ORIGINS", "").split(",")) - {""}


def digest(value):
    return sha256(value.encode()).hexdigest()


def cookie_name(db):
    return "cheema_session_" + digest(str(db.get_bind().url.database))[:14]


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def audit(connection, actor, action, record=None, branch=None, before=None, after=None, operation=None):
    connection.exec_driver_sql("""INSERT INTO employee_activity
        (employee_id,branch_id,action,record,before_values,after_values,operation_id)
        VALUES (?,?,?,?,?,?,?)""", (
        actor, branch, action, str(record) if record is not None else None,
        json.dumps(before, default=str, ensure_ascii=False) if before is not None else None,
        json.dumps(after, default=str, ensure_ascii=False) if after is not None else None,
        operation or str(uuid4()),
    ))


def activity(db, action, record=None, branch=None, before=None, after=None, operation=None):
    audit(db.connection(), db.info["actor"]["id"], action, record, branch, before, after, operation)


def account(connection, employee_id):
    return connection.exec_driver_sql("SELECT * FROM employees WHERE id=?", (employee_id,)).mappings().first()


def account_branches(connection, employee_id):
    return [dict(row) for row in connection.exec_driver_sql("""SELECT b.id,b.name,b.branch_code
        FROM branches b JOIN employee_branches eb ON eb.branch_id=b.id
        JOIN sync_installation i ON i.singleton=1
        WHERE eb.employee_id=? AND b.is_active=1 AND (i.branch_id IS NULL OR i.branch_id=b.id)
        ORDER BY b.id""", (employee_id,)).mappings()]


def permissions(employee):
    if employee["role"] == "OWNER":
        return OWNER_PERMISSIONS
    return staff_permissions(employee) - OWNER_ONLY


def staff_permissions(employee):
    if employee["role"] == "BRANCH_MANAGER":
        grants = GRANTS.intersection(json.loads(employee["grants"]))
        return {"browse"} | grants | ({"stock_history"} if "stock" in grants else set())
    return {"browse", "pos"} | ({"expense_entry","own_payslips","closing_submit"} & set(json.loads(employee["grants"]))) if employee["role"] == "CASHIER" else {"browse","chakki_entry"} | ({"own_payslips"} & set(json.loads(employee["grants"])))


def public_employee(connection, employee, *, admin=False):
    data = {key: employee[key] for key in (
        "id", "username", "full_name", "role", "active", "last_login", "created_at", "must_change_password"
    )}
    data["branches"] = account_branches(connection, employee["id"])
    data["permissions"] = sorted(permissions(employee))
    if admin:
        data["phone"] = employee["phone"]
        data["grants"] = json.loads(employee["grants"])
    return data


def authorize(db, permission):
    actor = db.info.get("actor")
    if actor is None:
        raise ApiError(401, "Sign in required", "sign_in_required", "Please sign in to continue.")
    if not actor["active"] or actor["must_change_password"] or permission not in permissions(actor):
        raise ApiError(403, "Permission denied", "permission_denied", "You do not have permission for this action.")
    return actor


def load_actor(request, db):
    connection = db.connection()
    token = request.cookies.get(cookie_name(db))
    if token and len(token) < 100:
        actor = connection.exec_driver_sql("""SELECT e.* FROM employees e JOIN employee_sessions s
            ON s.employee_id=e.id WHERE s.token_hash=? AND s.expires_at>? AND e.active=1""",
            (digest(token), int(time()))).mappings().first()
        if actor:
            db.info["actor"] = actor
            return actor
    raise ApiError(401, "Sign in required", "sign_in_required", "Please sign in to continue.")


def check_origin(request):
    origin = request.headers.get("origin")
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and origin and origin not in ORIGINS:
        raise ApiError(403, "Origin not allowed", "permission_denied", "Request came from an unapproved website.")


def establish_session(db, employee_id, request, response):
    secure = request.url.scheme == "https"
    peer = request.client.host if request.client else ""
    if not secure and peer not in {"127.0.0.1", "::1"}:
        raise ApiError(403, "HTTPS required", "secure_connection_required", "Use HTTPS to sign in outside this computer.")
    raw = token_urlsafe(32)
    connection = db.connection()
    prior = request.cookies.get(cookie_name(db))
    if prior:
        connection.exec_driver_sql("DELETE FROM employee_sessions WHERE token_hash=?", (digest(prior),))
    connection.exec_driver_sql("DELETE FROM employee_sessions WHERE expires_at<=?", (int(time()),))
    connection.exec_driver_sql("INSERT INTO employee_sessions VALUES (?,?,?)", (digest(raw), employee_id, int(time()) + SESSION_SECONDS))
    response.set_cookie(cookie_name(db), raw, httponly=True, secure=secure, samesite="strict", max_age=SESSION_SECONDS, path="/")


def revoke(connection, employee_id):
    connection.exec_driver_sql("DELETE FROM employee_sessions WHERE employee_id=?", (employee_id,))


def verify_password(password_hash, password):
    try:
        return HASHER.verify(password_hash, password)
    except VerificationError:
        return False


class Credentials(BaseModel):
    username: str = Field(max_length=64)
    password: SecretStr = Field(max_length=128)
    portal: Literal["owner", "staff"] | None = None


class PasswordReset(BaseModel):
    # Short number passwords are the owner's choice; check_limit stops guessing after five wrong tries.
    password: SecretStr = Field(min_length=5, max_length=128)


class PasswordChange(PasswordReset):
    current_password: SecretStr = Field(max_length=128)


class EmployeeEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str = Field(min_length=1, max_length=120)
    username: str = Field(min_length=3, max_length=64)
    role: Literal["OWNER", "BRANCH_MANAGER", "CASHIER", "CHAKKI_WORKER"]
    phone: str | None = Field(default=None, max_length=40)
    active: bool = True
    branch_ids: list[int] = Field(min_length=1, max_length=100)
    grants: set[str] = Field(default_factory=set)

    @field_validator("full_name", "username", "phone", mode="before")
    @classmethod
    def strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value):
        value = value.lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]+", value):
            raise ValueError("Use letters, numbers, dots, underscores or hyphens.")
        return value


class NewEmployee(EmployeeEdit, PasswordReset):
    pass


def save_employee(connection, data, employee_id=None, password=None, change_password=False):
    if not data.grants <= GRANTS or (data.role != "BRANCH_MANAGER" and data.grants - ({"expense_entry","own_payslips","closing_submit"} if data.role == "CASHIER" else {"own_payslips"} if data.role == "CHAKKI_WORKER" else set())):
        raise ApiError(422, "Invalid grants", "validation_failed", "Only branch managers accept explicit grants.")
    values = (data.username, data.full_name, data.role, data.phone or None, int(data.active), json.dumps(sorted(data.grants)))
    duplicate = connection.exec_driver_sql("SELECT id FROM employees WHERE username=?", (data.username,)).scalar()
    if duplicate is not None and duplicate != employee_id:
        raise ApiError(409, "Username already used", "duplicate_username", "Choose a different username.")
    if employee_id is None:
        employee_id = connection.exec_driver_sql("""INSERT INTO employees
            (username,full_name,role,phone,active,grants,password_hash,must_change_password) VALUES (?,?,?,?,?,?,?,?)""",
            (*values, HASHER.hash(password), int(change_password))).lastrowid
    else:
        connection.exec_driver_sql("""UPDATE employees SET username=?,full_name=?,role=?,phone=?,
             active=?,grants=? WHERE id=?""", (*values, employee_id))
        connection.exec_driver_sql("DELETE FROM employee_branches WHERE employee_id=?", (employee_id,))
    connection.exec_driver_sql("INSERT INTO employee_branches VALUES (?,?)",
                               [(employee_id, branch_id) for branch_id in sorted(set(data.branch_ids))])
    return employee_id


def allowed_target(connection, actor, employee_id=None, branch_ids=None):
    allowed = {branch["id"] for branch in account_branches(connection, actor["id"])}
    if branch_ids is not None and not set(branch_ids) <= allowed:
        raise ApiError(403, "Branch access denied", "permission_denied", "Assign only branches you can access.")
    if employee_id is not None:
        employee = account(connection, employee_id)
        if employee is None:
            raise ApiError(404, "Employee not found", "not_found", "Employee not found.")
        assigned = set(connection.exec_driver_sql("SELECT branch_id FROM employee_branches WHERE employee_id=?", (employee_id,)).scalars())
        if not assigned <= allowed:
            raise ApiError(403, "Branch access denied", "permission_denied", "This account includes branches outside your access.")
        return employee


def check_limit(connection, key, max_count):
    row = connection.exec_driver_sql("SELECT count,reset_at FROM employee_login_limits WHERE bucket=?", (key,)).first()
    return row is not None and row[1] > int(time()) and row[0] >= max_count


def fail_login(connection, key):
    now = int(time())
    connection.exec_driver_sql("""INSERT INTO employee_login_limits VALUES (?,1,?)
        ON CONFLICT(bucket) DO UPDATE SET count=CASE WHEN reset_at<=? THEN 1 ELSE count+1 END,
        reset_at=CASE WHEN reset_at<=? THEN excluded.reset_at ELSE reset_at END""", (key, now + 300, now, now))


def register_auth_routes(app, require_schema, current_employee):
    @app.post("/auth/login")
    @app.post("/auth/owner/login")
    @app.post("/auth/staff/login")
    def login(data: Credentials, request: Request, response: Response, db=Depends(require_schema)):
        connection = db.connection()
        username = data.username.strip().lower()
        user_key = digest("user:" + username)
        peer_key = digest("peer:" + (request.client.host if request.client else "unknown"))
        candidate = connection.exec_driver_sql("SELECT * FROM employees WHERE username=?", (username,)).mappings().first()
        actor = candidate["id"] if candidate else None
        if check_limit(connection, user_key, 5) or check_limit(connection, peer_key, 30):
            audit(connection, actor, "LOGIN_RATE_LIMITED")
            db.commit()
            raise ApiError(429, "Too many sign-in attempts", "login_rate_limited", "Wait five minutes before trying again.")
        valid = verify_password(candidate["password_hash"] if candidate else DUMMY_HASH, data.password.get_secret_value())
        if not candidate or not candidate["active"] or not valid:
            fail_login(connection, user_key)
            fail_login(connection, peer_key)
            audit(connection, actor, "LOGIN_FAILED")
            db.commit()
            raise ApiError(401, "Invalid sign-in", "invalid_credentials", "The username or password was not accepted.")
        portal = "owner" if request.url.path == "/auth/owner/login" else "staff" if request.url.path == "/auth/staff/login" else data.portal
        if portal and (candidate["role"] == "OWNER") != (portal == "owner"):
            fail_login(connection, user_key)
            fail_login(connection, peer_key)
            audit(connection, actor, "LOGIN_PORTAL_REJECTED")
            db.commit()
            raise ApiError(403, "Portal access denied", "portal_access_denied",
                           "Use the correct portal for your account. / اپنے اکاؤنٹ کا درست پورٹل استعمال کریں۔")
        establish_session(db, actor, request, response)
        connection.exec_driver_sql("DELETE FROM employee_login_limits WHERE bucket=? OR reset_at<=?", (user_key, int(time())))
        connection.exec_driver_sql("UPDATE employees SET last_login=? WHERE id=?", (utc_now(), actor))
        if HASHER.check_needs_rehash(candidate["password_hash"]):
            connection.exec_driver_sql("UPDATE employees SET password_hash=? WHERE id=?", (HASHER.hash(data.password.get_secret_value()), actor))
        audit(connection, actor, "LOGIN_SUCCESS")
        result = public_employee(connection, account(connection, actor))
        db.commit()
        return result

    @app.get("/auth/me")
    def me(actor=Depends(current_employee), db=Depends(require_schema)):
        return public_employee(db.connection(), actor)

    @app.post("/auth/logout")
    def logout(request: Request, response: Response, actor=Depends(current_employee), db=Depends(require_schema)):
        connection = db.connection()
        name = cookie_name(db)
        connection.exec_driver_sql("DELETE FROM employee_sessions WHERE token_hash=?", (digest(request.cookies[name]),))
        activity(db, "LOGOUT")
        db.commit()
        response.delete_cookie(name, path="/")
        return {"message": "Signed out"}

    @app.post("/auth/password")
    def change_password(data: PasswordChange, actor=Depends(current_employee), db=Depends(require_schema)):
        if not verify_password(actor["password_hash"], data.current_password.get_secret_value()):
            raise ApiError(400, "Current password incorrect", "invalid_credentials", "Check your current password.")
        connection = db.connection()
        connection.exec_driver_sql("UPDATE employees SET password_hash=?,must_change_password=0 WHERE id=?",
                                   (HASHER.hash(data.password.get_secret_value()), actor["id"]))
        revoke(connection, actor["id"])
        activity(db, "PASSWORD_CHANGED", actor["id"])
        db.commit()
        return {"message": "Password changed. Sign in again."}

    @app.get("/employees")
    def employees(_actor=Depends(current_employee), db=Depends(require_schema)):
        actor = authorize(db, "employees")
        connection = db.connection()
        allowed = {branch["id"] for branch in account_branches(connection, actor["id"])}
        result = []
        for employee in connection.exec_driver_sql("SELECT * FROM employees ORDER BY username").mappings():
            assigned = set(connection.exec_driver_sql("SELECT branch_id FROM employee_branches WHERE employee_id=?", (employee["id"],)).scalars())
            if assigned <= allowed:
                result.append(public_employee(connection, employee, admin=True))
        return result

    @app.post("/employees")
    def create_employee(data: NewEmployee, _actor=Depends(current_employee), db=Depends(require_schema)):
        actor = authorize(db, "employees")
        connection = db.connection()
        allowed_target(connection, actor, branch_ids=data.branch_ids)
        employee_id = save_employee(connection, data, password=data.password.get_secret_value(), change_password=True)
        result = public_employee(connection, account(connection, employee_id), admin=True)
        activity(db, "EMPLOYEE_CREATED", employee_id, after={"role": data.role, "branches": data.branch_ids})
        db.commit()
        return result

    @app.put("/employees/{employee_id}")
    def edit_employee(employee_id: int, data: EmployeeEdit, _actor=Depends(current_employee), db=Depends(require_schema)):
        actor = authorize(db, "employees")
        connection = db.connection()
        old = allowed_target(connection, actor, employee_id, data.branch_ids)
        if old["role"] == "OWNER" and old["active"] and (data.role != "OWNER" or not data.active):
            active = connection.exec_driver_sql("SELECT COUNT(*) FROM employees WHERE role='OWNER' AND active=1").scalar_one()
            if active <= 1:
                raise ApiError(409, "Last active owner", "last_owner", "Keep at least one active owner.")
        previous = public_employee(connection, old, admin=True)
        save_employee(connection, data, employee_id=employee_id)
        revoke(connection, employee_id)
        result = public_employee(connection, account(connection, employee_id), admin=True)
        fields = {"full_name", "username", "role", "active", "branches", "grants"}
        activity(db, "EMPLOYEE_EDITED", employee_id,
                 before={key: previous[key] for key in fields}, after={key: result[key] for key in fields})
        db.commit()
        return result

    @app.post("/employees/{employee_id}/reset-password")
    def reset_password(employee_id: int, data: PasswordReset, _actor=Depends(current_employee), db=Depends(require_schema)):
        actor = authorize(db, "employees")
        connection = db.connection()
        allowed_target(connection, actor, employee_id)
        connection.exec_driver_sql("UPDATE employees SET password_hash=?,must_change_password=1 WHERE id=?",
                                   (HASHER.hash(data.password.get_secret_value()), employee_id))
        revoke(connection, employee_id)
        activity(db, "PASSWORD_RESET", employee_id)
        db.commit()
        return {"message": "Password reset. Existing sessions were revoked."}

    @app.get("/employees/activity")
    def list_activity(before_id: int | None = Query(default=None, gt=0), _actor=Depends(current_employee), db=Depends(require_schema)):
        actor = authorize(db, "audit")
        connection = db.connection()
        branch_ids = [branch["id"] for branch in account_branches(connection, actor["id"])]
        scope = ",".join("?" for _ in branch_ids)
        rows = connection.exec_driver_sql(f"""SELECT a.*,e.full_name FROM employee_activity a
            LEFT JOIN employees e ON e.id=a.employee_id WHERE
            (a.branch_id IN ({scope}) OR (a.branch_id IS NULL AND (a.employee_id IS NULL OR NOT EXISTS (
                SELECT 1 FROM employee_branches eb WHERE eb.employee_id=a.employee_id AND eb.branch_id NOT IN ({scope})
            )))) AND a.id < ? ORDER BY a.id DESC LIMIT 51""", (*branch_ids,*branch_ids,before_id or 9223372036854775807)).mappings().all()
        return {"records": [dict(row) for row in rows[:50]], "next_before_id": rows[49]["id"] if len(rows)>50 else None}
