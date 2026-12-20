from os import environ
from uuid import uuid4
from contextlib import asynccontextmanager

from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

import models
import schemas
from api_errors import ApiError, handle_http_error, handle_server_error, handle_validation_error
from auth import ORIGINS, account_branches, activity, authorize, check_origin, load_actor, permissions, register_auth_routes
from database import DB_PATH, DEMO_APPLICATION_ID, INITIAL_BRANCH_CODE, SCHEMA_VERSION, get_db
from onboarding import register_onboarding
from measurements import MAX_QUANTITY, MeasurementError, ProductType, calculate_line_amount, canonical_unit, convert_quantity
from migrate import CATALOGUE_FIELDS, INVENTORY_FIELDS
from pricing import register_pricing_routes
from pos import register_pos_routes
from purchases import register_purchase_routes
from inventory_costing import adjust_cost
from finance import register_finance_routes
from expenses import register_expenses
from payroll import register_payroll
from closing import register_closing
from chakki import register_chakki
from udhaar import register_udhaar
from financial_reports import register_financial_reports
from owner_dashboard import register_owner_dashboard
from synchronization import register_synchronization
from branch_transfers import register_transfers
from branding import ExportBranding, NAME
from sync_worker import launch as launch_sync, shutdown as shutdown_sync
from accounting import carrying_paisa, post, register_accounting_routes
from backup_manager import recovery_required
from backup_routes import register_backup_routes
from hardware import register_hardware_routes
from voice import register_voice
from request_limits import BranchBodyLimit

PRODUCT_FIELDS = (*CATALOGUE_FIELDS, "product_type", "pack_size", "pack_unit", "name_urdu", "brand")
@asynccontextmanager
async def lifespan(_app):
    launch_sync(DB_PATH)
    try:
        yield
    finally:
        shutdown_sync()


app = FastAPI(title=NAME, lifespan=lifespan)
app.add_middleware(ExportBranding)
app.add_exception_handler(RequestValidationError, handle_validation_error)
app.add_exception_handler(StarletteHTTPException, handle_http_error)
app.middleware("http")(handle_server_error)
app.add_middleware(BranchBodyLimit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ORIGINS),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Cheema-Training"],
)


def require_schema(request: Request, db: Session = Depends(get_db)):
    check_origin(request)
    active_database = db.get_bind().url.database
    if active_database and active_database != ":memory:" and recovery_required(active_database):
        raise ApiError(503, "Database recovery must be authorized before operations resume",
                       "recovery_required", "This store is in recovery mode. Contact the owner.")
    if not DB_PATH.is_file() and db.get_bind().url.database == str(DB_PATH):
        raise ApiError(503, "Store database is missing", "database_unavailable",
                       "The local store database is unavailable.")
    connection = db.connection()
    request.state.training_environment = connection.exec_driver_sql('PRAGMA application_id').scalar_one() == DEMO_APPLICATION_ID
    if request.method in {"POST", "PUT", "DELETE"}:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    if connection.exec_driver_sql("PRAGMA user_version").scalar_one() != SCHEMA_VERSION:
        raise ApiError(503, "Store database requires the multi-branch migration", "database_unavailable",
                       "The local store database needs maintenance.")
    if request.method in {"POST", "PUT", "DELETE"}:
        connection.exec_driver_sql("INSERT INTO sync_capture_context VALUES (1,?)", (uuid4().hex,))
        connection.info["sync_capture_group"] = True
    return db


def current_employee(request: Request, db: Session = Depends(require_schema)):
    return load_actor(request, db)


def inventory_branch(
    request: Request,
    branch_id: int | None = Query(default=None, gt=0),
    actor=Depends(current_employee),
    db: Session = Depends(require_schema),
) -> models.Branch:
    authorize(db, "browse")
    allowed_code = environ.get("UTILITY_STORE_BRANCH_CODE", INITIAL_BRANCH_CODE)
    choices = account_branches(db.connection(), actor["id"])
    header = request.headers.get("x-branch-id")
    if header is not None and (not header.isascii() or not header.isdecimal() or len(header) > 15):
        raise HTTPException(403, "Inventory access for this branch is not enabled")
    requested = branch_id if branch_id is not None else int(header) if header is not None else None
    if requested is not None and requested not in {item["id"] for item in choices}:
        raise HTTPException(403, "Inventory access for this branch is not enabled")
    if not choices:
        raise ApiError(403, "No branch assigned", "branch_unavailable", "No active branch is assigned to your account.")
    default = next((item["id"] for item in choices if item["branch_code"] == allowed_code), choices[0]["id"])
    return db.get(models.Branch, requested if requested is not None else default)


