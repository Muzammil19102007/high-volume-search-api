"""Reusable idempotency support for authenticated write operations.

What it guarantees
------------------
For one (user, operation, key) combination, while the key has not expired:

* the business mutation runs AT MOST once inside this database;
* a retry with the same request content returns the stored response;
* a retry with different content is rejected (IdempotencyConflictError);
* a failed operation leaves no record, so the client may retry and it runs again.

How
---
Everything happens in ONE database transaction:

1. ``INSERT ... ON CONFLICT DO UPDATE ... WHERE expired`` claims the key. If another
   transaction is mid-flight with the same key, PostgreSQL makes this statement wait
   until that transaction commits or rolls back. There is no check-then-insert race.
2. Only the transaction that won the claim runs the handler (the business mutation).
3. The response is stored on the same row and everything commits together. If the
   process dies before COMMIT, neither the mutation nor the record exists. If it dies
   after COMMIT but before the client sees the response, the retry replays the
   stored response.

Limits (please read)
--------------------
* After a key expires (default 24 hours) the same key is treated as a brand-new
  request and the operation runs again. Choose a TTL longer than any realistic retry window.
* "At most once" applies to changes made through the database session passed to the
  handler. It does NOT cover external side effects (emails, payments, webhooks);
  those need their own idempotency.
* Only the SHA-256 hash of the request is stored, never the request itself. Responses
  containing passwords, tokens or similar secrets are refused (SensitiveResponseError).
* The handler must NOT commit, roll back, close the session, execute transaction
  control SQL, or use a separate connection. This is a trusted internal contract,
  not a sandbox. Pass a dedicated session with no unrelated pending writes.
* The response filter is only a heuristic; handlers must approve response fields.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, null, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import IdempotencyKey
from app.utils.exceptions import (
    IdempotencyConflictError,
    IdempotencyInProgressError,
    InvalidIdempotencyKeyError,
)

IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
DEFAULT_TTL = timedelta(hours=24)
MIN_TTL = timedelta(minutes=1)
MAX_TTL = timedelta(days=30)

_TABLE = IdempotencyKey.__table__
_UNIQUE_CONSTRAINT = "uq_idempotency_keys_user_operation_key"
_KEY_PATTERN = re.compile(r"[A-Za-z0-9._:\-]{8,255}")
_OPERATION_PATTERN = re.compile(r"[a-z0-9._:\-]{1,100}")
_MAX_CLAIM_ATTEMPTS = 3

# Response keys that must never be stored in the database.
_SENSITIVE_KEYS = frozenset(
    {
        "password", "password_hash", "hashed_password", "access_token", "refresh_token",
        "id_token", "token", "secret", "client_secret", "jwt", "authorization",
        "api_key", "apikey", "private_key",
    }
)  # fmt: skip
_JWT_LIKE = re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*")

Handler = Callable[[Session], tuple[int, dict[str, Any]]]


class SensitiveResponseError(ValueError):
    """The handler's response contains data that must not be stored."""


@dataclass(frozen=True)
class IdempotentResult:
    status_code: int
    body: dict[str, Any]
    replayed: bool  # True when this is a stored response, not a fresh execution


def validate_idempotency_key(key: str) -> str:
    """Accept 8-255 characters from A-Z a-z 0-9 . _ : - (UUIDs fit)."""
    if not isinstance(key, str) or not _KEY_PATTERN.fullmatch(key):
        raise InvalidIdempotencyKeyError(
            "The idempotency key must be 8-255 characters using letters, digits, '.', '_', ':' or '-'."
        )
    return key


def compute_request_hash(payload: Any) -> str:
    """SHA-256 of the canonical JSON form of ``payload`` (64 hex characters).

    Canonical means sorted object keys, no whitespace and ASCII escaping, so the
    same content always gives the same hash. List order matters. ``1`` and ``1.0``
    differ. NaN/Infinity and non-JSON types raise an error instead of hashing.
    """
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def assert_response_storable(body: Any) -> None:
    """Defensive heuristic only, not a secret detector. Handlers must explicitly
    construct approved, non-sensitive response fields; never pass arbitrary data.
    """
    if isinstance(body, dict):
        for key, value in body.items():
            if str(key).lower().replace("-", "_") in _SENSITIVE_KEYS:
                raise SensitiveResponseError(f"response field '{key}' must not be stored")
            assert_response_storable(value)
    elif isinstance(body, (list, tuple)):
        for item in body:
            assert_response_storable(item)
    elif isinstance(body, str) and (_JWT_LIKE.fullmatch(body) or body.startswith("$argon2")):
        raise SensitiveResponseError("response contains a token or password hash and must not be stored")


