# Backend Core Configuration
# This file defines all application settings and configurations

from typing import Optional, Union
from enum import Enum
from functools import lru_cache
import hashlib
import logging
import os
import secrets
import string

from pydantic import (
    AliasChoices,
    SecretStr,
    HttpUrl,
    field_validator,
    model_validator,
    Field,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# Secrets that have been published in this repository and therefore must never
# sign a real token. Matched by exact value rather than substring: a substring
# check on words like "test" or "example" would reject legitimate random
# secrets that happen to contain them.
_PUBLISHED_PLACEHOLDER_SECRETS = frozenset(
    {
        # Former hardcoded default of JWTSettings.secret_key.
        b'\x0c\xee\x8dQ\x10\x18\t8\xc7\xe3D!\x1aHN\xa3O\x9d;\x14e\xe5\xc3L\x12\x82\xc7\x03\xd1\x87\x1fD',
        # Shipped in .env.example, which the quickstart copies to .env.
        b'\xc3x\x07\xf8M\xc6\x82U\x96\x95\xe4\x80\xe9\xbf=\xb0\xe1\x1aU=p\xb6\xf08\xd7O\xfa?\xd9\x94\xb2\xef',
    }
)

# A key at least this long is assumed generated, not typed, so the character
# composition rules are waived. 64 is the output length of both
# `openssl rand -hex 32` and `secrets.token_urlsafe(48)`.
_HIGH_ENTROPY_KEY_LENGTH = 64
# Guards against a long but degenerate key such as "aaaa...". Hex output uses
# 16 symbols, so this stays comfortably below any real generator's variety.
_MIN_DISTINCT_CHARS = 12

# Loopback only, so a stock install works and anything wider is an explicit
# opt-in. host.docker.internal is included because .env.example ships it as the
# default OLLAMA_URL; omitting it would reject the documented Docker setup.
_DEFAULT_ALLOWED_LLM_HOSTS = "localhost,127.0.0.1,::1,ollama,vllm,host.docker.internal"


# ==============================================================================
# INDIVIDUAL SETTINGS CLASSES (in order of dependency)
# ==============================================================================


# Configure database connection URL (set DATABASE_URL env var in production)
class DatabaseSettings(BaseSettings):
    """Database connection settings.

    WP1: pool parameters are configurable with conservative production
    defaults. ``idle_in_transaction_timeout_ms`` mirrors PostgreSQL's
    ``idle_in_transaction_session_timeout`` at the application layer
    (applied per-connection on connect); 0 disables the guard.
    """

    DATABASE_URL: str = "sqlite:///./dev.db"

    # SQLAlchemy QueuePool configuration (WP1)
    pool_size: int = Field(default=20, validation_alias="DB_POOL_SIZE")
    max_overflow: int = Field(default=40, validation_alias="DB_MAX_OVERFLOW")
    pool_timeout: int = Field(default=30, validation_alias="DB_POOL_TIMEOUT")
    pool_recycle: int = Field(default=3600, validation_alias="DB_POOL_RECYCLE")
    pool_pre_ping: bool = Field(default=True, validation_alias="DB_POOL_PRE_PING")
    # Application-level idle-in-transaction guard (ms). 0 = disabled.
    idle_in_transaction_timeout_ms: int = Field(
        default=30000, validation_alias="DB_IDLE_IN_TX_TIMEOUT_MS"
    )

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


# Configure API keys for external services
class OllamaSettings(BaseSettings):
    """Ollama LLM service settings."""

    # API key is optional and masked in logs for security
    api_key: Optional[SecretStr] = None

    # Validates that the URL is a real web address
    base_url: HttpUrl = Field(default="http://localhost:11434", validation_alias="OLLAMA_URL")

    # Defaulting to an Ollama-native model name like 'llama3' or 'mistral'
    model_name: str = Field(default="llama3", validation_alias="OLLAMA_MODEL")

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


class YouTubeSettings(BaseSettings):
    """YouTube API settings."""

    api_key: Optional[SecretStr] = None
    # You can validate that the base URL is a real URL
    base_url: HttpUrl = "https://www.googleapis.com/youtube/v3"

    # You can validate that the channel ID is a valid YouTube channel ID
    channel_ids: Optional[list[str]] = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


# Configure CORS allowed origins
class CorsSettings(BaseSettings):
    """
    CORS (Cross-Origin Resource Sharing) configuration.

    A list of origins is a whitelist of web addresses (protocols, domains, and ports)
    that your backend trustingly allows to access its data.
    """

    # A list of origins that are allowed to make requests
    # Default to an empty list for safety
    origins: list[str] = []

    @field_validator("origins", mode="before")
    @classmethod
    def parse_origins(cls, v: Union[str, list[str]]) -> list[str]:
        """
        Parse origins from environment variable or direct input.

        Pydantic validators run before the field is saved. This one handles
        the case where origins come from an environment variable (string)
        vs direct Python code (list).

        Args:
            cls: CorsSettings class
            v: Value being passed in - can be a string (from env var) or list

        Returns:
            list[str]: Clean list of origins
        """
        import json
        # If it's already a list, return as-is
        if isinstance(v, list):
            return v
        # If the input looks like a JSON array, parse it properly
        if isinstance(v, str) and v.startswith("["):
            try:
                parsed = json.loads(v)
                if isinstance(parsed, list):
                    return [str(i).strip() for i in parsed]
            except json.JSONDecodeError:
                pass
        # Otherwise, split by commas
        if isinstance(v, str):
            return [i.strip() for i in v.split(",")]
        return v

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_prefix="CORS_")


