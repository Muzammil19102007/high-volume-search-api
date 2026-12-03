"""Seed the travel database with realistic, reproducible, retry-safe data.

Usage (from the project root)::

    python -m scripts.seed_data
    python -m scripts.seed_data --count 120000 --batch-size 5000
    python -m scripts.seed_data --count 1000 --target test

How it stays safe to run again and again
----------------------------------------
* Tour N always has the reference ``TRV-00000N`` and always the same content
  (see ``scripts/travel_data.py``).
* Every batch is ONE transaction using
  ``INSERT ... ON CONFLICT (tour_reference) DO NOTHING RETURNING tour_reference``.
  Rows that already exist are skipped, never changed or deleted.
* The rows PostgreSQL actually returned are the inserted rows. Everything else
  in the batch was skipped, and skipped rows are compared with what we would
  have generated so conflicting content is reported instead of hidden.
* Only transient database errors (lost connection, deadlock, serialization
  failure) are retried, a bounded number of times.

Exit codes: 0 success, 1 failed batches or database error, 2 bad arguments,
3 conflicting existing data found, 4 refused for database-safety reasons.
"""

from __future__ import annotations

import argparse
import math
import os
import random
import re
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import NamedTuple, TypeVar

from dotenv import dotenv_values
from sqlalchemy import Connection, Engine, create_engine, func, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError, OperationalError

from app.config import get_settings
from app.models.destination import Destination
from app.models.tour import Tour
from scripts.travel_data import (
    DEFAULT_COUNT,
    DEFAULT_REFERENCE_DATE,
    DEFAULT_REFERENCE_PREFIX,
    DEFAULT_SEED,
    DESTINATIONS,
    FINGERPRINT_FIELDS,
    GeneratedTour,
    iter_tour_batches,
    make_reference,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOURS = Tour.__table__
DESTINATIONS_TABLE = Destination.__table__

#: The only database each target may write to.
EXPECTED_DATABASES: dict[str, str] = {
    "development": "travel_search",
    "test": "travel_search_test",
}
TEST_URL_ENV_VAR = "TEST_DATABASE_URL"

DEFAULT_BATCH_SIZE = 5_000
MAX_COUNT = 999_999  # references have 6 digits
MAX_BATCH_SIZE = 50_000
INSERT_CHUNK_SIZE = 1_000  # rows per INSERT statement (14 columns x 1000 < 65,535 parameters)
MAX_CONSECUTIVE_FAILED_BATCHES = 3
MAX_CONFLICT_EXAMPLES = 10

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2  # argparse uses 2 for bad arguments
EXIT_CONFLICTS = 3
EXIT_SAFETY = 4

#: SQLSTATE codes that mean "try again may work".
TRANSIENT_SQLSTATES = frozenset(
    {
        "40001",  # serialization_failure
        "40P01",  # deadlock_detected
        "53300",  # too_many_connections
        "55P03",  # lock_not_available
        "57P01",  # admin_shutdown
        "57P02",  # crash_shutdown
        "57P03",  # cannot_connect_now
        "08000", "08001", "08003", "08004", "08006", "08007", "08P01",  # connection problems
    }
)  # fmt: skip

#: Marker used when a skipped reference could not be found for verification.
UNVERIFIED_FIELD = "<row not found>"

#: SQLSTATE classes whose driver messages are never printed (connection,
#: authentication, resources, operator intervention, system errors). Their
#: text can contain host names, user names or connection details.
_MESSAGE_HIDDEN_SQLSTATE_CLASSES = frozenset({"08", "28", "53", "57", "58"})

#: Patterns removed from any driver message that is printed.
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://\S+"), "<redacted-url>"),  # connection URLs
    (
        re.compile(r"(?i)\b(password|passwd|pwd|passfile|sslpassword|sslkey|secret|token|api_?key)\b\s*[=:]\s*\S+"),
        r"\1=<redacted>",
    ),
    (re.compile(r"(?i)\b(host|hostaddr|user|dbname|port|service|options)\s*=\s*\S+"), r"\1=<redacted>"),  # conninfo
)

