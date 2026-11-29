"""Rate limiting and IP bans.

Two layers. A sliding-window counter in memory rejects bursts cheaply, and an
IP that keeps tripping it is written to a table, so the ban survives a restart
and is shared by every instance. The counters are deliberately not shared:
they are a cheap first filter, and coordinating them would cost a round trip
on every request to save nothing the ban list does not already cover.

The one thing that has to be exactly right is which address a request is
attributed to. Behind a proxy every request arrives from the proxy's address,
so keying on it would rate-limit and then ban the whole internet at once.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import get_settings
from app.db import get_session_factory
from app.models import BannedIp

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Rule:
    """`requests` allowed per `seconds`, for one bucket of endpoints."""

    requests: int
    seconds: int


# Verifying a Google token costs an RSA verification and, on a cold cache, a
# round trip to Google — the most expensive thing an anonymous caller can ask
# for, so it is the tightest bucket.
AUTH = Rule(requests=20, seconds=60)
# Anything that writes: posting a tuition, bidding, editing a profile.
WRITE = Rule(requests=60, seconds=60)
# Reads are cheap but not free; this is high enough that a person browsing
# quickly will never see it.
READ = Rule(requests=300, seconds=60)

# Tripping a limit this many times inside BAN_WINDOW earns a ban. One burst is
# someone reloading; a dozen is a script.
VIOLATIONS_BEFORE_BAN = 10
BAN_WINDOW = 300
BAN_DURATION = timedelta(hours=6)

# Never throttled: the platform polls it to decide whether the app is alive.
EXEMPT_PATHS = {"/health", "/docs", "/openapi.json", "/redoc"}


def _is_public(candidate: str) -> bool:
    """True for an address that could belong to a real client on the internet."""
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_unspecified
    )


def client_ip(request: Request) -> str:
    """The caller's address, as far as it can be trusted.

    Counting a fixed number of proxy hops does not survive contact with a real
    deployment: this one runs Cloudflare in front of Envoy in front of the app,
    so the rightmost X-Forwarded-For entry is an internal 10.x address. Keying
    on that puts every user in one bucket and bans them all together.

    So: take Cloudflare's own header when it is there, since Cloudflare sets it
    from the connection and strips any copy the client sent. Otherwise walk the
    forwarded chain from the right and take the first public address. That is
    self-configuring for any number of hops, and it resists forgery — whatever
    a client writes itself ends up to the *left* of the address the edge proxy
    appends, so the real one is found first.
    """
    settings = get_settings()

    # trusted_proxies = 0 means no proxy in front, so the headers are the
    # client's to invent and must be ignored entirely.
    if settings.trusted_proxies > 0:
        cloudflare = request.headers.get("cf-connecting-ip", "").strip()
        if cloudflare and _is_public(cloudflare):
            return cloudflare

        forwarded = request.headers.get("x-forwarded-for", "")
        chain = [part.strip() for part in forwarded.split(",") if part.strip()]
        for candidate in reversed(chain):
            if _is_public(candidate):
                return candidate

        # Every hop was internal: fall through rather than key on a 10.x
        # address that belongs to the platform and not to any user.
        if chain:
            log.debug("no public address in x-forwarded-for: %s", forwarded)

    return request.client.host if request.client else "unknown"


class SlidingWindow:
    """Per-address request timestamps, trimmed as they age out."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._violations: dict[str, deque[float]] = defaultdict(deque)

    def check(self, ip: str, bucket: str, rule: Rule) -> bool:
        """True if the request is within the limit."""
        now = time.monotonic()
        window = self._hits[(ip, bucket)]
        cutoff = now - rule.seconds
        while window and window[0] < cutoff:
            window.popleft()

        if len(window) >= rule.requests:
            return False

        window.append(now)
        return True

    def record_violation(self, ip: str) -> int:
        """Count a rejection and return how many are inside the ban window."""
        now = time.monotonic()
        recent = self._violations[ip]
        while recent and recent[0] < now - BAN_WINDOW:
            recent.popleft()
        recent.append(now)
        return len(recent)

    def forget(self, ip: str) -> None:
        self._violations.pop(ip, None)

    def sweep(self) -> None:
        """Drop empty deques so a long run does not accumulate dead keys."""
        for key in [k for k, v in self._hits.items() if not v]:
            self._hits.pop(key, None)


def bucket_for(request: Request) -> tuple[str, Rule]:
    path = request.url.path
    if path.startswith("/auth"):
        return "auth", AUTH
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        return "write", WRITE
    return "read", READ


