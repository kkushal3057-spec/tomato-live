from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException


def error_response(code: str, message: str, status: int, details=None):
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
            }
        },
    )


async def validation_handler(_: Request, exc: RequestValidationError):
    details = []
    for error in exc.errors():
        location = error.get("loc", ())
        field_parts = [
            str(part)
            for part in location
            if part not in {"body", "query", "header", "path", "cookie"}
        ]
        details.append(
            {
                "field": ".".join(field_parts) or "request",
                "issue": error.get("msg", "Invalid value"),
                "type": error.get("type", "validation_error"),
            }
        )
    return error_response("VALIDATION_ERROR", "Invalid request", 422, details)


async def http_handler(_: Request, exc: StarletteHTTPException):
    code = {
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        409: "CONFLICT",
    }.get(exc.status_code, "HTTP_ERROR")
    detail = exc.detail
    if isinstance(detail, dict):
        message = str(detail.get("message", "Request failed"))
        details = detail.get("details", {})
    elif isinstance(detail, list):
        message = "Request failed"
        details = detail
    else:
        message = str(detail)
        details = {}
    return error_response(code, message, exc.status_code, details)
