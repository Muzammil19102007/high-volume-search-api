"""Application errors and the handlers that turn every failure into one JSON shape.

Every error response looks like::

    {"error": {"code": "INVALID_CREDENTIALS", "message": "Invalid email or password."}}

Validation errors add a sanitized ``details`` list. Responses never contain the
request input, SQL text, credentials or stack traces.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

MAX_VALIDATION_DETAILS = 20
MAX_DETAIL_MESSAGE_LENGTH = 200


# ---------------------------------------------------------------------------
# Application errors (raise these from services and dependencies)
# ---------------------------------------------------------------------------

class AppError(Exception):
    """Base class: a failure with a stable code and a safe, human-readable message."""

    status_code: int = 500
    code: str = "INTERNAL_SERVER_ERROR"
    message: str = "An unexpected error occurred."

    def __init__(self, message: str | None = None, *, headers: Mapping[str, str] | None = None) -> None:
        self.message = message or type(self).message
        self.headers = dict(headers) if headers else None
        super().__init__(self.message)


class InvalidCredentialsError(AppError):
    status_code = 401
    code = "INVALID_CREDENTIALS"
    message = "Invalid email or password."


class NotAuthenticatedError(AppError):
    """No usable bearer token was sent."""

    status_code = 401
    code = "NOT_AUTHENTICATED"
    message = "Authentication required."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message, headers={"WWW-Authenticate": "Bearer"})


class InvalidAccessTokenError(AppError):
    """The token is malformed, forged, for the wrong audience, or the user is gone."""

    status_code = 401
    code = "INVALID_TOKEN"
    message = "Invalid or expired access token."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message, headers={"WWW-Authenticate": "Bearer"})


class TokenExpiredError(InvalidAccessTokenError):
    code = "TOKEN_EXPIRED"
    message = "The access token has expired. Please log in again."


class PermissionDeniedError(AppError):
    status_code = 403
    code = "FORBIDDEN"
    message = "You do not have permission to perform this action."


class EmailAlreadyRegisteredError(AppError):
    status_code = 409
    code = "EMAIL_ALREADY_REGISTERED"
    message = "An account with this email already exists."


class InvalidIdempotencyKeyError(AppError):
    status_code = 400
    code = "INVALID_IDEMPOTENCY_KEY"
    message = "The idempotency key is invalid."


class IdempotencyConflictError(AppError):
    status_code = 409
    code = "IDEMPOTENCY_KEY_REUSED"
    message = "This idempotency key was already used with a different request."


class IdempotencyInProgressError(AppError):
    status_code = 409
    code = "IDEMPOTENCY_REQUEST_IN_PROGRESS"
    message = "A request with this idempotency key is still being processed. Retry shortly."


class ServerConfigurationError(AppError):
    """The server is misconfigured (for example, no usable JWT secret).

    ``log_detail`` is written to the server log only; the client sees a generic message.
    """

    status_code = 500
    code = "SERVER_MISCONFIGURED"
    message = "The server is not configured correctly. Please contact the administrator."

    def __init__(self, log_detail: str) -> None:
        self.log_detail = log_detail
        super().__init__()


# ---------------------------------------------------------------------------
# Response building
# ---------------------------------------------------------------------------

_HTTP_ERROR_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "NOT_AUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "VALIDATION_ERROR",
    429: "TOO_MANY_REQUESTS",
}

_HTTP_ERROR_MESSAGES: dict[int, str] = {
    401: "Authentication required.",
    403: "You do not have permission to perform this action.",
    404: "The requested resource was not found.",
    405: "This HTTP method is not allowed for this resource.",
    409: "The request conflicts with the current state of the resource.",
}


def error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: Sequence[Mapping[str, str]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Build the standard error response."""
    body: dict[str, Any] = {"code": code, "message": message}
    if details:
        body["details"] = list(details)
    return JSONResponse(status_code=status_code, content={"error": body}, headers=dict(headers or {}))


def sanitize_validation_errors(errors: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Keep only field, message and type. The submitted input and context are dropped.

    Dropping ``input`` matters: it can contain the password the user just typed.
    """
    details: list[dict[str, str]] = []
    for error in errors[:MAX_VALIDATION_DETAILS]:
        location = ".".join(str(part) for part in error.get("loc", ()))
        # Extra field names are attacker-controlled and may themselves contain secrets.
        if error.get("type") == "extra_forbidden":
            location = "body"
        message = str(error.get("msg", "Invalid value."))
        message = message.removeprefix("Value error, ")[:MAX_DETAIL_MESSAGE_LENGTH]
        details.append({"field": location, "message": message, "type": str(error.get("type", "invalid"))})
    return details


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    if isinstance(exc, ServerConfigurationError):
        logger.error("Server configuration problem: %s", exc.log_detail)
    return error_response(exc.status_code, exc.code, exc.message, headers=exc.headers)


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Handle framework errors (404 unknown route, 405 wrong method, ...).

    Headers set by the framework (for example ``Allow`` on 405) are preserved.
    The framework's own ``detail`` text is not echoed; we use fixed messages.
    """
    status = exc.status_code
    if status >= 500:
        return error_response(status, "INTERNAL_SERVER_ERROR", "An unexpected error occurred.", headers=exc.headers)
    code = _HTTP_ERROR_CODES.get(status, f"HTTP_{status}")
    message = _HTTP_ERROR_MESSAGES.get(status)
    if message is None:
        try:
            message = HTTPStatus(status).phrase + "."
        except ValueError:
            message = "The request could not be processed."
    return error_response(status, code, message, headers=exc.headers)


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(
        422,
        "VALIDATION_ERROR",
        "The request contains invalid data.",
        details=sanitize_validation_errors(exc.errors()),
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Last line of defence: log safely and return a generic 500.

    The exception MESSAGE is deliberately not logged, because database errors can
    contain SQL parameters (for example a password hash). Only the exception type
    and the code locations are logged.
    """
    logger.error("Unhandled %s", type(exc).__name__)
    return error_response(500, "INTERNAL_SERVER_ERROR", "An unexpected error occurred.")


def register_exception_handlers(app: FastAPI) -> None:
    """Attach all handlers to ``app``."""
    app.add_exception_handler(AppError, app_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_exception_handler)  # type: ignore[arg-type]
    # Catch endpoint exceptions inside Starlette's outer ServerErrorMiddleware,
    # which otherwise re-raises them to the ASGI server for logging.
    @app.middleware("http")
    async def safe_unhandled_errors(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception as exc:
            return await unhandled_exception_handler(request, exc)

