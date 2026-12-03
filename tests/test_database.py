import os
from datetime import date, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError


@pytest.fixture(scope="module")
def db_engine():
    url = make_url(os.environ["TEST_DATABASE_URL"])

    if url.database != "travel_search_test":
        raise RuntimeError("Unsafe test database")

    engine = create_engine(url)

    try:
        with engine.connect() as conn:
            database = conn.execute(
                text("SELECT current_database()")
            ).scalar_one()

            assert database == "travel_search_test"

        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def conn(db_engine):
    with db_engine.connect() as connection:
        transaction = connection.begin()

        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def destination_id(conn):
    return conn.execute(
        text("""
            INSERT INTO destinations (name, country, region)
            VALUES (:name, 'India', 'South Asia')
            RETURNING id
        """),
        {"name": f"Test-{uuid4().hex}"},
    ).scalar_one()


@pytest.fixture
def user_id(conn):
    return conn.execute(
        text("""
            INSERT INTO users (email, password_hash)
            VALUES (:email, 'test-hash')
            RETURNING id
        """),
        {"email": f"{uuid4().hex}@example.com"},
    ).scalar_one()


def insert_tour(conn, destination_id, **changes):
    values = {
        "reference": uuid4().hex,
        "destination": destination_id,
        "title": "Himalayan Adventure Tour",
        "description": "Mountain trekking and sightseeing",
        "category": "Adventure",
        "price": 15000,
        "currency": "INR",
        "duration": 5,
        "start": date(2027, 1, 10),
        "end": date(2027, 1, 14),
        "capacity": 20,
        "seats": 15,
        "rating": 4.5,
    }

    values.update(changes)

    return conn.execute(
        text("""
            INSERT INTO tours (
                tour_reference, destination_id,
                title, description, category,
                price, currency, duration_days,
                start_date, end_date,
                group_capacity, available_seats, rating
            )
            VALUES (
                :reference, :destination,
                :title, :description, :category,
                :price, :currency, :duration,
                :start, :end,
                :capacity, :seats, :rating
            )
            RETURNING id
        """),
        values,
    ).scalar_one()


def assert_constraint(conn, operation, constraint):
    with pytest.raises(IntegrityError) as error:
        with conn.begin_nested():
            operation()

    assert error.value.orig.diag.constraint_name == constraint


def test_database_connection(conn):
    assert conn.execute(
        text("SELECT current_database()")
    ).scalar_one() == "travel_search_test"


def test_database_tables(db_engine):
    expected = {
        "destinations",
        "tours",
        "users",
        "idempotency_keys",
        "alembic_version",
    }

    assert expected.issubset(
        inspect(db_engine).get_table_names()
    )


def test_tour_indexes(db_engine):
    indexes = {
        index["name"]
        for index in inspect(db_engine).get_indexes("tours")
    }

    expected = {
        "ix_tours_search_vector",
        "ix_tours_price_id",
        "ix_tours_duration_id",
        "ix_tours_rating_id",
        "ix_tours_start_date_id",
        "ix_tours_category_price_id",
        "ix_tours_destination_id_start_date_id",
    }

    assert expected.issubset(indexes)


def test_valid_tour(conn, destination_id):
    tour_id = insert_tour(conn, destination_id)
    assert tour_id > 0


def test_duplicate_tour_reference(conn, destination_id):
    reference = uuid4().hex

    insert_tour(conn, destination_id, reference=reference)

    assert_constraint(
        conn,
        lambda: insert_tour(
            conn, destination_id, reference=reference
        ),
        "uq_tours_tour_reference",
    )


@pytest.mark.parametrize(
    "changes,constraint",
    [
        ({"price": -100}, "ck_tours_price_positive"),
        ({"rating": 6}, "ck_tours_rating_range"),
        ({"seats": 25}, "ck_tours_seats_in_range"),
        ({"currency": "USD"}, "ck_tours_currency_inr"),
        ({"duration": 6}, "ck_tours_duration_matches_dates"),
        ({"title": "   "}, "ck_tours_title_not_blank"),
        ({"destination": -1}, "fk_tours_destination_id_destinations"),
    ],
)
def test_invalid_tour(conn, destination_id, changes, constraint):
    assert_constraint(
        conn,
        lambda: insert_tour(conn, destination_id, **changes),
        constraint,
    )


def test_invalid_user_role(conn):
    assert_constraint(
        conn,
        lambda: conn.execute(
            text("""
                INSERT INTO users (email, password_hash, role)
                VALUES (:email, 'test-hash', 'invalid')
            """),
            {"email": f"{uuid4().hex}@example.com"},
        ),
        "ck_users_role_valid",
    )


def test_duplicate_email(conn, user_id):
    assert_constraint(
        conn,
        lambda: conn.execute(
            text("""
                INSERT INTO users (email, password_hash)
                SELECT email, password_hash
                FROM users WHERE id = :id
            """),
            {"id": user_id},
        ),
        "uq_users_email",
    )


def test_duplicate_idempotency_key(conn, user_id):
    params = {
        "user_id": user_id,
        "key": uuid4().hex,
        "hash": "a" * 64,
    }

    query = text("""
        INSERT INTO idempotency_keys (
            user_id, idempotency_key, operation,
            request_hash, expires_at
        )
        VALUES (
            :user_id, :key, 'create_tour',
            :hash, now() + interval '1 day'
        )
    """)

    conn.execute(query, params)

    assert_constraint(
        conn,
        lambda: conn.execute(query, params),
        "uq_idempotency_keys_user_operation_key",
    )


def test_full_text_search(conn, destination_id):
    tour_id = insert_tour(conn, destination_id)

    result = conn.execute(
        text("""
            SELECT search_vector @@
                   plainto_tsquery('english', 'mountain trekking')
            FROM tours
            WHERE id = :id
        """),
        {"id": tour_id},
    ).scalar_one()

    assert result is True