# Configure logging levels and formats
class LoggingSettings(BaseSettings):
    """Logging configuration."""

    # See .env to override this value
    LOG_LEVEL: str = "INFO"
    # Log format for console output
    LOG_FORMAT: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


# Authentication & JWT
class JWTSettings(BaseSettings):
    """
    JWT (JSON Web Token) authentication settings.

    Secret Keys: JWT_SECRET_KEY has no default. Outside production an ephemeral
    random key is generated at startup so the quickstart still boots; in
    production the key must be supplied explicitly. Either way no published
    placeholder can ever sign a token.

    Algorithms: Set ALGORITHM: str = "HS256" as a default.

    Expirations: Use int values for ACCESS_TOKEN_EXPIRE_MINUTES.
    """

    # Use SecretStr to prevent accidental logging of the key.
    # Deliberately has no default: a hardcoded one is published the moment the
    # repository is public, and every strength check below would still pass it.
    # Resolution happens in _resolve_secret_key below.
    #
    # This class has no env_prefix, so the field name alone would bind to
    # SECRET_KEY while every deployment artifact sets JWT_SECRET_KEY. Prod ran
    # for months on an unread variable because of that mismatch. JWT_SECRET_KEY
    # is the documented name and wins; SECRET_KEY stays accepted so the
    # hand-patched production host does not break on the next deploy.
    secret_key: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices("JWT_SECRET_KEY", "SECRET_KEY"),
    )

    # Field encryption key for Fernet symmetric encryption of API keys and secrets
    # Should be overridden in .env for production
    # Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    field_encryption_key: Optional[SecretStr] = None

    # Standard JWT defaults
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30

    @field_validator("secret_key", mode="after")
    @classmethod
    def validate_jwt_secret(cls, v: Optional[SecretStr]) -> Optional[SecretStr]:
        """Validate JWT secret key strength and format."""
        # An unset key is resolved in _resolve_secret_key, which either
        # generates one or fails, depending on the environment.
        #
        # A blank value is treated the same as unset, not as "set to nothing".
        # docker-compose.yml passes `JWT_SECRET_KEY: ${JWT_SECRET_KEY}` with no
        # `:-` default, so leaving it unset in .env (the documented way to get
        # an auto-generated dev key) arrives in the container as an empty
        # string, not an absent variable. Rejecting that outright broke
        # `docker compose up -d` on a genuinely fresh clone.
        if v is None or not v.get_secret_value().strip():
            return None

        raw_value = v.get_secret_value()

        # 1. Length Check
        if len(raw_value) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters long")

        # 2. Published placeholders. Checked by exact value first, so the two
        #    secrets that exist in this repo can never be used, then by the
        #    looser "change-me" heuristic for anything else.
        if hashlib.sha256(raw_value.encode()).digest() in _PUBLISHED_PLACEHOLDER_SECRETS:
            raise ValueError(
                "JWT_SECRET_KEY is set to a placeholder published in this "
                "repository and would be public knowledge. Generate a real key: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        if "change-me" in raw_value.lower():
            raise ValueError("JWT_SECRET_KEY must be changed from the default value")

        # 3. High-entropy keys skip the composition rules below.
        #    Those rules exist to stop weak human-chosen passphrases. The output
        #    of `openssl rand -hex 32` or `secrets.token_urlsafe(48)` is 64
        #    characters of pure randomness with no uppercase or punctuation, and
        #    rejecting it would push operators toward weaker, typeable keys.
        #    Character variety is still required so "aaaa..." cannot pass.
        if len(raw_value) >= _HIGH_ENTROPY_KEY_LENGTH:
            if len(set(raw_value)) < _MIN_DISTINCT_CHARS:
                raise ValueError(
                    "JWT_SECRET_KEY is long but has too little variety to be "
                    'random. Generate one with: python -c "import secrets; '
                    'print(secrets.token_urlsafe(48))"'
                )
            return v

        # 4. Digit Check
        if not any(c.isdigit() for c in raw_value):
            raise ValueError("JWT_SECRET_KEY must contain at least one digit")

        # 4. Casing Check (Ensures BOTH exist)
        if not any(c.isupper() for c in raw_value):
            raise ValueError(
                "JWT_SECRET_KEY must contain at least one uppercase letter"
            )
        if not any(c.islower() for c in raw_value):
            raise ValueError(
                "JWT_SECRET_KEY must contain at least one lowercase letter"
            )

        # 5. Special Character Check
        # Using string.punctuation: !"#$%&'()*+,-./:;<=>?@[\]^_`{|}~
        if not any(c in string.punctuation for c in raw_value):
            raise ValueError(
                "JWT_SECRET_KEY must contain at least one special character"
            )

        return v

    @model_validator(mode="after")
    def _resolve_secret_key(self) -> "JWTSettings":
        """Supply a secret when none was configured, or refuse to start.

        Production must set JWT_SECRET_KEY explicitly. Everywhere else an
        ephemeral random key is generated so `cp .env.example .env` still boots
        without a published secret ever signing a token. Tokens issued with a
        generated key do not survive a restart, which is correct for dev.
        """
        if self.secret_key is not None:
            return self

        environment = os.getenv("ENVIRONMENT", "development").strip().lower()
        if environment == "production":
            raise ValueError(
                "JWT_SECRET_KEY must be set when ENVIRONMENT=production. "
                'Generate one with: python -c "import secrets; '
                'print(secrets.token_urlsafe(48))"'
            )

        self.secret_key = SecretStr(secrets.token_urlsafe(48))
        logger.warning(
            "JWT_SECRET_KEY is not set. Generated an ephemeral key for "
            "environment=%s. Tokens will be invalidated on restart. Set "
            "JWT_SECRET_KEY explicitly for any persistent deployment.",
            environment,
        )
        return self

    # populate_by_name keeps `JWTSettings(secret_key=...)` working now that the
    # field carries a validation_alias.
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", populate_by_name=True
    )


