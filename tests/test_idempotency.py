"""Idempotency service tests.

The "business mutation" used here is inserting a row into ``destinations`` with the
country ``IdemTestLand`` (cleaned up by the shared fixtures). Counting those rows
shows exactly how many times the mutation really ran.
"""

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update

from app.models import Destination, IdempotencyKey
from app.services.idempotency_service import (
    DEFAULT_TTL,
    SensitiveResponseError,
    assert_response_storable,
    compute_request_hash,
    run_idempotent,
    validate_idempotency_key,
)
from app.utils.exceptions import IdempotencyConflictError, InvalidIdempotencyKeyError
from tests.conftest import IDEMPOTENCY_TEST_COUNTRY

OPERATION = "test.create_destination"


def _new_key() -> str:
    return f"key-{uuid4().hex}"


class Counter:
    """Handler factory that records how many times the mutation actually ran."""

    def __init__(self, delay: float = 0.0) -> None:
        self.calls = 0
        self.delay = delay
        self._lock = threading.Lock()

    def handler(self, db):
        with self._lock:
            self.calls += 1
        db.add(Destination(name=f"IDEM-{uuid4().hex}", country=IDEMPOTENCY_TEST_COUNTRY, region="Test"))
        db.flush()
        if self.delay:
            time.sleep(self.delay)  # hold the transaction open to widen any race window
        return 201, {"result": "created"}


def _run(session_factory, user_id, key, payload, handler, operation=OPERATION, **kwargs):
    with session_factory() as db:
        return run_idempotent(
            db, user_id=user_id, operation=operation, key=key, request_payload=payload, handler=handler, **kwargs
        )


def _destinations(session_factory) -> int:
    with session_factory() as session:
        return session.scalar(
            select(func.count()).select_from(Destination).where(Destination.country == IDEMPOTENCY_TEST_COUNTRY)
        )


def _records(session_factory, user_id) -> list:
    with session_factory() as session:
        return list(session.scalars(select(IdempotencyKey).where(IdempotencyKey.user_id == user_id)))


# ===========================================================================
# Unit tests (no database)
# ===========================================================================

def test_request_hash_is_canonical_and_deterministic() -> None:
    first = {"b": [1, 2, {"y": 2, "x": 1}], "a": "é"}
    reordered = {"a": "é", "b": [1, 2, {"x": 1, "y": 2}]}
    assert compute_request_hash(first) == compute_request_hash(reordered)
    expected = hashlib.sha256(b'{"a":"\\u00e9","b":[1,2,{"x":1,"y":2}]}').hexdigest()
    assert compute_request_hash(first) == expected
    assert len(compute_request_hash(first)) == 64


def test_request_hash_changes_when_content_changes() -> None:
    base = compute_request_hash({"a": 1, "b": [1, 2]})
    assert compute_request_hash({"a": 1, "b": [2, 1]}) != base  # list order matters
    assert compute_request_hash({"a": "1", "b": [1, 2]}) != base  # types matter
    assert compute_request_hash({"a": 1, "b": [1, 2], "c": None}) != base
    assert compute_request_hash({"a": 1.0, "b": [1, 2]}) != base


def test_request_hash_refuses_values_that_cannot_be_canonicalised() -> None:
    with pytest.raises(ValueError):
        compute_request_hash({"x": float("nan")})
    with pytest.raises(TypeError):
        compute_request_hash({"x": {1, 2}})


@pytest.mark.parametrize(
    "key",
    ["", "short", "a" * 256, "has space in it", "slash/not/allowed", "ключ-ключ-ключ", "semi;colon-key", "tab\tkey-key"],
)
def test_invalid_keys_are_rejected(key) -> None:
    with pytest.raises(InvalidIdempotencyKeyError):
        validate_idempotency_key(key)


@pytest.mark.parametrize("key", ["abcdefgh", "a" * 255, str(uuid4()), "order.create:2026-12-04_abc"])
def test_valid_keys_are_accepted(key) -> None:
    assert validate_idempotency_key(key) == key


