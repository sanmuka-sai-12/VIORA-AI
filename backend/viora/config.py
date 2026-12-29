import os
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy.engine import make_url

DEFAULT_ACCESS_SECONDS = 15 * 60
DEFAULT_REFRESH_SECONDS = 7 * 24 * 60 * 60
DEFAULT_ABSOLUTE_SECONDS = 30 * 24 * 60 * 60
DEFAULT_SUPABASE_JWKS_CACHE_TTL_SECONDS = 300
DEFAULT_SUPABASE_JWKS_CACHE_MAX_KEYS = 16
DEFAULT_SUPABASE_JWKS_ROTATION_COOLDOWN_SECONDS = 30
DEFAULT_SUPABASE_REQUEST_TIMEOUT_SECONDS = 5.0
DEFAULT_INVITATION_TTL_SECONDS = 7 * 24 * 60 * 60


def _validate_endpoint_url(
    raw: str, *, allow_path: bool = False, allow_local_http: bool = True
) -> str:
    cleaned = raw.strip().rstrip("/")
    parts = urlsplit(cleaned)
    local_http = (
        allow_local_http
        and parts.scheme == "http"
        and parts.hostname in {"127.0.0.1", "localhost"}
    )
    if (
        (parts.scheme != "https" and not local_http)
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or (not allow_path and parts.path not in {"", "/"})
    ):
        raise ValueError("Expected an explicit HTTPS endpoint URL")
    _ = parts.port
    return cleaned


class SupabaseAuthSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    url: str
    anon_key: SecretStr
    issuer: str | None = None
    audience: str = Field(default="authenticated", min_length=1)
    jwks_url: str | None = None
    jwks_cache_ttl_seconds: int = Field(
        default=DEFAULT_SUPABASE_JWKS_CACHE_TTL_SECONDS, ge=1, le=86_400
    )
    jwks_cache_max_keys: int = Field(
        default=DEFAULT_SUPABASE_JWKS_CACHE_MAX_KEYS, ge=1, le=128
    )
    jwks_rotation_cooldown_seconds: int = Field(
        default=DEFAULT_SUPABASE_JWKS_ROTATION_COOLDOWN_SECONDS, ge=0, le=3_600
    )
    request_timeout_seconds: float = Field(
        default=DEFAULT_SUPABASE_REQUEST_TIMEOUT_SECONDS, gt=0.0, le=30.0
    )

    @property
    def effective_issuer(self) -> str:
        return self.issuer if self.issuer is not None else f"{self.url}/auth/v1"

    @property
    def effective_jwks_url(self) -> str:
        return (
            self.jwks_url
            if self.jwks_url is not None
            else f"{self.url}/auth/v1/.well-known/jwks.json"
        )

    @model_validator(mode="after")
    def validate_supabase(self) -> Self:
        normalized_url = _validate_endpoint_url(self.url, allow_path=False)
        object.__setattr__(self, "url", normalized_url)
        raw_anon_key = self.anon_key.get_secret_value().strip()
        if not raw_anon_key:
            raise ValueError("Supabase anon key must not be empty")
        if raw_anon_key.startswith("sb_secret_"):
            raise ValueError(
                "Privileged Supabase secret keys cannot be used as the login publishable/anon key"
            )
        if self.issuer is not None:
            if not self.issuer.strip() or self.issuer != self.issuer.strip():
                raise ValueError("Supabase issuer must not be empty or padded")
            if len(self.issuer.encode("utf-8")) > 256:
                raise ValueError("Supabase issuer exceeds maximum length")
        if self.jwks_url is not None:
            normalized_jwks = _validate_endpoint_url(self.jwks_url, allow_path=True)
            object.__setattr__(self, "jwks_url", normalized_jwks)
        if len(self.effective_issuer.encode("utf-8")) > 256:
            raise ValueError("Supabase issuer exceeds maximum length")
        return self


class SupabaseAdminSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    url: str
    secret_key: SecretStr
    issuer: str | None = None
    request_timeout_seconds: float = Field(
        default=DEFAULT_SUPABASE_REQUEST_TIMEOUT_SECONDS, gt=0.0, le=30.0
    )
    redirect_urls: tuple[str, ...] = ()

    @property
    def effective_issuer(self) -> str:
        return self.issuer if self.issuer is not None else f"{self.url}/auth/v1"

    @model_validator(mode="after")
    def validate_admin(self) -> Self:
        normalized_url = _validate_endpoint_url(self.url, allow_path=False)
        object.__setattr__(self, "url", normalized_url)
        raw_secret = self.secret_key.get_secret_value().strip()
        if not raw_secret:
            raise ValueError("Supabase secret key must not be empty")
        if raw_secret.startswith("sb_publishable_"):
            raise ValueError(
                "Publishable Supabase keys cannot be used as the administrative secret key"
            )
        if self.issuer is not None:
            if not self.issuer.strip() or self.issuer != self.issuer.strip():
                raise ValueError("Supabase issuer must not be empty or padded")
            if len(self.issuer.encode("utf-8")) > 256:
                raise ValueError("Supabase issuer exceeds maximum length")
        if len(self.effective_issuer.encode("utf-8")) > 256:
            raise ValueError("Supabase issuer exceeds maximum length")
        normalized_redirects: list[str] = []
        for target in self.redirect_urls:
            normalized_redirects.append(_validate_endpoint_url(target, allow_path=True))
        object.__setattr__(self, "redirect_urls", tuple(normalized_redirects))
        return self


class AuthSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    signing_key: SecretStr
    provider: Literal["local", "supabase"] = "local"
    supabase: SupabaseAuthSettings | None = None
    supabase_admin: SupabaseAdminSettings | None = None
    issuer: str = Field(default="viora", min_length=1)
    audience: str = Field(default="viora-api", min_length=1)
    access_seconds: int = Field(default=DEFAULT_ACCESS_SECONDS, gt=0)
    refresh_seconds: int = Field(default=DEFAULT_REFRESH_SECONDS, gt=0)
    absolute_seconds: int = Field(default=DEFAULT_ABSOLUTE_SECONDS, gt=0)
    invitation_ttl_seconds: int = Field(
        default=DEFAULT_INVITATION_TTL_SECONDS, ge=300, le=30 * 24 * 60 * 60
    )
    cookie_secure: bool = True
    login_rate_limit: int = Field(default=10, gt=0)
    login_rate_window_seconds: int = Field(default=60, gt=0)
    refresh_rate_limit: int = Field(default=30, gt=0)
    refresh_rate_window_seconds: int = Field(default=60, gt=0)

    @model_validator(mode="after")
    def validate_security(self) -> Self:
        if len(self.signing_key.get_secret_value().encode()) < 32:
            raise ValueError(
                "JWT signing key requires at least 32 bytes of random secret material"
            )
        if self.refresh_seconds > self.absolute_seconds:
            raise ValueError("Refresh lifetime cannot exceed absolute session lifetime")
        if self.provider == "supabase" and self.supabase is None:
            raise ValueError(
                "Supabase authentication settings are required when provider is 'supabase'"
            )
        if self.provider == "local" and (
            self.supabase is not None or self.supabase_admin is not None
        ):
            raise ValueError(
                "Supabase authentication settings cannot be configured for local provider"
            )
        return self


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    auth: AuthSettings | None = None
    database_url: SecretStr
    onboarding_database_url: SecretStr | None = None
    environment: Literal["development", "test", "production"] = "development"
    cors_origins: tuple[str, ...] = ()
    pool_size: int = Field(default=5, gt=0)
    pool_timeout: int = Field(default=5, gt=0)
    media_storage_dir: str = Field(default="./storage", min_length=1)
    storage_provider: Literal["local", "s3"] = "local"
    s3_bucket_name: str | None = None
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_key_prefix: str = ""
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    cloudflare_account_id: str | None = None
    cloudflare_api_token: SecretStr | None = None
    cloudflare_ai_model: str = "@cf/meta/llama-3.1-8b-instruct-fast"
    cloudflare_ai_gateway_slug: str | None = None
    cloudflare_worker_url: str | None = None
    cloudflare_worker_secret: SecretStr | None = None
    ai_provider: Literal["none", "cloudflare", "cloudflare_worker", "openai"] = "none"
    trusted_ai_hosts: tuple[str, ...] = (
        "api.openai.com",
        "api.cloudflare.com",
        "gateway.ai.cloudflare.com",
        "vioracreator.speedrun3ai.workers.dev",
    )
    allow_local_ai_endpoint: bool = False
    default_ai_model: str = "gpt-4o-mini"
    default_embedding_model: str = "text-embedding-3-small"
    embedding_provider: Literal["none", "local_onnx", "fake"] = "local_onnx"
    local_embedding_model_dir: str | None = "./storage/models/bge-small-en-v1.5-int8"
    source_max_bytes: int = Field(
        default=10 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024
    )
    source_max_pdf_pages: int = Field(default=100, ge=1, le=500)
    source_max_text_chars: int = Field(default=200_000, ge=10, le=1_000_000)
    source_min_text_chars: int = Field(default=3, ge=1, le=100)
    worker_poll_interval_seconds: float = Field(default=0.25, gt=0.0, le=60.0)
    worker_lease_seconds: int = Field(default=30, ge=5, le=600)
    worker_heartbeat_seconds: int = Field(default=5, ge=1, le=300)
    worker_max_attempts: int = Field(default=3, ge=1, le=10)
    worker_concurrency: int = Field(default=2, ge=1, le=16)
    worker_page_workers: int = Field(default=2, ge=1, le=8)
    worker_task_timeout_seconds: float = Field(default=60.0, ge=1.0, le=600.0)
    worker_enable_ocr: bool = True
    extraction_cache_ttl_seconds: int = Field(
        default=7 * 24 * 3600, ge=60, le=90 * 24 * 3600
    )

    @model_validator(mode="after")
    def validate_connections(self) -> Self:
        from sqlalchemy.exc import ArgumentError

        try:
            url = make_url(self.database_url.get_secret_value())
        except ArgumentError:
            raise ValueError("Invalid database URL") from None
        if url.drivername != "postgresql+psycopg" or not url.database:
            raise ValueError("A PostgreSQL psycopg database is required")
        if self.onboarding_database_url is not None:
            try:
                ob_url = make_url(self.onboarding_database_url.get_secret_value())
            except ArgumentError:
                raise ValueError("Invalid onboarding database URL") from None
            if ob_url.drivername != "postgresql+psycopg" or not ob_url.database:
                raise ValueError("A PostgreSQL psycopg onboarding database is required")
        for origin in self.cors_origins:
            parts = urlsplit(origin)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or "*" in origin
                or parts.username
                or parts.password
                or parts.path
                or parts.query
                or parts.fragment
            ):
                raise ValueError("Expected an explicit HTTP origin")
            _ = parts.port
        if (
            self.environment == "production"
            and self.auth is not None
            and not self.auth.cookie_secure
        ):
            raise ValueError("Production requires Secure authentication cookies")
        if (
            self.environment == "production"
            and self.auth is not None
            and self.auth.supabase is not None
            and (
                urlsplit(self.auth.supabase.url).scheme != "https"
                or urlsplit(self.auth.supabase.effective_jwks_url).scheme != "https"
            )
        ):
            raise ValueError(
                "Production requires HTTPS for Supabase authentication endpoints"
            )
        if (
            self.environment == "production"
            and self.auth is not None
            and self.auth.supabase_admin is not None
            and (
                urlsplit(self.auth.supabase_admin.url).scheme != "https"
                or any(
                    urlsplit(r).scheme != "https"
                    for r in self.auth.supabase_admin.redirect_urls
                )
            )
        ):
            raise ValueError(
                "Production requires HTTPS for Supabase admin and redirect URLs"
            )
        if self.environment == "production" and self.allow_local_ai_endpoint:
            raise ValueError(
                "Local insecure AI endpoints cannot be enabled in production"
            )
        if self.embedding_provider == "fake" and self.environment != "test":
            raise ValueError(
                "Fake embedding provider is restricted to test environments"
            )
        if self.storage_provider == "s3":
            if not (self.s3_bucket_name and self.s3_bucket_name.strip()):
                raise ValueError("S3_BUCKET_NAME is required when STORAGE_PROVIDER=s3")
            if self.s3_access_key_id is None or not self.s3_access_key_id.get_secret_value().strip():
                raise ValueError("S3_ACCESS_KEY_ID is required when STORAGE_PROVIDER=s3")
            if self.s3_secret_access_key is None or not self.s3_secret_access_key.get_secret_value().strip():
                raise ValueError("S3_SECRET_ACCESS_KEY is required when STORAGE_PROVIDER=s3")
            if self.s3_endpoint_url:
                ep = urlsplit(self.s3_endpoint_url.strip())
                local_http = (
                    self.environment != "production"
                    and ep.scheme == "http"
                    and ep.hostname in {"127.0.0.1", "localhost"}
                )
                if (
                    (ep.scheme != "https" and not local_http)
                    or not ep.hostname
                    or ep.username
                    or ep.password
                    or ep.query
                    or ep.fragment
                ):
                    raise ValueError(
                        "S3_ENDPOINT_URL must be an explicit HTTPS URL (no credentials/query)"
                    )
        return self

    @classmethod
    def load(cls) -> Self:
        values = {
            **dotenv_values(Path(__file__).resolve().parents[2] / ".env"),
            **os.environ,
        }
        auth_provider = values.get("AUTH_PROVIDER", "local")
        supabase_cfg: dict[str, object] | None = None
        if auth_provider == "supabase":
            supabase_cfg = {
                "url": values.get("AUTH_SUPABASE_URL"),
                "anon_key": values.get("AUTH_SUPABASE_ANON_KEY"),
                "issuer": values.get("AUTH_SUPABASE_ISSUER") or None,
                "audience": values.get("AUTH_SUPABASE_AUDIENCE", "authenticated"),
                "jwks_url": values.get("AUTH_SUPABASE_JWKS_URL") or None,
                "jwks_cache_ttl_seconds": values.get(
                    "AUTH_SUPABASE_JWKS_CACHE_TTL_SECONDS",
                    DEFAULT_SUPABASE_JWKS_CACHE_TTL_SECONDS,
                ),
                "jwks_cache_max_keys": values.get(
                    "AUTH_SUPABASE_JWKS_CACHE_MAX_KEYS",
                    DEFAULT_SUPABASE_JWKS_CACHE_MAX_KEYS,
                ),
                "jwks_rotation_cooldown_seconds": values.get(
                    "AUTH_SUPABASE_JWKS_ROTATION_COOLDOWN_SECONDS",
                    DEFAULT_SUPABASE_JWKS_ROTATION_COOLDOWN_SECONDS,
                ),
                "request_timeout_seconds": values.get(
                    "AUTH_SUPABASE_REQUEST_TIMEOUT_SECONDS",
                    DEFAULT_SUPABASE_REQUEST_TIMEOUT_SECONDS,
                ),
            }
        supabase_admin_cfg: dict[str, object] | None = None
        if auth_provider == "supabase" and values.get("AUTH_SUPABASE_SECRET_KEY"):
            supabase_admin_cfg = {
                "url": values.get("AUTH_SUPABASE_URL"),
                "secret_key": values.get("AUTH_SUPABASE_SECRET_KEY"),
                "issuer": values.get("AUTH_SUPABASE_ISSUER") or None,
                "request_timeout_seconds": values.get(
                    "AUTH_SUPABASE_REQUEST_TIMEOUT_SECONDS",
                    DEFAULT_SUPABASE_REQUEST_TIMEOUT_SECONDS,
                ),
                "redirect_urls": tuple(
                    x.strip()
                    for x in (values.get("AUTH_SUPABASE_REDIRECT_URLS") or "").split(
                        ","
                    )
                    if x.strip()
                ),
            }
        return cls.model_validate(
            {
                "database_url": values.get("DATABASE_URL"),
                "onboarding_database_url": values.get("AUTH_ONBOARDING_DATABASE_URL")
                or None,
                "auth": {
                    "signing_key": values.get("AUTH_SIGNING_KEY"),
                    "provider": auth_provider,
                    "supabase": supabase_cfg,
                    "supabase_admin": supabase_admin_cfg,
                    "issuer": values.get("AUTH_ISSUER", "viora"),
                    "audience": values.get("AUTH_AUDIENCE", "viora-api"),
                    "access_seconds": values.get(
                        "AUTH_ACCESS_SECONDS", DEFAULT_ACCESS_SECONDS
                    ),
                    "refresh_seconds": values.get(
                        "AUTH_REFRESH_SECONDS", DEFAULT_REFRESH_SECONDS
                    ),
                    "absolute_seconds": values.get(
                        "AUTH_ABSOLUTE_SECONDS", DEFAULT_ABSOLUTE_SECONDS
                    ),
                    "invitation_ttl_seconds": values.get(
                        "AUTH_INVITATION_TTL_SECONDS", DEFAULT_INVITATION_TTL_SECONDS
                    ),
                    "cookie_secure": values.get("AUTH_COOKIE_SECURE", "true"),
                    "login_rate_limit": values.get("AUTH_LOGIN_RATE_LIMIT", 10),
                    "login_rate_window_seconds": values.get(
                        "AUTH_LOGIN_RATE_WINDOW_SECONDS", 60
                    ),
                    "refresh_rate_limit": values.get("AUTH_REFRESH_RATE_LIMIT", 30),
                    "refresh_rate_window_seconds": values.get(
                        "AUTH_REFRESH_RATE_WINDOW_SECONDS", 60
                    ),
                }
                if values.get("AUTH_SIGNING_KEY")
                else None,
                "environment": values.get("APP_ENV", "development"),
                "cors_origins": tuple(
                    x.strip()
                    for x in (values.get("CORS_ORIGINS") or "").split(",")
                    if x.strip()
                ),
                "pool_size": values.get("DB_POOL_SIZE", 5),
                "pool_timeout": values.get("DB_POOL_TIMEOUT", 5),
                "media_storage_dir": values.get("MEDIA_STORAGE_DIR", "./storage"),
                "storage_provider": (values.get("STORAGE_PROVIDER") or "local").strip().lower(),
                "s3_bucket_name": values.get("S3_BUCKET_NAME") or None,
                "s3_endpoint_url": values.get("S3_ENDPOINT_URL") or None,
                "s3_region": values.get("S3_REGION") or None,
                "s3_access_key_id": values.get("S3_ACCESS_KEY_ID") or None,
                "s3_secret_access_key": values.get("S3_SECRET_ACCESS_KEY") or None,
                "s3_key_prefix": values.get("S3_KEY_PREFIX") or "",
                "openai_api_key": values.get("OPENAI_API_KEY"),
                "openai_base_url": values.get("OPENAI_BASE_URL"),
                "cloudflare_account_id": values.get("CLOUDFLARE_ACCOUNT_ID"),
                "cloudflare_api_token": values.get("CLOUDFLARE_API_TOKEN"),
                "cloudflare_ai_model": values.get(
                    "CLOUDFLARE_AI_MODEL", "@cf/meta/llama-3.1-8b-instruct-fast"
                ),
                "cloudflare_ai_gateway_slug": values.get("CLOUDFLARE_AI_GATEWAY_SLUG"),
                "cloudflare_worker_url": values.get("CLOUDFLARE_WORKER_URL"),
                "cloudflare_worker_secret": values.get("CLOUDFLARE_WORKER_SECRET"),
                "ai_provider": values.get("AI_PROVIDER", "none"),
                "trusted_ai_hosts": tuple(
                    x.strip().lower()
                    for x in (
                        values.get("TRUSTED_AI_HOSTS")
                        or "api.openai.com,api.cloudflare.com,gateway.ai.cloudflare.com,vioracreator.speedrun3ai.workers.dev"
                    ).split(",")
                    if x.strip()
                ),
                "allow_local_ai_endpoint": values.get(
                    "ALLOW_LOCAL_AI_ENDPOINT", "false"
                ),
                "default_ai_model": values.get("DEFAULT_AI_MODEL", "gpt-4o-mini"),
                "default_embedding_model": values.get(
                    "DEFAULT_EMBEDDING_MODEL", "text-embedding-3-small"
                ),
                "embedding_provider": values.get("EMBEDDING_PROVIDER", "local_onnx"),
                "local_embedding_model_dir": values.get(
                    "LOCAL_EMBEDDING_MODEL_DIR",
                    "./storage/models/bge-small-en-v1.5-int8",
                ),
                "source_max_bytes": values.get("SOURCE_MAX_BYTES", 10 * 1024 * 1024),
                "source_max_pdf_pages": values.get("SOURCE_MAX_PDF_PAGES", 100),
                "source_max_text_chars": values.get("SOURCE_MAX_TEXT_CHARS", 200_000),
                "source_min_text_chars": values.get("SOURCE_MIN_TEXT_CHARS", 3),
                "worker_poll_interval_seconds": values.get(
                    "WORKER_POLL_INTERVAL_SECONDS", 0.25
                ),
                "worker_lease_seconds": values.get("WORKER_LEASE_SECONDS", 30),
                "worker_heartbeat_seconds": values.get("WORKER_HEARTBEAT_SECONDS", 5),
                "worker_max_attempts": values.get("WORKER_MAX_ATTEMPTS", 3),
                "worker_concurrency": values.get("WORKER_CONCURRENCY", 2),
                "worker_page_workers": values.get("WORKER_PAGE_WORKERS", 2),
                "worker_task_timeout_seconds": values.get(
                    "WORKER_TASK_TIMEOUT_SECONDS", 60.0
                ),
                "worker_enable_ocr": values.get("WORKER_ENABLE_OCR", "true"),
                "extraction_cache_ttl_seconds": values.get(
                    "EXTRACTION_CACHE_TTL_SECONDS", 7 * 24 * 3600
                ),
            }
        )
