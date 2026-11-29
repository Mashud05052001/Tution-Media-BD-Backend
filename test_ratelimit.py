"""Rate limiting and IP bans.

The part worth testing hardest is which address a request is attributed to.
Behind a proxy every request arrives from the proxy, so getting this wrong
does not fail loudly — it quietly rate-limits every user as one, and then
bans them all together.

Run:  .venv\\Scripts\\python.exe test_ratelimit.py
"""

import uuid

from fastapi.testclient import TestClient

from app import ratelimit
from app.config import get_settings
from app.db import get_session_factory
from app.main import app
from fixture_guard import refuse_on_linked_database
from app.models import BannedIp

client = TestClient(app)

OK = "  [ok]"


def check(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(f"FAILED: {label}")
    print(f"{OK} {label}")


def fresh_middleware() -> ratelimit.RateLimitMiddleware:
    """The live middleware instance, so a test can reset its counters."""
    for mw in app.user_middleware:
        if mw.cls is ratelimit.RateLimitMiddleware:
            return mw
    raise AssertionError("the rate limit middleware is not installed")


def reset() -> None:
    """Clear in-memory counters between cases."""
    ratelimit.RateLimitMiddleware.dispatch  # noqa: B018 - keeps the import honest
    for obj in _instances():
        obj.windows = ratelimit.SlidingWindow()
        obj.bans = ratelimit.BanList()


def _instances():
    # Starlette builds the stack lazily; reach the instance through it.
    stack = getattr(app, "middleware_stack", None)
    found = []
    node = stack
    while node is not None:
        if isinstance(node, ratelimit.RateLimitMiddleware):
            found.append(node)
        node = getattr(node, "app", None)
    return found


def as_ip(ip: str) -> dict[str, str]:
    """Pose as a given client, the way the proxy in front of us would."""
    return {"X-Forwarded-For": ip}


def main() -> None:
    refuse_on_linked_database("test_ratelimit.py")

    settings = get_settings()
    settings.rate_limit_enabled = True
    settings.trusted_proxies = 1

    # Force the stack to build so the middleware instance exists.
    client.get("/health")
    reset()

    print("\n-- which address a request is attributed to --")
    req_ip = "93.184.216.34"

    class FakeRequest:
        def __init__(self, headers, client_host="10.0.0.1"):
            self.headers = headers
            self.client = type("C", (), {"host": client_host})()

    settings.trusted_proxies = 1
    got = ratelimit.client_ip(FakeRequest({"x-forwarded-for": f"{req_ip}"}))
    check("a single hop reads the forwarded address", got == req_ip)

    # This is the case that was wrong in production: the platform runs
    # Cloudflare in front of Envoy, so the rightmost entry is an internal
    # address. Keying on it put every user in one bucket.
    real = ratelimit.client_ip(
        FakeRequest({"x-forwarded-for": f"{req_ip}, 10.130.14.141"})
    )
    check("internal hops are skipped, not keyed on", real == req_ip)

    deep = ratelimit.client_ip(
        FakeRequest({"x-forwarded-for": f"{req_ip}, 172.16.0.9, 10.130.14.141, 192.168.1.1"})
    )
    check("however many internal hops there are", deep == req_ip)

    # A caller can write anything into the left of the chain; the address the
    # edge proxy appends sits to its right and is found first.
    forged = ratelimit.client_ip(
        FakeRequest({"x-forwarded-for": f"1.2.3.4, {req_ip}, 10.0.0.3"})
    )
    check("a forged prefix cannot change it", forged == req_ip)

    cf = ratelimit.client_ip(
        FakeRequest({"cf-connecting-ip": req_ip, "x-forwarded-for": "1.2.3.4, 10.0.0.3"})
    )
    check("Cloudflare's own header wins when present", cf == req_ip)

    internal_only = ratelimit.client_ip(
        FakeRequest({"x-forwarded-for": "10.0.0.1, 10.0.0.2"}, "10.0.0.7")
    )
    check("an all-internal chain falls back rather than keying on 10.x",
          internal_only == "10.0.0.7")

    settings.trusted_proxies = 0
    direct = ratelimit.client_ip(FakeRequest({"x-forwarded-for": "9.9.9.9"}, "10.0.0.5"))
    check("with no proxy the header is ignored entirely", direct == "10.0.0.5")
    settings.trusted_proxies = 1

    no_header = ratelimit.client_ip(FakeRequest({}, "10.0.0.9"))
    check("a missing header falls back to the socket", no_header == "10.0.0.9")

    print("\n-- the limit itself --")
    reset()
    ip = f"45.33.32.{uuid.uuid4().int % 200}"
    rule = ratelimit.AUTH
    codes = []
    for _ in range(rule.requests + 3):
        r = client.post("/auth/google", json={"credential": "x"}, headers=as_ip(ip))
        codes.append(r.status_code)

    check("requests inside the limit are served", codes[0] != 429)
    check("the limit is enforced", 429 in codes)
    check(
        "it allows about the configured number first",
        codes.index(429) >= rule.requests - 1,
    )
    limited = client.post("/auth/google", json={"credential": "x"}, headers=as_ip(ip))
    check("a throttled reply says how long to wait", "retry-after" in limited.headers)

    print("\n-- one address being throttled does not affect another --")
    other = client.get("/tuitions", headers=as_ip("45.33.40.250"))
    check("a different address is unaffected", other.status_code == 200)

    print("\n-- health is never throttled --")
    reset()
    ip2 = "45.33.40.77"
    for _ in range(ratelimit.READ.requests + 5):
        client.get("/health", headers=as_ip(ip2))
    check("health still answers", client.get("/health", headers=as_ip(ip2)).status_code == 200)

    print("\n-- repeated abuse earns a ban --")
    reset()
    bad = f"45.33.{100 + uuid.uuid4().int % 50}.7"
    factory = get_session_factory()
    with factory() as db:
        existing = db.get(BannedIp, bad)
        if existing:
            db.delete(existing)
            db.commit()

    # Blow through the limit repeatedly until the ban threshold is crossed.
    for _ in range((ratelimit.AUTH.requests + 2) * (ratelimit.VIOLATIONS_BEFORE_BAN + 2)):
        client.post("/auth/google", json={"credential": "x"}, headers=as_ip(bad))

    with factory() as db:
        row = db.get(BannedIp, bad)
    check("the ban was written to the database", row is not None)
    if row is not None:
        check("it records why", "rate-limit" in row.reason)
        check("and it expires", row.expires_at is not None)

    blocked = client.get("/tuitions", headers=as_ip(bad))
    check("a banned address is refused on every route", blocked.status_code == 429)

    clean = client.get("/tuitions", headers=as_ip("45.33.40.251"))
    check("while everyone else is served", clean.status_code == 200)

    with factory() as db:
        row = db.get(BannedIp, bad)
        if row:
            db.delete(row)
            db.commit()

    print("\n-- a preflight is never blocked --")
    reset()
    # The origin has to be one CORS allows, or the 400 under test would come
    # from CORS rather than from the rate limiter.
    allowed = get_settings().cors_origin_list[0]
    pre = client.options(
        "/auth/google",
        headers={**as_ip(bad), "Origin": allowed,
                 "Access-Control-Request-Method": "POST"},
    )
    check("OPTIONS passes through even from a banned address", pre.status_code < 400)

    print("\nAll checks passed.\n")


if __name__ == "__main__":
    main()
