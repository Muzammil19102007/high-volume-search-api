"""Security tests.

* Unit tests (no database): passwords, JWT, secret configuration, error sanitization,
  OpenAPI security scheme.
* Integration tests (travel_search_test only): token + database behaviour and RBAC.

This file does not use ``from __future__ import annotations`` on purpose: the small
test application below defines routes at module level and FastAPI reads their annotations.
"""

import logging
import secrets
import string
import time

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import update

from app.config import Settings, get_settings
from app.database import get_db
from app.main import app as main_app
from app.models import User, UserRole
from app.utils import security
from app.utils.dependencies import require_admin, require_any_role, require_roles, require_staff
from app.utils.exceptions import (
    InvalidAccessTokenError,
    ServerConfigurationError,
    TokenExpiredError,
    register_exception_handlers,
    sanitize_validation_errors,
)
from app.utils.security import (
    REQUIRED_CLAIMS,
    create_access_token,
    decode_access_token,
    get_dummy_password_hash,
    hash_password,
    verify_password,
)

_DROP = object()


def _settings(**overrides) -> Settings:
    values = {"_env_file": None, "db_user": "unused", "db_password": "unused"}
    values.update(overrides)
    return Settings(**values)


def _claims(settings: Settings, **changes) -> dict:
    now = int(time.time())
    claims = {
        "sub": "1", "iat": now, "exp": now + 600, "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience, "jti": "token-id-1", "token_type": "access",
    }  # fmt: skip
    for name, value in changes.items():
        if value is _DROP:
            claims.pop(name)
        else:
            claims[name] = value
    return claims


def _encode(claims: dict, secret: str, algorithm: str = "HS256") -> str:
    return jwt.encode(claims, secret, algorithm=algorithm)


# ===========================================================================
# Passwords
# ===========================================================================

def test_passwords_are_hashed_with_argon2id() -> None:
    password = "A-very-long-test-password-1"
    hashed = hash_password(password)
    assert hashed.startswith("$argon2id$")
    assert password not in hashed
    assert verify_password(password, hashed) is True
    assert verify_password(password + "x", hashed) is False
    assert verify_password("", hashed) is False


def test_each_hash_uses_a_unique_salt() -> None:
    password = "Same-password-for-both-1"
    first, second = hash_password(password), hash_password(password)
    assert first != second
    assert verify_password(password, first) and verify_password(password, second)


@pytest.mark.parametrize("bad_hash", ["", "not-a-hash", "$argon2id$broken", "plaintext-password"])
def test_malformed_hashes_never_verify(bad_hash) -> None:
    assert verify_password("anything-at-all-123", bad_hash) is False


def test_dummy_hash_is_a_valid_argon2id_hash_that_matches_nothing_useful() -> None:
    dummy = get_dummy_password_hash()
    assert dummy.startswith("$argon2id$")
    assert get_dummy_password_hash() == dummy  # computed once
    assert verify_password("some-guess-1234567", dummy) is False


# ===========================================================================
# Secret and settings configuration
# ===========================================================================

def test_default_token_lifetime_is_30_minutes(monkeypatch) -> None:
    monkeypatch.delenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", raising=False)
    assert _settings().jwt_access_token_expire_minutes == 30


@pytest.mark.parametrize("minutes", [0, -1, 1441, 100000])
def test_token_lifetime_is_bounded(minutes) -> None:
    with pytest.raises(ValidationError):
        _settings(jwt_access_token_expire_minutes=minutes)


@pytest.mark.parametrize("minutes", [1, 30, 1440])
def test_valid_token_lifetimes_are_accepted(minutes) -> None:
    assert _settings(jwt_access_token_expire_minutes=minutes).jwt_access_token_expire_minutes == minutes


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_issuer_and_audience_are_rejected(blank) -> None:
    with pytest.raises(ValidationError):
        _settings(jwt_issuer=blank)
    with pytest.raises(ValidationError):
        _settings(jwt_audience=blank)