def inventory_query(branch: models.Branch, *, include_archived=False):
    query = select(models.BranchInventory).where(models.BranchInventory.branch_id == branch.id)
    return query if include_archived else query.where(models.BranchInventory.archived_at.is_(None))


def find_inventory(product_id: int, branch: models.Branch, db: Session, *, include_archived=False):
    inventory = db.scalar(inventory_query(branch, include_archived=include_archived).where(
        models.BranchInventory.product_id == product_id
    ))
    if inventory is None:
        raise HTTPException(404, "Product not found in this branch")
    return inventory


def product_response(inventory: models.BranchInventory, db: Session):
    product = inventory.product
    grants = permissions(db.info["actor"])
    result = {
        **{field: getattr(product, field) for field in PRODUCT_FIELDS},
        **{field: getattr(inventory, field) for field in INVENTORY_FIELDS},
        "archived_at": inventory.archived_at,
    }
    if "financial" in grants:
        result["gross_profit_per_unit"] = (
            None if product.product_type == ProductType.SERVICE
            else inventory.selling_price - inventory.purchase_price
        )
    if "prices" not in grants:
        result.pop("purchase_price")
    return result


def save_product(db: Session, inventory: models.BranchInventory, action, before=None):
    try:
        db.flush()
        # Resolve and validate the response inside the same transaction as the write.
        db.refresh(inventory)
        db.refresh(inventory.product)
        result = schemas.ProductResponse.model_validate(product_response(inventory, db))
        if action in {"PRODUCT_CREATED","PRODUCT_ACTIVATED"}:
            cost = carrying_paisa(db.connection(), inventory.id)
            actor = authorize(db, "inventory")
            post(db.connection(),inventory.branch_id,"INVENTORY_OPENING",inventory.id,"Opening stock",actor["id"],
                 [("INVENTORY",cost),("OPENING",-cost)])
        activity(db, action, inventory.product_id, inventory.branch_id, before=before,
                 after=result.model_dump(exclude_unset=True))
        db.commit()
    except IntegrityError as error:
        db.rollback()
        if "UNIQUE constraint failed: products.barcode" in str(error.orig):
            raise ApiError(409, "Barcode already exists", "duplicate_barcode",
                           "This barcode is already assigned to another product.", "barcode") from error
        raise
    return result


@app.get("/")
def home(request: Request):
    desktop_index = getattr(request.app.state, "desktop_index", None)
    if desktop_index is not None:
        return FileResponse(desktop_index, headers={"Cache-Control": "no-cache"})
    return {"message": "Utility Store System is Running"}


@app.get("/system/mode")
def system_mode(db: Session = Depends(require_schema)):
    application_id = db.connection().exec_driver_sql("PRAGMA application_id").scalar_one()
    return {"demo_mode": application_id == DEMO_APPLICATION_ID}


@app.get("/branches", response_model=list[schemas.BranchResponse])
def get_branches(actor=Depends(current_employee), db: Session = Depends(require_schema)):
    authorize(db, "browse")
    ids = [item["id"] for item in account_branches(db.connection(), actor["id"])]
    return db.scalars(select(models.Branch).where(models.Branch.id.in_(ids)).order_by(models.Branch.id)).all()


@app.get("/branches/{branch_id}", response_model=schemas.BranchResponse)
def get_branch(branch_id: int, actor=Depends(current_employee), db: Session = Depends(require_schema)):
    authorize(db, "browse")
    allowed = {item["id"] for item in account_branches(db.connection(), actor["id"])}
    branch = db.get(models.Branch, branch_id) if branch_id in allowed else None
    if branch is None:
        raise HTTPException(404, "Branch not found")
    return branch


