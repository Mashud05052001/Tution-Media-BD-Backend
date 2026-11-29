from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Local development reads the .env file that sits next to requirements.txt.
# Real environment variables win over it (override=False), so on Vercel —
# where there is no .env file and the variables are set on the service — the
# host's values are what the app uses.
BACKEND_DIR = Path(__file__).resolve().parents[1]
ENV_FILE = BACKEND_DIR / ".env"
load_dotenv(ENV_FILE, override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    # Pooled (pgbouncer) — what the API uses at runtime. Empty is allowed so
    # the app still boots before the database is wired up; endpoints that need
    # it answer 503 until it is set.
    database_url: str = ""
    # Direct connection — what Alembic uses, because migrations issue DDL
    # that a transaction-mode pooler does not handle well.
    database_url_unpooled: str = ""

    # Signs access tokens and keys the OTP hash. Must be at least 32 bytes
    # for HS256. Override in production via .env or the host's env
    # vars — main.py refuses to treat this default as production-safe.
    jwt_secret: str = "dev-only-insecure-key-change-me-before-deploying"

    # Which browser origins may call this API — the deployed frontend, plus
    # the two ports Vite uses locally. Set CORS_ORIGINS to override, as a
    # comma-separated list, or to "*" to allow any origin again. An origin is
    # scheme + host + port and is matched exactly, so a Vercel preview
    # deployment on its own hostname is not covered by the production entry.
    cors_origins: str = (
        "https://tution-mediabd.vercel.app,"
        "http://localhost:5173,"
        "http://localhost:5174"
    )

    # In development the OTP is logged instead of sent by SMS.
    sms_enabled: bool = False

    rate_limit_enabled: bool = True

    # Whether anything proxies this app. Non-zero means the forwarding headers
    # come from infrastructure and may be read; 0 means the app is exposed
    # directly, where trusting them would let a caller pick their own address
    # and walk around every ban. The count itself is not used — the chain is
    # walked from the right for the first public address, because the number of
    # hops in front of a deployment is not knowable in advance.
    trusted_proxies: int = 1

    # The OAuth client this app's "Sign in with Google" button belongs to.
    # Only the ID is needed: the browser sends an ID token Google has already
    # signed, and we verify that signature against Google's public keys. The
    # client *secret* is only used by the redirect/authorization-code flow,
    # which this app does not use. Aliased so an env var named either
    # GOOGLE_CLIENT_ID or the console's own Client_ID is picked up.
    google_client_id: str = Field(
        default="",
        validation_alias=AliasChoices("GOOGLE_CLIENT_ID", "Client_ID", "CLIENT_ID"),
    )

    # What a tutor pays to bid again on a tuition that turned them down. The
    # first bid on any post is free; this is charged per further attempt on
    # that same post. Set REBID_FEE to change it without a deploy of its own.
    #
    # Nothing charges it yet — see the rebid-unlock endpoint in routers/bids.py
    # — so this is currently only the number the UI quotes.
    rebid_fee: int = 50

    # A tutor signing in with Google must use an academic address, so a
    # guardian knows they are a real student. Widen or change it here rather
    # than in the endpoint.
    tutor_email_suffix: str = ".ac.bd"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id)

    @property
    def database_configured(self) -> bool:
        return bool(self.database_url)

    @property
    def sqlalchemy_url(self) -> str:
        return _to_psycopg(self.database_url)

    @property
    def migration_url(self) -> str:
        return _to_psycopg(self.database_url_unpooled or self.database_url)


def _to_psycopg(url: str) -> str:
    """SQLAlchemy needs the driver named in the scheme."""
    if url.startswith("postgresql+"):
        return url
    return url.replace("postgres://", "postgresql+psycopg://", 1).replace(
        "postgresql://", "postgresql+psycopg://", 1
    )


DEV_SECRET = "dev-only-insecure-key-change-me-before-deploying"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
