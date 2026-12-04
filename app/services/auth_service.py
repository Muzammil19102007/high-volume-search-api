"""Registration and login logic.

Transaction rule: ``register_user`` commits (or rolls back) its own transaction.
``authenticate_user`` only reads and writes nothing.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import User, UserRole
from app.utils.exceptions import EmailAlreadyRegisteredError, InvalidCredentialsError
from app.utils.security import (
    get_dummy_password_hash,
    hash_password,
    normalize_email,
    verify_password,
)

EMAIL_UNIQUE_CONSTRAINT = "uq_users_email"
_UNIQUE_VIOLATION_SQLSTATE = "23505"


def is_unique_violation(error: IntegrityError, constraint_name: str) -> bool:
    """True if ``error`` is a PostgreSQL unique violation of ``constraint_name``."""
    original = error.orig
    if getattr(original, "sqlstate", None) != _UNIQUE_VIOLATION_SQLSTATE:
        return False
    return getattr(getattr(original, "diag", None), "constraint_name", None) == constraint_name


def register_user(db: Session, email: str, password: str) -> User:
    """Create a customer account.

    * The role is always ``customer``; callers cannot choose it.
    * Duplicates are stopped by the database unique constraint, so two requests
      racing for the same email cannot both succeed (no check-then-insert race).
    * The password is hashed first, so a duplicate attempt costs the same time as
      a new registration.

    Raises EmailAlreadyRegisteredError for a duplicate email.
    """
    password_hash = hash_password(password)
    user = User(
        email=normalize_email(email),
        password_hash=password_hash,
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()  # the session is unusable until it is rolled back
        if is_unique_violation(error, EMAIL_UNIQUE_CONSTRAINT):
            raise EmailAlreadyRegisteredError() from None  # hide the raw database error
        raise
    db.refresh(user)  # load id and the server-generated timestamps
    return user


def authenticate_user(db: Session, email: str, password: str) -> User:
    """Return the active user for valid credentials.

    Every failure raises the same InvalidCredentialsError, and a password check
    always runs (against a dummy hash if the email is unknown) so the response
    does not reveal whether the account exists or is inactive.
    """
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None:
        verify_password(password, get_dummy_password_hash())
        raise InvalidCredentialsError()
    password_ok = verify_password(password, user.password_hash)
    if not password_ok or not user.is_active:
        raise InvalidCredentialsError()
    return user