@pytest.mark.parametrize(
    "body",
    [
        {"access_token": "abc"}, {"user": {"password_hash": "x"}}, {"items": [{"Password": "p"}]},
        {"Refresh-Token": "x"}, {"note": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"},
        {"hash": "$argon2id$v=19$m=65536,t=3,p=4$abc$def"}, {"authorization": "Bearer x"},
    ],
)  # fmt: skip
def test_sensitive_responses_are_refused(body) -> None:
    with pytest.raises(SensitiveResponseError):
        assert_response_storable(body)


def test_ordinary_responses_are_allowed() -> None:
    assert_response_storable({"id": 5, "name": "Goa", "tags": ["beach", "sun"], "nested": {"count": 2}})


# ===========================================================================
# Integration tests (travel_search_test only)
# ===========================================================================

def test_first_request_runs_the_mutation_and_stores_the_response(session_factory, create_user) -> None:
    user, counter = create_user(), Counter()
    result = _run(session_factory, user.id, _new_key(), {"n": 1}, counter.handler)
    assert (result.status_code, result.body, result.replayed) == (201, {"result": "created"}, False)
    assert counter.calls == 1 and _destinations(session_factory) == 1

    (record,) = _records(session_factory, user.id)
    assert record.status_code == 201 and record.response_body == {"result": "created"}
    assert record.operation == OPERATION and len(record.request_hash) == 64
    assert record.expires_at - record.created_at >= DEFAULT_TTL  # default: 24 hours


def test_repeated_request_returns_the_stored_response_without_running_again(session_factory, create_user) -> None:
    user, counter, key = create_user(), Counter(), _new_key()
    first = _run(session_factory, user.id, key, {"n": 1}, counter.handler)
    second = _run(session_factory, user.id, key, {"n": 1}, counter.handler)
    assert second.replayed is True
    assert (second.status_code, second.body) == (first.status_code, first.body)
    assert counter.calls == 1 and _destinations(session_factory) == 1
    assert len(_records(session_factory, user.id)) == 1


def test_same_key_with_different_payload_is_a_conflict(session_factory, create_user) -> None:
    user, counter, key = create_user(), Counter(), _new_key()
    _run(session_factory, user.id, key, {"n": 1}, counter.handler)
    with pytest.raises(IdempotencyConflictError):
        _run(session_factory, user.id, key, {"n": 2}, counter.handler)
    assert counter.calls == 1 and _destinations(session_factory) == 1


def test_different_users_can_use_the_same_key(session_factory, create_user) -> None:
    first_user, second_user, counter, key = create_user(), create_user(), Counter(), _new_key()
    assert _run(session_factory, first_user.id, key, {"n": 1}, counter.handler).replayed is False
    assert _run(session_factory, second_user.id, key, {"n": 1}, counter.handler).replayed is False
    assert counter.calls == 2 and _destinations(session_factory) == 2


def test_different_operations_can_use_the_same_key(session_factory, create_user) -> None:
    user, counter, key = create_user(), Counter(), _new_key()
    assert _run(session_factory, user.id, key, {"n": 1}, counter.handler, operation="test.op_a").replayed is False
    assert _run(session_factory, user.id, key, {"n": 1}, counter.handler, operation="test.op_b").replayed is False
    assert counter.calls == 2 and len(_records(session_factory, user.id)) == 2


def test_payload_key_order_does_not_matter_for_replay(session_factory, create_user) -> None:
    user, counter, key = create_user(), Counter(), _new_key()
    _run(session_factory, user.id, key, {"a": 1, "b": {"x": 1, "y": 2}}, counter.handler)
    again = _run(session_factory, user.id, key, {"b": {"y": 2, "x": 1}, "a": 1}, counter.handler)
    assert again.replayed is True and counter.calls == 1


def test_concurrent_requests_with_one_key_run_the_mutation_once(session_factory, create_user) -> None:
    user, counter, key = create_user(), Counter(delay=0.4), _new_key()
    workers = 8
    barrier = threading.Barrier(workers)

    def attempt():
        barrier.wait(timeout=30)
        return _run(session_factory, user.id, key, {"n": 1}, counter.handler)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(attempt) for _ in range(workers)]
        results = [future.result(timeout=120) for future in futures]

    assert counter.calls == 1  # the business mutation ran exactly once
    assert _destinations(session_factory) == 1
    assert sum(1 for r in results if not r.replayed) == 1
    assert sum(1 for r in results if r.replayed) == workers - 1
    assert len({(r.status_code, str(r.body)) for r in results}) == 1  # everyone got the same response
    assert len(_records(session_factory, user.id)) == 1


def test_failed_operation_rolls_back_everything_and_can_be_retried(session_factory, create_user) -> None:
    user, key = create_user(), _new_key()

    def failing(db):
        db.add(Destination(name=f"IDEM-{uuid4().hex}", country=IDEMPOTENCY_TEST_COUNTRY, region="Test"))
        db.flush()  # the INSERT really happened inside the transaction ...
        raise RuntimeError("simulated crash")  # ... and then the operation fails

    with pytest.raises(RuntimeError):
        _run(session_factory, user.id, key, {"n": 1}, failing)
    assert _destinations(session_factory) == 0  # business change rolled back
    assert _records(session_factory, user.id) == []  # no "completed" record left behind

    counter = Counter()
    retry = _run(session_factory, user.id, key, {"n": 1}, counter.handler)  # same key works afterwards
    assert retry.replayed is False and counter.calls == 1 and _destinations(session_factory) == 1


def test_lost_response_is_recovered_by_retrying(session_factory, create_user) -> None:
    """The commit succeeded but the client never saw the response; the retry gets it."""
    user, counter, key = create_user(), Counter(), _new_key()
    _run(session_factory, user.id, key, {"n": 1}, counter.handler)  # result thrown away = response lost

    retry = _run(session_factory, user.id, key, {"n": 1}, counter.handler)  # new session, as after a restart
    assert retry.replayed is True and retry.body == {"result": "created"} and retry.status_code == 201
    assert counter.calls == 1 and _destinations(session_factory) == 1


