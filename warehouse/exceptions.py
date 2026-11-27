"""Normalized API error formatting."""

from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler


class ConflictError(APIException):
    status_code = 409
    default_detail = "The requested operation conflicts with current warehouse state."
    default_code = "conflict"


def custom_exception_handler(exc, context) -> Response | None:
    response = exception_handler(exc, context)
    if response is None:
        return None

    if isinstance(exc, ValidationError) and isinstance(response.data, dict):
        field_errors = {}
        non_field = []
        for key, value in response.data.items():
            messages = [str(v) for v in value] if isinstance(value, list) else [str(value)]
            if key in {"non_field_errors", "detail"}:
                non_field.extend(messages)
            else:
                field_errors[key] = messages
        detail = (
            non_field[0]
            if non_field
            else next(iter(field_errors.values()))[0]
            if field_errors
            else "Invalid request data."
        )
        response.data = {
            "detail": detail,
            "code": "validation_error",
            "errors": field_errors,
        }
    elif isinstance(response.data, dict) and "detail" in response.data:
        response.data = {
            "detail": str(response.data["detail"]),
            "code": getattr(exc, "default_code", "error"),
            "errors": {},
        }

    return response
