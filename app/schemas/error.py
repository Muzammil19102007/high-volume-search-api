"""Schemas that describe the standard error response in OpenAPI."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ValidationIssue(BaseModel):
    """One problem found in the request. The submitted value is never included."""

    field: str = Field(examples=["body.password"])
    message: str = Field(examples=["String should have at least 12 characters"])
    type: str = Field(examples=["string_too_short"])


class ErrorBody(BaseModel):
    code: str = Field(description="Stable machine-readable error code.", examples=["INVALID_CREDENTIALS"])
    message: str = Field(description="Human-readable explanation.", examples=["Invalid email or password."])
    details: list[ValidationIssue] | None = Field(
        default=None, description="Present only for validation errors (HTTP 422)."
    )


class ErrorResponse(BaseModel):
    """Every error returned by the API has this shape."""

    error: ErrorBody


_DESCRIPTIONS: dict[int, str] = {
    400: "Bad request.",
    401: "Missing, invalid or expired credentials.",
    403: "Authenticated, but not allowed to do this.",
    404: "Resource not found.",
    405: "Method not allowed.",
    409: "Conflict with existing data.",
    422: "Validation error: the request body or parameters are invalid.",
    500: "Unexpected server error.",
}


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """Build the ``responses=`` argument of a route for the given status codes."""
    return {code: {"model": ErrorResponse, "description": _DESCRIPTIONS[code]} for code in status_codes}
