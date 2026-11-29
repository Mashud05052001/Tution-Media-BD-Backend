"""Database engine and session.

The engine is built lazily. That matters for deployment: the container must
boot and serve /health and /docs even before DATABASE_URL is configured,
otherwise the first deploy of a new environment crash-loops.
"""

import time
from collections.abc import Iterator
from contextvars import ContextVar

from fastapi import HTTPException, status
from sqlalchemy import Engine, create_engine, event, exc
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None

# A pooled connection idle longer than this is checked before it is handed
# out; one used more recently than this is handed out as it is.
IDLE_PING_AFTER_S = 30.0

# Per-request database accounting, read by the Server-Timing middleware in
# main.py. The middleware puts a fresh dict here for each request; sync
# endpoints run in a worker thread with a copy of the context, and the copy
# still points at the same dict, so what the thread counts is what the
# middleware reads.
db_timing: ContextVar[dict[str, float] | None] = ContextVar("db_timing", default=None)


def _track(engine: Engine) -> None:
    """Count queries, time them, and notice new connections, per request."""

    @event.listens_for(engine, "before_cursor_execute")
    def _start(conn, _cursor, _stmt, _params, _context, _many):
        conn.info["query_started"] = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _stop(conn, _cursor, _stmt, _params, _context, _many):
        bucket = db_timing.get()
        started = conn.info.pop("query_started", None)
        if bucket is not None and started is not None:
            bucket["queries"] += 1
            bucket["ms"] += (time.perf_counter() - started) * 1000

    @event.listens_for(engine, "connect")
    def _connected(_dbapi_conn, _record):
        bucket = db_timing.get()
        if bucket is not None:
            bucket["connects"] += 1


def _ping_when_idle(engine: Engine) -> None:
    """Check a pooled connection only if it has been sitting idle.

    `pool_pre_ping` checked every connection on every checkout: a `SELECT 1`
    before each request's real work. Measured from the deployed API that
    round trip costs ~0.4s, because the API and the Singapore database are
    far apart — so every request paid it, including ones a few hundred
    milliseconds after the last, on a connection that was certainly fine.

    Stale connections come from idleness: Neon suspends compute after five
    idle minutes, and middleboxes drop quiet sockets. So the check now runs
    only on a connection idle for more than IDLE_PING_AFTER_S. A failed check
    raises DisconnectionError, which makes the pool discard it and hand out a
    fresh one — the same recovery pre_ping gave, without its cost on the warm
    path. pool_recycle still retires anything older than Neon's suspend window.
    """

    @event.listens_for(engine, "checkin")
    def _stamp(_dbapi_conn, record):
        record.info["checked_in_at"] = time.monotonic()

    @event.listens_for(engine, "checkout")
    def _check(dbapi_conn, record, _proxy):
        last = record.info.get("checked_in_at")
        if last is None or time.monotonic() - last < IDLE_PING_AFTER_S:
            return
        try:
            alive = engine.dialect.do_ping(dbapi_conn)
        except Exception as err:  # noqa: BLE001 — any failure means replace it
            raise exc.DisconnectionError() from err
        if not alive:
            raise exc.DisconnectionError()


class Base(DeclarativeBase):
    pass


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings = get_settings()
        if not settings.database_configured:
            raise RuntimeError("DATABASE_URL is not set")
        _engine = create_engine(
            settings.sqlalchemy_url,
            # No pool_pre_ping: it cost a round trip on every request. Idle
            # connections are checked instead — see _ping_when_idle.
            # Neon suspends compute after 5 minutes idle; recycle before a
            # stale socket is handed to a request.
            pool_recycle=280,
            # Enough connections that a burst does not queue behind the pool,
            # and few enough to stay well inside what the pooler allows.
            pool_size=10,
            max_overflow=10,
            # Fail fast rather than letting a request hang on a starved pool.
            pool_timeout=10,
            connect_args={
                # Without keepalives an idle socket can be dropped silently by
                # something in the middle, which pre_ping then has to discover
                # and replace — a full reconnect on an otherwise cheap request.
                "keepalives": 1,
                "keepalives_idle": 30,
                "keepalives_interval": 10,
                "keepalives_count": 3,
            },
        )
        _ping_when_idle(_engine)
        _track(_engine)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(), autoflush=False, expire_on_commit=False
        )
    return _SessionLocal


def get_db() -> Iterator[Session]:
    if not get_settings().database_configured:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Database is not configured on this deployment",
        )
    db = get_session_factory()()
    try:
        yield db
    finally:
        db.close()
