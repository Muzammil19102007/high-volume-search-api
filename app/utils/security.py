"""Security helpers: passwords, email normalization and JWT access tokens.

Nothing here touches the database.
"""

from __future__ import annotations

import functools
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.config import Settings
from app.utils.exceptions import (
    InvalidAccessTokenError,
    ServerConfigurationError,
    TokenExpiredError,
)

# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------

# Argon2id with the library's default cost settings.
_password_hasher = PasswordHash((Argon2Hasher(),))


def hash_password(password: str) -> str:
    """Hash a password with Argon2id. A new random salt is used every time."""
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Return True only if ``password`` matches ``password_hash``.

    A malformed or unknown hash format counts as "no match" instead of an error.
    """
    try:
        return bool(_password_hasher.verify(password, password_hash))
    except Exception:  # noqa: BLE001 - any failure to verify means "not verified"
        return False


@functools.cache
def get_dummy_password_hash() -> str:
    """A valid Argon2id hash of a random throw-away password.

    Login verifies against this when the email does not exist, so unknown and
    known accounts cost about the same time.
    """
    return _password_hasher.hash(secrets.token_urlsafe(32))


# ---------------------------------------------------------------------------
# Email normalization and validation (no extra dependency)
# ---------------------------------------------------------------------------

EMAIL_MAX_LENGTH = 254
_EMAIL_LOCAL_PATTERN = re.compile(
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
)
_EMAIL_LABEL_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def normalize_email(email: str) -> str:
    """Trim surrounding whitespace and lowercase (matches the users table check)."""
    return email.strip().lower()


def is_valid_email(email: str) -> bool:
    """Practical email format check for an already normalized address.

    Accepts ASCII addresses with a dotted domain. It does not check that the
    mailbox exists. Internationalized (non-ASCII) addresses are rejected.
    """
    if not 3 <= len(email) <= EMAIL_MAX_LENGTH or email.count("@") != 1:
        return False
    local, domain = email.split("@")
    if not local or len(local) > 64 or not _EMAIL_LOCAL_PATTERN.fullmatch(local):
        return False
    labels = domain.split(".")
    if len(domain) > 253 or len(labels) < 2:
        return False
    if not all(_EMAIL_LABEL_PATTERN.fullmatch(label) for label in labels):
        return False
    return not labels[-1].isdigit()  # "user@192.168.0.1" style domains are rejected


# ---------------------------------------------------------------------------
# JWT access tokens (HS256 only)
# ---------------------------------------------------------------------------

JWT_ALGORITHM = "HS256"
TOKEN_TYPE_ACCESS = "access"
REQUIRED_CLAIMS = ("sub", "iat", "exp", "iss", "aud", "jti", "token_type")
MAX_TOKEN_LENGTH = 4096  # reject absurdly large tokens before parsing
CLOCK_SKEW_LEEWAY_SECONDS = 5
_USER_ID_PATTERN = re.compile(r"[1-9][0-9]{0,18}")
_MAX_BIGINT = 2**63 - 1


@dataclass(frozen=True)
class TokenClaims:
    """The validated, typed content of an access token."""

    user_id: int
    jti: str
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class IssuedToken:
    token: str
    expires_in: int  # seconds
    claims: TokenClaims


def require_jwt_secret(settings: Settings) -> str:
    """Return the JWT secret, or raise if it is missing, a placeholder or too weak."""
    problem = settings.jwt_secret_problem()
    if problem is not None or settings.jwt_secret_key is None:
        raise ServerConfigurationError(problem or "JWT_SECRET_KEY is not set.")
    return settings.jwt_secret_key.get_secret_value()


def create_access_token(user_id: int, settings: Settings, *, now: datetime | None = None) -> IssuedToken:
    """Create a signed access token containing only non-confidential claims."""
    secret = require_jwt_secret(settings)
    issued_at = (now or datetime.now(UTC)).replace(microsecond=0)
    lifetime = timedelta(minutes=settings.jwt_access_token_expire_minutes)
    expires_at = issued_at + lifetime
    jti = secrets.token_urlsafe(16)
    payload = {
        "sub": str(user_id),
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "jti": jti,
        "token_type": TOKEN_TYPE_ACCESS,
    }
    token = jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)
    claims = TokenClaims(user_id=user_id, jti=jti, issued_at=issued_at, expires_at=expires_at)
    return IssuedToken(token=token, expires_in=int(lifetime.total_seconds()), claims=claims)


def decode_access_token(token: str, settings: Settings) -> TokenClaims:
    """Validate a token completely and return its claims.

    Raises TokenExpiredError for an expired token and InvalidAccessTokenError
    for everything else that is wrong with it.
    """
    if not token or len(token) > MAX_TOKEN_LENGTH:
        raise InvalidAccessTokenError()
    secret = require_jwt_secret(settings)
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[JWT_ALGORITHM],  # explicit allow-list: "none", HS512, RS256... are rejected
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            leeway=CLOCK_SKEW_LEEWAY_SECONDS,
            options={"require": list(REQUIRED_CLAIMS), "verify_iat": False, "verify_exp": False},
        )
    except jwt.ExpiredSignatureError:
        raise TokenExpiredError() from None
    except (jwt.InvalidTokenError, TypeError, ValueError, OverflowError, OSError):
        raise InvalidAccessTokenError() from None

    # Validate signed timestamps before converting or comparing them. bool is not an integer claim.
    iat, exp = payload["iat"], payload["exp"]
    if any(type(value) is not int or not 0 <= value <= 253402300799 for value in (iat, exp)):
        raise InvalidAccessTokenError()
    if exp <= iat:
        raise InvalidAccessTokenError()
    now = datetime.now(UTC).timestamp()
    if iat > now + CLOCK_SKEW_LEEWAY_SECONDS:
        raise InvalidAccessTokenError()
    if exp <= now - CLOCK_SKEW_LEEWAY_SECONDS:
        raise TokenExpiredError()
    try:
        issued_at = datetime.fromtimestamp(iat, UTC)
        expires_at = datetime.fromtimestamp(exp, UTC)
    except (ValueError, OverflowError, OSError):
        raise InvalidAccessTokenError() from None

    if payload.get("token_type") != TOKEN_TYPE_ACCESS:
        raise InvalidAccessTokenError()
    subject = payload.get("sub")
    if not isinstance(subject, str) or not _USER_ID_PATTERN.fullmatch(subject) or int(subject) > _MAX_BIGINT:
        raise InvalidAccessTokenError()
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        raise InvalidAccessTokenError()
    return TokenClaims(
        user_id=int(subject),
        jti=jti,
        issued_at=issued_at,
        expires_at=expires_at,
    )