@pytest.mark.parametrize(
    "bad_secret",
    [
        None, "", "   ",
        "replace-with-a-generated-secret",  # the .env.example placeholder
        "change-me-" * 6, "your-secret-key-" * 4, "password" * 8,
        "short-but-random-Xk39",  # fewer than 43 characters
        (string.ascii_letters + string.digits)[:42],  # one character short of 256 bits
        "ab" * 30,  # long, but almost no variety
    ],
)  # fmt: skip
def test_missing_placeholder_or_weak_jwt_secrets_are_rejected(bad_secret) -> None:
    settings = _settings(jwt_secret_key=bad_secret)
    assert settings.jwt_secret_problem() is not None
    with pytest.raises(ServerConfigurationError) as error:
        create_access_token(1, settings)
    assert error.value.status_code == 500
    assert "JWT_SECRET_KEY" in error.value.log_detail
    if bad_secret and bad_secret.strip():
        assert bad_secret not in error.value.log_detail  # the secret is never echoed
        assert bad_secret not in error.value.message
    with pytest.raises(ServerConfigurationError):
        decode_access_token("a.b.c", settings)


def test_a_generated_secret_is_accepted() -> None:
    assert _settings(jwt_secret_key=secrets.token_urlsafe(32)).jwt_secret_problem() is None
    assert _settings(jwt_secret_key=secrets.token_urlsafe(48)).jwt_secret_problem() is None


# ===========================================================================
# JWT generation and validation
# ===========================================================================

@pytest.fixture
def jwt_settings(test_settings) -> Settings:
    return test_settings


def test_token_round_trip_and_claims(jwt_settings, jwt_secret) -> None:
    issued = create_access_token(42, jwt_settings)
    claims = decode_access_token(issued.token, jwt_settings)
    assert claims.user_id == 42
    assert issued.expires_in == 30 * 60 and claims.jti == issued.claims.jti

    raw = jwt.decode(issued.token, options={"verify_signature": False})
    assert set(raw) == set(REQUIRED_CLAIMS)  # exactly the required claims, nothing confidential
    assert raw["sub"] == "42" and isinstance(raw["sub"], str)
    assert raw["token_type"] == "access"
    assert raw["iss"] == jwt_settings.jwt_issuer and raw["aud"] == jwt_settings.jwt_audience
    assert raw["exp"] - raw["iat"] == 30 * 60
    assert jwt.get_unverified_header(issued.token)["alg"] == "HS256"
    for forbidden in ("password", "hash", "email", "role"):
        assert not any(forbidden in name for name in raw)


def test_every_token_has_a_unique_jti(jwt_settings) -> None:
    jtis = {create_access_token(1, jwt_settings).claims.jti for _ in range(50)}
    assert len(jtis) == 50


def test_expired_token_is_rejected(jwt_settings, jwt_secret) -> None:
    now = int(time.time())
    token = _encode(_claims(jwt_settings, iat=now - 7200, exp=now - 3600), jwt_secret)
    with pytest.raises(TokenExpiredError):
        decode_access_token(token, jwt_settings)


def test_token_signed_with_another_secret_is_rejected(jwt_settings) -> None:
    token = _encode(_claims(jwt_settings), secrets.token_urlsafe(48))
    with pytest.raises(InvalidAccessTokenError) as error:
        decode_access_token(token, jwt_settings)
    assert not isinstance(error.value, TokenExpiredError)


def test_tampered_payload_is_rejected(jwt_settings, jwt_secret) -> None:
    import base64
    import json

    token = _encode(_claims(jwt_settings, sub="1"), jwt_secret)
    header, payload, signature = token.split(".")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    data["sub"] = "2"
    forged = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(f"{header}.{forged}.{signature}", jwt_settings)


@pytest.mark.parametrize("algorithm", ["HS512", "HS384", "none"])
def test_unsupported_algorithms_are_rejected(jwt_settings, jwt_secret, algorithm) -> None:
    key = "" if algorithm == "none" else jwt_secret
    token = _encode(_claims(jwt_settings), key, algorithm)
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, jwt_settings)


