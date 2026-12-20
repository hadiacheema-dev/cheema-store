
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from pydantic_core import PydanticCustomError

from measurements import LOOSE_UNITS, PACKAGED_UNITS, PACK_SIZE_UNITS, ProductType, canonical_unit


def check_pack_configuration(pack_size, pack_unit, product_type):
    if pack_size is None and pack_unit is not None:
        raise PydanticCustomError("pack_size_required", "Enter the pack size")
    if pack_size is not None and pack_unit is None:
        raise PydanticCustomError("pack_unit_required", "Choose the pack size unit")
    if pack_size is not None and product_type != ProductType.PACKAGED:
        raise PydanticCustomError("pack_not_allowed", "Pack size applies only to packaged products")

class CatalogueFields(BaseModel):
    name: str = Field(min_length=1)
    name_urdu: str | None = Field(default=None, max_length=150)
    category: str = Field(min_length=1)
    brand: str | None = Field(default=None, max_length=120)
    barcode: Optional[str] = None
    unit: str = Field(min_length=1)
    pack_size: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=3)
    pack_unit: str | None = None


class InventoryFields(BaseModel):
    product_type: ProductType = ProductType.WEIGHT_OR_VOLUME
    purchase_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    selling_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    stock_quantity: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=3)
    minimum_stock: Decimal = Field(default=Decimal("5"), ge=0, max_digits=12, decimal_places=3)


class InventoryWrite(InventoryFields):
    purchase_price: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=2, validate_default=True)
    selling_price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    minimum_stock: Decimal = Field(
        default_factory=lambda data: Decimal(0 if data.get("product_type") == ProductType.SERVICE else 5),
        ge=0, max_digits=12, decimal_places=3,
    )

    @field_validator("purchase_price")
    @classmethod
    def check_purchase_price(cls, value: Decimal, info: ValidationInfo) -> Decimal:
        if value is None:
            return value
        service = info.data.get("product_type") == ProductType.SERVICE
        if service and value != 0:
            raise PydanticCustomError("service_purchase_price", "Service purchase price must be zero")
        if not service and value <= 0:
            raise PydanticCustomError("positive_purchase_price", "Purchase price must be greater than zero")
        return value

    @field_validator("product_type", mode="before")
    @classmethod
    def accept_previous_type_labels(cls, value: object) -> object:
        if value == "service":
            return ProductType.SERVICE
        if value == "stock":
            return ProductType.WEIGHT_OR_VOLUME
        return value

    @field_validator("stock_quantity", "minimum_stock")
    @classmethod
    def check_service_stock(cls, value: Decimal, info: ValidationInfo) -> Decimal:
        product_type = info.data.get("product_type")
        if product_type == ProductType.SERVICE and value != 0:
            raise PydanticCustomError("service_stock", "Services must have zero stock and minimum stock")
        if product_type == ProductType.PACKAGED and value != value.to_integral_value():
            raise PydanticCustomError("whole_quantity", "Packaged quantities must be whole numbers")
        return value

    @field_validator("selling_price")
    @classmethod
    def check_selling_price(cls, value: Decimal, info: ValidationInfo) -> Decimal:
        purchase_price = info.data.get("purchase_price")
        if value is not None and purchase_price is not None and value <= purchase_price:
            raise PydanticCustomError("price_order", "Selling price must be greater than purchase price")
        return value


class ProductCreate(CatalogueFields, InventoryWrite):
    @model_validator(mode="before")
    @classmethod
    def infer_previous_product_type(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        unit = data.get("unit")
        if not isinstance(unit, str):
            return data
        if data.get("product_type") in (None, "stock") and unit.strip().lower() in PACKAGED_UNITS:
            return {**data, "product_type": ProductType.PACKAGED}
        if data.get("product_type") == "service" and unit.strip().lower() == "service":
            return {**data, "unit": "kg"}
        return data

    @field_validator("name", "name_urdu", "category", "barcode", "brand", mode="before")
    @classmethod
    def normalize_text(cls, value: object, info: ValidationInfo) -> object:
        if isinstance(value, str):
            value = value.strip()
            if info.field_name in {"barcode", "name_urdu", "brand"} and not value:
                return None
        return value

    @field_validator("unit")
    @classmethod
    def check_unit(cls, value: str, info: ValidationInfo) -> str:
        try:
            unit = canonical_unit(value)
        except ValueError as error:
            raise PydanticCustomError("invalid_unit", "Choose a valid measurement unit") from error
        product_type = info.data.get("product_type")
        if product_type == ProductType.SERVICE and unit != "kg":
            raise PydanticCustomError("invalid_unit", "Grinding services must be priced per kilogram")
        if product_type == ProductType.PACKAGED and unit not in PACKAGED_UNITS:
            raise PydanticCustomError("invalid_unit", "Packaged products must sell by packet, bottle or piece")
        if product_type == ProductType.WEIGHT_OR_VOLUME and unit not in LOOSE_UNITS:
            raise PydanticCustomError("invalid_unit", "Loose products must use kilograms or litres")
        return unit

    @field_validator("pack_unit")
    @classmethod
    def check_pack_unit(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            unit = canonical_unit(value)
        except ValueError as error:
            raise PydanticCustomError("invalid_unit", "Choose a valid pack size unit") from error
        if unit not in PACK_SIZE_UNITS:
            raise PydanticCustomError("invalid_unit", "Pack size must use kg, gram, litre or ml")
        return unit

    @model_validator(mode="after")
    def check_pack_size(self):
        check_pack_configuration(self.pack_size, self.pack_unit, self.product_type)
        return self


class ProductEdit(ProductCreate):
    purchase_price: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    selling_price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)


class ProductResponse(CatalogueFields, InventoryFields):
    id: int
    purchase_price: Decimal | None = None
    gross_profit_per_unit: Decimal | None = None
    archived_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class StockAdjustment(BaseModel):
    operation_id: UUID
    direction: Literal["increase", "decrease"]
    quantity: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    expected_stock: Decimal = Field(ge=0, max_digits=12, decimal_places=3)
    unit: str
    reason: str = Field(min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("reason", "notes", mode="before")
    @classmethod
    def trim_description(cls, value, info):
        if isinstance(value, str):
            value = value.strip()
            if not value and info.field_name == "notes":
                return None
        return value


class StockMovementResponse(BaseModel):
    id: int
    product_id: int
    branch_id: int
    movement_type: str
    previous_quantity: Decimal
    quantity_change: Decimal
    resulting_quantity: Decimal
    unit: str
    reason: str
    notes: str | None
    transaction_reference: str | None
    actor_id: int | None
    created_at: datetime
    operation_id: str

    model_config = ConfigDict(from_attributes=True)

    @field_validator("created_at")
    @classmethod
    def mark_utc(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=timezone.utc)


class StockAdjustmentResponse(BaseModel):
    movement: StockMovementResponse
    product: ProductResponse


class StockMovementPage(BaseModel):
    movements: list[StockMovementResponse]
    next_before_id: int | None


class BarcodeProduct(BaseModel):
    id: int
    name: str
    name_urdu: str | None
    barcode: str
    product_type: ProductType
    unit: str
    selling_price: Decimal
    stock_quantity: Decimal
    minimum_stock: Decimal


class QuantityConversion(BaseModel):
    quantity: Decimal
    unit: str


class LinePrice(QuantityConversion):
    unit_price: Decimal
    amount: Decimal
    currency: str = "PKR"


class BranchResponse(BaseModel):
    id: int
    name: str
    branch_code: str
    address: str | None
    is_active: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
