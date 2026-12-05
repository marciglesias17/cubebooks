"""Domain errors mapped to RFC 7807-style HTTP responses."""

from fastapi import Request
from fastapi.responses import JSONResponse


class DomainError(Exception):
    status_code = 400
    title = "Bad request"

    def __init__(self, detail: str):
        self.detail = detail
        super().__init__(detail)


class NotFoundError(DomainError):
    status_code = 404
    title = "Not found"


class ConflictError(DomainError):
    status_code = 409
    title = "Conflict"


class PermissionDeniedError(DomainError):
    status_code = 403
    title = "Forbidden"


class InvalidStateError(DomainError):
    status_code = 422
    title = "Invalid state"


async def domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"type": "about:blank", "title": exc.title, "detail": exc.detail},
        media_type="application/problem+json",
    )
