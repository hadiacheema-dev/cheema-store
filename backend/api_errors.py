"""Public API errors and redacted server-side failure logging."""
import logging
from http import HTTPStatus
from uuid import uuid4

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

logger = logging.getLogger("uvicorn.error")

STATUS_CODES = {
    400: "invalid_request", 403: "branch_access_denied", 404: "not_found",
    405: "method_not_allowed", 409: "conflict", 422: "validation_failed", 503: "store_unavailable",
}
FIELD_LABELS = {
    "name": "product name", "name_urdu": "Urdu name", "category": "category", "unit": "unit",
    "product_type": "product type", "barcode": "barcode", "pack_size": "pack size",
    "pack_unit": "pack size unit", "purchase_price": "purchase price", "selling_price": "selling price",
    "stock_quantity": "stock quantity", "minimum_stock": "minimum stock", "quantity": "quantity",
    "from_unit": "source unit", "to_unit": "target unit",
}
VALIDATION_CODES = {
    "missing": "required", "string_too_short": "required", "string_too_long": "text_too_long",
    "greater_than": "positive_required", "greater_than_equal": "non_negative",
    "decimal_max_places": "decimal_precision", "decimal_max_digits": "number_too_large",
    "decimal_whole_digits": "number_too_large", "decimal_parsing": "invalid_number",
    "decimal_type": "invalid_number", "finite_number": "invalid_number",
    "enum": "invalid_choice", "json_invalid": "invalid_request",
}
DOMAIN_MESSAGES = {
    "positive_purchase_price": ("positive_required", "Purchase price must be greater than zero."),
    "service_purchase_price": ("service_purchase_price", "Services do not have a purchase price."),
    "service_stock": ("service_stock", "Services must have zero stock and minimum stock."),
    "whole_quantity": ("whole_quantity", "Enter a whole number of packages."),
    "price_order": ("price_order", "Selling price must be greater than purchase price."),
    "invalid_unit": ("invalid_unit", "Choose a valid measurement unit for this product."),
    "pack_size_required": ("required", "Enter the pack size."),
    "pack_unit_required": ("required", "Choose the pack size unit."),
    "pack_not_allowed": ("invalid_pack_size", "Only packaged products can have a pack size."),
}
PACK_FIELDS = {"pack_size_required": "pack_size", "pack_unit_required": "pack_unit", "pack_not_allowed": "pack_size"}


class ApiError(HTTPException):
    def __init__(self, status: int, detail: str, code: str, message: str, field: str | None = None):
        super().__init__(status, detail)
        self.code = code
        self.message = message
        self.field = field


def error_response(status, detail, code, message, fields=(), *, headers=None, reference=None):
    error = {"code": code, "message": message, "fields": list(fields)}
    if reference:
        error["reference"] = reference
    return JSONResponse({"detail": detail, "error": error}, status_code=status, headers=headers)


def field_issue(field, code, message):
    return {"field": field, "code": code, "message": message}


def validation_issue(issue):
    kind = issue["type"]
    loc = issue["loc"]
    field = PACK_FIELDS.get(kind, loc[-1] if len(loc) > 1 and isinstance(loc[-1], str) else None)
    if kind in DOMAIN_MESSAGES:
        code, message = DOMAIN_MESSAGES[kind]
    else:
        label = FIELD_LABELS.get(field, "value")
        code = VALIDATION_CODES.get(kind, "invalid_value")
        messages = {
            "required": f"Please enter the {label}.",
            "text_too_long": f"The {label} is too long.",
            "positive_required": f"The {label} must be greater than zero.",
            "non_negative": f"The {label} cannot be negative.",
            "decimal_precision": f"The {label} has too many decimal places.",
            "number_too_large": f"The {label} is too large.",
            "invalid_number": f"Enter a valid number for {label}.",
            "invalid_choice": f"Choose a valid {label}.",
            "invalid_request": "The request could not be read.",
        }
        message = messages.get(code, f"Check the {label} and try again.")
    return field_issue(field, code, message)


async def handle_validation_error(_request: Request, exc: RequestValidationError):
    issues = [issue for issue in exc.errors() if issue["type"] != "default_factory_not_called"]
    fields = [validation_issue(issue) for issue in issues]
    # Keep the legacy detail list and locations. Submitted values and contexts may be sensitive.
    detail = [
        {"loc": issue["loc"], "type": issue["type"], "msg": field["message"]}
        for issue, field in zip(issues, fields)
    ]
    return error_response(422, detail, "validation_failed", "Check the highlighted fields.", fields)


async def handle_http_error(_request: Request, exc: HTTPException):
    if isinstance(exc, ApiError):
        fields = [field_issue(exc.field, exc.code, exc.message)] if exc.field else []
        return error_response(exc.status_code, exc.detail, exc.code, exc.message, fields, headers=exc.headers)
    code = STATUS_CODES.get(exc.status_code, "request_failed")
    try:
        message = HTTPStatus(exc.status_code).phrase
    except ValueError:
        message = "Request failed"
    if exc.status_code < 500 and isinstance(exc.detail, str):
        message = exc.detail
    return error_response(exc.status_code, message, code, message, headers=exc.headers)


async def handle_server_error(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception as failure:
        reference = uuid4().hex
        route = request.scope.get("route")
        route_template = getattr(route, "path", "<unmatched>")
        # Log only a known route template, exception class and generated correlation ID.
        logger.error("store_failure reference=%s route=%s exception=%s",
                     reference, route_template, type(failure).__name__)
        if isinstance(failure, SQLAlchemyError):
            message = "The local store database could not complete the operation. Please try again."
            return error_response(503, message, "database_unavailable", message, reference=reference)
        message = "The store system could not complete the operation. Please try again."
        return error_response(500, message, "server_failure", message, reference=reference)