@pytest.mark.parametrize("claim", REQUIRED_CLAIMS)
def test_each_missing_required_claim_is_rejected(jwt_settings, jwt_secret, claim) -> None:
    token = _encode(_claims(jwt_settings, **{claim: _DROP}), jwt_secret)
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, jwt_settings)


def test_wrong_issuer_and_audience_are_rejected(jwt_settings, jwt_secret) -> None:
    for changes in ({"iss": "someone-else"}, {"aud": "another-service"}):
        with pytest.raises(InvalidAccessTokenError):
            decode_access_token(_encode(_claims(jwt_settings, **changes), jwt_secret), jwt_settings)


@pytest.mark.parametrize("token_type", ["refresh", "ACCESS", "", "id"])
def test_wrong_token_type_is_rejected(jwt_settings, jwt_secret, token_type) -> None:
    token = _encode(_claims(jwt_settings, token_type=token_type), jwt_secret)
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, jwt_settings)


@pytest.mark.parametrize("subject", ["abc", "0", "-1", "01", "1.5", "", " 1", "1 ", "9" * 20, "1e3", "٣"])
def test_invalid_subjects_are_rejected(jwt_settings, jwt_secret, subject) -> None:
    token = _encode(_claims(jwt_settings, sub=subject), jwt_secret)
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, jwt_settings)


def test_token_issued_in_the_future_is_rejected(jwt_settings, jwt_secret) -> None:
    now = int(time.time())
    token = _encode(_claims(jwt_settings, iat=now + 3600, exp=now + 7200), jwt_secret)
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, jwt_settings)


@pytest.mark.parametrize("token", ["", "abc", "a.b", "a.b.c", "a.b.c.d", "....", "x" * 5000])
def test_malformed_tokens_are_rejected(jwt_settings, token) -> None:
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, jwt_settings)


def test_unsafe_token_creation_input_is_not_possible_without_a_secret() -> None:
    with pytest.raises(ServerConfigurationError):
        create_access_token(1, _settings())


# ===========================================================================
# Error responses never leak secrets
# ===========================================================================

error_app = FastAPI()
register_exception_handlers(error_app)


# The sensitive text lives in a constant so that the traceback's SOURCE LINE does not contain it;
# the test then proves the runtime exception MESSAGE is not logged or returned.
_LEAKY_MESSAGE = "SELECT * FROM users WHERE password_hash='$argon2id$leaky' -- hunter2-secret"


@error_app.get("/boom")
def boom():
    raise RuntimeError(_LEAKY_MESSAGE)


def test_unexpected_errors_return_a_generic_500_and_do_not_log_the_message(caplog) -> None:
    caplog.set_level(logging.ERROR)
    with TestClient(error_app, raise_server_exceptions=False) as client:
        response = client.get("/boom")
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL_SERVER_ERROR", "message": "An unexpected error occurred."}
    }
    for leaked in ("SELECT", "hunter2", "argon2", "Traceback", "RuntimeError", "password_hash"):
        assert leaked not in response.text
    assert "hunter2-secret" not in caplog.text and "SELECT" not in caplog.text  # message is not logged either
    assert "RuntimeError" in caplog.text  # the type and locations are, for debugging


def test_validation_error_sanitizer_drops_input_and_context() -> None:
    errors = [
        {"type": "string_too_short", "loc": ("body", "password"), "msg": "String should have at least 12 characters",
         "input": "my-secret-pw", "ctx": {"min_length": 12}},
        {"type": "value_error", "loc": ("body", "email"), "msg": "Value error, Enter a valid email address.",
         "input": "bad", "ctx": {"error": ValueError("x")}},
    ]  # fmt: skip
    cleaned = sanitize_validation_errors(errors)
    assert cleaned[0] == {"field": "body.password", "message": "String should have at least 12 characters",
                          "type": "string_too_short"}  # fmt: skip
    assert cleaned[1]["message"] == "Enter a valid email address."
    assert "my-secret-pw" not in str(cleaned)
    assert len(sanitize_validation_errors(errors * 30)) == 20