# Configure service timeouts
class ServiceTimeouts(BaseSettings):
    """Service timeout configuration."""

    YOUTUBE_API_TIMEOUT: int = 30  # seconds
    DOC_CONVERSION_TIMEOUT: int = 60  # seconds
    whisper_timeout: int = 300  # seconds (5 min for audio transcription)
    llm_timeout: int = 120  # seconds (2 min for LLM generation)

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


# Configure rate limiting parameters
class RateLimitingConfig(BaseSettings):
    """Rate limiting configuration."""

    MAX_REQUESTS_PER_MINUTE: int = 100
    RATE_LIMIT_WINDOW: int = 60  # seconds
    ENABLE_RATE_LIMITING: bool = True

    model_config = SettingsConfigDict(env_prefix="RATE_LIMIT_", case_sensitive=False, env_file=".env", extra="ignore")


# Configure cache settings
class CacheSettings(BaseSettings):
    """Cache configuration for Redis."""

    cache_type: str = Field(default="redis", description="Cache backend type")
    redis_url: str = Field(default="redis://localhost:6379/0", description="Redis connection URL")
    redis_host: str = Field(default="localhost", description="Redis host")
    redis_port: int = Field(default=6379, description="Redis port")
    redis_db: int = Field(default=0, description="Redis database number")
    redis_password: str | None = Field(default=None, description="Redis password")
    cache_ttl: int = Field(default=3600, description="Default cache TTL in seconds")

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)