class BanList:
    """The banned addresses, cached so the common case touches no database.

    Both database calls here run in a worker thread, scheduled and not awaited.
    That is the whole point: this class is consulted from `dispatch`, which runs
    on the event loop, and its queries take a couple of hundred milliseconds
    against a database in another region. Blocking there does not just slow the
    request that triggered it — it stalls the loop, so every request in flight
    waits for a ban-list refresh that concerns none of them.

    The cost of not waiting is that a ban can be up to `_ttl` seconds stale on
    an instance that has not seen it yet. A six-hour ban tolerates that; a
    frozen event loop does not.
    """

    def __init__(self) -> None:
        self._until: dict[str, datetime] = {}
        # Deliberately stale from the start: the first request is served from
        # an empty list rather than waiting on a query. The refresh it kicks
        # off lands well inside the first window.
        self._loaded_at = 0.0
        self._ttl = 30.0
        self._refreshing = False
        # asyncio only holds a weak reference to a running task, so a task
        # nobody keeps can be collected mid-flight and silently never finish.
        # These are the strong references; each one drops itself when done.
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> bool:
        """Run `coro` in the background. False if there is no loop to run it."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return False
        task = loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    def _load(self) -> dict[str, datetime]:
        """The blocking part. Only ever called in a worker thread."""
        now = datetime.now(timezone.utc)
        with get_session_factory()() as db:
            db.execute(delete(BannedIp).where(BannedIp.expires_at <= now))
            db.commit()
            rows = db.scalars(select(BannedIp)).all()
            return {row.ip: row.expires_at for row in rows}

    async def _refresh_now(self) -> None:
        try:
            self._until = await run_in_threadpool(self._load)
        except Exception:  # noqa: BLE001 - a database blip must not block traffic
            log.exception("could not refresh the ban list; serving the cached one")
        finally:
            self._refreshing = False

    def refresh_if_stale(self) -> None:
        """Schedule a refresh if the cache has aged out. Never blocks.

        `_loaded_at` and `_refreshing` are both set before the task is created,
        so a burst of concurrent requests schedules exactly one query.
        """
        if self._refreshing or time.monotonic() - self._loaded_at < self._ttl:
            return
        self._refreshing = True
        self._loaded_at = time.monotonic()
        if not self._spawn(self._refresh_now()):
            # No loop running (called in synchronously) — skip rather than
            # block. The next call from inside a loop picks it up.
            self._refreshing = False

    def is_banned(self, ip: str) -> bool:
        self.refresh_if_stale()
        until = self._until.get(ip)
        if until is None:
            return False
        if until <= datetime.now(timezone.utc):
            self._until.pop(ip, None)
            return False
        return True

    def _persist(self, ip: str, reason: str, expires: datetime) -> None:
        """The blocking part. Only ever called in a worker thread."""
        with get_session_factory()() as db:
            existing = db.get(BannedIp, ip)
            if existing is None:
                db.add(BannedIp(ip=ip, reason=reason, expires_at=expires, hits=1))
            else:
                existing.reason = reason
                existing.expires_at = expires
                existing.hits += 1
            db.commit()

    async def _persist_bg(self, ip: str, reason: str, expires: datetime) -> None:
        try:
            await run_in_threadpool(self._persist, ip, reason, expires)
        except Exception:  # noqa: BLE001
            log.exception("could not persist the ban for %s", ip)

    def ban(self, ip: str, reason: str) -> None:
        expires = datetime.now(timezone.utc) + BAN_DURATION
        # Hold it locally first, so this instance stops serving the address
        # immediately whether or not the write succeeds.
        self._until[ip] = expires
        log.warning("banned %s until %s (%s)", ip, expires.isoformat(), reason)
        if not self._spawn(self._persist_bg(ip, reason, expires)):
            # Called outside a loop: write inline rather than lose the row,
            # which would leave the ban local to this process.
            try:
                self._persist(ip, reason, expires)
            except Exception:  # noqa: BLE001
                log.exception("could not persist the ban for %s", ip)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Rejects banned addresses outright and throttles the rest."""

    def __init__(self, app) -> None:
        super().__init__(app)
        self.windows = SlidingWindow()
        self.bans = BanList()
        self._requests = 0

    async def dispatch(self, request: Request, call_next):
        settings = get_settings()
        if not settings.rate_limit_enabled or request.url.path in EXEMPT_PATHS:
            return await call_next(request)

        # A preflight carries no credentials and no payload; failing one only
        # hides the real response's CORS headers from the browser.
        if request.method == "OPTIONS":
            return await call_next(request)

        ip = client_ip(request)

        if self.bans.is_banned(ip):
            return JSONResponse(
                {"detail": "Too many requests from this address. Try again later."},
                status_code=429,
            )

        bucket, rule = bucket_for(request)
        if not self.windows.check(ip, bucket, rule):
            count = self.windows.record_violation(ip)
            if count >= VIOLATIONS_BEFORE_BAN:
                self.bans.ban(ip, f"{count} rate-limit violations on {bucket}")
                self.windows.forget(ip)
            return JSONResponse(
                {"detail": "Too many requests. Slow down and try again in a minute."},
                status_code=429,
                headers={"Retry-After": str(rule.seconds)},
            )

        self._requests += 1
        if self._requests % 5_000 == 0:
            self.windows.sweep()

        return await call_next(request)


__all__ = ["RateLimitMiddleware", "client_ip", "AUTH", "WRITE", "READ"]
