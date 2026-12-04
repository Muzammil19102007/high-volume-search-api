"""Authentication endpoints: register, login and the current user's profile."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from app.schemas.error import error_responses
from app.services.auth_service import authenticate_user, register_user
from app.utils.dependencies import CurrentUser
from app.utils.security import create_access_token, require_jwt_secret

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])

_NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a customer account",
    description=(
        "Creates a **customer** account. The role cannot be chosen here; `role` and "
        "`is_active` are rejected as unexpected fields.\n\n"
        "A duplicate email returns **409**. This is duplicate *prevention*, not response "
        "*replay*: if the first response is lost, log in instead of registering again."
    ),
    responses=error_responses(409, 422, 500),
)
def register(payload: RegisterRequest, db: Annotated[Session, Depends(get_db)]) -> UserResponse:
    user = register_user(db, payload.email, payload.password)
    return UserResponse.model_validate(user)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Log in and receive an access token",
    description=(
        "Returns a short-lived signed JWT. Wrong password, unknown email and inactive "
        "account all give the same **401** response."
    ),
    responses=error_responses(401, 422, 500),
)
def login(
    payload: LoginRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    require_jwt_secret(settings)  # fail before doing password work if the server is misconfigured
    user = authenticate_user(db, payload.email, payload.password)
    issued = create_access_token(user.id, settings)
    response.headers.update(_NO_STORE_HEADERS)  # tokens must never be cached
    return TokenResponse(access_token=issued.token, token_type="bearer", expires_in=issued.expires_in)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get the current user",
    description="Requires `Authorization: Bearer <access_token>`.",
    responses=error_responses(401, 500),
)
def read_current_user(current_user: CurrentUser, response: Response) -> UserResponse:
    response.headers.update(_NO_STORE_HEADERS)
    return UserResponse.model_validate(current_user)
