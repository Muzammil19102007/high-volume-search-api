"""Read-only verification of the seeded travel dataset.

Usage (from the project root)::

    python -m scripts.verify_data
    python -m scripts.verify_data --count 1000 --target test

The script only runs SELECT statements inside a READ ONLY transaction, so it
cannot change any data. Exit code 0 means every required check passed, 1 means
at least one required check failed, 4 means the database target was refused.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, distinct, func, select, text, tuple_
from sqlalchemy.exc import DBAPIError

from scripts.seed_data import (
    DESTINATIONS_TABLE,
    DEFAULT_COUNT,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_SAFETY,
    MAX_COUNT,
    TOURS,
    DatabaseSafetyError,
    _bounded_int,
    _prefix,
    assert_safe_database,
    create_target_engine,
    describe_error,
    EXPECTED_DATABASES,
)
from scripts.travel_data import (
    CATEGORIES,
    DEFAULT_REFERENCE_PREFIX,
    DESTINATIONS,
    MAX_CAPACITY,
    MAX_DURATION,
    MAX_PRICE,
    MIN_CAPACITY,
    MIN_DURATION,
    MIN_PRICE,
    make_reference,
)

PASS, FAIL, INFO = "PASS", "FAIL", "INFO"


@dataclass(frozen=True)
class CheckResult:
    """One line of the verification report."""

    name: str
    status: str  # PASS, FAIL or INFO (INFO never affects the exit code)
    detail: str


def _check(name: str, ok: bool, detail: str) -> CheckResult:
    return CheckResult(name, PASS if ok else FAIL, detail)


_SEEDED_WHERE = "t.tour_reference ~ :pattern AND t.tour_reference BETWEEN :first AND :last"

_AGGREGATE_SQL = text(
    f"""
    SELECT
        count(*)                                        AS seeded,
        min(t.price)                                    AS min_price,
        max(t.price)                                    AS max_price,
        min(t.duration_days)                            AS min_duration,
        max(t.duration_days)                            AS max_duration,
        min(t.rating)                                   AS min_rating,
        max(t.rating)                                   AS max_rating,
        min(t.group_capacity)                           AS min_capacity,
        max(t.group_capacity)                           AS max_capacity,
        count(*) FILTER (WHERE t.is_active)             AS active,
        count(*) FILTER (WHERE NOT t.is_active)         AS inactive,
        count(*) FILTER (WHERE t.end_date < t.start_date
                            OR (t.end_date - t.start_date + 1) <> t.duration_days) AS bad_dates,
        count(*) FILTER (WHERE t.available_seats < 0
                            OR t.available_seats > t.group_capacity)               AS bad_seats,
        count(*) FILTER (WHERE d.id IS NULL)            AS orphans,
        count(*) FILTER (WHERE t.search_vector IS NULL
                            OR length(t.search_vector) = 0)                        AS bad_vectors,
        count(DISTINCT d.id)                            AS destinations_used,
        count(DISTINCT d.country)                       AS countries_used
    FROM tours t
    LEFT JOIN destinations d ON d.id = t.destination_id
    WHERE {_SEEDED_WHERE}
    """
)

_CATEGORY_SQL = text(
    f"SELECT t.category, count(*) AS n FROM tours t WHERE {_SEEDED_WHERE} GROUP BY t.category ORDER BY t.category"
)

_MISSING_SQL = text(
    """
    SELECT g.n
    FROM generate_series(1, :count) AS g(n)
    WHERE NOT EXISTS (
        SELECT 1 FROM tours t WHERE t.tour_reference = :prefix || '-' || lpad(g.n::text, 6, '0')
    )
    ORDER BY g.n
    LIMIT 5
    """
)

_MISSING_COUNT_SQL = text(
    """
    SELECT count(*)
    FROM generate_series(1, :count) AS g(n)
    WHERE NOT EXISTS (
        SELECT 1 FROM tours t WHERE t.tour_reference = :prefix || '-' || lpad(g.n::text, 6, '0')
    )
    """
)


def run_checks(conn: Connection, count: int, prefix: str) -> list[CheckResult]:
    """Run every verification query (SELECT only) and return the results."""
    results: list[CheckResult] = []
    params = {
        "pattern": f"^{prefix}-[0-9]{{6}}$",
        "first": make_reference(prefix, 1),
        "last": make_reference(prefix, count),
    }

    total, distinct_refs = conn.execute(
        select(func.count(), func.count(distinct(TOURS.c.tour_reference)))
    ).one()
    row = conn.execute(_AGGREGATE_SQL, params).one()
    seeded = row.seeded

    results.append(CheckResult("Total tours in table", INFO, f"{total:,}"))
    results.append(_check("Seeded tour count", seeded == count, f"{seeded:,} found, {count:,} expected"))
    results.append(_check("Unique tour references", distinct_refs == total, f"{distinct_refs:,} unique of {total:,}"))
    results.append(_check("Duplicate reference count", total - distinct_refs == 0, str(total - distinct_refs)))

    # Destinations and countries from the catalogue.
    keys = [d.key for d in DESTINATIONS]
    cols = DESTINATIONS_TABLE.c
    present, present_countries = conn.execute(
        select(func.count(), func.count(distinct(cols.country))).where(tuple_(cols.country, cols.name).in_(keys))
    ).one()
    expected_countries = len({d.country for d in DESTINATIONS})
    results.append(_check("Catalogue destinations present", present == len(DESTINATIONS),
                          f"{present} found, {len(DESTINATIONS)} expected"))  # fmt: skip
    results.append(_check("Catalogue countries present", present_countries == expected_countries,
                          f"{present_countries} found, {expected_countries} expected"))  # fmt: skip
    results.append(CheckResult("Destinations used by seeded tours", INFO, str(row.destinations_used)))
    results.append(CheckResult("Countries used by seeded tours", INFO, str(row.countries_used)))

    # Category distribution.
    distribution = {r.category: r.n for r in conn.execute(_CATEGORY_SQL, params)}
    invalid = sorted(set(distribution) - set(CATEGORIES))
    results.append(_check("Only valid categories", not invalid, "none invalid" if not invalid else f"invalid: {invalid}"))
    summary = ", ".join(f"{name}={distribution.get(name, 0):,}" for name in CATEGORIES)
    if count >= 1000:
        missing_categories = [name for name in CATEGORIES if distribution.get(name, 0) == 0]
        results.append(_check("All 10 categories present", not missing_categories, summary))
    else:
        results.append(CheckResult("Category distribution", INFO, summary))

    # Value ranges (only meaningful when seeded rows exist).
    if seeded:
        results.append(_check("Price range", MIN_PRICE <= row.min_price and row.max_price <= MAX_PRICE,
                              f"INR {row.min_price:,.2f} to INR {row.max_price:,.2f}"))  # fmt: skip
        results.append(_check("Duration range", MIN_DURATION <= row.min_duration and row.max_duration <= MAX_DURATION,
                              f"{row.min_duration} to {row.max_duration} days"))  # fmt: skip
        results.append(_check("Rating range", 0 <= row.min_rating and row.max_rating <= 5,
                              f"{row.min_rating} to {row.max_rating}"))  # fmt: skip
        results.append(_check("Group capacity range", MIN_CAPACITY <= row.min_capacity and row.max_capacity <= MAX_CAPACITY,
                              f"{row.min_capacity} to {row.max_capacity}"))  # fmt: skip
    else:
        results.append(CheckResult("Value ranges", FAIL, "no seeded rows to check"))

    results.append(CheckResult("Active tours", INFO, f"{row.active:,}"))
    results.append(CheckResult("Inactive tours", INFO, f"{row.inactive:,}"))
    if count >= 100:
        results.append(_check("Both active and inactive tours exist", row.active > 0 and row.inactive > 0,
                              f"active={row.active:,}, inactive={row.inactive:,}"))  # fmt: skip

    results.append(_check("Invalid dates", row.bad_dates == 0, str(row.bad_dates)))
    results.append(_check("Invalid available seats", row.bad_seats == 0, str(row.bad_seats)))
    results.append(_check("Missing destination relationships", row.orphans == 0, str(row.orphans)))
    results.append(_check("Generated search vectors", row.bad_vectors == 0, f"{row.bad_vectors} empty or missing"))

    missing_total = conn.execute(_MISSING_COUNT_SQL, {"count": count, "prefix": prefix}).scalar_one()
    detail = str(missing_total)
    if missing_total:
        first_missing = [make_reference(prefix, r.n) for r in conn.execute(_MISSING_SQL, {"count": count, "prefix": prefix})]
        detail += f" (first missing: {', '.join(first_missing)})"
    results.append(_check("Missing expected seed references", missing_total == 0, detail))
    return results


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.verify_data",
        description="Read-only verification of the seeded travel dataset.",
    )
    parser.add_argument("--count", type=_bounded_int("count", 1, MAX_COUNT), default=DEFAULT_COUNT,
                        help=f"expected number of seeded tours (default {DEFAULT_COUNT:,})")  # fmt: skip
    parser.add_argument("--target", choices=sorted(EXPECTED_DATABASES), default="development",
                        help="which database to check (default development)")  # fmt: skip
    parser.add_argument("--reference-prefix", type=_prefix, default=DEFAULT_REFERENCE_PREFIX,
                        help="advanced: reference prefix (default TRV)")  # fmt: skip
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    engine = None
    try:
        engine = create_target_engine(args.target)
        database = assert_safe_database(engine, args.target)
        with engine.connect() as conn:
            # First statement of the transaction: everything after it is read-only.
            conn.execute(text("SET TRANSACTION READ ONLY"))
            results = run_checks(conn, args.count, args.reference_prefix)
            conn.rollback()
    except DatabaseSafetyError as exc:
        print(f"SAFETY ERROR: {exc}", file=sys.stderr)
        return EXIT_SAFETY
    except DBAPIError as exc:
        print(f"DATABASE ERROR: {describe_error(exc)}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        if engine is not None:
            engine.dispose()

    print(f"Verifying database: {database} (expecting {args.count:,} tours, prefix {args.reference_prefix})")
    print("-" * 78)
    for result in results:
        print(f"[{result.status}] {result.name}: {result.detail}")
    failures = [r for r in results if r.status == FAIL]
    print("-" * 78)
    if failures:
        print(f"RESULT: FAIL ({len(failures)} required check(s) failed)")
        return EXIT_FAILED
    print("RESULT: PASS (all required checks passed)")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
