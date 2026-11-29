import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.config import DEV_SECRET, get_settings
from app.db import db_timing, get_engine
from app.ratelimit import RateLimitMiddleware
from app.routers import (
    auth,
    bids,
    chat,
    notifications,
    profiles,
    reviews,
    tuitions,
    updates,
)

logging.basicConfig(level=logging.INFO)
settings = get_settings()

app = FastAPI(
    title="TuitionBD API",
    description="Guardians post tuitions; tutors bid on them.",
    version="0.1.0",
)

# Added before CORS, which means it runs *inside* it: Starlette treats the
# most recently added middleware as the outermost, so this ordering is what
# puts CORS headers on a 429. Without them a browser sees a network error
# instead of "slow down".
app.add_middleware(RateLimitMiddleware)


class ServerTimingMiddleware:
    """Say, on every response, how much of it was the database.

    Adds `Server-Timing: db;dur=<ms>;desc="<n> queries, <c> new connections"`,
    which the browser's DevTools show under Timing for each request. The API
    is slow when it is far from its database, and this is how to see that
    from the outside: total time against db time, and whether a request had
    to open a connection first.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        bucket = {"queries": 0, "ms": 0.0, "connects": 0}
        token = db_timing.set(bucket)

        async def send_with_timing(message):
            if message["type"] == "http.response.start":
                desc = f'{int(bucket["queries"])} queries, {int(bucket["connects"])} new connections'
                value = f'db;dur={bucket["ms"]:.0f};desc="{desc}"'
                message.setdefault("headers", []).append((b"server-timing", value.encode()))
            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            db_timing.reset(token)


app.add_middleware(ServerTimingMiddleware)

_cors_origins = settings.cors_origin_list
_allow_any_origin = "*" in _cors_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    # Every endpoint authenticates from an Authorization header, never a
    # cookie, so credentialed requests are not needed. Leaving them off is
    # what lets a wildcard stay a plain "Access-Control-Allow-Origin: *"
    # instead of being echoed back per origin.
    allow_credentials=not _allow_any_origin,
    allow_methods=["*"],
    allow_headers=["*"],
    # Every request carries an Authorization header, so each one is preceded
    # by a CORS preflight unless the browser may cache the answer. An hour
    # (Chrome caps at two) keeps that extra round trip off almost every call.
    max_age=3600,
)

if settings.jwt_secret == DEV_SECRET:
    logging.getLogger(__name__).warning(
        "JWT_SECRET is the built-in development value. Set a real one before "
        "deploying, or every token this API issues is forgeable."
    )

app.include_router(auth.router)
app.include_router(tuitions.router)
app.include_router(bids.router)
app.include_router(profiles.router)
app.include_router(notifications.router)
app.include_router(chat.router)
app.include_router(updates.router)
app.include_router(reviews.router)


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    """Reports the database separately, so a missing DATABASE_URL shows up as
    a degraded check rather than a container that will not start."""
    if not settings.database_configured:
        return {"status": "ok", "database": "not configured"}
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — surfaced verbatim for debugging
        return {"status": "degraded", "database": f"unreachable: {type(exc).__name__}"}
    return {"status": "ok", "database": "connected"}