T = TypeVar("T")


class DatabaseSafetyError(RuntimeError):
    """Raised when a write would go to the wrong database (nothing is written)."""


# ---------------------------------------------------------------------------
# Configuration objects
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SeedConfig:
    """Validated settings for one seed run."""

    count: int = DEFAULT_COUNT
    batch_size: int = DEFAULT_BATCH_SIZE
    seed: int = DEFAULT_SEED
    reference_date: date = DEFAULT_REFERENCE_DATE
    reference_prefix: str = DEFAULT_REFERENCE_PREFIX

    def __post_init__(self) -> None:
        if not 1 <= self.count <= MAX_COUNT:
            raise ValueError(f"count must be between 1 and {MAX_COUNT:,}")
        if not 1 <= self.batch_size <= MAX_BATCH_SIZE:
            raise ValueError(f"batch size must be between 1 and {MAX_BATCH_SIZE:,}")
        if not 0 <= self.seed <= 2_147_483_647:
            raise ValueError("seed must be between 0 and 2147483647")
        if not date(2000, 1, 1) <= self.reference_date <= date(2100, 12, 31):
            raise ValueError("reference date must be between 2000-01-01 and 2100-12-31")
        if not re.fullmatch(r"[A-Z]{2,8}", self.reference_prefix):
            raise ValueError("reference prefix must be 2-8 capital letters")

    @property
    def total_batches(self) -> int:
        return math.ceil(self.count / self.batch_size)

    @property
    def first_reference(self) -> str:
        return make_reference(self.reference_prefix, 1)

    @property
    def last_reference(self) -> str:
        return make_reference(self.reference_prefix, self.count)


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retries with exponential backoff for transient errors only."""

    max_attempts: int = 4
    base_delay: float = 0.5
    max_delay: float = 8.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

    def delay_for(self, attempt: int) -> float:
        """Seconds to wait after failed attempt number ``attempt`` (1-based)."""
        delay = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        jitter = random.uniform(0, self.base_delay) if self.base_delay > 0 else 0.0
        return delay + jitter


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@dataclass
class BatchResult:
    """What happened to one batch."""

    batch_number: int
    total_batches: int
    first_reference: str
    last_reference: str
    attempted: int
    inserted: int = 0
    skipped: int = 0
    conflicts: int = 0
    attempts: int = 1
    uncertain: bool = False  # a retry happened, so earlier attempt may have committed
    error: str | None = None
    seconds: float = 0.0

    @property
    def failed(self) -> bool:
        return self.error is not None


@dataclass
class SeedReport:
    """Totals for a whole run."""

    database_name: str
    requested: int
    destination_count: int = 0
    destinations_inserted: int = 0
    batches: list[BatchResult] = field(default_factory=list)
    conflict_count: int = 0
    conflict_examples: list[str] = field(default_factory=list)
    destination_conflicts: list[str] = field(default_factory=list)
    aborted_reason: str | None = None
    final_seeded_count: int | None = None
    seconds: float = 0.0

    @property
    def inserted(self) -> int:
        return sum(b.inserted for b in self.batches)

    @property
    def skipped(self) -> int:
        return sum(b.skipped for b in self.batches)

    @property
    def failed_batches(self) -> list[BatchResult]:
        return [b for b in self.batches if b.failed]

    @property
    def uncertain_batches(self) -> int:
        return sum(1 for b in self.batches if b.uncertain and not b.failed)

    @property
    def final_count_problem(self) -> str | None:
        """Why the final seeded count cannot be trusted, or None when it matches."""
        if self.final_seeded_count is None:
            return "final seeded count could not be determined"
        if self.final_seeded_count != self.requested:
            return (
                f"final seeded count {self.final_seeded_count:,} does not match "
                f"requested {self.requested:,}"
            )
        return None

    @property
    def exit_code(self) -> int:
        # A run is only successful if the database really holds every requested row.
        if self.failed_batches or self.aborted_reason or self.final_count_problem:
            return EXIT_FAILED
        if self.conflict_count or self.destination_conflicts:
            return EXIT_CONFLICTS
        return EXIT_OK


class _Outcome(NamedTuple):
    """Result of one successful batch transaction."""

    inserted: int
    skipped: int
    conflicts: list[tuple[str, tuple[str, ...]]]  # (reference, differing field names)


class _RetriesExhausted(Exception):
    """Internal: a database operation failed for good."""

    def __init__(self, original: DBAPIError, attempts: int) -> None:
        super().__init__("database operation failed")  # never embed SQL text or parameters
        self.original = original
        self.attempts = attempts


# ---------------------------------------------------------------------------
# Database target selection and safety
# ---------------------------------------------------------------------------

def _load_test_database_url() -> str | None:
    """Read TEST_DATABASE_URL from the environment, then from the project .env."""
    value = os.environ.get(TEST_URL_ENV_VAR)
    if value:
        return value
    env_file = PROJECT_ROOT / ".env"
    if env_file.is_file():
        return dotenv_values(env_file).get(TEST_URL_ENV_VAR) or None
    return None


def resolve_database_url(target: str) -> URL:
    """Return the connection URL for ``target`` after checking its database name.

    The check happens BEFORE any connection is opened. Passwords are never
    included in error messages.
    """
    if target not in EXPECTED_DATABASES:
        raise DatabaseSafetyError(f"unknown target {target!r}; choose development or test")

    if target == "development":
        configured = get_settings().database_url
        url = configured if isinstance(configured, URL) else make_url(str(configured))
    else:
        raw = _load_test_database_url()
        if not raw:
            raise DatabaseSafetyError(f"{TEST_URL_ENV_VAR} is not set; refusing to guess a test database")
        url = make_url(raw)

    expected = EXPECTED_DATABASES[target]
    if url.database != expected:
        raise DatabaseSafetyError(
            f"target {target!r} must use database {expected!r}, but the configured URL points to {url.database!r}"
        )
    return url


def create_target_engine(target: str) -> Engine:
    """Create an engine for the chosen target (validated first)."""
    return create_engine(resolve_database_url(target), pool_pre_ping=True)


def assert_safe_database(engine: Engine, target: str) -> str:
    """Ask PostgreSQL which database we are really connected to and verify it.

    Returns the database name. Raises DatabaseSafetyError on any mismatch.
    """
    if target not in EXPECTED_DATABASES:
        raise DatabaseSafetyError(f"unknown target {target!r}; choose development or test")
    with engine.connect() as conn:
        actual = conn.execute(text("SELECT current_database()")).scalar_one()
    if target == "test" and actual == EXPECTED_DATABASES["development"]:
        raise DatabaseSafetyError("test target is connected to the development database; refusing to write")
    if actual != EXPECTED_DATABASES[target]:
        raise DatabaseSafetyError(
            f"connected to database {actual!r} but target {target!r} requires {EXPECTED_DATABASES[target]!r}; refusing to write"
        )
    return str(actual)


# ---------------------------------------------------------------------------
# Error classification and retries
# ---------------------------------------------------------------------------

def get_sqlstate(exc: BaseException) -> str | None:
    """Return the PostgreSQL SQLSTATE of a wrapped driver error, if any."""
    return getattr(getattr(exc, "orig", None), "sqlstate", None)


def is_transient_error(exc: BaseException) -> bool:
    """True only for errors where retrying the same batch can help.

    Integrity, data, permission and programming errors are permanent.
    """
    if not isinstance(exc, DBAPIError):
        return False
    sqlstate = get_sqlstate(exc)
    if sqlstate is not None:
        return sqlstate in TRANSIENT_SQLSTATES
    # No SQLSTATE usually means the connection itself failed.
    return exc.connection_invalidated or isinstance(exc, OperationalError)


def _redact(message: str) -> str:
    """Remove URLs, password/token assignments and connection-string fields."""
    for pattern, replacement in _REDACTIONS:
        message = pattern.sub(replacement, message)
    return message


def describe_error(exc: BaseException) -> str:
    """Short description of a database error that cannot expose credentials.

    Only the driver's own message is used (never ``str(exc)``, which contains
    the SQL statement and its parameters). Messages from connection,
    authentication and server-level errors, and from errors without a
    SQLSTATE, are withheld completely. Other messages are redacted first and
    truncated afterwards, so a cut can never leave half a secret visible.
    """
    orig = getattr(exc, "orig", exc)
    name = type(orig).__name__
    sqlstate = get_sqlstate(exc)
    state = f" [SQLSTATE {sqlstate}]" if sqlstate else ""
    if sqlstate is None or sqlstate[:2] in _MESSAGE_HIDDEN_SQLSTATE_CLASSES:
        return f"{name}{state}: details withheld (connection, authentication or unclassified error)"
    first_line = (_redact(str(orig)).strip().splitlines() or [""])[0][:160]
    return f"{name}{state}: {first_line}"


def _run_with_retries(
    operation: Callable[[], T], retry: RetryPolicy, sleep: Callable[[float], None]
) -> tuple[T, int]:
    """Run ``operation``; retry transient DB errors up to retry.max_attempts."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return operation(), attempt
        except DBAPIError as exc:
            if attempt >= retry.max_attempts or not is_transient_error(exc):
                raise _RetriesExhausted(exc, attempt) from exc
            sleep(retry.delay_for(attempt))


