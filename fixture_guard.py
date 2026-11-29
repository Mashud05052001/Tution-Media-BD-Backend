"""Stops the fixture-writing scripts from running against the real database.

smoke_test.py, test_google_auth.py and test_ratelimit.py all write: accounts,
posts, bids, threads, messages, notifications, ban rows. That is the point of
them - they exercise the product end to end against a real Postgres rather
than a mock. It is also why running one against the database the live site
uses quietly fills it with "Rashed Karim" and "Tanvir Ahmed" again.

The rule is a comparison, not a list: the backend `.env` holds the
project's real database URL. If the script is pointed
at that same compute, it refuses. Point it at a branch and it runs.

The pooled and unpooled connection strings differ by a `-pooler` suffix on the
same endpoint, so the endpoint id is what gets compared rather than the host.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# The backend's own .env holds the real (deployed) database's URL.
LINKED_ENV = Path(__file__).resolve().parent / ".env"

OVERRIDE = "ALLOW_FIXTURES_ON_LINKED_DB"


def _endpoint_of(url: str) -> str | None:
    """The Neon endpoint a connection string points at.

    Parsed by hand rather than with urlsplit, because the value arrives
    quoted in a .env file and may carry a driver in the scheme
    (`postgresql+psycopg://`), neither of which urlsplit is expecting.
    """
    if not url:
        return None
    match = re.search(r"@([^/:?]+)", url.strip().strip("\"'"))
    if not match:
        return None
    label = match.group(1).split(".")[0]
    return label[: -len("-pooler")] if label.endswith("-pooler") else label


def _linked_endpoint() -> str | None:
    if not LINKED_ENV.exists():
        return None
    for line in LINKED_ENV.read_text(encoding="utf-8").splitlines():
        if line.startswith("DATABASE_URL="):
            return _endpoint_of(line.split("=", 1)[1])
    return None


def refuse_on_linked_database(what: str) -> None:
    """Exit unless this is pointed somewhere safe to write fixtures.

    Call it before the first write. `what` names the script, so the message
    says which one stopped.
    """
    from app.config import get_settings

    if os.getenv(OVERRIDE) == "1":
        print(f"[{OVERRIDE}=1] writing fixtures to the linked database on purpose.\n")
        return

    settings = get_settings()
    if not settings.database_configured:
        return  # Nothing to protect; the app itself will report this.

    target = _endpoint_of(settings.database_url)
    linked = _linked_endpoint()

    # No linked file to compare against means the operator supplied the URL
    # themselves, which is already a deliberate act.
    if linked is None or target != linked:
        return

    print(
        f"\n  {what} writes fixture data, and this is the project's linked database\n"
        f"  ({target}) - the one the app and the deployed site use.\n"
        f"\n  Run it against a Neon branch instead:\n"
        f"\n      neon branches create --name fixtures\n"
        f'      DATABASE_URL="<branch connection string>" \\\n'
        f"      DATABASE_URL_UNPOOLED=\"<same>\" .venv/Scripts/python.exe {what}\n"
        f"\n  Or set {OVERRIDE}=1 if you really do mean this one.\n",
        file=sys.stderr,
    )
    raise SystemExit(1)
