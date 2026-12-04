import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, inspect
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.database import get_db
from app.main import app
from app.models import Destination, User
from app.utils.security import hash_password
from scripts.seed_data import DatabaseSafetyError, assert_safe_database, create_target_engine


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


# ===========================================================================
# Day 4 fixtures: authentication and idempotency tests.
# Everything below uses ONLY the travel_search_test database.
# ===========================================================================

#: Every user created by tests uses this email domain. Cleanup deletes only these users
#: (their idempotency keys disappear with them through ON DELETE CASCADE).
TEST_EMAIL_DOMAIN = "auth-test.example.com"
TEST_PASSWORD = "Correct-Horse-9-Battery"
#: Destinations created by idempotency tests use this country; cleanup deletes only these.
IDEMPOTENCY_TEST_COUNTRY = "IdemTestLand"


def unique_email() -> str:
    """A fresh test email address that cleanup will recognise."""
    return f"user-{uuid4().hex[:16]}@{TEST_EMAIL_DOMAIN}"


@pytest.fixture(scope="session")
def test_engine():
    """Engine for travel_search_test. The connected database name is verified first."""
    try:
        engine = create_target_engine("test")
    except DatabaseSafetyError as exc:
        pytest.fail(f"Test database is not configured safely: {exc}")
    assert_safe_database(engine, "test")  # SELECT current_database() must be travel_search_test
    missing = {"users", "idempotency_keys", "destinations"} - set(inspect(engine).get_table_names())
    if missing:
        pytest.fail(f"travel_search_test is missing tables {sorted(missing)}; run the Alembic migrations on it")
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def session_factory(test_engine):
    return sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)


@pytest.fixture(scope="session")
def jwt_secret() -> str:
    """A random secret generated for this test run only (independent of .env)."""
    return secrets.token_urlsafe(48)


@pytest.fixture(scope="session")
def test_settings(jwt_secret) -> Settings:
    """Settings with test-only JWT values. The database fields are never used."""
    return Settings(
        _env_file=None,
        db_user="unused",
        db_password="unused",
        jwt_secret_key=jwt_secret,
        jwt_issuer="travel-search-api-test",
        jwt_audience="travel-search-clients-test",
    )


@pytest.fixture(scope="session")
def test_password_hash() -> str:
    """Hash TEST_PASSWORD once; hashing is deliberately slow."""
    return hash_password(TEST_PASSWORD)


def _purge_test_data(engine) -> None:
    with engine.begin() as connection:
        connection.execute(delete(User).where(User.email.like(f"%@{TEST_EMAIL_DOMAIN}")))
        connection.execute(delete(Destination).where(Destination.country == IDEMPOTENCY_TEST_COUNTRY))


@pytest.fixture
def clean_test_data(test_engine):
    """Remove only this suite's own users and destinations, before and after each test."""
    _purge_test_data(test_engine)
    yield
    _purge_test_data(test_engine)


@pytest.fixture
def create_user(session_factory, test_password_hash, clean_test_data):
    """Insert a user directly (fast: no hashing). Returns a function."""

    def _create(*, email: str | None = None, role: str = "customer", is_active: bool = True) -> User:
        with session_factory() as session:
            user = User(
                email=email or unique_email(),
                password_hash=test_password_hash,
                role=role,
                is_active=is_active,
            )
            session.add(user)
            session.commit()
            session.refresh(user)
            return user

    return _create


@pytest.fixture
def auth_client(clean_test_data, session_factory, test_settings):
    """TestClient for the real app, wired to the test database and test JWT settings."""

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_settings, None)