# ---------------------------------------------------------------------------
# Destinations
# ---------------------------------------------------------------------------

@dataclass
class DestinationSync:
    ids: dict[tuple[str, str], int]
    inserted: int
    region_conflicts: list[str]


def ensure_destinations(engine: Engine) -> DestinationSync:
    """Insert missing catalogue destinations and return one id per (country, name).

    One INSERT ... ON CONFLICT DO NOTHING plus one SELECT; no per-row queries.
    """
    rows = [{"name": d.name, "country": d.country, "region": d.region} for d in DESTINATIONS]
    keys = [d.key for d in DESTINATIONS]
    cols = DESTINATIONS_TABLE.c
    with engine.begin() as conn:
        result = conn.execute(
            pg_insert(DESTINATIONS_TABLE)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["country", "name"])
            .returning(cols.id)
        )
        inserted = len(result.all())
        existing = conn.execute(
            select(cols.country, cols.name, cols.id, cols.region).where(tuple_(cols.country, cols.name).in_(keys))
        ).all()

    ids = {(row.country, row.name): row.id for row in existing}
    if len(ids) != len(DESTINATIONS):
        raise RuntimeError("destination catalogue could not be fully loaded from the database")
    wanted_regions = {d.key: d.region for d in DESTINATIONS}
    region_conflicts = [
        f"{row.name}, {row.country}: stored region {row.region!r}, catalogue region {wanted_regions[(row.country, row.name)]!r}"
        for row in existing
        if row.region != wanted_regions[(row.country, row.name)]
    ]
    return DestinationSync(ids=ids, inserted=inserted, region_conflicts=region_conflicts)


