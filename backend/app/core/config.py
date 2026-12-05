"""INFRASTRUCTURE configuration (env vars / Docker secrets).

Business configuration lives in the database and is managed from the admin
panel (SettingsService). Only what is required to boot the app belongs here.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class InfraSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CUBEBOOKS_", env_file=".env", extra="ignore")

    # Database: MySQL in prod, SQLite for quick dev/tests
    database_url: str = "sqlite+aiosqlite:///./cubebooks.db"
    redis_url: str = "redis://localhost:6379/0"

    # Master keys (mandatory in production)
    secret_key: str = "dev-secret-change-me-dev-secret-change-me"  # JWT signing
    config_master_key: str = ""                        # Fernet (derived in dev if empty)

    # Document storage
    docs_path: str = "./data/docs"
    # Backend: "local" (default) or "s3" (any S3-compatible store).
    storage_backend: str = "local"
    s3_bucket: str = ""
    s3_endpoint_url: str = ""  # empty -> AWS; set for Wasabi/R2/MinIO
    s3_region: str = ""        # "auto" is fine for Cloudflare R2
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_prefix: str = "docs/"

    # Anthropic (infra-level default; may be overridden from DB settings)
    anthropic_api_key: str = ""

    # Cloudflare Turnstile bot-check on login. Enforced only when BOTH the
    # secret and the public site key are set (the login page needs the key to
    # render the widget); with only the secret it is ignored and logged.
    turnstile_secret: str = ""
    turnstile_sitekey: str = ""

    # Environment
    environment: str = "dev"  # dev | prod
    cors_origins: list[str] = ["http://localhost:3000"]
    # Public base URL of the frontend (invitation links, emails)
    public_url: str = "http://localhost:3000"

    access_token_minutes: int = 15
    refresh_token_days: int = 14

    # ------------------------------------------------------------------
    # MCP server + its OAuth 2.1 authorization server
    # ------------------------------------------------------------------
    # "write" (default), "readonly" (mutating tools hidden and refused, even
    # for a credential holding the scope) or "disabled" (the endpoint 404s).
    # This is an operator kill switch for a rollout or an incident, NOT the
    # everyday authorization mechanism — that is the consented scopes. Making
    # "readonly" the default would refuse a user who deliberately approved
    # write access, with no way for them to fix it.
    mcp_mode: str = "write"
    # Canonical URI of this MCP server (RFC 8707 `resource`). It is baked into
    # every token's audience, so changing it invalidates every live grant.
    mcp_public_url: str = "http://localhost:8000/api/mcp"
    # Issuer of the authorization server. Same host as the API in this
    # deployment; RFC 8414 fixes its metadata at the issuer root.
    oauth_issuer: str = "http://localhost:8000"
    # Path on the frontend where the consent screen lives.
    oauth_consent_path: str = "/oauth/consent"
    oauth_access_token_ttl_seconds: int = 3600
    oauth_refresh_token_ttl_days: int = 30
    # RFC 7591 dynamic registration, loopback and private-use redirect targets
    # only. ChatGPT and Claude Code self-register through it; turning it off
    # means only clients registered from an account work.
    oauth_dcr_enabled: bool = True

    @property
    def mcp_enabled(self) -> bool:
        return self.mcp_mode.lower() != "disabled"

    @property
    def mcp_writes_enabled(self) -> bool:
        return self.mcp_mode.lower() == "write"

    @property
    def oauth_consent_url(self) -> str:
        return f"{self.public_url.rstrip('/')}{self.oauth_consent_path}"

    @property
    def oauth_issuer_url(self) -> str:
        return self.oauth_issuer.rstrip("/")


@lru_cache
def get_infra() -> InfraSettings:
    return InfraSettings()