def run_idempotent(
    db: Session,
    *,
    user_id: int,
    operation: str,
    key: str,
    request_payload: Any,
    handler: Handler,
    ttl: timedelta = DEFAULT_TTL,
) -> IdempotentResult:
    """Run ``handler`` at most once per (user, operation, key) and replay its response.

    ``handler(db)`` performs the business mutation using ``db`` (add/flush/execute,
    but no commit) and returns ``(status_code, json_body)``. Both the mutation and
    the idempotency record are committed together by this function. Any exception
    rolls everything back and is re-raised.

    Raises InvalidIdempotencyKeyError, IdempotencyConflictError (same key, different
    request), IdempotencyInProgressError (rare), SensitiveResponseError, or whatever
    the handler raises.
    """
    validate_idempotency_key(key)
    if not _OPERATION_PATTERN.fullmatch(operation):
        raise ValueError("operation must be 1-100 characters of a-z 0-9 . _ : -")
    if not MIN_TTL <= ttl <= MAX_TTL:
        raise ValueError("ttl must be between 1 minute and 30 days")
    request_hash = compute_request_hash(request_payload)

    try:
        return _run(db, user_id, operation, key, request_hash, handler, ttl)
    except Exception:
        db.rollback()  # undoes the claim and any partial business changes together
        raise


def _run(
    db: Session,
    user_id: int,
    operation: str,
    key: str,
    request_hash: str,
    handler: Handler,
    ttl: timedelta,
) -> IdempotentResult:
    for _ in range(_MAX_CLAIM_ATTEMPTS):
        now = db.scalar(select(func.clock_timestamp()))  # database clock: one time source for all servers

        # Step 1: claim the key. Returns a row if we inserted it OR took over an
        # EXPIRED record; returns nothing if an unexpired record exists.
        claim = pg_insert(_TABLE).values(
            user_id=user_id,
            operation=operation,
            idempotency_key=key,
            request_hash=request_hash,
            created_at=now,
            expires_at=now + ttl,
        )
        claim = claim.on_conflict_do_update(
            constraint=_UNIQUE_CONSTRAINT,
            set_={
                "request_hash": claim.excluded.request_hash,
                "response_body": null(),
                "status_code": null(),
                "created_at": claim.excluded.created_at,
                "expires_at": claim.excluded.expires_at,
            },
            where=_TABLE.c.expires_at <= claim.excluded.created_at,
        ).returning(_TABLE.c.id)
        claimed_id = db.execute(claim).scalar_one_or_none()

        if claimed_id is not None:
            # Step 2: we own the key. Run the business mutation in this same transaction.
            # Guard common accidental transaction control by trusted handlers.
            from sqlalchemy import event

            def forbid_commit(session):
                raise RuntimeError("Idempotency handler must not commit")

            transaction = db.get_transaction()
            event.listen(db, "before_commit", forbid_commit)
            try:
                status_code, body = handler(db)
            finally:
                event.remove(db, "before_commit", forbid_commit)
            if db.get_transaction() is not transaction or not transaction.is_active:
                raise RuntimeError("Idempotency handler ended the owned transaction")
            if type(status_code) is not int or not 100 <= status_code <= 599 or not isinstance(body, dict):
                raise ValueError("Handler must return an HTTP status and JSON object")
            body = json.loads(json.dumps(body, allow_nan=False))  # must be plain JSON
            assert_response_storable(body)
            # Step 3: store the response on the same row, then commit everything at once.
            db.execute(
                update(_TABLE).where(_TABLE.c.id == claimed_id).values(response_body=body, status_code=status_code)
            )
            # Start the replay window at completion, not before a potentially slow handler.
            completed_at = db.scalar(select(func.clock_timestamp()))
            db.execute(update(_TABLE).where(_TABLE.c.id == claimed_id).values(expires_at=completed_at + ttl))
            db.commit()
            return IdempotentResult(status_code=status_code, body=body, replayed=False)

        # An unexpired record exists. (Our statement waited for any in-flight owner to finish.)
        existing = db.execute(
            select(_TABLE.c.request_hash, _TABLE.c.response_body, _TABLE.c.status_code, _TABLE.c.expires_at).where(
                _TABLE.c.user_id == user_id,
                _TABLE.c.operation == operation,
                _TABLE.c.idempotency_key == key,
            )
        ).one_or_none()
        if existing is None or existing.expires_at <= db.scalar(select(func.clock_timestamp())):
            continue  # it vanished or just expired between the two statements: claim again
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError()
        if existing.response_body is None or existing.status_code is None:
            raise IdempotencyInProgressError()  # cannot normally happen: records commit complete
        db.commit()  # nothing to write; ends the read transaction
        return IdempotentResult(status_code=existing.status_code, body=existing.response_body, replayed=True)

    raise IdempotencyInProgressError()
