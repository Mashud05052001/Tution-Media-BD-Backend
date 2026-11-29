# TutionMedia Backend

FastAPI backend for TutionMedia, a tuition marketplace where guardians post tuition opportunities and tutors submit bids. The API also manages tutor and guardian profiles, hiring decisions, chat, notifications, and reviews.

## Stack

- Python 3.12
- FastAPI and Pydantic Settings
- SQLAlchemy 2 and PostgreSQL (Neon)
- Alembic database migrations
- Google ID token sign-in and JWT bearer access tokens
- Vercel Python runtime for deployment

## Local setup

Run these commands from this backend folder.

### 1. Create a virtual environment

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

On macOS or Linux, use `python3.12 -m venv .venv` and `source .venv/bin/activate` for the first two commands.

### 2. Configure environment variables

Copy the example file and fill in the values:

```powershell
Copy-Item .env.example .env
```

The API reads `.env` from this folder. Environment variables supplied by the hosting platform take precedence over values in the file.

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL connection used by the API. Use the Neon pooled connection string for runtime traffic. |
| `DATABASE_URL_UNPOOLED` | Direct PostgreSQL connection used by Alembic for schema migrations. If omitted, migrations fall back to `DATABASE_URL`. |
| `JWT_SECRET` | Secret used to sign API access tokens. Set a unique, random value of at least 32 bytes outside local development. |
| `GOOGLE_CLIENT_ID` | Google OAuth client ID for the frontend that obtains the ID token. The backend verifies the token audience against this value. |
| `CORS_ORIGINS` | Comma-separated browser origins allowed to call the API, including scheme and port when applicable. |
| `TUTOR_EMAIL_SUFFIX` | Email domain suffix required for tutor accounts; defaults to `.ac.bd`. |
| `RATE_LIMIT_ENABLED` | Enables the API's request rate limiting; defaults to `true`. |
| `TRUSTED_PROXIES` | Set to `0` when running directly on localhost. Set to a positive value when deployed behind a trusted proxy so the API can read forwarded client IP headers. |
| `REBID_FEE` | Rebid fee amount returned to the client; defaults to `50`. |

Generate a local JWT secret with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

The tutor email suffix is checked against the email in Google's verified ID token. Google sign-in also requires a configured client ID. Guardians may use any verified Google email.

### 3. Apply database migrations

Configure both database URLs, then run:

```powershell
alembic upgrade head
```

Use a Neon direct/unpooled URL for `DATABASE_URL_UNPOOLED`; schema changes should not run through the transaction-mode pooler.

### 4. Start the API

```powershell
python run.py
```

The server listens on `http://localhost:8000` by default. Set `PORT` to change the port. Interactive API documentation is at `/docs`, the ReDoc page is at `/redoc`, and the health endpoint is `/health`.

The app can start before a database is configured so health and API documentation remain available. Database-backed routes return `503` until `DATABASE_URL` is set. `/health` reports whether the database is configured and reachable.

## API overview

All routes are served from the API root. Protected routes use an access token in the `Authorization` header:

```http
Authorization: Bearer <access_token>
```

| Area | Routes and behavior |
| --- | --- |
| Authentication | `POST /auth/google` signs in or registers; `GET /auth/me` returns the current account. |
| Tuitions | `GET /tuitions` browses and filters the board; create, view, save, and manage posts under `/tuitions`. |
| Bids | Tutors bid on posts; guardians can view bids and accept, shortlist, or decline them. Tutor bid history is under `/bids/mine`. |
| Profiles | Read and update tutor and guardian profiles under `/profiles`. |
| Chat | Threads and messages are under `/chat`; unread message count is available at `/chat/unread`. |
| Notifications | List notifications and mark one or all as read under `/notifications`. |
| Updates | `GET /updates` returns current tuition engagements. |
| Reviews | Guardians can review a tutor after accepting their bid; tutor reviews are available under `/profiles/tutor/reviews`. |

For request and response schemas, authentication requirements, and the complete route list, use the generated OpenAPI page at `/docs` while the server is running.

## Project layout

```text
app/
  main.py          FastAPI app, middleware, health endpoint, router setup
  config.py        Environment and application settings
  db.py            PostgreSQL engine and SQLAlchemy sessions
  models.py        SQLAlchemy models
  schemas.py       Pydantic request and response schemas
  routers/         Authentication, tuition, bids, profiles, chat, and more
api/index.py       Vercel ASGI entry point
run.py             Local Uvicorn entry point
alembic/           Versioned database migrations
requirements.txt   Python dependencies
```

## Database changes

Create a migration after changing SQLAlchemy models:

```powershell
alembic revision --autogenerate -m "describe the change"
```

Review the generated migration before applying it. Apply migrations with `alembic upgrade head`; use `alembic downgrade -1` to roll back one revision where that migration supports it.

## Checks and database-backed scripts

The repository includes `smoke_test.py`, `test_edge_cases.py`, `test_google_auth.py`, and `test_ratelimit.py`. These are executable integration scripts that write accounts and other fixture data to the configured PostgreSQL database; they are not isolated unit tests. Run them only against a disposable development database or a separate Neon branch, never the live database. The fixture-writing scripts use `fixture_guard.py` to refuse writes when the configured endpoint matches the database URL in this folder's `.env`.

Example:

```powershell
$env:DATABASE_URL = "<Neon branch pooled connection string>"
$env:DATABASE_URL_UNPOOLED = "<Neon branch direct connection string>"
python smoke_test.py
```

## Deployment

The project is configured for Vercel. `vercel.json` rewrites requests to `api/index.py`, which exports the FastAPI app. Set the production environment variables in the Vercel project, including `DATABASE_URL`, `DATABASE_URL_UNPOOLED`, `JWT_SECRET`, `GOOGLE_CLIENT_ID`, and `CORS_ORIGINS`. Add the exact deployed frontend origin to `CORS_ORIGINS` and apply pending Alembic migrations against the production database before deploying code that depends on them.

Do not deploy with the built-in development JWT secret. Keep `.env` out of version control; only `.env.example` is intended to be committed.
