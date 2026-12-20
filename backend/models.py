from datetime import datetime, timezone
from datetime import date
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from database import Base
from measurements import ProductType


class FixedPoint(TypeDecorator):
    impl = Integer
    cache_ok = True

    def __init__(self, scale: int, signed: bool = False):
        super().__init__()
        self.scale = scale
        self.signed = signed

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        scaled = Decimal(str(value)).scaleb(self.scale)
        if not scaled.is_finite() or scaled != scaled.to_integral_value():
            raise ValueError(f"Value must fit exactly in {self.scale} decimal places")
        minimum = -999_999_999_999 if self.signed else 0
        if not minimum <= scaled <= 999_999_999_999:
            raise ValueError("Value is outside the supported range")
        return int(scaled)

    def process_result_value(self, value, dialect):
        return None if value is None else Decimal(value).scaleb(-self.scale)


def utc_now():
    # SQLite stores these timestamps without a time zone. All values are UTC.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Branch(Base):
    __tablename__ = "branches"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    branch_code: Mapped[str] = mapped_column(String, unique=True)
    address: Mapped[str | None] = mapped_column(String)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    category: Mapped[str] = mapped_column(String)
    brand: Mapped[str | None] = mapped_column(String(120))
    name_urdu: Mapped[str | None] = mapped_column(String(150))
    barcode: Mapped[str | None] = mapped_column(String, unique=True)
    unit: Mapped[str] = mapped_column(String)
    product_type: Mapped[str] = mapped_column(String, default=ProductType.WEIGHT_OR_VOLUME.value)
    pack_size: Mapped[Decimal | None] = mapped_column(FixedPoint(3))
    pack_unit: Mapped[str | None] = mapped_column(String)


class BranchInventory(Base):
    __tablename__ = "branch_inventory"
    __table_args__ = (UniqueConstraint("branch_id", "product_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    purchase_price: Mapped[Decimal] = mapped_column(FixedPoint(2))
    selling_price: Mapped[Decimal] = mapped_column(FixedPoint(2))
    stock_quantity: Mapped[Decimal] = mapped_column(FixedPoint(3))
    minimum_stock: Mapped[Decimal] = mapped_column(FixedPoint(3))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)
    opened_by: Mapped[int | None] = mapped_column(Integer)

    product: Mapped[Product] = relationship()


class StockMovement(Base):
    __tablename__ = "stock_movements"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    movement_type: Mapped[str] = mapped_column(String)
    previous_quantity: Mapped[Decimal] = mapped_column(FixedPoint(3))
    quantity_change: Mapped[Decimal] = mapped_column(FixedPoint(3, signed=True))
    resulting_quantity: Mapped[Decimal] = mapped_column(FixedPoint(3))
    unit: Mapped[str] = mapped_column(String)
    reason: Mapped[str] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(String)
    transaction_reference: Mapped[str | None] = mapped_column(String)
    actor_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    operation_id: Mapped[str] = mapped_column(String, unique=True)


class PriceReference(Base):
    __tablename__ = "price_references"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    amount: Mapped[Decimal] = mapped_column(FixedPoint(2))
    reference_unit: Mapped[str] = mapped_column(String)
    source_url: Mapped[str] = mapped_column(String)
    effective_date: Mapped[date] = mapped_column(Date)
    district: Mapped[str] = mapped_column(String)
    price_type: Mapped[str] = mapped_column(String)
    valid_until: Mapped[date | None] = mapped_column(Date)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    is_maximum: Mapped[bool] = mapped_column(Boolean, default=False)


class PriceOperation(Base):
    __tablename__ = "price_operations"

    operation_id: Mapped[str] = mapped_column(String, primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    payload_hash: Mapped[str] = mapped_column(String)


class PriceHistory(Base):
    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    previous_purchase_price: Mapped[Decimal] = mapped_column(FixedPoint(2))
    new_purchase_price: Mapped[Decimal] = mapped_column(FixedPoint(2))
    previous_selling_price: Mapped[Decimal] = mapped_column(FixedPoint(2))
    new_selling_price: Mapped[Decimal] = mapped_column(FixedPoint(2))
    reason: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    employee_id: Mapped[int | None] = mapped_column(Integer)
    operation_id: Mapped[str] = mapped_column(String, unique=True)
    batch_id: Mapped[str] = mapped_column(ForeignKey("price_operations.operation_id"))
