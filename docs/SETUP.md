# Installation and setup

## 1. Prerequisites

Install Python 3.14, PostgreSQL 18 and Git. Open PowerShell in the repository root. Ensure PostgreSQL is running on port 5432 (or adjust configuration). Commands below assume a fresh local setup; do not recreate existing databases or roles.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## 2. Provision PostgreSQL

Connect using an administrator account (adjust the executable path if needed):

```powershell
& 'C:\Program Files\PostgreSQL\18\bin\psql.exe' -h localhost -U postgres -d postgres
```

In psql, run the following on a fresh installation:

```sql
CREATE ROLE travel_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
\password travel_app
CREATE DATABASE travel_search OWNER travel_app;
CREATE DATABASE travel_search_test OWNER travel_app;
\q
```

Choose a strong local password when prompted. Both databases are owned by the application role in this fresh-install example so migrations can create tables and indexes without administrator privileges.

## 3. Configuration

```powershell
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"
code .env
```

Set `DB_USER=travel_app`, `DB_PASSWORD` to your chosen password, `DB_NAME=travel_search`, and `JWT_SECRET_KEY` to the generated value. Keep the remaining example defaults unless needed. Do not share the generated secret or commit `.env`. The default access-token lifetime is 30 minutes.

## 4. Migrate and seed

```powershell
$env:MIGRATION_TARGET = 'development'
python -m alembic upgrade head
python -m alembic current
python -m alembic check
python -m scripts.seed_data --count 120000 --batch-size 5000 --target development
python -m scripts.verify_data --count 120000 --target development
```

Expected migration head at Day 8: `fd1dd3a0a97b`. Repeat the same seed command to verify duplicate prevention. Keep the seed, reference date and prefix unchanged for identical reruns. Do not use the test database for development data.

## 5. Run the API

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `/health`, `/docs` and `/openapi.json` on `http://127.0.0.1:8000`. Use Ctrl+C to stop the server.

## 6. Run tests

In a separate activated PowerShell terminal, from the repository root:

```powershell
$env:TEST_DATABASE_URL = python -c "from app.config import get_settings; print(get_settings().database_url.set(database='travel_search_test').render_as_string(hide_password=False))"
$env:MIGRATION_TARGET = 'test'
python -m alembic upgrade head
python -m alembic check
python -m pytest -q
```

Keep the development database available for health checks. Database-backed test fixtures verify the separate test database name before writing. Environment variables are terminal-local; configure them again in a new terminal. Never print or share the test database URL because it contains credentials.

## 7. Reproduce benchmarks

Use the seeded development database. Run the database benchmark from the repository root:

```powershell
$env:MIGRATION_TARGET = 'development'
python -m benchmarks.run_performance
```

Start Uvicorn without reload, register a local benchmark account through Swagger, and run in another terminal:

```powershell
python -m benchmarks.run_api_performance --requests 200 --workers 5
Copy-Item benchmarks/day8_api_results.json benchmarks/day8_api_concurrent.json
python -m benchmarks.run_api_performance --requests 500 --workers 10
Copy-Item benchmarks/day8_api_results.json benchmarks/day8_api_high_load.json
```

The script prompts for credentials and runs a single-worker baseline plus the requested concurrency. It overwrites `day8_api_results.json`; the database benchmark also writes its results file. Back up committed evidence before rerunning if you need to preserve historical measurements.
