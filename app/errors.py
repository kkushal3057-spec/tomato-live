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
    details = [
        {"field": ".".join(map(str, error["loc"][1:])), "issue": error["msg"]}
        for error in exc.errors()
    ]
    return error_response("VALIDATION_ERROR", "Invalid request", 422, details)


async def http_handler(_: Request, exc: StarletteHTTPException):
    code = {
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        409: "CONFLICT",
    }.get(exc.status_code, "HTTP_ERROR")
    return error_response(code, str(exc.detail), exc.status_code)
