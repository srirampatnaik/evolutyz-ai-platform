from typing import List, Optional, Union
from pydantic import AnyHttpUrl, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # General
    PROJECT_NAME: str = "Evolutyz AI Marketing Platform"
    VERSION: str = "0.1.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = "production"
    DEBUG: bool = False

    # Deployment mode: "local" (developer machine, docker compose, tests) or "hosted" (the single-container Early Access
    # image on Render). Hosted mode is STRICT: the settings validator below refuses to start with development
    # authentication, plain-http cookies, host-less links, migrator / bootstrap credentials, or quotas switched off.
    DEPLOYMENT_MODE: str = "local"

    # Authentication
    # Development-only header-based auth (see app/core/dev_auth.py). Fails closed: it is honoured
    # only when DEV_AUTH_ENABLED is explicitly true AND ENVIRONMENT is "development" or "testing".
    # Anywhere else it is ignored; in hosted mode enabling it is a STARTUP ERROR.
    DEV_AUTH_ENABLED: bool = False

    @property
    def dev_auth_allowed(self) -> bool:
        return self.DEV_AUTH_ENABLED and self.ENVIRONMENT in ("development", "testing") and self.DEPLOYMENT_MODE != "hosted"

    @property
    def is_hosted(self) -> bool:
        return self.DEPLOYMENT_MODE == "hosted"

    # Session (cookie) authentication for invite-only accounts (app/auth). The secret signs CSRF tokens.
    SESSION_SECRET: Optional[str] = None            # >= 32 characters; REQUIRED when development auth is off
    SESSION_COOKIE_SECURE: bool = True              # False is allowed only in development / testing
    SESSION_IDLE_MINUTES: int = 720                 # a session unused for this long ends
    SESSION_ABSOLUTE_HOURS: int = 168               # hard lifetime, whatever the activity (7 days)
    INVITE_TTL_HOURS: int = 72
    RESET_TTL_HOURS: int = 24
    PUBLIC_BASE_URL: Optional[str] = None           # e.g. https://evolutyz-early-access.onrender.com (used for links + Origin check)
    TRUSTED_XFF_INDEX: int = 0                      # 0 = ignore X-Forwarded-For; N = the Nth entry from the END (see auth/web.py)
    LOGIN_MAX_FAILURES_PER_EMAIL: int = 5
    LOGIN_MAX_FAILURES_PER_IP: int = 20
    LOGIN_WINDOW_MINUTES: int = 15
    TOKEN_MAX_ATTEMPTS_PER_IP: int = 15             # bad invite / reset token guesses per window
    MIN_PASSWORD_LENGTH: int = 12
    ARGON2_TIME_COST: int = 3
    ARGON2_MEMORY_KIB: int = 32768                  # 32 MiB: safe on a 512 MB host; raise on bigger machines
    ARGON2_PARALLELISM: int = 1
    ARGON2_MAX_CONCURRENT: int = 1                  # simultaneous hashes (memory-hard work is serialised)

    # Early Access marketing review
    EARLY_ACCESS_MODE: bool = False                 # shows the Early Access notice and evaluation labels
    EVALUATION_ONLY: bool = False                   # only evaluation scopes (product:eval-*) may be used to generate
    EVALUATION_SCOPE: str = "product:eval-early-access"

    # Temporary public demo (app/auth/demo.py): visitors use the workspace without signing in. Owner and administration stay
    # protected by account sign-in. The limits below apply to anonymous visitors only, ON TOP of the quotas further down.
    PUBLIC_DEMO_MODE: bool = False
    DEMO_VISITOR_TTL_DAYS: int = 30
    DEMO_NEW_VISITORS_PER_IP_PER_HOUR: int = 60
    DEMO_WRITES_PER_IP_PER_MINUTE: int = 60
    DEMO_MAX_CONCURRENT_CALLS: int = 2              # simultaneous visitor rewrites / image calls (jobs have their own limits)
    DEMO_IP_JOBS_PER_DAY: int = 10                  # per network address, rolling 24 hours
    DEMO_IP_REWRITES_PER_DAY: int = 20
    DEMO_IP_IMAGE_RETRIES_PER_DAY: int = 20
    DEMO_IP_FEEDBACK_PER_DAY: int = 30
    DEMO_GLOBAL_JOBS_PER_DAY: int = 20              # all visitors together, per UTC day
    DEMO_GLOBAL_REWRITES_PER_DAY: int = 40
    DEMO_GLOBAL_IMAGE_CALLS_PER_DAY: int = 75

    # Usage protection (app/quota). Counts of operations, never dollars. -1 = unlimited, 0 = none.
    # Off by default for local development; ALWAYS on (cannot be disabled) in hosted mode.
    QUOTAS_ENABLED: bool = False
    QUOTA_USER_JOBS_PER_DAY: int = 2
    QUOTA_USER_REWRITES_PER_DAY: int = 3
    QUOTA_USER_IMAGE_RETRIES_PER_DAY: int = 4
    QUOTA_GLOBAL_JOBS_PER_MONTH: int = 60
    QUOTA_GLOBAL_REWRITES_PER_MONTH: int = 60
    QUOTA_GLOBAL_IMAGE_CALLS_PER_MONTH: int = 150
    QUOTA_MAX_ACTIVE_JOBS_PER_USER: int = 1
    QUOTA_MAX_ACTIVE_JOBS_GLOBAL: int = 3
    QUOTA_EXEMPT_ADMINS: bool = False

    # CORS
    BACKEND_CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",") if i.strip()]
        elif isinstance(v, list):
            return v
        return []

    # Database
    POSTGRES_SERVER: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_DB: str = "evolutyz_brain"
    DATABASE_URL: Optional[str] = None
    ASYNC_DATABASE_URL: Optional[str] = None
    # Connection handling (see app/database/session.py). Hosted defaults are small: Neon Free + a 512 MB host.
    DB_POOL_SIZE: Optional[int] = None              # default: 10 local, 3 hosted
    DB_MAX_OVERFLOW: Optional[int] = None           # default: 20 local, 2 hosted
    DB_POOL_RECYCLE_SECONDS: int = 300              # Neon closes idle connections; recycle before it does
    DB_POOL_TIMEOUT_SECONDS: float = 30.0
    DB_PREPARED_STATEMENTS: str = "auto"            # auto | on | off. "auto" = off when the URL goes through a pooler (-pooler host)
    DB_SSL_VERIFY: bool = True                      # hosted mode ALWAYS verifies the server certificate (cannot be disabled)
    # Migration identity (Alembic only; never set on backend / worker / Beat). Migrations log in as the migrator and
    # SET ROLE to the owner role. There is no fallback from DATABASE_URL; see alembic/env.py and docs/database-roles.md.
    MIGRATION_DATABASE_URL: Optional[str] = None
    MIGRATION_ROLE: Optional[str] = None

    @property
    def sync_database_uri(self) -> str:
        if self.DATABASE_URL:
            # Ensure sync postgresql driver is used if psycopg2 / postgresql schema is specified
            if self.DATABASE_URL.startswith("postgresql+asyncpg://"):
                return self.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
            return self.DATABASE_URL
        return f"postgresql+psycopg2://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    @property
    def async_database_uri(self) -> str:
        if self.ASYNC_DATABASE_URL:
            return self.ASYNC_DATABASE_URL
        if self.DATABASE_URL:
            if self.DATABASE_URL.startswith("postgresql://"):
                return self.DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://")
            elif self.DATABASE_URL.startswith("postgresql+psycopg2://"):
                return self.DATABASE_URL.replace("postgresql+psycopg2://", "postgresql+asyncpg://")
            return self.DATABASE_URL
        return f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    # Redis & Celery
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: Optional[str] = None
    CELERY_RESULT_BACKEND: Optional[str] = None

    @property
    def celery_broker(self) -> str:
        return self.CELERY_BROKER_URL or self.REDIS_URL

    @property
    def celery_backend(self) -> str:
        return self.CELERY_RESULT_BACKEND or self.REDIS_URL

    # Knowledge ingestion (Milestone 3)
    KNOWLEDGE_STORAGE_BACKEND: str = "local"          # "local" (development) or "s3" (any S3-compatible store, e.g. Neon Object Storage)
    KNOWLEDGE_STORAGE_DIR: str = "var/knowledge"      # relative paths resolve against the backend root
    INGESTION_MAX_UPLOAD_BYTES: int = 25 * 1024 * 1024
    INGESTION_MAX_PDF_PAGES: int = 1000
    INGESTION_MAX_EXTRACTED_CHARS: int = 5_000_000
    INGESTION_MAX_UNCOMPRESSED_BYTES: int = 200 * 1024 * 1024  # DOCX zip-bomb guard
    INGESTION_CHUNK_SIZE: int = 1200                  # target characters per chunk
    INGESTION_CHUNK_OVERLAP: int = 150                # characters carried into the next chunk
    INGESTION_MAX_ATTEMPTS: int = 5                   # total executions per job (auto + manual retries)
    INGESTION_STALE_AFTER_SECONDS: int = 1800         # QUEUED/RUNNING jobs older than this may be re-claimed

    # Public website ingestion / crawler (Milestone 3B)
    CRAWL_USER_AGENT: str = "EvolutyzBrainBot/1.0 (+https://www.evolutyz.com/)"
    CRAWL_ROBOTS_TOKEN: str = "EvolutyzBrainBot"      # product token matched against robots.txt groups
    CRAWL_REQUEST_TIMEOUT_SECONDS: float = 15.0
    CRAWL_REQUEST_DELAY_SECONDS: float = 1.0          # minimum gap between requests to one host
    CRAWL_MAX_RETRIES: int = 2                        # per request (timeouts, connection errors, 5xx, 429)
    CRAWL_BACKOFF_BASE_SECONDS: float = 1.0
    CRAWL_MAX_RETRY_AFTER_SECONDS: float = 30.0       # longer Retry-After => fail the URL instead of waiting
    CRAWL_MAX_RESPONSE_BYTES: int = 5 * 1024 * 1024
    CRAWL_MAX_REDIRECTS: int = 5
    CRAWL_DEFAULT_MAX_DEPTH: int = 2
    CRAWL_DEFAULT_MAX_PAGES: int = 50
    CRAWL_HARD_MAX_DEPTH: int = 5
    CRAWL_HARD_MAX_PAGES: int = 500
    CRAWL_MAX_DURATION_SECONDS: int = 1800
    CRAWL_ALLOWED_PORTS: List[int] = [80, 443]
    CRAWL_MIN_CONTENT_CHARS: int = 80                 # shorter extracted text counts as an empty page
    CRAWL_MAX_SITEMAPS: int = 20
    CRAWL_MAX_SITEMAP_URLS: int = 5000
    # Crawl-job liveness (heartbeat/lease): a RUNNING job is stale only after NO heartbeat for the timeout,
    # so long crawls that keep beating are never mis-detected; a QUEUED job is stale after the queue timeout.
    CRAWL_MAX_ATTEMPTS: int = 3                       # total executions per crawl job (claims incl. recoveries)
    CRAWL_HEARTBEAT_INTERVAL_SECONDS: float = 30.0
    CRAWL_HEARTBEAT_TIMEOUT_SECONDS: int = 300
    CRAWL_QUEUE_TIMEOUT_SECONDS: int = 1800
    CRAWL_RECOVERY_SWEEP_SECONDS: int = 300           # period of the recover_stale_crawls task run by the celery_beat service (min 30)
    # JavaScript rendering (fallback only; see docs/architecture.md). OFF by default, and a source must ALSO opt in
    # (crawl_config.render_js, set by a reviewer through the audited endpoint). The browser runs in a separate,
    # network-isolated container; every browser request is brokered through the worker's SafeFetcher.
    CRAWL_JS_RENDERING_ENABLED: bool = False
    CRAWL_RENDERER_WS_ENDPOINT: str = "ws://renderer:3000/render"   # internal-network address of the renderer container
    CRAWL_RENDER_TIMEOUT_SECONDS: float = 30.0                       # whole-page wall clock
    CRAWL_RENDER_SETTLE_SECONDS: float = 4.0                         # extra wait for network idle after load (best effort)
    CRAWL_RENDER_MAX_SUBREQUESTS: int = 60                           # brokered requests per rendered page (incl. the document)
    CRAWL_RENDER_MAX_BYTES: int = 15 * 1024 * 1024                   # total response bytes per rendered page
    CRAWL_RENDER_MAX_REDIRECTS: int = 10                             # redirect hops handed to the browser per page
    CRAWL_RENDER_MAX_PAGES_PER_JOB: int = 50                         # rendered pages per crawl job (hard cap)
    CRAWL_RENDER_MAX_CONCURRENT: int = 2                             # simultaneous renders across all workers
    CRAWL_RENDER_SUBREQUEST_DELAY_SECONDS: float = 0.1               # politeness gap for page sub-resources
    # Login-walled / approved-access-only platforms: may be registered as sources but are NEVER fetched.
    CRAWL_RESTRICTED_DOMAINS: List[str] = [
        "linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com",
    ]

    # LLM & OpenRouter
    OPENROUTER_API_KEY: Optional[str] = None
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    DEFAULT_LLM_MODEL: str = "anthropic/claude-sonnet-5.5"   # verified present in the OpenRouter catalog (the old 3.5 id is not)
    IMAGE_ASPECT_RATIO: str = "16:9"              # sent to the image API; empty = omit (for models without aspect_ratio)
    IMAGE_GENERATION_MODEL: Optional[str] = None   # an image-capable OpenRouter model; unset => image generation unavailable

    # Provider selection for the Blog Writing Agent. Explicit and never silently changed: if the selected provider is not
    # configured the request fails with a clear error; nothing falls back to another (paid) provider.
    LLM_PROVIDER: str = "openrouter"               # openrouter | anthropic
    IMAGE_PROVIDER: str = "openrouter"             # openrouter | openai
    LLM_TIMEOUT_SECONDS: float = 180.0
    IMAGE_TIMEOUT_SECONDS: float = 180.0
    LLM_MAX_RETRIES: int = 2                       # SDK-level retries for 429 / 5xx / connection errors (anthropic, openai)

    # Direct Anthropic (text). Model ids are configuration, not code.
    ANTHROPIC_API_KEY: Optional[str] = None
    ANTHROPIC_BASE_URL: Optional[str] = None       # default: the official API
    ANTHROPIC_MODEL: str = "claude-sonnet-5-5"
    ANTHROPIC_EFFORT: str = "medium"               # low|medium|high|xhigh|max; empty = omit (for models without effort)
    ANTHROPIC_MAX_TOKENS: int = 8000

    # Direct OpenAI (images)
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_BASE_URL: Optional[str] = None
    OPENAI_IMAGE_MODEL: str = "gpt-image-2.5-flare"
    OPENAI_IMAGE_SIZE: str = "1536x864"            # WIDTHxHEIGHT (multiples of 16) or 1024x1024 / 1536x1024 / 1024x1536
    OPENAI_IMAGE_QUALITY: str = "medium"           # low|medium|high (xhigh|max on the 2.5 models); auto

    # Blog generation jobs (automatic visuals). The image cap is a HARD limit: code uses min(setting, 3).
    BLOG_MAX_IMAGES_PER_JOB: int = 3
    BLOG_IMAGE_CONCURRENCY: int = 2                # simultaneous image calls inside one job
    BLOG_JOB_CONCURRENCY: int = 3                  # simultaneous jobs in this process
    BLOG_JOB_MAX_TEXT_CALLS: int = 4               # writing-model calls per job (outline + article + one repair each)
    BLOG_JOB_MAX_TOTAL_TOKENS: int = 80000         # input + output tokens per job, checked after every model call
    BLOG_JOB_LEASE_SECONDS: float = 90.0           # a RUNNING job without a heartbeat for this long is considered dead
    BLOG_JOB_HEARTBEAT_SECONDS: float = 15.0
    BLOG_JOB_SWEEP_SECONDS: float = 30.0
    # Optional, admin-supplied estimates shown before generation. Never hard-coded: unset means "no dollar estimate shown".
    TEXT_COST_ESTIMATE_USD: Optional[float] = None   # per article (all writing calls)
    IMAGE_COST_ESTIMATE_USD: Optional[float] = None  # per image

    # Embeddings
    EMBEDDING_PROVIDER: str = "openai"
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_API_KEY: Optional[str] = None
    EMBEDDING_DIMENSION: int = 1536

    # Observability (Langfuse)
    LANGFUSE_PUBLIC_KEY: Optional[str] = None
    LANGFUSE_SECRET_KEY: Optional[str] = None
    LANGFUSE_HOST: Optional[str] = None

    # Object storage (any S3-compatible service: Neon Object Storage, Cloudflare R2, MinIO, AWS S3). Path-style addressing only.
    S3_ENDPOINT_URL: Optional[str] = None
    S3_BUCKET: Optional[str] = None
    S3_ACCESS_KEY: Optional[str] = None
    S3_SECRET_KEY: Optional[str] = None
    S3_REGION: str = "us-east-1"
    S3_KEY_PREFIX: str = ""

    @model_validator(mode="after")
    def _validate_security_posture(self) -> "Settings":
        """Fail LOUDLY at start-up on an unsafe combination instead of silently ignoring it."""
        problems: List[str] = []
        hosted = self.DEPLOYMENT_MODE == "hosted"
        if self.DEPLOYMENT_MODE not in ("local", "hosted"):
            problems.append("DEPLOYMENT_MODE must be 'local' or 'hosted'")
        # Outside hosted mode an unsafe DEV_AUTH_ENABLED is IGNORED (``dev_auth_allowed`` stays false: fail closed, the
        # long-standing local behaviour). In hosted mode it is a start-up error so it can never go unnoticed.
        if not hosted and (self.PUBLIC_BASE_URL or "").startswith("https://"):
            problems.append("PUBLIC_BASE_URL is an https address (a public deployment) but DEPLOYMENT_MODE is not 'hosted': refusing to start "
                            "without the hosted safeguards (quotas, evaluation-only, no API docs, verified database TLS)")
        if self.PUBLIC_DEMO_MODE:
            if not self.QUOTAS_ENABLED or not self.EVALUATION_ONLY:
                problems.append("PUBLIC_DEMO_MODE requires QUOTAS_ENABLED=true and EVALUATION_ONLY=true")
            if len(self.SESSION_SECRET or "") < 32:
                problems.append("PUBLIC_DEMO_MODE requires SESSION_SECRET with at least 32 characters")
        if hosted:
            if self.DEV_AUTH_ENABLED:
                problems.append("DEV_AUTH_ENABLED=true is never allowed in hosted mode")
            if not self.SESSION_COOKIE_SECURE:
                problems.append("SESSION_COOKIE_SECURE=false is not allowed in hosted mode")
            if self.ENVIRONMENT != "production":
                problems.append("hosted mode requires ENVIRONMENT=production")
            if not self.SESSION_SECRET or len(self.SESSION_SECRET) < 32:
                problems.append("hosted mode requires SESSION_SECRET with at least 32 characters")
            if not (self.PUBLIC_BASE_URL or "").startswith("https://"):
                problems.append("hosted mode requires PUBLIC_BASE_URL starting with https://")
            if not self.QUOTAS_ENABLED:
                problems.append("hosted mode requires QUOTAS_ENABLED=true")
            if not self.EVALUATION_ONLY or not self.EARLY_ACCESS_MODE:
                problems.append("hosted Early Access mode requires EARLY_ACCESS_MODE=true and EVALUATION_ONLY=true")
            if self.KNOWLEDGE_STORAGE_BACKEND != "s3":
                problems.append("hosted mode requires KNOWLEDGE_STORAGE_BACKEND=s3 (the Render filesystem is ephemeral)")
            if not self.DB_SSL_VERIFY:
                problems.append("hosted mode requires DB_SSL_VERIFY=true")
            if not self.DATABASE_URL:
                problems.append("hosted mode requires DATABASE_URL (the runtime role)")
            import os
            if self.MIGRATION_DATABASE_URL or self.MIGRATION_ROLE:
                problems.append("MIGRATION_DATABASE_URL / MIGRATION_ROLE must NOT be set on the hosted service (set via .env or the environment)")
            for forbidden in ("MIGRATION_DATABASE_URL", "POSTGRES_BOOTSTRAP_PASSWORD", "EVOLUTYZ_MIGRATOR_PASSWORD"):
                if os.environ.get(forbidden):
                    problems.append(f"{forbidden} must NOT be set on the hosted service (owner / migrator credentials never live there)")
        if problems:
            raise ValueError("Unsafe configuration: " + "; ".join(problems))
        return self


settings = Settings()