# Define feature flags
class FeatureFlags(BaseSettings):
    """Feature flags for enabling/disabling functionality."""

    ENABLE_ANALYTICS: bool = True
    ENABLE_LOGGING: bool = True
    ENABLE_METRICS: bool = True
    ENABLE_DEBUG_MODE: bool = False

    model_config = SettingsConfigDict(env_prefix="FEATURE_", case_sensitive=False, env_file=".env", extra="ignore")


class EmailSettings(BaseSettings):
    """SMTP email configuration for sending transactional emails."""

    MAIL_USERNAME: str = ""
    MAIL_PASSWORD: SecretStr = SecretStr("")
    MAIL_FROM: str = "noreply@example.com"
    MAIL_SERVER: str = "smtp.gmail.com"
    MAIL_PORT: int = 587
    MAIL_STARTTLS: bool = True
    MAIL_SSL_TLS: bool = False

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


class PasswordResetSettings(BaseSettings):
    """Password reset token configuration."""

    token_expire_minutes: int = Field(default=60, validation_alias="PASSWORD_RESET_EXPIRE_MINUTES")
    frontend_reset_url: str = Field(default="http://localhost:3000/reset-password", validation_alias="PASSWORD_RESET_URL")

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


class SentrySettings(BaseSettings):
    """Sentry error monitoring configuration."""

    dsn: str = ""
    enabled: bool = False
    environment: str = "development"
    traces_sample_rate: float = Field(default=0.1, ge=0.0, le=1.0)

    model_config = SettingsConfigDict(env_prefix="SENTRY_", env_file=".env", extra="ignore")


class ApiKeySettings(BaseSettings):
    """Machine-to-machine API key for trusted internal automation clients."""

    vidistiller_api_key: str = Field(default="", validation_alias="VIDISTILLER_API_KEY")

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


class VLLMFleetSettings(BaseSettings):
    """vLLM server URLs for the on-prem GPU fleet.

    Each VM runs vLLM directly on port 8000 (OpenAI-compatible /v1/chat/completions).
    vllm-manager on port 8100 is used only for model discovery/swapping, NOT for
    inference requests — it blocks /v1/chat/completions with 409.
    URLs are read from env so the fleet can be reconfigured without code changes.
    """

    primary_url: str = Field(default="", validation_alias="VLLM_PRIMARY_URL")
    secondary_url: str = Field(default="", validation_alias="VLLM_SECONDARY_URL")
    vision_url: str = Field(default="", validation_alias="VLLM_VISION_URL")
    auxiliary_url: str = Field(default="", validation_alias="VLLM_AUXILIARY_URL")
    model_profiles_path: str = Field(
        default="",
        validation_alias="LLM_MODEL_PROFILES_PATH",
    )
    allow_cloud_fallback: bool = Field(
        default=False,
        validation_alias="LLM_ALLOW_CLOUD_FALLBACK",
    )

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


class StorageSettings(BaseSettings):
    """File storage and upload configuration."""

    data_dir: str = Field(default="", validation_alias="DATA_DIR")
    max_import_size_bytes: int = Field(
        default=100 * 1024 * 1024,  # 100 MB
        validation_alias="MAX_IMPORT_SIZE_BYTES",
    )

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