def test_invalid_token_response_does_not_echo_the_token(auth_client) -> None:
    token = "eyJ" + "a" * 40 + ".bbbbbbbbbbbbbbbb.cccccccccccccccc"
    response = auth_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert token not in response.text


def test_login_with_unusable_jwt_secret_returns_a_generic_500(auth_client, create_user) -> None:
    user = create_user()
    main_app.dependency_overrides[get_settings] = lambda: _settings(jwt_secret_key="replace-me")
    response = auth_client.post("/api/v1/auth/login", json={"email": user.email, "password": "whatever-123456"})
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "SERVER_MISCONFIGURED"
    assert "JWT_SECRET_KEY" not in response.text and "replace-me" not in response.text


# ===========================================================================
# Swagger / OpenAPI
# ===========================================================================

def test_openapi_declares_bearer_security_for_protected_endpoints_only() -> None:
    schema = main_app.openapi()
    scheme = schema["components"]["securitySchemes"]["BearerAuth"]
    assert scheme["type"] == "http" and scheme["scheme"] == "bearer"

    me = schema["paths"]["/api/v1/auth/me"]["get"]
    assert {"BearerAuth": []} in me["security"]
    assert "security" not in schema["paths"]["/api/v1/auth/login"]["post"]
    assert "security" not in schema["paths"]["/api/v1/auth/register"]["post"]
    health = schema["paths"].get("/health")
    if health is not None:  # the health endpoint must stay public
        assert "security" not in health["get"]


def test_openapi_documents_the_standard_error_schema() -> None:
    schema = main_app.openapi()
    assert "ErrorResponse" in schema["components"]["schemas"]
    expected = {
        ("/api/v1/auth/register", "post"): {"409", "422", "500"},
        ("/api/v1/auth/login", "post"): {"401", "422", "500"},
        ("/api/v1/auth/me", "get"): {"401", "500"},
    }
    for (path, method), codes in expected.items():
        responses = schema["paths"][path][method]["responses"]
        for code in codes:
            ref = responses[code]["content"]["application/json"]["schema"]["$ref"]
            assert ref.endswith("/ErrorResponse"), (path, code)


# ===========================================================================
# Role-based access control (test-only application; no production endpoints)
# ===========================================================================

rbac_app = FastAPI()
register_exception_handlers(rbac_app)


@rbac_app.get("/any")
def any_role(user=Depends(require_any_role)):
    return {"id": user.id, "role": user.role}


@rbac_app.get("/staff")
def staff_only(user=Depends(require_staff)):
    return {"id": user.id, "role": user.role}


@rbac_app.get("/admin")
def admin_only(user=Depends(require_admin)):
    return {"id": user.id, "role": user.role}


@pytest.fixture
def rbac_client(clean_test_data, session_factory, test_settings):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    rbac_app.dependency_overrides[get_db] = override_get_db
    rbac_app.dependency_overrides[get_settings] = lambda: test_settings
    try:
        with TestClient(rbac_app) as client:
            yield client
    finally:
        rbac_app.dependency_overrides.clear()


def _auth(user, settings) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id, settings).token}"}


def _set_user(session_factory, user_id: int, **values) -> None:
    with session_factory() as session:
        session.execute(update(User).where(User.id == user_id).values(**values))
        session.commit()


@pytest.mark.parametrize(
    ("role", "any_status", "staff_status", "admin_status"),
    [("customer", 200, 403, 403), ("agent", 200, 200, 403), ("admin", 200, 200, 200)],
)
def test_role_permission_matrix(rbac_client, create_user, test_settings, role, any_status, staff_status, admin_status):
    headers = _auth(create_user(role=role), test_settings)
    assert rbac_client.get("/any", headers=headers).status_code == any_status
    assert rbac_client.get("/staff", headers=headers).status_code == staff_status
    assert rbac_client.get("/admin", headers=headers).status_code == admin_status


def test_forbidden_response_format(rbac_client, create_user, test_settings) -> None:
    response = rbac_client.get("/admin", headers=_auth(create_user(role="customer"), test_settings))
    assert response.status_code == 403
    assert response.json() == {
        "error": {"code": "FORBIDDEN", "message": "You do not have permission to perform this action."}
    }


