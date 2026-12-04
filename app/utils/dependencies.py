"""FastAPI dependencies for authentication and role-based access control."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import User, UserRole
from app.utils.exceptions import InvalidAccessTokenError, NotAuthenticatedError, PermissionDeniedError
from app.utils.security import decode_access_token

# auto_error=False lets us return our own consistent JSON 401 instead of FastAPI's default.
# Using this scheme is what makes Swagger show the "Authorize" button.
bearer_scheme = HTTPBearer(
    scheme_name="BearerAuth",
    bearerFormat="JWT",
    description="Paste the access_token returned by POST /api/v1/auth/login.",
    auto_error=False,
)


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> User:
    """Return the active user identified by the bearer token.

    The user's role and active flag are read from the database on every request,
    never from the token, so role changes and deactivation apply immediately.
    """
    if credentials is None or not credentials.credentials:
        raise NotAuthenticatedError()
    claims = decode_access_token(credentials.credentials, settings)
    user = db.get(User, claims.user_id)
    if user is None or not user.is_active:
        raise InvalidAccessTokenError()  # same answer as a bad token: no account hints
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_roles(*roles: UserRole | str) -> Callable[[User], User]:
    """Build a dependency that only lets users with one of ``roles`` through.

    Example::

        @router.post("/tours", dependencies=[Depends(require_roles("agent", "admin"))])
    """
    if not roles:
        raise ValueError("require_roles needs at least one role")
    allowed = frozenset(UserRole(role).value for role in roles)  # ValueError for unknown roles

    def check_role(user: Annotated[User, Depends(get_current_user)]) -> User:
        if user.role not in allowed:
            raise PermissionDeniedError()
        return user

    return check_role


# Ready-made dependencies matching the planned access rules.
require_any_role = require_roles(UserRole.CUSTOMER, UserRole.AGENT, UserRole.ADMIN)
require_staff = require_roles(UserRole.AGENT, UserRole.ADMIN)
require_admin = require_roles(UserRole.ADMIN)