class AdmissionSettings(BaseSettings):
    """Admission control and sidecar lease configuration (WP2).

    Conservative production defaults; every value is operator-configurable.
    The lease TTL must exceed the maximum LLM request timeout plus a grace
    period (Review Round 1 Finding 5), and slots are only reclaimed after a
    quarantine window so a stale external request can never be silently
    overcommitted.
    """

    # Global active-job cap (0 = unlimited, but then no queueing occurs).
    global_active_limit: int = Field(default=4, validation_alias="ADMISSION_GLOBAL_ACTIVE_LIMIT")
    # Per-user active-job cap.
    per_user_active_limit: int = Field(default=2, validation_alias="ADMISSION_PER_USER_ACTIVE_LIMIT")
    # Sidecar lease TTL (seconds). Default 1200 > LLM_TIMEOUT 600 + grace.
    lease_ttl_seconds: int = Field(default=1200, validation_alias="LEASE_TTL_SECONDS")
    # Heartbeat interval (seconds); must be well below the TTL.
    heartbeat_interval_seconds: int = Field(default=60, validation_alias="LEASE_HEARTBEAT_INTERVAL_SECONDS")
    # Quarantine after expiry before a slot may be reset to free (seconds).
    quarantine_seconds: int = Field(default=900, validation_alias="LEASE_QUARANTINE_SECONDS")
    # Scheduler sweep interval (seconds) for outbox recovery.
    sweep_interval_seconds: int = Field(default=30, validation_alias="ADMISSION_SWEEP_INTERVAL_SECONDS")
    # Number of slots per sidecar (capacity lane).
    slots_per_sidecar: int = Field(default=1, validation_alias="SIDECAR_SLOTS")
    # WP3-hotfix: sidecar telemetry is shared across the API and Celery
    # worker processes through Redis (the API scheduler probes and publishes;
    # every worker process reads through the shared store into its own local
    # cache). TTL bounds how long a published snapshot survives in Redis after
    # the API dies; the local cache TTL bounds how often a worker re-reads
    # Redis (short, so a re-read is at most a few seconds stale vs the shared
    # store). Staleness/fail-closed semantics are unchanged: any entry older
    # than STALE_TELEMETRY_SECONDS is rejected at the eligibility checks.
    telemetry_redis_ttl_seconds: int = Field(default=120, validation_alias="TELEMETRY_REDIS_TTL_SECONDS")
    local_telemetry_cache_ttl_seconds: int = Field(default=5, validation_alias="LOCAL_TELEMETRY_CACHE_TTL_SECONDS")

    model_config = SettingsConfigDict(env_prefix="", env_file=".env", extra="ignore")


# Transcript confidence scores — named constants instead of inline magic numbers.
# YouTube's own captions are authoritative transcripts; lower score reflects minor
# formatting artefacts (auto-timing, HTML entities). Whisper is a local model with
# high word-level accuracy on clean audio, hence the higher score.
TRANSCRIPT_CONFIDENCE_CAPTIONS: float = 0.85   # youtube_captions / yt_dlp_captions
TRANSCRIPT_CONFIDENCE_WHISPER: float = 0.90    # whisper_local


class SlideDetectionSettings(BaseSettings):
    """Configuration for slide detection in presentation-style videos."""

    ssim_threshold: float = 0.85
    ssim_ambiguous_low: float = 0.85
    ssim_ambiguous_high: float = 0.93
    sampling_fps: float = 1.0
    min_slide_duration: float = 3.0
    llm_model: str = "mistral"
    llm_timeout: int = 30
    ocr_enabled: bool = True
    layout_sample_count: int = 5
    incremental_ssim_threshold: float = 0.95
    # WP3: batched ambiguity classification. Items per request; 1 = legacy
    # sequential behavior. Concurrency > 1 enables bounded parallel batches
    # under the sidecar lease (Review Round 1 Finding 8).
    llm_batch_size: int = Field(default=20, validation_alias="SLIDE_LLM_BATCH_SIZE")
    llm_batch_concurrency: int = Field(default=1, validation_alias="SLIDE_LLM_BATCH_CONCURRENCY")

    # Fast, dynamic content-region analysis.  Presentation videos frequently
    # switch between a slide-plus-speaker layout and speaker-only segments, so
    # one layout vote for the whole file is not sufficient.  Frames are reduced
    # before CV work and a new region must persist for a few samples before it
    # becomes the active temporal segment.
    scan_max_width: int = Field(default=640, ge=160, le=1920, validation_alias="SLIDE_SCAN_MAX_WIDTH")
    layout_analysis_width: int = Field(default=320, ge=160, le=960, validation_alias="SLIDE_LAYOUT_ANALYSIS_WIDTH")
    layout_confirm_samples: int = Field(default=2, ge=1, le=10, validation_alias="SLIDE_LAYOUT_CONFIRM_SAMPLES")
    slide_presence_score: float = Field(default=0.45, ge=0.0, le=1.0, validation_alias="SLIDE_PRESENCE_SCORE")

    # pip_speaker (screencasting) tuning: screen motion scores 0.80-0.90 naturally,
    # so real transitions need a lower floor and slides need a longer minimum duration.
    pip_speaker_ssim_threshold: float = 0.65
    pip_speaker_ssim_ambiguous_low: float = 0.65
    pip_speaker_ssim_ambiguous_high: float = 0.80
    pip_speaker_min_slide_duration: float = 20.0

    model_config = SettingsConfigDict(env_prefix="SLIDE_", case_sensitive=False, env_file=".env", extra="ignore")