@app.post("/products", response_model=schemas.ProductResponse, response_model_exclude_unset=True)
def add_product(
    product: schemas.ProductCreate,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    authorize(db, "inventory")
    catalogue = models.Product(**product.model_dump(include=set(PRODUCT_FIELDS)))
    inventory = models.BranchInventory(
        branch_id=branch.id,
        opened_by=db.info["actor"]["id"],
        product=catalogue,
        **product.model_dump(include=set(INVENTORY_FIELDS)),
    )
    db.add(inventory)
    return save_product(db, inventory, "PRODUCT_CREATED")


@app.get("/products", response_model=list[schemas.ProductResponse], response_model_exclude_unset=True)
def get_products(
    archived: bool = False,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    query = inventory_query(branch, include_archived=archived)
    if archived:
        authorize(db, "archive")
        query = query.where(models.BranchInventory.archived_at.is_not(None))
    return [product_response(row, db) for row in db.scalars(query).all()]


@app.get("/inventory/branch", response_model=schemas.BranchResponse)
def get_inventory_branch(branch: models.Branch = Depends(inventory_branch)):
    return branch


@app.get("/inventory/barcode", response_model=schemas.BarcodeProduct)
def lookup_barcode(
    barcode: str = Query(min_length=1),
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    barcode = barcode.strip()
    if not barcode:
        raise ApiError(422, "Barcode is required", "required", "Please enter or scan a barcode.", "barcode")
    product_id = db.scalar(select(models.Product.id).where(models.Product.barcode == barcode))
    if product_id is None:
        raise ApiError(404, "Product not found. Please check the barcode.", "barcode_not_found",
                       "Product not found. Please check the barcode.")
    inventory = db.scalar(inventory_query(branch).where(models.BranchInventory.product_id == product_id))
    if inventory is None:
        raise ApiError(404, "Product is unavailable at the active branch.", "barcode_unavailable_at_branch",
                       "This product is unavailable at the active branch.")
    product = inventory.product
    return schemas.BarcodeProduct(
        id=product.id, name=product.name, name_urdu=product.name_urdu, barcode=product.barcode,
        product_type=product.product_type, unit=product.unit, selling_price=inventory.selling_price,
        stock_quantity=inventory.stock_quantity, minimum_stock=inventory.minimum_stock,
    )


@app.get("/products/{product_id}", response_model=schemas.ProductResponse, response_model_exclude_unset=True)
def get_product(
    product_id: int,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    return product_response(find_inventory(product_id, branch, db), db)


@app.put("/products/{product_id}", response_model=schemas.ProductResponse, response_model_exclude_unset=True)
def update_product(
    product_id: int,
    updated: schemas.ProductEdit,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    authorize(db, "inventory")
    inventory = find_inventory(product_id, branch, db)
    before = product_response(inventory, db)
    if "stock_quantity" in updated.model_fields_set and updated.stock_quantity != inventory.stock_quantity:
        raise ApiError(409, "Use Adjust Stock to change the available quantity", "stock_adjustment_required",
                       "Use Adjust Stock to change the available quantity.")
    if any(getattr(updated, field) is not None and getattr(updated, field) != getattr(inventory, field)
           for field in ("purchase_price", "selling_price")):
        raise ApiError(409, "Use Price Management", "price_update_required",
                       "Use Price Management to update purchase prices, selling prices or service charges.")
    if updated.unit != inventory.product.unit or updated.product_type != inventory.product.product_type:
        raise HTTPException(409, "Assigned product unit and type cannot be changed")
    optional_fields = {"pack_size", "pack_unit", "name_urdu", "brand"}
    catalogue_fields = set(PRODUCT_FIELDS) - (optional_fields - updated.model_fields_set)
    changes = {
        field: value for field, value in updated.model_dump(include=catalogue_fields).items()
        if value != getattr(inventory.product, field)
    }
    if changes and db.scalar(select(models.BranchInventory.id).where(
        models.BranchInventory.product_id == product_id,
        models.BranchInventory.branch_id != branch.id,
    ).limit(1)) is not None:
        raise HTTPException(409, "Product details are shared across branches")
    for field, value in changes.items():
        setattr(inventory.product, field, value)
    for field, value in updated.model_dump(include={"minimum_stock"}).items():
        setattr(inventory, field, value)
    return save_product(db, inventory, "PRODUCT_EDITED", before)


@app.post("/inventory/{product_id}", response_model=schemas.ProductResponse, response_model_exclude_unset=True)
def add_branch_inventory(
    product_id: int,
    details: schemas.InventoryWrite,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    authorize(db, "inventory")
    product = db.get(models.Product, product_id)
    if product is None:
        raise HTTPException(404, "Catalogue product not found")
    if details.product_type != product.product_type:
        raise ApiError(422, "Inventory product type must match the catalogue", "invalid_choice",
                       "Choose the same product type as the catalogue entry.", "product_type")
    if db.scalar(inventory_query(branch, include_archived=True).where(models.BranchInventory.product_id == product_id)):
        raise HTTPException(409, "Product is already in this branch")
    inventory = models.BranchInventory(
        branch_id=branch.id, product=product, opened_by=db.info["actor"]["id"], **details.model_dump(include=set(INVENTORY_FIELDS))
    )
    db.add(inventory)
    return save_product(db, inventory, "PRODUCT_ACTIVATED")


@app.get("/inventory/stock-controls")
def get_stock_controls(_branch: models.Branch = Depends(inventory_branch), db: Session = Depends(require_schema)):
    grants = permissions(db.info["actor"])
    return {"enabled": "stock" in grants, "archive": "archive" in grants,
            "inventory": "inventory" in grants, "history": "stock_history" in grants}


@app.get("/products/{product_id}/stock-movements", response_model=schemas.StockMovementPage)
def stock_history(
    product_id: int,
    before_id: int | None = Query(default=None, gt=0),
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    authorize(db, "stock_history")
    find_inventory(product_id, branch, db, include_archived=True)
    movement = models.StockMovement
    query = select(movement).where(movement.branch_id == branch.id, movement.product_id == product_id)
    if before_id is not None:
        query = query.where(movement.id < before_id)
    rows = db.scalars(query.order_by(movement.id.desc()).limit(51)).all()
    return {"movements": rows[:50], "next_before_id": rows[49].id if len(rows) > 50 else None}


@app.post("/products/{product_id}/stock-adjustments", response_model=schemas.StockAdjustmentResponse, response_model_exclude_unset=True)
def adjust_stock(
    product_id: int,
    adjustment: schemas.StockAdjustment,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    actor = authorize(db, "stock")
    inventory = find_inventory(product_id, branch, db, include_archived=True)
    unit = request_unit(adjustment.unit, "unit")
    change = adjustment.quantity if adjustment.direction == "increase" else -adjustment.quantity
    operation_id = str(adjustment.operation_id)
    existing = db.scalar(select(models.StockMovement).where(models.StockMovement.operation_id == operation_id))
    if existing is not None:
        if (
            existing.branch_id != branch.id or existing.product_id != product_id
            or existing.movement_type != "STOCK_ADJUSTMENT" or existing.unit != unit
            or existing.quantity_change != change or existing.previous_quantity != adjustment.expected_stock
            or existing.reason != adjustment.reason or existing.notes != adjustment.notes
        ):
            raise ApiError(409, "Operation already used", "operation_conflict",
                           "This operation identifier was already used for a different adjustment.")
        return {"movement": existing, "product": product_response(inventory, db)}
    if inventory.archived_at is not None or inventory.product.product_type == ProductType.SERVICE:
        raise ApiError(409, "Stock adjustment unavailable", "stock_adjustment_unavailable",
                       "Stock adjustments require an active merchandise product.")
    if unit != inventory.product.unit:
        raise ApiError(422, "Use the product stock unit", "invalid_unit",
                       "Use the product’s stock unit for this adjustment.", "unit")
    if inventory.product.product_type == ProductType.PACKAGED and change != change.to_integral_value():
        raise ApiError(422, "Packaged stock must be whole", "whole_quantity",
                       "Enter a whole number of packages.", "quantity")
    if inventory.stock_quantity != adjustment.expected_stock:
        raise ApiError(409, "Stock changed", "stock_changed",
                       "Stock changed since you opened the form. Reload the current quantity and try again.")
    result = inventory.stock_quantity + change
    if not 0 <= result <= MAX_QUANTITY:
        raise ApiError(422, "Resulting stock out of range", "quantity_out_of_range",
                       "The adjustment would put stock outside the allowed range.", "quantity")
    prior_cost = carrying_paisa(db.connection(),inventory.id)
    adjust_cost(db.connection(), inventory.id, int(inventory.stock_quantity.scaleb(3)),
                int(change.scaleb(3)), int(inventory.purchase_price.scaleb(2)))
    movement = models.StockMovement(
        product_id=product_id, branch_id=branch.id, movement_type="STOCK_ADJUSTMENT",
        previous_quantity=inventory.stock_quantity, quantity_change=change, resulting_quantity=result,
        unit=unit, reason=adjustment.reason, notes=adjustment.notes, operation_id=operation_id, actor_id=actor["id"],
    )
    db.add(movement)
    db.flush()
    db.refresh(movement)
    db.refresh(inventory)
    response = schemas.StockAdjustmentResponse.model_validate(
        {"movement": movement, "product": product_response(inventory, db)}
    )
    cost_change = carrying_paisa(db.connection(),inventory.id)-prior_cost
    post(db.connection(),branch.id,"STOCK_ADJUSTMENT",movement.id,"Manual stock adjustment",actor["id"],
         [("INVENTORY",cost_change),("INVENTORY_VARIANCE",-cost_change)])
    activity(db, "STOCK_ADJUSTED", product_id, branch.id, before={"quantity": movement.previous_quantity},
             after={"quantity": movement.resulting_quantity}, operation=operation_id)
    db.commit()
    return response


@app.delete("/products/{product_id}")
def archive_product(
    product_id: int,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    authorize(db, "archive")
    inventory = find_inventory(product_id, branch, db, include_archived=True)
    if inventory.stock_quantity != 0:
        raise ApiError(409, "Stock must be zero before archiving", "archive_stock_remaining",
                       "Adjust stock to zero with a reason before archiving.")
    if inventory.archived_at is None:
        inventory.archived_at = models.utc_now()
        activity(db, "PRODUCT_ARCHIVED", product_id, branch.id)
    db.commit()
    return {"message": "Product archived"}


@app.post("/products/{product_id}/restore", response_model=schemas.ProductResponse, response_model_exclude_unset=True)
def restore_product(
    product_id: int,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    authorize(db, "archive")
    inventory = find_inventory(product_id, branch, db, include_archived=True)
    inventory.archived_at = None
    return save_product(db, inventory, "PRODUCT_RESTORED")


@app.get("/inventory/low-stock", response_model=list[schemas.ProductResponse], response_model_exclude_unset=True)
def low_stock(
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    rows = db.scalars(inventory_query(branch).where(
        models.BranchInventory.stock_quantity <= models.BranchInventory.minimum_stock,
        ~models.BranchInventory.product.has(product_type=ProductType.SERVICE.value),
    )).all()
    return [product_response(row, db) for row in rows]


def request_unit(unit: str, field: str):
    try:
        return canonical_unit(unit)
    except ValueError as error:
        raise ApiError(422, str(error), "invalid_unit", "Choose a valid measurement unit.", field) from error


def quantity_error(error: MeasurementError, source: str, target: str):
    field = {"source": source, "target": target}.get(error.parameter, error.parameter)
    return ApiError(422, str(error), error.code, str(error) + ".", field)


@app.get("/products/{product_id}/convert", response_model=schemas.QuantityConversion)
def convert_product_quantity(
    product_id: int,
    from_unit: str,
    quantity: Decimal = Query(ge=0, max_digits=12, decimal_places=3),
    to_unit: str | None = None,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    product = find_inventory(product_id, branch, db).product
    source = request_unit(from_unit, "from_unit")
    target = request_unit(to_unit, "to_unit") if to_unit is not None else product.unit
    try:
        converted = convert_quantity(quantity, source, target, product.unit)
    except MeasurementError as error:
        raise quantity_error(error, "from_unit", "to_unit") from error
    return schemas.QuantityConversion(quantity=converted, unit=target)


@app.get("/products/{product_id}/price-quote", response_model=schemas.LinePrice)
def quote_product_price(
    product_id: int,
    quantity: Decimal = Query(max_digits=12, decimal_places=3),
    unit: str | None = None,
    branch: models.Branch = Depends(inventory_branch),
    db: Session = Depends(require_schema),
):
    inventory = find_inventory(product_id, branch, db)
    selling_unit = inventory.product.unit
    source = request_unit(unit, "unit") if unit is not None else selling_unit
    try:
        billed_quantity, amount = calculate_line_amount(
            inventory.selling_price, quantity, source, selling_unit
        )
    except MeasurementError as error:
        raise quantity_error(error, "unit", "unit") from error
    return schemas.LinePrice(
        quantity=billed_quantity, unit=selling_unit, unit_price=inventory.selling_price, amount=amount,
    )


register_pricing_routes(app, inventory_branch, require_schema)
register_auth_routes(app, require_schema, current_employee)
register_pos_routes(app, inventory_branch, require_schema)
register_hardware_routes(app, inventory_branch, current_employee, require_schema)
register_purchase_routes(app, inventory_branch, require_schema)
register_accounting_routes(app, inventory_branch, require_schema)
register_finance_routes(app, inventory_branch, require_schema)
register_expenses(app, inventory_branch, require_schema)
register_payroll(app, inventory_branch, require_schema)
register_closing(app, inventory_branch, require_schema)
register_chakki(app, inventory_branch, require_schema)
register_udhaar(app, inventory_branch, require_schema)
register_financial_reports(app,require_schema,current_employee)
register_owner_dashboard(app,require_schema,current_employee)
register_synchronization(app,require_schema,current_employee)
register_transfers(app,inventory_branch,require_schema)
register_backup_routes(app,require_schema,current_employee,DB_PATH)
register_onboarding(app,inventory_branch,require_schema)
register_voice(app,inventory_branch,require_schema,current_employee)