def test_missing_token_is_401_with_www_authenticate(rbac_client) -> None:
    for path in ("/any", "/staff", "/admin"):
        response = rbac_client.get(path)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


def test_role_changes_apply_immediately(rbac_client, create_user, session_factory, test_settings) -> None:
    user = create_user(role="customer")
    headers = _auth(user, test_settings)  # one token, reused throughout
    assert rbac_client.get("/staff", headers=headers).status_code == 403

    _set_user(session_factory, user.id, role="agent")
    assert rbac_client.get("/staff", headers=headers).status_code == 200
    assert rbac_client.get("/admin", headers=headers).status_code == 403

    _set_user(session_factory, user.id, role="admin")
    assert rbac_client.get("/admin", headers=headers).status_code == 200

    _set_user(session_factory, user.id, role="customer")  # demotion takes effect at once
    assert rbac_client.get("/staff", headers=headers).status_code == 403


def test_role_claims_inside_a_token_are_ignored(rbac_client, create_user, test_settings, jwt_secret) -> None:
    user = create_user(role="customer")
    token = _encode(_claims(test_settings, sub=str(user.id), role="admin", roles=["admin"]), jwt_secret)
    response = rbac_client.get("/admin", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_token_for_a_deleted_user_is_rejected(rbac_client, create_user, session_factory, test_settings) -> None:
    user = create_user()
    headers = _auth(user, test_settings)
    assert rbac_client.get("/any", headers=headers).status_code == 200
    with session_factory() as session:
        session.delete(session.get(User, user.id))
        session.commit()
    response = rbac_client.get("/any", headers=headers)
    assert response.status_code == 401 and response.json()["error"]["code"] == "INVALID_TOKEN"


def test_token_for_an_inactive_user_is_rejected(rbac_client, create_user, session_factory, test_settings) -> None:
    active = create_user()
    headers = _auth(active, test_settings)
    assert rbac_client.get("/any", headers=headers).status_code == 200
    _set_user(session_factory, active.id, is_active=False)  # deactivation applies immediately
    assert rbac_client.get("/any", headers=headers).status_code == 401

    already_inactive = create_user(is_active=False)
    assert rbac_client.get("/any", headers=_auth(already_inactive, test_settings)).status_code == 401


def test_token_for_a_user_id_that_never_existed_is_rejected(rbac_client, test_settings) -> None:
    token = create_access_token(9_000_000_000_000, test_settings).token
    assert rbac_client.get("/any", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_require_roles_validates_its_arguments() -> None:
    with pytest.raises(ValueError):
        require_roles()
    with pytest.raises(ValueError):
        require_roles("superuser")
    assert callable(require_roles(UserRole.ADMIN))
    assert callable(require_roles("agent", UserRole.ADMIN))


def test_security_module_exposes_no_algorithm_other_than_hs256() -> None:
    assert security.JWT_ALGORITHM == "HS256"


@pytest.mark.parametrize("claim", ["iat", "exp"])
@pytest.mark.parametrize("value", [True, False, None, "123", 1.5, float("nan"), float("inf"), -1, 10**100, [], {}])
def test_malformed_timestamp_claim_is_rejected(jwt_settings, jwt_secret, claim, value):
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(_encode(_claims(jwt_settings, **{claim: value}), jwt_secret), jwt_settings)


@pytest.mark.parametrize("email", ["a..b@example.com", ".a@example.com", "a.@example.com", "a@-example.com", "a@example-.com", "a@example..com", "a@" + "x"*64 + ".com", "x"*65 + "@example.com"])
def test_invalid_email_boundaries(email):
    assert not security.is_valid_email(email)


def test_valid_email_boundaries():
    assert security.is_valid_email("x"*64 + "@" + "y"*63 + ".com")


def test_unhandled_exception_does_not_escape_to_server():
    with TestClient(error_app) as client:
        assert client.get("/boom").status_code == 500