# Add environment-specific settings (dev, test, prod)
class Environment(str, Enum):
    """Application environment."""

    DEVELOPMENT = "development"
    TESTING = "testing"
    PRODUCTION = "production"

# Combine all settings
class Settings(BaseSettings):
    """
    Main settings class that combines all application configuration.

    This is the single source of truth for all application settings.
    Load from environment variables and .env files.
    """

    # Every sub-settings field uses default_factory. A bare `DatabaseSettings()`
    # here is evaluated when this class is *defined*, i.e. at import, freezing
    # whatever env vars happened to be set then and making the module itself
    # un-importable if a security-gated field (jwt) fails to validate. With
    # default_factory the env is read when Settings() is constructed — which,
    # with the lru_cache on get_settings(), is the first real access — so tests,
    # tooling and per-deploy env all see the current environment.
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    jwt: JWTSettings = Field(default_factory=JWTSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    cors: CorsSettings = Field(default_factory=CorsSettings)
    ollama: OllamaSettings = Field(default_factory=OllamaSettings)
    youtube: YouTubeSettings = Field(default_factory=YouTubeSettings)
    service_timeouts: ServiceTimeouts = Field(default_factory=ServiceTimeouts)
    rate_limiting: RateLimitingConfig = Field(default_factory=RateLimitingConfig)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    features: FeatureFlags = Field(default_factory=FeatureFlags)
    slide_detection: SlideDetectionSettings = Field(default_factory=SlideDetectionSettings)
    sentry: SentrySettings = Field(default_factory=SentrySettings)
    email: EmailSettings = Field(default_factory=EmailSettings)
    password_reset: PasswordResetSettings = Field(default_factory=PasswordResetSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    admission: AdmissionSettings = Field(default_factory=AdmissionSettings)
    api_key: ApiKeySettings = Field(default_factory=ApiKeySettings)
    vllm_fleet: VLLMFleetSettings = Field(default_factory=VLLMFleetSettings)
    environment: Environment = Environment.DEVELOPMENT

    # Hosts the backend may use as an LLM / vLLM endpoint. These legitimately
    # point at private addresses (a local Ollama, an on-prem vLLM fleet), so
    # they cannot be screened by IP range like other fetch targets are; an
    # operator-controlled allowlist is used instead.
    allowed_llm_hosts: str = _DEFAULT_ALLOWED_LLM_HOSTS

    @property
    def allowed_llm_host_list(self) -> list[str]:
        """allowed_llm_hosts parsed into a list of hostnames.

        A blank value means "not configured", not "allow nothing":
        docker-compose passes `${ALLOWED_LLM_HOSTS:-}` and would otherwise
        hand every deployment an empty allowlist that rejects local Ollama.
        """
        source = self.allowed_llm_hosts.strip() or _DEFAULT_ALLOWED_LLM_HOSTS
        return [h.strip() for h in source.split(",") if h.strip()]

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")

# Cache settings
@lru_cache()
def get_settings() -> Settings:
    """
    Get cached settings instance.

    Uses lru_cache to ensure only one Settings object is created per application run.
    This is the recommended pattern for FastAPI applications.

    Usage in FastAPI:
        from fastapi import Depends

        def get_user(settings: Settings = Depends(get_settings)):
            db_url = settings.database.DATABASE_URL

    Returns:
        Settings: Cached settings instance
    """
    return Settings()
