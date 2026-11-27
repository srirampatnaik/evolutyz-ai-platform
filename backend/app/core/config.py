from typing import List, Optional, Union
from pydantic import AnyHttpUrl, field_validator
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

    # Authentication
    # Development-only header-based auth (see app/core/dev_auth.py). Fails closed: it is honoured
    # only when DEV_AUTH_ENABLED is explicitly true AND ENVIRONMENT is "development" or "testing".
    DEV_AUTH_ENABLED: bool = False

    @property
    def dev_auth_allowed(self) -> bool:
        return self.DEV_AUTH_ENABLED and self.ENVIRONMENT in ("development", "testing")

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
    KNOWLEDGE_STORAGE_BACKEND: str = "local"          # "local" now; "s3"/"r2" planned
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

    # Embeddings
    EMBEDDING_PROVIDER: str = "openai"
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_API_KEY: Optional[str] = None
    EMBEDDING_DIMENSION: int = 1536

    # Observability (Langfuse)
    LANGFUSE_PUBLIC_KEY: Optional[str] = None
    LANGFUSE_SECRET_KEY: Optional[str] = None
    LANGFUSE_HOST: Optional[str] = None

    # Storage (AWS S3 / Cloudflare R2)
    S3_BUCKET: Optional[str] = None
    S3_ACCESS_KEY: Optional[str] = None
    S3_SECRET_KEY: Optional[str] = None
    S3_REGION: str = "us-east-1"


settings = Settings()

