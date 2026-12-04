# API reference

Base URL: `http://127.0.0.1:8000`. Interactive Swagger: `/docs`; OpenAPI JSON: `/openapi.json`; ReDoc: `/redoc`.

## Health

`GET /health` — public. Returns `status`, `database`, `version`. HTTP 200 when healthy; HTTP 503 with degraded/down status when the database is unavailable.

## Register

`POST /api/v1/auth/register` — public, JSON body:

```json
{"email":"demo@example.com","password":"your-local-passphrase"}
```

Email is trimmed and lowercased; password must be 12–128 characters and is not trimmed. Extra fields are rejected. Creates a customer only. HTTP 201 returns `id`, `email`, `role`, `is_active`, `created_at`. Duplicate email: 409. Invalid input: 422. If a registration response is lost, try login rather than creating another account.

## Login

`POST /api/v1/auth/login` — public, JSON body with email and password. HTTP 200 returns `access_token`, `token_type` (`bearer`), and `expires_in` (seconds). Invalid credentials or inactive account: 401. Invalid input: 422. Send the token as `Authorization: Bearer <access_token>` on protected endpoints. Login responses are not cacheable.

## Current user

`GET /api/v1/auth/me` — bearer token required. HTTP 200 returns the same public user fields as registration. Missing, expired or invalid credentials: 401.

## Tour search

`GET /api/v1/tours/search` — bearer token required; customer, agent and admin roles permitted. Returns active tours only.

| Parameter | Type / constraint | Meaning |
|---|---|---|
| q | Required string, 1–200 characters | English full-text query |
| destination | String, max 120 | Exact case-insensitive name |
| country | String, max 80 | Exact case-insensitive country |
| category | String, max 50 | Exact case-insensitive category |
| min_price, max_price | Decimal, nonnegative, up to 10 digits and 2 decimal places | Inclusive INR price range |
| min_duration, max_duration | Integer, 1–2147483647 | Inclusive duration in days |
| start_date_from, start_date_to | Date, YYYY-MM-DD | Inclusive departure date range |
| min_rating | Decimal, 0–5, one decimal place | Minimum rating |
| min_available_seats | Integer, 0–2147483647 | Minimum remaining seats |
| sort | Enum, default relevance | Sort order |
| limit | Integer, 1–100, default 20 | Page size |
| cursor | String, max 1024 | Continuation token |

Text filters cannot be blank or contain null characters. Range minimums must not exceed maximums. Search supports quoted phrases and OR; parsed queries with no indexable positive term return no results.

Sorting: `relevance`, `price_asc`, `price_desc`, `rating_desc`, `duration_asc`, `duration_desc`, `start_date_asc`, `start_date_desc`. Ties use ascending tour ID.

Example request (PowerShell; paste a valid token into `$token` locally):

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/tours/search?q=beach&country=India&min_price=5000&max_price=30000&sort=price_asc&limit=20' -Headers @{Authorization="Bearer $token"}
```

HTTP 200 response fields: `query`, `limit`, `returned_count`, `results`, `has_more`, `next_cursor`. Each result contains `id`, `tour_reference`, `title`, `category`, `destination_id`, `destination_name`, `country`, `price`, `currency`, `duration_days`, `start_date`, `end_date`, `available_seats`, `rating`, `relevance`. Decimal price and rating are serialized as strings. Empty results are successful responses.

### Pagination

Use `next_cursor` from the previous response as the `cursor` query parameter (URL-encode it), keeping the same query, filters and sort. Stop when `has_more` is false. Cursors are signed, not encrypted. Tampered cursors or changed query/filter combinations return 422. Stable traversal assumes unchanged matching data and sort keys; this is not a snapshot across requests.

### Errors

Search documents HTTP 401, 403, 422 and 500. Standard application errors use the following structure:

```json
{"error":{"code":"INVALID_CREDENTIALS","message":"Invalid email or password."}}
```

Validation errors may include `details` with field, message and type. Other common statuses include 404 (not found), 405 (method not allowed), and 409 (conflict). Health's 503 uses its health response schema instead. See the generated OpenAPI specification for exact response models.

## Export OpenAPI

With the local server running, execute from the repository root:

```powershell
Invoke-WebRequest -Uri 'http://127.0.0.1:8000/openapi.json' -OutFile 'docs/openapi.json'
```

The exported file is a portable API specification. Regenerate it after endpoint changes. No access token is required to export it.
