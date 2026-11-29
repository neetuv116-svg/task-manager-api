
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import exception_handler


def error_response(code, message, details=None, status=status.HTTP_400_BAD_REQUEST):
    """Build a Response in the standard error shape."""
    return Response(
        {
            "error": {
                "code": str(code),
                "message": str(message),
                "details": details or [],
            }
        },
        status=status,
    )


def serializer_errors_to_details(errors, prefix=""):
    """Turn serializer.errors (nested dicts/lists) into a flat details list.

    {"title": ["must not be empty"]}  ->  [{"field": "title", "issue": "must not be empty"}]
    """
    details = []
    if isinstance(errors, dict):
        for field, value in errors.items():
            name = f"{prefix}.{field}" if prefix else str(field)
            details.extend(serializer_errors_to_details(value, name))
    elif isinstance(errors, (list, tuple)):
        if all(not isinstance(item, (dict, list, tuple)) for item in errors):
            for item in errors:
                details.append({"field": prefix or "non_field_errors", "issue": str(item)})
        else:
            for index, item in enumerate(errors):
                details.extend(serializer_errors_to_details(item, f"{prefix}[{index}]"))
    else:
        details.append({"field": prefix or "non_field_errors", "issue": str(errors)})
    return details


_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    406: "NOT_ACCEPTABLE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    429: "THROTTLED",
}


def api_exception_handler(exc, context):

    response = exception_handler(exc, context)
    if response is None:
        return None  # real server error -> let Django show/log it

    if isinstance(exc, exceptions.ValidationError):
        code, message = "VALIDATION_ERROR", "Validation failed"
        details = serializer_errors_to_details(exc.detail)
    elif isinstance(exc, exceptions.ParseError):
        code, message = "INVALID_JSON", "Request body is not valid JSON"
        details = [{"field": "body", "issue": str(exc.detail)}]
    else:
        code = _STATUS_CODES.get(response.status_code, "ERROR")
        detail = getattr(exc, "detail", str(exc))
        message = detail if isinstance(detail, str) else "Request failed"
        details = [] if isinstance(detail, str) else serializer_errors_to_details(detail)

    response.data = {"error": {"code": code, "message": str(message), "details": details}}
    return response