# ---------------------------------------------------------------------------
# Tours
# ---------------------------------------------------------------------------

def _chunks(items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _find_conflicts(
    conn: Connection, skipped: Sequence[GeneratedTour], dest_ids: dict[tuple[str, str], int]
) -> list[tuple[str, tuple[str, ...]]]:
    """Compare skipped (already existing) rows with what we would have inserted.

    Every skipped reference ends up in exactly one of two states: verified as
    identical (not returned), or reported. A skipped reference that the SELECT
    does not return (for example, the conflicting row was deleted by someone
    else in the meantime) is reported with UNVERIFIED_FIELD; it is never
    treated as a matching row. The final seeded-count check then also fails.
    """
    by_reference = {tour.reference: tour for tour in skipped}
    conflicts: list[tuple[str, tuple[str, ...]]] = []
    seen: set[str] = set()
    columns = [TOURS.c[name] for name in FINGERPRINT_FIELDS]
    for chunk in _chunks(list(by_reference), INSERT_CHUNK_SIZE):
        stmt = select(TOURS.c.tour_reference, *columns).where(TOURS.c.tour_reference.in_(chunk))
        for row in conn.execute(stmt):
            seen.add(row[0])
            tour = by_reference[row[0]]
            expected = tour.fingerprint(dest_ids[tour.destination_key])
            actual = tuple(row[1:])
            if actual != expected:
                differing = tuple(n for n, a, e in zip(FINGERPRINT_FIELDS, actual, expected) if a != e)
                conflicts.append((row[0], differing))
    for reference in by_reference:  # keeps generation order
        if reference not in seen:
            conflicts.append((reference, (UNVERIFIED_FIELD,)))
    return conflicts


def describe_conflict(reference: str, fields: tuple[str, ...]) -> str:
    """One readable line for the report."""
    if fields == (UNVERIFIED_FIELD,):
        return f"{reference}: skipped by ON CONFLICT but not found when verifying its content"
    return f"{reference}: differs in {', '.join(fields)}"


def _insert_batch_once(
    engine: Engine, tours: Sequence[GeneratedTour], dest_ids: dict[tuple[str, str], int]
) -> _Outcome:
    """Insert one batch in ONE transaction and report what really happened."""
    rows = [tour.as_row(dest_ids[tour.destination_key]) for tour in tours]
    inserted_refs: set[str] = set()
    with engine.begin() as conn:
        for chunk in _chunks(rows, INSERT_CHUNK_SIZE):
            result = conn.execute(
                pg_insert(TOURS)
                .values(list(chunk))
                .on_conflict_do_nothing(index_elements=["tour_reference"])
                .returning(TOURS.c.tour_reference)
            )
            inserted_refs.update(result.scalars())
        skipped = [tour for tour in tours if tour.reference not in inserted_refs]
        conflicts = _find_conflicts(conn, skipped, dest_ids) if skipped else []
    return _Outcome(inserted=len(inserted_refs), skipped=len(skipped), conflicts=conflicts)


def count_seeded_tours(conn: Connection, prefix: str, count: int) -> int:
    """Count rows whose reference is PREFIX-000001 .. PREFIX-<count>."""
    first, last = make_reference(prefix, 1), make_reference(prefix, count)
    stmt = (
        select(func.count())
        .select_from(TOURS)
        .where(TOURS.c.tour_reference.between(first, last))
        .where(TOURS.c.tour_reference.op("~")(f"^{prefix}-[0-9]{{6}}$"))
    )
    return int(conn.execute(stmt).scalar_one())


def run_seed(
    engine: Engine,
    config: SeedConfig,
    target: str,
    *,
    log: Callable[[str], None] | None = None,
    on_batch: Callable[[BatchResult], None] | None = None,
    retry: RetryPolicy | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SeedReport:
    """Seed destinations and tours. Safe to run repeatedly and concurrently.

    The connected database is verified before anything is written.
    ``on_batch`` runs after each batch commits; if it raises, the exception
    propagates (already committed batches stay, so the run can be resumed).
    """
    retry = retry or RetryPolicy()
    say = log or (lambda _message: None)
    started = time.perf_counter()

    database_name = assert_safe_database(engine, target)  # raises BEFORE any write
    report = SeedReport(database_name=database_name, requested=config.count)

    try:
        sync, _ = _run_with_retries(lambda: ensure_destinations(engine), retry, sleep)
    except _RetriesExhausted as exc:
        report.aborted_reason = f"destination setup failed: {describe_error(exc.original)}"
        report.seconds = time.perf_counter() - started
        return report
    report.destination_count = len(sync.ids)
    report.destinations_inserted = sync.inserted
    report.destination_conflicts = sync.region_conflicts

    say(f"Selected database : {database_name}")
    say(f"Requested tours   : {config.count:,} ({config.reference_prefix} references, seed {config.seed})")
    say(f"Destinations      : {report.destination_count} ({sync.inserted} newly inserted)")
    say(f"Batch size        : {config.batch_size:,} ({config.total_batches} batches)")

    consecutive_failures = 0
    batches = iter_tour_batches(
        config.count, config.batch_size, config.seed, config.reference_date, config.reference_prefix
    )
    for number, tours in enumerate(batches, start=1):
        batch_started = time.perf_counter()
        result = BatchResult(
            batch_number=number,
            total_batches=config.total_batches,
            first_reference=tours[0].reference,
            last_reference=tours[-1].reference,
            attempted=len(tours),
        )
        stop = False
        try:
            outcome, attempts = _run_with_retries(
                lambda tours=tours: _insert_batch_once(engine, tours, sync.ids), retry, sleep
            )
            result.inserted, result.skipped = outcome.inserted, outcome.skipped
            result.conflicts, result.attempts = len(outcome.conflicts), attempts
            # After a retry we cannot know whether an earlier attempt committed
            # (for example the connection dropped during COMMIT). The retry is
            # still correct, but "inserted" may undercount for this batch.
            result.uncertain = attempts > 1
            report.conflict_count += len(outcome.conflicts)
            for reference, fields in outcome.conflicts:
                if len(report.conflict_examples) < MAX_CONFLICT_EXAMPLES:
                    report.conflict_examples.append(describe_conflict(reference, fields))
            consecutive_failures = 0
        except _RetriesExhausted as exc:
            result.error = describe_error(exc.original)
            result.attempts = exc.attempts
            consecutive_failures += 1
            if not is_transient_error(exc.original):
                report.aborted_reason = f"permanent database error in batch {number}"
                stop = True
            elif consecutive_failures >= MAX_CONSECUTIVE_FAILED_BATCHES:
                report.aborted_reason = f"{consecutive_failures} batches in a row failed"
                stop = True
        result.seconds = time.perf_counter() - batch_started
        report.batches.append(result)

        say(format_batch_line(result))
        if on_batch is not None:
            on_batch(result)
        if stop:
            break

    try:
        with engine.connect() as conn:
            report.final_seeded_count = count_seeded_tours(conn, config.reference_prefix, config.count)
    except DBAPIError:
        report.final_seeded_count = None
    report.seconds = time.perf_counter() - started
    return report


# ---------------------------------------------------------------------------
# Text output
# ---------------------------------------------------------------------------

def format_batch_line(result: BatchResult) -> str:
    width = len(str(result.total_batches))
    head = f"[{result.batch_number:>{width}}/{result.total_batches}] {result.first_reference}..{result.last_reference}"
    if result.failed:
        return f"{head}  FAILED after {result.attempts} attempt(s): {result.error}"
    note = f"  (retried, {result.attempts} attempts; inserted count may be low)" if result.uncertain else ""
    return (
        f"{head}  inserted={result.inserted:,} skipped={result.skipped:,} "
        f"conflicts={result.conflicts:,} ({result.seconds:.1f}s){note}"
    )


def format_summary(report: SeedReport) -> list[str]:
    final = f"{report.final_seeded_count:,}" if report.final_seeded_count is not None else "unknown"
    lines = [
        "",
        "Seed summary",
        "------------",
        f"Database          : {report.database_name}",
        f"Requested tours   : {report.requested:,}",
        f"Destinations      : {report.destination_count} ({report.destinations_inserted} newly inserted)",
        f"Inserted records  : {report.inserted:,}",
        f"Skipped records   : {report.skipped:,} (already existed)",
        f"Conflicting rows  : {report.conflict_count:,}",
        f"Failed batches    : {len(report.failed_batches)}",
        f"Total time        : {report.seconds:.1f}s",
        f"Final seeded count: {final}",
    ]
    if report.uncertain_batches:
        lines.append(
            f"Note: {report.uncertain_batches} batch(es) needed a retry; their 'inserted' figure may be too low. "
            "The final seeded count above is authoritative."
        )
    for example in report.conflict_examples:
        lines.append(f"  CONFLICT {example}")
    for message in report.destination_conflicts[:MAX_CONFLICT_EXAMPLES]:
        lines.append(f"  DESTINATION CONFLICT {message}")
    if report.conflict_count:
        lines.append("Existing rows with different content were NOT changed. Check --seed / --reference-date.")
    if report.aborted_reason:
        lines.append(f"ABORTED: {report.aborted_reason}")
    if report.final_count_problem:
        lines.append(f"FINAL COUNT PROBLEM: {report.final_count_problem}")
    return lines


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def _bounded_int(name: str, minimum: int, maximum: int) -> Callable[[str], int]:
    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a whole number, got {value!r}") from None
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f"{name} must be between {minimum:,} and {maximum:,}")
        return number

    return parse


def _iso_date(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise argparse.ArgumentTypeError("reference date must look like YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a real calendar date") from None
    if not date(2000, 1, 1) <= parsed <= date(2100, 12, 31):
        raise argparse.ArgumentTypeError("reference date must be between 2000-01-01 and 2100-12-31")
    return parsed


def _prefix(value: str) -> str:
    if not re.fullmatch(r"[A-Z]{2,8}", value):
        raise argparse.ArgumentTypeError("reference prefix must be 2-8 capital letters")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.seed_data",
        description="Seed realistic, reproducible travel tours (safe to run repeatedly).",
    )
    parser.add_argument("--count", type=_bounded_int("count", 1, MAX_COUNT), default=DEFAULT_COUNT,
                        help=f"number of tours (default {DEFAULT_COUNT:,})")  # fmt: skip
    parser.add_argument("--batch-size", type=_bounded_int("batch size", 1, MAX_BATCH_SIZE), default=DEFAULT_BATCH_SIZE,
                        help=f"rows per transaction (default {DEFAULT_BATCH_SIZE:,})")  # fmt: skip
    parser.add_argument("--seed", type=_bounded_int("seed", 0, 2_147_483_647), default=DEFAULT_SEED,
                        help=f"random seed (default {DEFAULT_SEED})")  # fmt: skip
    parser.add_argument("--reference-date", type=_iso_date, default=DEFAULT_REFERENCE_DATE,
                        help=f"YYYY-MM-DD used to place tour dates (default {DEFAULT_REFERENCE_DATE})")  # fmt: skip
    parser.add_argument("--target", choices=sorted(EXPECTED_DATABASES), default="development",
                        help="which database to write to (default development)")  # fmt: skip
    parser.add_argument("--reference-prefix", type=_prefix, default=DEFAULT_REFERENCE_PREFIX,
                        help="advanced: reference prefix; keep TRV for real data (tests use another)")  # fmt: skip
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and validate arguments. Invalid input exits with status 2."""
    return build_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        config = SeedConfig(
            count=args.count,
            batch_size=args.batch_size,
            seed=args.seed,
            reference_date=args.reference_date,
            reference_prefix=args.reference_prefix,
        )
    except ValueError as exc:
        build_parser().error(str(exc))

    engine: Engine | None = None
    try:
        engine = create_target_engine(args.target)
        report = run_seed(engine, config, args.target, log=lambda m: print(m, flush=True))
    except DatabaseSafetyError as exc:
        print(f"SAFETY ERROR: {exc}", file=sys.stderr)
        return EXIT_SAFETY
    except DBAPIError as exc:
        print(f"DATABASE ERROR: {describe_error(exc)}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        if engine is not None:
            engine.dispose()

    for line in format_summary(report):
        print(line)
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
