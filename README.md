# High-volume Travel Search API

A FastAPI and PostgreSQL backend for a boutique group-tour travel agency, developed for the Stage 2 internship task. It supports authenticated full-text search, filters, sorting and signed cursor pagination over a deterministic dataset of 120,000 synthetic tours.

## Features

- Weighted English full-text search using PostgreSQL TSVECTOR and GIN indexes, including a partial index for active tours.
- Exact case-insensitive destination, country and category filters, inclusive price, duration and departure-date ranges, minimum rating and available seats.
- Eight sorting options with tour ID as a deterministic tie-breaker.
- JWT bearer authentication, Argon2id password hashing and role checks.
- Retry-safe seed generation and unique email registration; reusable transactional idempotency service for future authenticated database mutations.
- Alembic migrations, validation, structured errors and interactive OpenAPI documentation.

## Quick start (Windows PowerShell)

Prerequisites: Python 3.14 (tested version), PostgreSQL 18, Git. Run commands from the repository root. See [setup guide](docs/SETUP.md) for database provisioning and test setup.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Configure `.env` with your database credentials and a generated JWT secret as described in the setup guide. Create the development database before continuing.

```powershell
$env:MIGRATION_TARGET = 'development'
python -m alembic upgrade head
python -m scripts.seed_data --count 120000 --batch-size 5000 --target development
python -m scripts.verify_data --count 120000 --target development
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [Swagger UI](http://127.0.0.1:8000/docs), register a customer, log in, then click Authorize and paste the access token (without the Bearer prefix). Try the search endpoint with `q=beach Goa`.

## API overview

| Method | Endpoint | Authentication | Purpose |
|---|---|---|---|
| GET | `/health` | No | Service and database health |
| POST | `/api/v1/auth/register` | No | Create customer account |
| POST | `/api/v1/auth/login` | No | Obtain access token |
| GET | `/api/v1/auth/me` | Bearer | Current user profile |
| GET | `/api/v1/tours/search` | Bearer | Search active tours |

See [API guide](docs/API.md) for parameters, examples, errors and pagination. Live OpenAPI JSON: `http://127.0.0.1:8000/openapi.json`. ReDoc: `http://127.0.0.1:8000/redoc`.

## Architecture

```text
Client -> FastAPI routers -> validation / authentication -> services
       -> SQLAlchemy + psycopg -> PostgreSQL
```

Tables: `destinations`, `tours`, `users`, `idempotency_keys`. Alembic manages the schema. Search first filters and ranks candidate IDs in a materialized CTE, then retrieves page details. Cursors are signed and bound to the query and filters; traversal assumes matching data and sort keys remain unchanged.

## Testing and performance

Configure the separate `travel_search_test` database using the setup guide before running `python -m pytest -q`. The last local regression run reported 376 passing tests and one dependency deprecation warning.

| Recorded Day 8 metric | Result |
|---|---:|
| Seeded tours | 120,000 |
| Database scenarios consistently under 100 ms | 13/14 |
| Common-keyword mean / maximum | 117.297 / 152.920 ms |
| Pagination | 50 pages, 1,000 unique tours |
| Recorded HTTP requests / failures | 1,400 / 0 |
| 10-worker HTTP mean / P95 | 121.47 / 211.59 ms |
| 10-worker throughput | 81.15 requests/s |

See [performance report](benchmarks/PERFORMANCE.md) and JSON evidence in `benchmarks/`. These are local measurements, not production guarantees. The common-keyword scenario does not yet meet the database target. HTTP latency is distinct from database execution time.

## Retry safety and deployment notes

Search is read-only. Seed reruns use deterministic references and conflict handling to avoid duplicate records. Registration rejects duplicate email with HTTP 409; it does not replay a lost response. The reusable idempotency service is tested but not exposed by a mutation endpoint. Use HTTPS, secure secret storage and shared rate limiting at deployment; these infrastructure controls are not provided by this local application. Never commit `.env`, credentials or access tokens.
