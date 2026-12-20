"""Exact conversions and line pricing for catalogue products."""
from decimal import Decimal, ROUND_HALF_UP
from enum import StrEnum


class ProductType(StrEnum):
    WEIGHT_OR_VOLUME = "WEIGHT_OR_VOLUME"
    PACKAGED = "PACKAGED"
    SERVICE = "SERVICE"


LOOSE_UNITS = {"kg", "litre"}
PACKAGED_UNITS = {"packet", "bottle", "piece"}
PACK_SIZE_UNITS = {"kg", "gram", "litre", "ml"}
MEASUREMENTS = {
    "kg": ("mass", 3), "gram": ("mass", 0),
    "litre": ("volume", 3), "ml": ("volume", 0),
    "piece": ("piece", 0), "packet": ("packet", 0), "bottle": ("bottle", 0),
}
ALIASES = {"g": "gram", "l": "litre", "liter": "litre"}
MAX_QUANTITY = Decimal("999999999.999")
MAX_PRICE = Decimal("9999999999.99")


class MeasurementError(ValueError):
    def __init__(self, code: str, message: str, parameter: str = "quantity"):
        super().__init__(message)
        self.code = code
        self.parameter = parameter


def canonical_unit(value: str) -> str:
    unit = value.strip().lower()
    unit = ALIASES.get(unit, unit)
    if unit not in MEASUREMENTS:
        raise ValueError("Unsupported unit")
    return unit


def convert_quantity(quantity: Decimal, source: str, target: str, base: str) -> Decimal:
    base = canonical_unit(base)
    source_dimension, source_exponent = MEASUREMENTS[canonical_unit(source)]
    target_dimension, target_exponent = MEASUREMENTS[canonical_unit(target)]
    base_dimension = MEASUREMENTS[base][0]
    if source_dimension != base_dimension or target_dimension != base_dimension:
        parameter = "source" if source_dimension != base_dimension else "target"
        raise MeasurementError("incompatible_units", "Units must be compatible with the product base unit", parameter)
    if not quantity.is_finite() or not 0 <= quantity <= MAX_QUANTITY:
        raise MeasurementError("quantity_out_of_range", "Quantity is outside the supported range")
    if base in PACKAGED_UNITS and quantity != quantity.to_integral_value():
        raise MeasurementError("whole_quantity", "Packaged products require a whole quantity")
    if quantity != quantity.quantize(Decimal("0.001")):
        raise MeasurementError("decimal_precision", "Input quantity may have at most three decimal places")
    converted = quantity.scaleb(source_exponent - target_exponent)
    if converted > MAX_QUANTITY:
        raise MeasurementError("quantity_out_of_range", "Converted quantity is outside the supported range")
    # Keep the established three-decimal representation where it can be exact.
    displayed = converted.quantize(Decimal("0.001"))
    return displayed if displayed == converted else converted.normalize()


def calculate_line_amount(
    unit_price: Decimal, quantity: Decimal, quantity_unit: str, selling_unit: str,
) -> tuple[Decimal, Decimal]:
    if not unit_price.is_finite() or not 0 < unit_price <= MAX_PRICE:
        raise ValueError("Unit price must be positive and in range")
    if unit_price != unit_price.quantize(Decimal("0.01")):
        raise ValueError("Unit price may have at most two decimal places")
    if not quantity.is_finite() or quantity <= 0:
        raise MeasurementError("positive_required", "Billable quantity must be greater than zero")
    billed_quantity = convert_quantity(quantity, quantity_unit, selling_unit, selling_unit)
    return billed_quantity, (unit_price * billed_quantity).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
