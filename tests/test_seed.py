"""Tests for the Day 3 seed system.

Two kinds of tests live here:

* Unit tests - pure Python, no database (generator, catalogue, CLI parsing).
* Integration tests - use ONLY the travel_search_test database. Every
  integration test uses the reference prefix SEEDTEST, so the rows it creates
  can never be confused with real TRV-... rows, and cleanup deletes only
  SEEDTEST-... tours and destinations that the test itself created.
"""

from __future__ import annotations

import statistics
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, exists, func, inspect, select, text, tuple_, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError

from scripts import seed_data, verify_data
from scripts.seed_data import (
    DESTINATIONS_TABLE,
    TOURS,
    DatabaseSafetyError,
    RetryPolicy,
    SeedConfig,
)
from scripts.travel_data import (
    CATEGORIES,
    DEFAULT_REFERENCE_DATE,
    DEFAULT_SEED,
    DESTINATIONS,
    FINGERPRINT_FIELDS,
    generate_tour,
    iter_tour_batches,
)

TEST_PREFIX = "SEEDTEST"
FAST_RETRY = RetryPolicy(max_attempts=3, base_delay=0.0)


def _no_sleep(_seconds: float) -> None:
    return None


# ===========================================================================
# Unit tests (no database)
# ===========================================================================

SAMPLE = [generate_tour(i) for i in range(1, 3001)]


def test_generation_is_deterministic() -> None:
    assert generate_tour(42) == generate_tour(42)
    assert generate_tour(42, seed=1) != generate_tour(42, seed=2)
    assert [generate_tour(i) for i in range(1, 50)] == [generate_tour(i) for i in range(1, 50)]


def test_references_are_unique_and_formatted() -> None:
    references = [tour.reference for tour in SAMPLE]
    assert len(set(references)) == len(references)
    assert references[0] == "TRV-000001"
    assert generate_tour(120_000).reference == "TRV-120000"


def test_destination_catalogue_is_realistic() -> None:
    assert len(DESTINATIONS) == 150
    assert len({d.country for d in DESTINATIONS}) == 30
    assert len({d.key for d in DESTINATIONS}) == 150
    for d in DESTINATIONS:
        assert d.name.strip() and d.country.strip() and d.region.strip()
        assert len(d.attractions) >= 3 and len(d.activities) >= 2
        assert d.categories and set(d.categories) <= set(CATEGORIES)
    used = Counter(category for d in DESTINATIONS for category in d.categories)
    assert set(used) == set(CATEGORIES)
    assert all(n >= 15 for n in used.values())


def test_categories_are_valid_and_match_destination() -> None:
    by_key = {d.key: d for d in DESTINATIONS}
    assert len(CATEGORIES) == 10
    for tour in SAMPLE:
        assert tour.category in CATEGORIES
        assert tour.category in by_key[tour.destination_key].categories
    assert {t.category for t in SAMPLE} == set(CATEGORIES)


def test_prices_and_ratings_are_valid() -> None:
    for tour in SAMPLE:
        assert isinstance(tour.price, Decimal)
        assert Decimal("3000.00") <= tour.price <= Decimal("350000.00")
        assert tour.price == tour.price.quantize(Decimal("0.01"))
        assert Decimal("0.0") <= tour.rating <= Decimal("5.0")
        assert tour.rating == tour.rating.quantize(Decimal("0.1"))


def test_duration_and_dates_are_valid() -> None:
    for tour in SAMPLE:
        assert 2 <= tour.duration_days <= 21
        assert tour.end_date >= tour.start_date
        assert (tour.end_date - tour.start_date).days + 1 == tour.duration_days


def test_capacity_and_available_seats_are_valid() -> None:
    for tour in SAMPLE:
        assert 5 <= tour.group_capacity <= 50
        assert 0 <= tour.available_seats <= tour.group_capacity


def test_dates_follow_the_reference_date() -> None:
    later = date(2027, 6, 1)
    a, b = generate_tour(7), generate_tour(7, reference_date=later)
    assert (b.start_date - a.start_date) == (later - DEFAULT_REFERENCE_DATE)