def test_expired_key_is_treated_as_a_new_request(session_factory, create_user) -> None:
    user, counter, key = create_user(), Counter(), _new_key()
    _run(session_factory, user.id, key, {"n": 1}, counter.handler)
    (old_record,) = _records(session_factory, user.id)

    with session_factory() as session:  # age the record by two days; it expired a day ago
        session.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.id == old_record.id)
            .values(created_at=func.now() - timedelta(days=2), expires_at=func.now() - timedelta(days=1))
        )
        session.commit()

    again = _run(session_factory, user.id, key, {"n": 1}, counter.handler)
    assert again.replayed is False and counter.calls == 2 and _destinations(session_factory) == 2
    (new_record,) = _records(session_factory, user.id)  # the expired record was taken over, not duplicated
    assert new_record.id == old_record.id and new_record.expires_at > old_record.expires_at

    with session_factory() as session:  # expire it again: a DIFFERENT payload is now allowed too
        session.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.id == old_record.id)
            .values(created_at=func.now() - timedelta(days=2), expires_at=func.now() - timedelta(days=1))
        )
        session.commit()
    changed = _run(session_factory, user.id, key, {"n": 999}, counter.handler)
    assert changed.replayed is False and counter.calls == 3


def test_custom_ttl_is_applied_and_bounds_are_enforced(session_factory, create_user) -> None:
    user, counter = create_user(), Counter()
    _run(session_factory, user.id, _new_key(), {"n": 1}, counter.handler, ttl=timedelta(hours=2))
    (record,) = _records(session_factory, user.id)
    assert record.expires_at - record.created_at >= timedelta(hours=2)

    for bad_ttl in (timedelta(0), timedelta(seconds=-5), timedelta(seconds=30), timedelta(days=31)):
        with pytest.raises(ValueError):
            _run(session_factory, user.id, _new_key(), {"n": 1}, counter.handler, ttl=bad_ttl)
    assert counter.calls == 1


@pytest.mark.parametrize("key", ["", "short", "a" * 256, "has space in key", "ключ-ключ-ключ"])
def test_invalid_key_is_rejected_before_any_work(session_factory, create_user, key) -> None:
    user, counter = create_user(), Counter()
    with pytest.raises(InvalidIdempotencyKeyError):
        _run(session_factory, user.id, key, {"n": 1}, counter.handler)
    assert counter.calls == 0 and _destinations(session_factory) == 0
    assert _records(session_factory, user.id) == []


def test_invalid_operation_name_is_rejected(session_factory, create_user) -> None:
    user, counter = create_user(), Counter()
    with pytest.raises(ValueError):
        _run(session_factory, user.id, _new_key(), {"n": 1}, counter.handler, operation="Bad Operation!")
    assert counter.calls == 0


@pytest.mark.parametrize(
    "body",
    [{"access_token": "abc"}, {"user": {"password_hash": "x"}}, {"note": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln"}],
)
def test_sensitive_response_is_never_stored_and_the_mutation_is_rolled_back(session_factory, create_user, body) -> None:
    user, key = create_user(), _new_key()

    def leaky(db):
        db.add(Destination(name=f"IDEM-{uuid4().hex}", country=IDEMPOTENCY_TEST_COUNTRY, region="Test"))
        db.flush()
        return 200, body

    with pytest.raises(SensitiveResponseError):
        _run(session_factory, user.id, key, {"n": 1}, leaky)
    assert _destinations(session_factory) == 0
    assert _records(session_factory, user.id) == []


def test_non_json_response_is_refused_and_rolled_back(session_factory, create_user) -> None:
    user = create_user()

    def not_json(db):
        db.add(Destination(name=f"IDEM-{uuid4().hex}", country=IDEMPOTENCY_TEST_COUNTRY, region="Test"))
        db.flush()
        return 200, {"value": {1, 2, 3}}  # a set cannot be stored as JSON

    with pytest.raises(TypeError):
        _run(session_factory, user.id, _new_key(), {"n": 1}, not_json)
    assert _destinations(session_factory) == 0 and _records(session_factory, user.id) == []


def test_error_style_responses_can_be_stored_and_replayed(session_factory, create_user) -> None:
    """A handler may deliberately return a 4xx result; that completed outcome is replayed too."""
    user, key = create_user(), _new_key()
    calls = []

    def rejected(db):
        calls.append(1)
        return 422, {"error": {"code": "NOT_ALLOWED", "message": "Business rule rejected the request."}}

    first = _run(session_factory, user.id, key, {"n": 1}, rejected)
    second = _run(session_factory, user.id, key, {"n": 1}, rejected)
    assert first.status_code == second.status_code == 422 and second.replayed and len(calls) == 1


def test_handler_commit_is_rejected_and_rolled_back(session_factory, create_user):
    user = create_user()
    counter = Counter()
    key = _new_key()
    def bad_handler(db):
        result = counter.handler(db)
        db.commit()
        return result
    with pytest.raises(RuntimeError, match="must not commit"):
        _run(session_factory, user.id, key, {}, bad_handler)
    assert _destinations(session_factory) == 0
    assert _run(session_factory, user.id, key, {}, counter.handler).replayed is False
