"""Authentication endpoint tests (PostgreSQL integration, travel_search_test only)."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from app.models import IdempotencyKey, User
from app.services import auth_service
from app.services.auth_service import register_user
from app.utils.exceptions import EmailAlreadyRegisteredError
from app.utils.security import create_access_token
from tests.conftest import TEST_EMAIL_DOMAIN, TEST_PASSWORD, unique_email

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"


def _register(client, email=None, password=TEST_PASSWORD, **extra):
    return client.post(REGISTER, json={"email": email or unique_email(), "password": password, **extra})


def _count_users(session_factory, email: str | None = None) -> int:
    with session_factory() as session:
        stmt = select(func.count()).select_from(User)
        stmt = stmt.where(User.email == email) if email else stmt.where(User.email.like(f"%@{TEST_EMAIL_DOMAIN}"))
        return session.scalar(stmt)


def _count_idempotency_keys(session_factory) -> int:
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(IdempotencyKey))


def _login(client, email, password=TEST_PASSWORD):
    return client.post(LOGIN, json={"email": email, "password": password})


# --------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------

def test_successful_registration(auth_client, session_factory) -> None:
    email = unique_email()
    response = _register(auth_client, email)
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "email", "role", "is_active", "created_at"}
    assert body["email"] == email and body["role"] == "customer" and body["is_active"] is True
    assert "password" not in response.text and "argon2" not in response.text

    with session_factory() as session:
        stored = session.scalar(select(User).where(User.email == email))
    assert stored.password_hash.startswith("$argon2id$")
    assert TEST_PASSWORD not in stored.password_hash
    assert stored.role == "customer"


def test_email_is_trimmed_and_lowercased(auth_client, session_factory) -> None:
    unique = unique_email()
    messy = f"   {unique.upper()}  "
    response = _register(auth_client, messy)
    assert response.status_code == 201
    assert response.json()["email"] == unique
    assert _count_users(session_factory, unique) == 1


def test_duplicate_registration_returns_409_without_second_account(auth_client, session_factory) -> None:
    email = unique_email()
    assert _register(auth_client, email).status_code == 201
    for attempt in (email, email.upper(), f"  {email}  "):
        response = _register(auth_client, attempt)
        assert response.status_code == 409
        assert response.json() == {
            "error": {"code": "EMAIL_ALREADY_REGISTERED", "message": "An account with this email already exists."}
        }
    assert _count_users(session_factory, email) == 1


def test_concurrent_registration_creates_exactly_one_account(session_factory, clean_test_data) -> None:
    email = unique_email()
    barrier = threading.Barrier(6)

    def attempt() -> str:
        barrier.wait(timeout=30)
        with session_factory() as db:
            try:
                register_user(db, email, "Concurrent-Password-1")
                return "created"
            except EmailAlreadyRegisteredError:
                return "duplicate"

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(attempt) for _ in range(6)]
        results = [future.result(timeout=120) for future in futures]

    assert results.count("created") == 1
    assert results.count("duplicate") == 5
    assert _count_users(session_factory, email) == 1


@pytest.mark.parametrize(
    "bad_email",
    [
        "not-an-email", "missing-at.example.com", "two@@example.com", "a@b", "@example.com",
        "user@", "user@-bad.example.com", "user@exa mple.com", "us er@example.com",
        "user..dots@example.com", ".leading@example.com", "user@example..com", "user@192.168.0.1",
        "ünïcode@example.com", "a" * 250 + "@example.com", "",
    ],
)  # fmt: skip
def test_invalid_email_is_rejected(auth_client, session_factory, bad_email) -> None:
    response = auth_client.post(REGISTER, json={"email": bad_email, "password": TEST_PASSWORD})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _count_users(session_factory) == 0


@pytest.mark.parametrize("length", [0, 1, 11])
def test_short_password_is_rejected(auth_client, session_factory, length) -> None:
    response = _register(auth_client, password="x" * length)
    assert response.status_code == 422
    assert _count_users(session_factory) == 0


def test_excessively_long_password_is_rejected_before_hashing(auth_client, session_factory, monkeypatch) -> None:
    def fail_if_called(_password):
        raise AssertionError("an oversized password must never reach the hasher")

    monkeypatch.setattr(auth_service, "hash_password", fail_if_called)
    response = _register(auth_client, password="x" * 129)
    assert response.status_code == 422
    assert _count_users(session_factory) == 0


def test_password_length_boundaries_are_accepted(auth_client) -> None:
    assert _register(auth_client, password="p" * 12).status_code == 201
    assert _register(auth_client, password="p" * 128).status_code == 201


def test_password_is_not_trimmed_or_changed(auth_client) -> None:
    email = unique_email()
    spaced = "  spaced passphrase 1  "
    assert _register(auth_client, email, spaced).status_code == 201
    assert _login(auth_client, email, spaced).status_code == 200
    assert _login(auth_client, email, spaced.strip()).status_code == 401
    assert _login(auth_client, email, spaced.upper()).status_code == 401


@pytest.mark.parametrize("extra", [{"role": "admin"}, {"is_active": False}, {"id": 5}, {"password_hash": "x"}])
def test_unexpected_fields_are_rejected(auth_client, session_factory, extra) -> None:
    response = _register(auth_client, **extra)
    assert response.status_code == 422
    issues = response.json()["error"]["details"]
    assert any(issue["type"] == "extra_forbidden" for issue in issues)
    assert _count_users(session_factory) == 0


def test_public_registration_always_creates_a_customer(auth_client) -> None:
    assert _register(auth_client).json()["role"] == "customer"


# --------------------------------------------------------------------------
# Login
# --------------------------------------------------------------------------

def test_successful_login_returns_a_working_token(auth_client, session_factory, test_settings) -> None:
    email = unique_email()
    _register(auth_client, email)
    users_before = _count_users(session_factory)
    keys_before = _count_idempotency_keys(session_factory)

    response = _login(auth_client, email)
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == test_settings.jwt_access_token_expire_minutes * 60
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"

    profile = auth_client.get(ME, headers={"Authorization": f"Bearer {body['access_token']}"})
    assert profile.status_code == 200 and profile.json()["email"] == email

    assert _count_users(session_factory) == users_before  # login creates nothing
    assert _count_idempotency_keys(session_factory) == keys_before


def test_login_normalizes_email(auth_client) -> None:
    email = unique_email()
    _register(auth_client, email)
    assert _login(auth_client, f"  {email.upper()} ").status_code == 200


def test_login_failures_are_indistinguishable(auth_client, create_user) -> None:
    email = unique_email()
    _register(auth_client, email)
    inactive = create_user(is_active=False)

    wrong_password = _login(auth_client, email, "Wrong-Password-123")
    unknown_email = _login(auth_client, unique_email(), "Wrong-Password-123")
    inactive_user = _login(auth_client, inactive.email, TEST_PASSWORD)  # correct password, inactive account

    for response in (wrong_password, unknown_email, inactive_user):
        assert response.status_code == 401
        assert response.json() == {"error": {"code": "INVALID_CREDENTIALS", "message": "Invalid email or password."}}


def test_unknown_email_still_runs_a_password_verification(auth_client, monkeypatch) -> None:
    calls: list[str] = []
    real_verify = auth_service.verify_password

    def spy(password, password_hash):
        calls.append(password_hash)
        return real_verify(password, password_hash)

    monkeypatch.setattr(auth_service, "verify_password", spy)
    assert _login(auth_client, unique_email(), "Some-Password-123").status_code == 401
    assert len(calls) == 1 and calls[0].startswith("$argon2id$")  # verified against the dummy hash


def test_oversized_login_password_never_reaches_the_hasher(auth_client, monkeypatch) -> None:
    def fail_if_called(*_args):
        raise AssertionError("oversized input must be rejected before password verification")

    monkeypatch.setattr(auth_service, "verify_password", fail_if_called)
    response = _login(auth_client, unique_email(), "x" * 129)
    assert response.status_code == 422
    assert "x" * 129 not in response.text


# --------------------------------------------------------------------------
# Profile and bearer authentication
# --------------------------------------------------------------------------

def test_profile_requires_a_token(auth_client) -> None:
    response = auth_client.get(ME)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "NOT_AUTHENTICATED"


@pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", "Bearer", "Token abc", "bearer "])
def test_profile_rejects_wrong_authorization_schemes(auth_client, header) -> None:
    response = auth_client.get(ME, headers={"Authorization": header})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("token", ["garbage", "a.b.c", "x" * 5000])
def test_profile_rejects_invalid_tokens(auth_client, token) -> None:
    response = auth_client.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "INVALID_TOKEN"


def test_profile_returns_current_data(auth_client, create_user, test_settings) -> None:
    user = create_user(role="agent")
    token = create_access_token(user.id, test_settings).token
    response = auth_client.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["role"] == "agent" and response.json()["id"] == user.id
    assert "password" not in response.text


def test_health_endpoint_still_works_without_authentication(auth_client) -> None:
    assert auth_client.get("/health").status_code == 200


def test_error_format_for_unknown_route_and_wrong_method(auth_client) -> None:
    missing = auth_client.get("/api/v1/does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"

    wrong_method = auth_client.get(LOGIN)
    assert wrong_method.status_code == 405
    assert wrong_method.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    assert "POST" in wrong_method.headers["allow"]  # framework header preserved


def test_validation_errors_do_not_echo_the_password(auth_client) -> None:
    secret_password = "Short-pw-1"  # 10 characters: too short, so validation fails
    response = auth_client.post(REGISTER, json={"email": "bad", "password": secret_password})
    assert response.status_code == 422
    assert secret_password not in response.text
    assert '"input"' not in response.text
