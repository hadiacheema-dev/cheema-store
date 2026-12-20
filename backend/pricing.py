"""Branch price updates, append-only history, and manually verified references."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from typing import Literal
from uuid import UUID, uuid5

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from api_errors import ApiError, validation_issue
from auth import activity, authorize, permissions
from measurements import MEASUREMENTS, ProductType, canonical_unit
from models import Branch, BranchInventory, PriceHistory, PriceOperation, PriceReference
from schemas import InventoryWrite

District = Literal["Islamabad", "Rawalpindi"]
ReferenceType = Literal["GOVERNMENT_NOTIFIED_RETAIL", "PBS_SURVEY_AVERAGE", "WHOLESALE_MARKET"]
GOVERNMENT = "GOVERNMENT_NOTIFIED_RETAIL"
REFERENCE_TYPES = (GOVERNMENT, "PBS_SURVEY_AVERAGE", "WHOLESALE_MARKET")


class NewPrices(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: int = Field(gt=0)
    previous_purchase_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    previous_selling_price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    purchase_price: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=2)
    selling_price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)


class PriceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID
    reason: str = Field(min_length=1, max_length=200)
    changes: list[NewPrices] = Field(min_length=1, max_length=100)

    @field_validator("reason", mode="before")
    @classmethod
    def trim_reason(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("changes")
    @classmethod
    def check_unique_products(cls, changes):
        if len({change.product_id for change in changes}) != len(changes):
            raise ValueError("List each product only once per update.")
        return changes


class ReferenceInput(BaseModel):
    product_id: int = Field(gt=0)
    price_type: ReferenceType
    district: District
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    reference_unit: str
    source_url: HttpUrl
    effective_date: date
    valid_until: date | None = None
    verified: bool = False
    is_maximum: bool = False

    @field_validator("reference_unit")
    @classmethod
    def validate_unit(cls, value):
        return canonical_unit(value)

    @model_validator(mode="after")
    def validate_verification(self):
        if self.verified and not self.valid_until:
            raise ValueError("Enter the verified validity end date.")
        if self.valid_until and self.valid_until < self.effective_date:
            raise ValueError("The validity end date must be on or after the effective date.")
        if self.is_maximum and (not self.verified or self.price_type != GOVERNMENT):
            raise ValueError("A maximum price must be a verified government-notified retail rate.")
        return self


class ReferenceView(BaseModel):
    id: int
    price_type: ReferenceType
    district: str
    amount: Decimal
    reference_unit: str
    source_url: str
    effective_date: date
    valid_until: date | None
    verified: bool
    is_maximum: bool
    status: Literal["current", "outdated", "unavailable"]
    maximum_exceeded: bool


class PriceRow(BaseModel):
    id: int
    name: str
    name_urdu: str | None
    category: str
    barcode: str | None
    product_type: ProductType
    unit: str
    purchase_price: Decimal
    selling_price: Decimal
    gross_profit_per_unit: Decimal | None
    gross_margin_percent: Decimal | None
    last_price_update: datetime | None
    references: list[ReferenceView]


class PriceList(BaseModel):
    branch_name: str
    writes_enabled: bool
    products: list[PriceRow]


class PriceHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    branch_id: int
    previous_purchase_price: Decimal
    new_purchase_price: Decimal
    previous_selling_price: Decimal
    new_selling_price: Decimal
    reason: str
    created_at: datetime
    employee_id: int | None
    operation_id: str
    batch_id: str

    @field_validator("created_at")
    @classmethod
    def mark_utc(cls, value):
        return value.replace(tzinfo=timezone.utc)


class HistoryPage(BaseModel):
    prices: list[PriceHistoryItem]
    next_before_id: int | None


def branch_prices(branch_id):
    return select(BranchInventory).where(
        BranchInventory.branch_id == branch_id, BranchInventory.archived_at.is_(None)
    ).options(joinedload(BranchInventory.product))


def profit(prices):
    if prices.product.product_type == ProductType.SERVICE:
        return None, None
    gross = prices.selling_price - prices.purchase_price
    percent = (gross * 100 / prices.selling_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return gross, percent


def reference_rate(reference, selling_unit):
    dimension, exponent = MEASUREMENTS[reference.reference_unit]
    target_dimension, target_exponent = MEASUREMENTS[selling_unit]
    return reference.amount.scaleb(target_exponent - exponent) if dimension == target_dimension else None


def reference_view(reference, inventory, today):
    converted = reference_rate(reference, inventory.product.unit)
    if not reference.verified or converted is None or reference.effective_date > today:
        status = "unavailable"
    elif reference.valid_until and reference.valid_until < today:
        status = "outdated"
    else:
        status = "current" if reference.valid_until else "unavailable"
    return ReferenceView(
        id=reference.id, price_type=reference.price_type, district=reference.district, amount=reference.amount,
        reference_unit=reference.reference_unit, source_url=reference.source_url,
        effective_date=reference.effective_date, valid_until=reference.valid_until,
        verified=reference.verified, is_maximum=reference.is_maximum, status=status,
        maximum_exceeded=(status == "current" and reference.price_type == GOVERNMENT
                          and reference.is_maximum and inventory.selling_price > converted),
    )


def today_in_pakistan():
    return datetime.now(timezone(timedelta(hours=5))).date()


def select_references(db, rows, district):
    if district is None or not rows:
        return {}
    inventories = {row.product_id: row for row in rows}
    references = db.scalars(select(PriceReference).where(
        PriceReference.product_id.in_(inventories),
        PriceReference.district == district, PriceReference.price_type.in_(REFERENCE_TYPES),
    ).order_by(PriceReference.effective_date.desc(), PriceReference.id.desc()))
    today = today_in_pakistan()
    candidates = defaultdict(dict)
    rank = {"current": 2, "outdated": 1, "unavailable": 0}
    for reference in references:
        view = reference_view(reference, inventories[reference.product_id], today)
        selected = candidates[reference.product_id]
        previous = selected.get(view.price_type)
        if previous is None or rank[view.status] > rank[previous.status]:
            selected[view.price_type] = view
    return {key: list(value.values()) for key, value in candidates.items()}


def batch_hash(update):
    rows = []
    for change in sorted(update.changes, key=lambda row: row.product_id):
        row = change.model_dump()
        for field, value in row.items():
            if isinstance(value, Decimal):
                row[field] = format(value, ".2f")
        rows.append(row)
    return sha256(json.dumps([update.reason, rows], sort_keys=True).encode()).hexdigest()


def validate_new_prices(change, inventory):
    try:
        InventoryWrite.model_validate({
            "product_type": inventory.product.product_type,
            "purchase_price": change.purchase_price, "selling_price": change.selling_price,
        })
    except ValidationError as failure:
        issue = failure.errors()[0]
        detail = validation_issue({**issue, "loc": ("body", *issue["loc"])})
        message = f"{inventory.product.name}: {detail['message']}"
        raise ApiError(422, message, detail["code"], message, detail["field"]) from failure


def history_for_batch(db, key):
    return db.scalars(select(PriceHistory).where(PriceHistory.batch_id == key).order_by(
        PriceHistory.id
    ).execution_options(populate_existing=True)).all()


def register_pricing_routes(app, inventory_branch, require_schema):
    @app.get("/pricing", response_model=PriceList)
    def prices(
        district: District | None = None,
        branch: Branch = Depends(inventory_branch),
        db: Session = Depends(require_schema),
    ):
        actor = authorize(db, "prices")
        inventories = db.scalars(branch_prices(branch.id)).all()
        latest = dict(db.execute(select(PriceHistory.product_id, func.max(PriceHistory.created_at)).where(
            PriceHistory.branch_id == branch.id
        ).group_by(PriceHistory.product_id)).all())
        references = select_references(db, inventories, district)
        products = []
        for item in inventories:
            product = item.product
            gross, margin = profit(item) if "financial" in permissions(actor) else (None, None)
            updated = latest.get(product.id)
            products.append(PriceRow(
                id=product.id, name=product.name, name_urdu=product.name_urdu, category=product.category,
                barcode=product.barcode, product_type=product.product_type, unit=product.unit,
                purchase_price=item.purchase_price, selling_price=item.selling_price,
                gross_profit_per_unit=gross, gross_margin_percent=margin,
                last_price_update=updated.replace(tzinfo=timezone.utc) if updated else None,
                references=references.get(product.id, []),
            ))
        return PriceList(branch_name=branch.name, writes_enabled=True, products=products)

    @app.post("/pricing/updates", response_model=list[PriceHistoryItem])
    def update_prices(update: PriceUpdate, branch: Branch = Depends(inventory_branch), db: Session = Depends(require_schema)):
        actor = authorize(db, "prices")
        key = str(update.operation_id)
        fingerprint = batch_hash(update)
        previous = db.get(PriceOperation, key)
        if previous is not None:
            if previous.branch_id != branch.id or previous.payload_hash != fingerprint:
                raise ApiError(409, "Operation already used", "operation_conflict",
                               "This operation already belongs to a different update.")
            return history_for_batch(db, key)

        items = {item.product_id: item for item in db.scalars(branch_prices(branch.id).where(
            BranchInventory.product_id.in_([change.product_id for change in update.changes])
        ))}
        movements = []
        for change in update.changes:
            item = items.get(change.product_id)
            if item is None:
                raise ApiError(404, "Product not available", "not_found", "A selected product is unavailable in this branch.")
            validate_new_prices(change, item)
            old = (item.purchase_price, item.selling_price)
            if old != (change.previous_purchase_price, change.previous_selling_price):
                raise ApiError(409, "Prices changed", "price_changed", f"Reload the latest prices for {item.product.name}.")
            if old == (change.purchase_price, change.selling_price):
                raise ApiError(422, "Prices did not change", "price_unchanged", f"Enter a changed price for {item.product.name}.")
            movements.append(PriceHistory(
                product_id=change.product_id, branch_id=branch.id, batch_id=key,
                operation_id=str(uuid5(update.operation_id, str(change.product_id))), reason=update.reason,
                previous_purchase_price=old[0], previous_selling_price=old[1],
                new_purchase_price=change.purchase_price, new_selling_price=change.selling_price,
                employee_id=actor["id"],
            ))
        db.add(PriceOperation(operation_id=key, branch_id=branch.id, payload_hash=fingerprint))
        db.flush()
        db.add_all(movements)
        db.flush()
        result = [PriceHistoryItem.model_validate(row) for row in history_for_batch(db, key)]
        for row in result:
            activity(db, "PRICE_CHANGED", row.product_id, branch.id,
                     before={"purchase": row.previous_purchase_price, "selling": row.previous_selling_price},
                     after={"purchase": row.new_purchase_price, "selling": row.new_selling_price}, operation=key)
        db.commit()
        return result

    @app.get("/pricing/{product_id}/history", response_model=HistoryPage)
    def price_history(
        product_id: int, before_id: int | None = Query(default=None, gt=0),
        branch: Branch = Depends(inventory_branch), db: Session = Depends(require_schema),
    ):
        authorize(db, "prices")
        if not db.scalar(select(BranchInventory.id).where(
            BranchInventory.branch_id == branch.id, BranchInventory.product_id == product_id
        )):
            raise ApiError(404, "Product not available", "not_found", "This product is unavailable in this branch.")
        query = select(PriceHistory).where(PriceHistory.branch_id == branch.id, PriceHistory.product_id == product_id)
        if before_id is not None:
            query = query.where(PriceHistory.id < before_id)
        rows = db.scalars(query.order_by(PriceHistory.id.desc()).limit(51)).all()
        return {"prices": rows[:50], "next_before_id": rows[49].id if len(rows) > 50 else None}

    @app.post("/pricing/references", response_model=ReferenceView)
    def add_reference(reference: ReferenceInput, branch: Branch = Depends(inventory_branch), db: Session = Depends(require_schema)):
        authorize(db, "financial")
        item = db.scalar(branch_prices(branch.id).where(BranchInventory.product_id == reference.product_id))
        if item is None:
            raise ApiError(404, "Product not available", "not_found", "This product is unavailable in this branch.")
        row = PriceReference(**reference.model_dump(exclude={"source_url"}), source_url=str(reference.source_url))
        if reference_rate(row, item.product.unit) is None:
            raise ApiError(422, "Incompatible reference unit", "invalid_unit", "Choose a reference unit compatible with the selling unit.", "reference_unit")
        db.add(row)
        db.flush()
        db.refresh(row)
        result = reference_view(row, item, today_in_pakistan())
        activity(db, "REFERENCE_ADDED", row.id, branch.id, after={"district": row.district, "price_type": row.price_type})
        db.commit()
        return result