def test_distributions_are_not_uniform() -> None:
    counts = Counter(t.category for t in SAMPLE)
    assert max(counts.values()) / min(counts.values()) > 1.5
    prices = [t.price for t in SAMPLE]
    assert statistics.median(prices) < statistics.mean(prices)  # right-skewed
    assert any(t.is_active for t in SAMPLE) and any(not t.is_active for t in SAMPLE)
    assert len({t.duration_days for t in SAMPLE}) > 10
    assert any(t.available_seats == 0 for t in SAMPLE)


def test_text_is_travel_specific_and_searchable() -> None:
    for tour in SAMPLE[:500]:
        country, name = tour.destination_key[0], tour.destination_key[1]
        assert name in tour.title
        assert name in tour.description and country in tour.description
        assert len(tour.description) > 150 and len(tour.title) <= 200
        assert "lorem" not in tour.description.lower()


def test_generation_is_independent_of_batch_size() -> None:
    expected = [generate_tour(i) for i in range(1, 251)]
    for batch_size in (1, 7, 50, 250, 1000):
        batches = list(iter_tour_batches(250, batch_size))
        assert [t for batch in batches for t in batch] == expected
        assert all(len(batch) <= batch_size for batch in batches)


@pytest.mark.parametrize(
    "args",
    [
        ["--count", "0"],
        ["--count", "-5"],
        ["--count", "abc"],
        ["--count", "1000000"],
        ["--batch-size", "0"],
        ["--batch-size", "50001"],
        ["--seed", "-1"],
        ["--reference-date", "2026-13-45"],
        ["--reference-date", "01/12/2026"],
        ["--target", "production"],
        ["--reference-prefix", "trv"],
    ],
)
def test_invalid_cli_arguments_are_rejected(args: list[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        seed_data.parse_args(args)
    assert exc_info.value.code == 2


def test_cli_defaults_match_requirements() -> None:
    args = seed_data.parse_args([])
    assert args.count == 120_000 and args.batch_size == 5_000
    assert args.target == "development" and args.reference_prefix == "TRV"
    assert args.seed == DEFAULT_SEED and args.reference_date == DEFAULT_REFERENCE_DATE


def test_transient_and_permanent_errors_are_classified() -> None:
    class FakeOrig(Exception):
        def __init__(self, sqlstate: str | None) -> None:
            super().__init__("fake")
            self.sqlstate = sqlstate

    assert seed_data.is_transient_error(OperationalError("x", {}, FakeOrig("40001")))
    assert seed_data.is_transient_error(OperationalError("x", {}, FakeOrig("40P01")))
    assert seed_data.is_transient_error(OperationalError("x", {}, FakeOrig(None)))
    assert not seed_data.is_transient_error(OperationalError("x", {}, FakeOrig("28P01")))  # bad password
    assert not seed_data.is_transient_error(IntegrityError("x", {}, FakeOrig("23505")))
    assert not seed_data.is_transient_error(ValueError("not a database error"))


def test_invalid_seed_config_is_rejected() -> None:
    for bad in (dict(count=0), dict(batch_size=0), dict(reference_prefix="abc")):
        with pytest.raises(ValueError):
            SeedConfig(**bad)


def _driver_error(sqlstate: str | None, message: str) -> Exception:
    """A fake psycopg-style error carrying a SQLSTATE and a message."""
    error = Exception(message)
    error.sqlstate = sqlstate  # type: ignore[attr-defined]
    return error


@pytest.mark.parametrize(
    ("final_count", "conflicts", "expected_exit"),
    [
        (100, 0, seed_data.EXIT_OK),
        (100, 3, seed_data.EXIT_CONFLICTS),  # conflict reporting is preserved
        (None, 0, seed_data.EXIT_FAILED),  # unknown final count
        (None, 3, seed_data.EXIT_FAILED),  # unknown wins over conflicts
        (99, 0, seed_data.EXIT_FAILED),  # incomplete
        (0, 0, seed_data.EXIT_FAILED),
        (101, 0, seed_data.EXIT_FAILED),  # more than requested is also not "equal"
    ],
)
def test_exit_code_requires_a_matching_final_count(final_count, conflicts, expected_exit) -> None:
    report = seed_data.SeedReport(
        database_name="travel_search_test",
        requested=100,
        conflict_count=conflicts,
        final_seeded_count=final_count,
    )
    assert report.exit_code == expected_exit
    if expected_exit == seed_data.EXIT_FAILED:
        assert report.final_count_problem or report.aborted_reason or report.failed_batches
    else:
        assert report.final_count_problem is None


def test_summary_explains_unknown_and_incomplete_counts() -> None:
    unknown = seed_data.SeedReport(database_name="d", requested=100, final_seeded_count=None)
    incomplete = seed_data.SeedReport(database_name="d", requested=100, final_seeded_count=99)
    assert any("could not be determined" in line for line in seed_data.format_summary(unknown))
    assert any("does not match requested 100" in line for line in seed_data.format_summary(incomplete))


def test_describe_error_never_exposes_credentials() -> None:
    secret_messages = [
        # (sqlstate, message) - connection/auth/unclassified messages must be withheld entirely
        ("28P01", 'FATAL: password authentication failed for user "travel_app" host=db.internal password=s3cret'),
        ("08006", "connection to server at db.internal failed: postgresql+psycopg://travel_app:s3cret@db.internal/travel_search"),
        (None, "could not translate host name; dsn=postgresql://travel_app:s3cret@db.internal:5432/travel_search"),
        # messages that ARE printed must be redacted
        ("23514", "check failed; conninfo postgresql://travel_app:s3cret@db.internal/x password=s3cret host=db.internal"),
        ("22001", "value too long; user=travel_app token: s3cret dbname=travel_search"),
    ]
    for sqlstate, message in secret_messages:
        # Secrets are also placed in the SQL parameters, which must never be printed.
        error = OperationalError("INSERT ... password=s3cret", {"password": "s3cret"}, _driver_error(sqlstate, message))
        text_out = seed_data.describe_error(error)
        for leaked in ("s3cret", "db.internal", "travel_app", "travel_search"):
            assert leaked not in text_out, (sqlstate, text_out)
        assert "INSERT" not in text_out  # statement text is never included

    # A harmless message keeps its useful part.
    harmless = IntegrityError("x", {}, _driver_error("23505", "duplicate key value violates unique constraint"))
    assert "duplicate key value" in seed_data.describe_error(harmless)
    assert "SQLSTATE 23505" in seed_data.describe_error(harmless)


def test_find_conflicts_never_passes_a_skipped_row_that_vanished() -> None:
    tours = [generate_tour(i, prefix=TEST_PREFIX) for i in range(1, 6)]
    dest_ids = {tour.destination_key: 1 for tour in tours}

    class FakeConnection:
        """Returns only the rows we choose, like a SELECT that missed some references."""

        def __init__(self, rows: list[tuple]) -> None:
            self.rows = rows

        def execute(self, _statement):
            return self.rows

    identical = [(t.reference, *t.fingerprint(1)) for t in tours[:2]]  # 1-2 exist and match
    tampered = (tours[2].reference, *[("Tampered" if f == "title" else v)
                                      for f, v in zip(FINGERPRINT_FIELDS, tours[2].fingerprint(1))])  # fmt: skip
    # tours[3] and tours[4] are "skipped by ON CONFLICT" but absent from the SELECT.
    conflicts = seed_data._find_conflicts(FakeConnection([*identical, tampered]), tours, dest_ids)

    assert conflicts == [
        (tours[2].reference, ("title",)),
        (tours[3].reference, (seed_data.UNVERIFIED_FIELD,)),
        (tours[4].reference, (seed_data.UNVERIFIED_FIELD,)),
    ]
    assert "not found" in seed_data.describe_conflict(tours[3].reference, (seed_data.UNVERIFIED_FIELD,))
    # Nothing returned at all: every skipped reference must be reported.
    assert len(seed_data._find_conflicts(FakeConnection([]), tours, dest_ids)) == 5


def test_target_url_must_match_expected_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://user:topsecret@localhost/travel_search")
    with pytest.raises(DatabaseSafetyError) as error:
        seed_data.resolve_database_url("test")
    assert "topsecret" not in str(error.value)

    monkeypatch.setattr(
        seed_data, "get_settings",
        lambda: SimpleNamespace(database_url=make_url("postgresql+psycopg://u:p@localhost/travel_search_test")),
    )  # fmt: skip
    with pytest.raises(DatabaseSafetyError):
        seed_data.resolve_database_url("development")


def test_cli_refuses_test_target_pointing_at_development(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://user:topsecret@localhost/travel_search")
    assert seed_data.main(["--count", "10", "--target", "test"]) == seed_data.EXIT_SAFETY
    captured = capsys.readouterr()
    assert "topsecret" not in captured.out + captured.err


# ===========================================================================
# Integration tests (travel_search_test only)
# ===========================================================================

@pytest.fixture(scope="module")
def engine():
    """Engine for travel_search_test; the connected database is verified."""
    try:
        eng = seed_data.create_target_engine("test")
    except DatabaseSafetyError as exc:
        pytest.fail(f"Test database is not configured safely: {exc}")
    seed_data.assert_safe_database(eng, "test")  # SELECT current_database() must be travel_search_test
    if not inspect(eng).has_table("tours"):
        pytest.fail("travel_search_test has no tours table; run 'alembic upgrade head' against it first")
    yield eng
    eng.dispose()


def _catalogue_ids(conn) -> dict[tuple[str, str], int]:
    cols = DESTINATIONS_TABLE.c
    keys = [d.key for d in DESTINATIONS]
    rows = conn.execute(select(cols.country, cols.name, cols.id).where(tuple_(cols.country, cols.name).in_(keys)))
    return {(r.country, r.name): r.id for r in rows}


def _delete_test_tours(engine) -> None:
    with engine.begin() as conn:
        conn.execute(delete(TOURS).where(TOURS.c.tour_reference.like(f"{TEST_PREFIX}-%")))


@pytest.fixture()
def clean_seed_data(engine):
    """Remove only SEEDTEST tours and only destinations this test created."""
    with engine.connect() as conn:
        existing_before = set(_catalogue_ids(conn))
    _delete_test_tours(engine)
    yield
    _delete_test_tours(engine)
    with engine.begin() as conn:
        created = [i for key, i in _catalogue_ids(conn).items() if key not in existing_before]
        if created:
            has_tours = exists().where(TOURS.c.destination_id == DESTINATIONS_TABLE.c.id)
            conn.execute(delete(DESTINATIONS_TABLE).where(DESTINATIONS_TABLE.c.id.in_(created), ~has_tours))


def _config(count: int, batch_size: int, **overrides) -> SeedConfig:
    return SeedConfig(count=count, batch_size=batch_size, reference_prefix=TEST_PREFIX, **overrides)


def _seed(engine, count: int, batch_size: int, **overrides) -> seed_data.SeedReport:
    return seed_data.run_seed(
        engine, _config(count, batch_size, **overrides), "test", retry=FAST_RETRY, sleep=_no_sleep
    )


def _test_row_count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(
            select(func.count()).select_from(TOURS).where(TOURS.c.tour_reference.like(f"{TEST_PREFIX}-%"))
        ).scalar_one()


def _test_rows(engine) -> list[tuple]:
    columns = [TOURS.c.tour_reference, *(TOURS.c[name] for name in FINGERPRINT_FIELDS)]
    columns += [TOURS.c.available_seats, TOURS.c.rating, TOURS.c.is_active]
    with engine.connect() as conn:
        stmt = select(*columns).where(TOURS.c.tour_reference.like(f"{TEST_PREFIX}-%")).order_by(TOURS.c.tour_reference)
        return [tuple(row) for row in conn.execute(stmt)]


def test_connected_database_is_the_test_database(engine) -> None:
    with engine.connect() as conn:
        assert conn.execute(text("SELECT current_database()")).scalar_one() == "travel_search_test"


def test_small_dataset_insertion(engine, clean_seed_data) -> None:
    report = _seed(engine, 250, 100)
    assert report.database_name == "travel_search_test"
    assert [b.attempted for b in report.batches] == [100, 100, 50]
    assert report.inserted == 250 and report.skipped == 0 and report.conflict_count == 0
    assert report.destination_count == 150 and not report.failed_batches
    assert report.final_seeded_count == 250 and _test_row_count(engine) == 250
    assert report.exit_code == seed_data.EXIT_OK


def test_repeated_execution_creates_no_duplicates(engine, clean_seed_data) -> None:
    first = _seed(engine, 300, 100)
    second = _seed(engine, 300, 100)
    assert first.inserted == 300
    assert second.inserted == 0 and second.skipped == 300 and second.conflict_count == 0
    assert second.destinations_inserted == 0
    assert _test_row_count(engine) == 300


def test_rows_do_not_depend_on_batch_size(engine, clean_seed_data) -> None:
    _seed(engine, 120, 50)
    rows_batch_50 = _test_rows(engine)
    _delete_test_tours(engine)
    _seed(engine, 120, 7)
    assert _test_rows(engine) == rows_batch_50


def test_interrupted_run_can_be_resumed(engine, clean_seed_data) -> None:
    class SimulatedCrash(Exception):
        pass

    def crash_after_two_batches(result: seed_data.BatchResult) -> None:
        if result.batch_number == 2:
            raise SimulatedCrash

    with pytest.raises(SimulatedCrash):
        seed_data.run_seed(
            engine, _config(500, 100), "test", on_batch=crash_after_two_batches, retry=FAST_RETRY, sleep=_no_sleep
        )
    assert _test_row_count(engine) == 200  # two committed batches survive

    resumed = _seed(engine, 500, 100)
    assert resumed.skipped == 200 and resumed.inserted == 300 and resumed.conflict_count == 0
    assert _test_row_count(engine) == 500


def test_concurrent_runs_do_not_create_duplicates(engine, clean_seed_data) -> None:
    barrier = threading.Barrier(2)

    def worker() -> seed_data.SeedReport:
        barrier.wait(timeout=30)
        return _seed(engine, 600, 200)

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = [future.result(timeout=300) for future in [pool.submit(worker), pool.submit(worker)]]

    assert _test_row_count(engine) == 600
    assert sum(r.inserted for r in reports) == 600  # each row inserted exactly once
    assert sum(r.skipped for r in reports) == 600
    assert all(r.conflict_count == 0 and not r.failed_batches for r in reports)
    with engine.connect() as conn:
        refs, distinct_refs = conn.execute(
            select(func.count(), func.count(func.distinct(TOURS.c.tour_reference))).where(
                TOURS.c.tour_reference.like(f"{TEST_PREFIX}-%")
            )
        ).one()
    assert refs == distinct_refs == 600
    with engine.connect() as conn:
        assert len(_catalogue_ids(conn)) == 150  # no duplicate destinations either


def test_different_reference_date_is_reported_as_conflict(engine, clean_seed_data) -> None:
    _seed(engine, 40, 20)
    before = _test_rows(engine)
    report = _seed(engine, 40, 20, reference_date=date(2027, 3, 1))
    assert report.inserted == 0 and report.conflict_count == 40
    assert report.exit_code == seed_data.EXIT_CONFLICTS
    assert report.conflict_examples and "start_date" in report.conflict_examples[0]
    assert _test_rows(engine) == before  # existing rows were not overwritten


def test_different_seed_is_reported_as_conflict(engine, clean_seed_data) -> None:
    _seed(engine, 40, 20, seed=1)
    report = _seed(engine, 40, 20, seed=2)
    assert report.inserted == 0 and report.conflict_count > 0


def test_tampered_row_is_detected_but_operational_changes_are_not(engine, clean_seed_data) -> None:
    _seed(engine, 30, 30)
    with engine.begin() as conn:
        conn.execute(update(TOURS).where(TOURS.c.tour_reference == f"{TEST_PREFIX}-000005").values(title="Tampered"))
        # Bookings, reviews and deactivation are normal live changes, not conflicts.
        conn.execute(
            update(TOURS)
            .where(TOURS.c.tour_reference == f"{TEST_PREFIX}-000006")
            .values(available_seats=0, is_active=False, rating=Decimal("1.5"))
        )
    report = _seed(engine, 30, 30)
    assert report.inserted == 0 and report.conflict_count == 1
    assert report.conflict_examples == [f"{TEST_PREFIX}-000005: differs in title"]
    with engine.connect() as conn:
        title = conn.execute(select(TOURS.c.title).where(TOURS.c.tour_reference == f"{TEST_PREFIX}-000005")).scalar_one()
    assert title == "Tampered"


def test_transient_error_is_retried_and_outcome_stays_correct(engine, clean_seed_data, monkeypatch) -> None:
    real = seed_data._insert_batch_once
    calls = {"n": 0}

    def flaky(eng, tours, dest_ids):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("INSERT", {}, type("E", (Exception,), {"sqlstate": "40P01"})("deadlock"))
        return real(eng, tours, dest_ids)

    monkeypatch.setattr(seed_data, "_insert_batch_once", flaky)
    report = _seed(engine, 50, 50)
    assert calls["n"] == 2 and report.batches[0].attempts == 2
    assert report.inserted == 50 and _test_row_count(engine) == 50


def test_uncertain_commit_is_safe_after_retry(engine, clean_seed_data, monkeypatch) -> None:
    """The first attempt commits but the 'acknowledgement' is lost; the retry must not duplicate."""
    real = seed_data._insert_batch_once
    calls = {"n": 0}

    def commit_then_lose_connection(eng, tours, dest_ids):
        outcome = real(eng, tours, dest_ids)
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("COMMIT", {}, type("E", (Exception,), {"sqlstate": "08006"})("connection lost"))
        return outcome

    monkeypatch.setattr(seed_data, "_insert_batch_once", commit_then_lose_connection)
    # The first call commits for real, then the fake error is raised.
    report = _seed(engine, 40, 40)
    assert _test_row_count(engine) == 40  # no duplicates, nothing missing
    assert report.batches[0].uncertain and report.uncertain_batches == 1
    assert report.final_seeded_count == 40


def test_permanent_error_is_not_retried(engine, clean_seed_data, monkeypatch) -> None:
    calls = {"n": 0}

    def broken(eng, tours, dest_ids):
        calls["n"] += 1
        raise IntegrityError("INSERT", {}, type("E", (Exception,), {"sqlstate": "23514"})("check violation"))

    monkeypatch.setattr(seed_data, "_insert_batch_once", broken)
    report = _seed(engine, 100, 50)
    assert calls["n"] == 1  # one attempt, then the run stops
    assert len(report.failed_batches) == 1 and report.aborted_reason
    assert report.exit_code == seed_data.EXIT_FAILED


def test_transient_retries_are_bounded(engine, clean_seed_data, monkeypatch) -> None:
    calls = {"n": 0}

    def always_down(eng, tours, dest_ids):
        calls["n"] += 1
        raise OperationalError("INSERT", {}, type("E", (Exception,), {"sqlstate": "08006"})("down"))

    monkeypatch.setattr(seed_data, "_insert_batch_once", always_down)
    report = _seed(engine, 100, 10)  # 10 batches, but the run gives up after 3 failed batches
    assert calls["n"] == FAST_RETRY.max_attempts * seed_data.MAX_CONSECUTIVE_FAILED_BATCHES
    assert len(report.failed_batches) == seed_data.MAX_CONSECUTIVE_FAILED_BATCHES
    assert report.aborted_reason and _test_row_count(engine) == 0


def test_wrong_target_is_refused_before_any_write(engine, clean_seed_data) -> None:
    with engine.connect() as conn:
        destinations_before = conn.execute(select(func.count()).select_from(DESTINATIONS_TABLE)).scalar_one()
    with pytest.raises(DatabaseSafetyError):
        seed_data.assert_safe_database(engine, "development")  # connected to the test database
    with pytest.raises(DatabaseSafetyError):
        seed_data.run_seed(engine, _config(10, 10), "development")
    with engine.connect() as conn:
        destinations_after = conn.execute(select(func.count()).select_from(DESTINATIONS_TABLE)).scalar_one()
    assert destinations_after == destinations_before and _test_row_count(engine) == 0


def test_unknown_final_count_makes_the_run_fail(engine, clean_seed_data, monkeypatch, capsys) -> None:
    def count_query_fails(*_args, **_kwargs):
        raise OperationalError("SELECT count(*)", {}, _driver_error("08006", "connection lost"))

    monkeypatch.setattr(seed_data, "count_seeded_tours", count_query_fails)
    report = _seed(engine, 30, 30)
    assert report.inserted == 30 and not report.failed_batches  # the inserts themselves worked
    assert report.final_seeded_count is None
    assert report.exit_code == seed_data.EXIT_FAILED

    code = seed_data.main(["--count", "30", "--batch-size", "30", "--target", "test", "--reference-prefix", TEST_PREFIX])
    assert code == seed_data.EXIT_FAILED  # the command line also fails, not just the report
    assert "could not be determined" in capsys.readouterr().out


def test_incomplete_final_count_makes_the_run_fail(engine, clean_seed_data, monkeypatch) -> None:
    monkeypatch.setattr(seed_data, "count_seeded_tours", lambda *_a, **_k: 29)
    report = _seed(engine, 30, 30)
    assert report.final_seeded_count == 29
    assert report.exit_code == seed_data.EXIT_FAILED
    assert "does not match requested 30" in report.final_count_problem


def test_count_helper_sees_missing_rows_and_rerun_repairs_them(engine, clean_seed_data) -> None:
    """No monkeypatching: the real count query reports a short count, and a rerun fixes it."""
    _seed(engine, 30, 30)
    with engine.begin() as conn:
        conn.execute(delete(TOURS).where(TOURS.c.tour_reference == f"{TEST_PREFIX}-000030"))
    with engine.connect() as conn:
        assert seed_data.count_seeded_tours(conn, TEST_PREFIX, 30) == 29
    report = _seed(engine, 30, 30)  # inserts only the missing row
    assert report.inserted == 1 and report.skipped == 29
    assert report.final_seeded_count == 30 and report.exit_code == seed_data.EXIT_OK


def test_generated_search_vectors_find_destination_and_country(engine, clean_seed_data) -> None:
    _seed(engine, 60, 60)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT t.tour_reference,
                       t.search_vector @@ plainto_tsquery('english', d.name)    AS finds_destination,
                       t.search_vector @@ plainto_tsquery('english', d.country) AS finds_country,
                       length(t.search_vector)                                  AS lexemes
                FROM tours t JOIN destinations d ON d.id = t.destination_id
                WHERE t.tour_reference LIKE :pattern
                """
            ),
            {"pattern": f"{TEST_PREFIX}-%"},
        ).all()
    assert len(rows) == 60
    assert all(r.lexemes > 0 and r.finds_destination and r.finds_country for r in rows)


def test_cli_run_prints_progress_without_secrets(engine, clean_seed_data, capsys) -> None:
    password = seed_data.resolve_database_url("test").password
    code = seed_data.main(["--count", "25", "--batch-size", "10", "--target", "test", "--reference-prefix", TEST_PREFIX])
    output = capsys.readouterr().out
    assert code == 0
    for expected in ("travel_search_test", "Requested tours", "Inserted records", "Skipped records",
                     "Failed batches", "Total time", "Final seeded count"):  # fmt: skip
        assert expected in output
    if password:
        assert password not in output


def test_verify_script_passes_and_is_read_only(engine, clean_seed_data, capsys) -> None:
    _seed(engine, 25, 25)
    args = ["--count", "25", "--target", "test", "--reference-prefix", TEST_PREFIX]
    rows_before = _test_rows(engine)
    assert verify_data.main(args) == 0
    assert "RESULT: PASS" in capsys.readouterr().out
    assert _test_rows(engine) == rows_before

    with engine.begin() as conn:  # remove one seeded row -> a required check must fail
        conn.execute(delete(TOURS).where(TOURS.c.tour_reference == f"{TEST_PREFIX}-000010"))
    assert verify_data.main(args) == 1
    out = capsys.readouterr().out
    assert "RESULT: FAIL" in out and f"{TEST_PREFIX}-000010" in out
