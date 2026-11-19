"""Pydantic schemas for knowledge sources, documents, chunks and ingestion jobs."""
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from app.brain.crawler.url_policy import (
    UrlNotAllowed, is_restricted_domain, normalize_host, same_site, validate_url_syntax,
)
from app.core.config import settings
from datetime import date as date_type

from app.models.knowledge import (
    AccessClassification, ApprovalStatus, ClaimReviewStatus, ClaimSubjectType, CrawlPolicy, CrawlStatus,
    DocumentCategory, DocumentStatus, EntityType, JobStatus, KnowledgeSourceType, ProvenanceClass, TrustClass,
    UsagePermission,
)
from app.schemas.brand import BrandScope, BrandScopeType

T = KnowledgeSourceType
# Public web sources: need a URL and a provenance (trust) class.
WEB_TYPES = {T.COMPANY_WEBSITE, T.PRODUCT_WEBSITE, T.BLOG, T.CASE_STUDY, T.SOCIAL_CONTENT,
             T.THIRD_PARTY_ARTICLE, T.PUBLIC_REFERENCE}
URL_REQUIRED_TYPES = WEB_TYPES
DEFAULT_TRUST = {
    T.COMPANY_WEBSITE: TrustClass.OFFICIAL_COMPANY, T.BLOG: TrustClass.OFFICIAL_COMPANY,
    T.PRODUCT_WEBSITE: TrustClass.OFFICIAL_PRODUCT, T.SOCIAL_CONTENT: TrustClass.APPROVED_SOCIAL,
    T.THIRD_PARTY_ARTICLE: TrustClass.THIRD_PARTY,
}


def validate_http_url(value: str) -> str:
    """http(s) only, no credentials, no non-public IP literals (full DNS/SSRF checks happen at fetch time)."""
    try:
        validate_url_syntax(value.strip())
    except UrlNotAllowed as exc:
        raise ValueError(f"source_url rejected: {exc.message}") from exc
    return value.strip()


_HOST_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def validate_render_host(value: str) -> str:
    """One exact public hostname (lowercased). No wildcards, schemes, ports, paths, credentials or IP literals;
    punycode only. Reuses the crawler's URL policy so internal / blocked / restricted hosts are refused."""
    host = (value or "").strip().lower()
    labels = host.split(".")
    if (not host or len(host) > 253 or len(labels) < 2 or not all(_HOST_LABEL.match(l) for l in labels)
            or labels[-1].isdigit()):
        raise ValueError(f"'{value}' is not an exact public hostname (no wildcards, schemes, ports, paths or IPs)")
    try:
        validate_url_syntax(f"https://{host}/")
    except UrlNotAllowed as exc:
        raise ValueError(f"'{host}' rejected: {exc.message}") from exc
    if is_restricted_domain(host):
        raise ValueError(f"'{host}' is an approved-access-only platform and is never fetched automatically")
    return host


def validate_render_hosts(hosts: List[str]) -> List[str]:
    out, seen = [], set()
    for raw in hosts:
        host = validate_render_host(raw)
        key = normalize_host(host)          # www.x and x are the same site for the crawler
        if key in seen:
            raise ValueError(f"duplicate host '{host}'")
        seen.add(key)
        out.append(host)
    return out


class CrawlConfig(BaseModel):
    """Per-source crawl limits. Every value is clamped to the global hard limits at crawl time."""

    model_config = ConfigDict(extra="forbid")

    seed_urls: List[str] = Field(default_factory=list, max_length=50)
    max_depth: int = Field(default=settings.CRAWL_DEFAULT_MAX_DEPTH, ge=0, le=settings.CRAWL_HARD_MAX_DEPTH)
    max_pages: int = Field(default=settings.CRAWL_DEFAULT_MAX_PAGES, ge=1, le=settings.CRAWL_HARD_MAX_PAGES)
    allowed_paths: List[str] = Field(default_factory=list, max_length=100)
    excluded_paths: List[str] = Field(default_factory=list, max_length=100)
    request_delay_seconds: float = Field(default=settings.CRAWL_REQUEST_DELAY_SECONDS, ge=0.5, le=60)
    follow_sitemaps: bool = True
    use_feeds: bool = True
    feed_urls: List[str] = Field(default_factory=list, max_length=10)
    render_js: bool = False
    # Exact extra hostnames the (future) JS renderer may load sub-resources from. Reviewer-only, audited.
    render_allowed_hosts: List[str] = Field(default_factory=list, max_length=10)

    @field_validator("render_allowed_hosts")
    @classmethod
    def _render_hosts(cls, v: List[str]) -> List[str]:
        return validate_render_hosts(v)

    @field_validator("allowed_paths", "excluded_paths")
    @classmethod
    def _paths(cls, v: List[str]) -> List[str]:
        for p in v:
            if not p.startswith("/") or len(p) > 200 or any(c.isspace() for c in p):
                raise ValueError("paths must start with '/' and contain no whitespace")
        return v

    @field_validator("seed_urls", "feed_urls")
    @classmethod
    def _urls(cls, v: List[str]) -> List[str]:
        return [validate_http_url(u) for u in v]

    @model_validator(mode="after")
    def _seeds_not_excluded(self) -> "CrawlConfig":
        """Same rule the crawler applies: explicit excluded_paths restrict seeds (built-in heuristics do not)."""
        from app.brain.crawler.url_policy import exclusion_reason

        bad = [u for u in self.seed_urls if exclusion_reason(u, self.excluded_paths, self.allowed_paths, is_seed=True)]
        if bad:
            raise ValueError(f"seed URLs match excluded_paths: {bad[:3]}")
        return self


class SourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    source_type: KnowledgeSourceType
    scope: str = Field(description="'corporate' or 'product:<slug>'")
    source_url: Optional[str] = Field(default=None, max_length=2048)
    access_classification: AccessClassification = AccessClassification.INTERNAL
    trust_class: Optional[TrustClass] = None
    crawl_config: Optional[CrawlConfig] = None

    @field_validator("scope")
    @classmethod
    def _scope(cls, v: str) -> str:
        return BrandScope.parse(v).key  # raises ValueError -> 422

    @field_validator("source_url")
    @classmethod
    def _url(cls, v: Optional[str]) -> Optional[str]:
        return validate_http_url(v) if v else None

    @model_validator(mode="after")
    def _url_required(self) -> "SourceCreate":
        if self.crawl_config and (self.crawl_config.render_js or self.crawl_config.render_allowed_hosts):
            raise ValueError("render_js / render_allowed_hosts cannot be set when a source is created; "
                             "use PUT /sources/{id}/crawl-config (reviewer-only, audited)")
        if self.source_type in URL_REQUIRED_TYPES and not self.source_url:
            raise ValueError(f"source_url is required for {self.source_type.value} sources")
        if self.source_type in WEB_TYPES:
            trust = self.trust_class or DEFAULT_TRUST.get(self.source_type)
            if trust is None:
                raise ValueError(f"trust_class is required for {self.source_type.value} sources")
            # Third-party content may never be labelled official, and official sources may not be third-party.
            if self.source_type == T.THIRD_PARTY_ARTICLE and trust != TrustClass.THIRD_PARTY:
                raise ValueError("THIRD_PARTY_ARTICLE sources must have trust_class THIRD_PARTY")
            if self.source_type in (T.COMPANY_WEBSITE, T.PRODUCT_WEBSITE, T.BLOG) and trust == TrustClass.THIRD_PARTY:
                raise ValueError(f"{self.source_type.value} is an official source type and cannot be THIRD_PARTY")
            self.trust_class = trust
        elif self.trust_class is not None or self.crawl_config is not None:
            raise ValueError("trust_class and crawl_config apply to public web source types only")
        if self.crawl_config and self.source_url:
            bad = [u for u in self.crawl_config.seed_urls + self.crawl_config.feed_urls
                   if not same_site(u, urlsplit(self.source_url).hostname or "")]
            if bad:
                raise ValueError(f"seed/feed URLs must be on the source's own domain; off-domain: {bad[:3]}")
        return self


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comment: Optional[str] = None


class SourceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    source_type: KnowledgeSourceType
    source_url: Optional[str] = None
    file_reference: Optional[str] = None
    scope_key: str = Field(serialization_alias="scope")
    scope_type: BrandScopeType
    product_key: Optional[str] = None
    access_classification: AccessClassification
    approval_status: ApprovalStatus
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_comment: Optional[str] = None
    trust_class: Optional[TrustClass] = None
    domain: Optional[str] = None
    crawl_policy: CrawlPolicy = CrawlPolicy.AUTO
    crawl_config: Optional[Dict[str, Any]] = None
    crawl_status: CrawlStatus = CrawlStatus.NEVER_CRAWLED
    crawl_error: Optional[str] = None
    last_crawled_at: Optional[datetime] = None
    last_successful_ingestion_at: Optional[datetime] = None
    created_by: str
    created_at: datetime            # = first discovered / registered
    updated_at: datetime

    @computed_field  # official vs third-party, derived from trust_class
    @property
    def origin(self) -> Optional[str]:
        if self.trust_class is None:
            return None
        return "THIRD_PARTY" if self.trust_class == TrustClass.THIRD_PARTY else "OFFICIAL"


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    status: JobStatus
    stage: Optional[str] = None
    attempts: int
    max_attempts: int
    error_code: Optional[str] = None
    last_error: Optional[str] = None
    queued_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    warnings: List[Dict[str, Any]] = Field(default_factory=list)   # non-fatal diagnostics on a completed job
    created_by: str
    created_at: datetime
    updated_at: datetime


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID
    scope_key: str = Field(serialization_alias="scope")
    title: str
    original_filename: str
    file_kind: str
    content_type: str
    size_bytes: int
    content_hash: str
    status: DocumentStatus
    page_count: Optional[int] = None
    char_count: Optional[int] = None
    chunk_count: int
    error_code: Optional[str] = None
    extraction_error: Optional[str] = None
    processed_at: Optional[datetime] = None
    created_by: str
    created_at: datetime
    updated_at: datetime
    approval_status: ApprovalStatus = ApprovalStatus.PENDING
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_comment: Optional[str] = None
    superseded_at: Optional[datetime] = None
    # governance (migration 0008): approval_status above is SEPARATE from usage_permission
    usage_permission: UsagePermission = UsagePermission.UNDETERMINED
    usage_permission_set_by: Optional[str] = None
    usage_permission_set_at: Optional[datetime] = None
    usage_permission_note: Optional[str] = None
    provenance_class: ProvenanceClass = ProvenanceClass.INTERNAL_CURATED
    document_category: Optional[DocumentCategory] = None
    client_entity_id: Optional[uuid.UUID] = None
    industry: Optional[str] = None
    document_date: Optional[date_type] = None
    version_label: Optional[str] = None
    source_url: Optional[str] = None
    superseded_by_id: Optional[uuid.UUID] = None
    supersession_reason: Optional[str] = None
    latest_job: Optional[JobRead] = None


class ChunkRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    scope_key: str = Field(serialization_alias="scope")
    chunk_index: int
    content: str
    heading_path: List[str]
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    char_count: int
    token_estimate: int
    chunk_metadata: Dict[str, Any] = Field(serialization_alias="metadata")


class UploadResponse(BaseModel):
    job_id: uuid.UUID
    document_id: uuid.UUID
    source_id: uuid.UUID
    job_status: JobStatus
    document_status: DocumentStatus
    error_code: Optional[str] = None


# ----------------------------------------------------------------------------- public web crawling
class CrawlRequest(BaseModel):
    """Start a crawl. Overrides can only narrow/adjust within the global hard limits."""

    model_config = ConfigDict(extra="forbid")

    source_id: Optional[uuid.UUID] = None
    seed_urls: Optional[List[str]] = Field(default=None, max_length=50)
    max_depth: Optional[int] = Field(default=None, ge=0, le=settings.CRAWL_HARD_MAX_DEPTH)
    max_pages: Optional[int] = Field(default=None, ge=1, le=settings.CRAWL_HARD_MAX_PAGES)
    allowed_paths: Optional[List[str]] = None
    excluded_paths: Optional[List[str]] = None

    @field_validator("seed_urls")
    @classmethod
    def _seeds(cls, v):
        return [validate_http_url(u) for u in v] if v else v

    @field_validator("allowed_paths", "excluded_paths")
    @classmethod
    def _paths(cls, v):
        return CrawlConfig._paths(v) if v else v


class CrawlJobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID
    status: str
    options: Dict[str, Any]
    stats: Dict[str, Any]
    attempts: int
    max_attempts: int = 3
    error_code: Optional[str] = None
    last_error: Optional[str] = None
    queued_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    heartbeat_at: Optional[datetime] = None
    events: List[Dict[str, Any]] = Field(default_factory=list)   # recovery / retry log
    created_by: str
    created_at: datetime
    updated_at: datetime
    stale: bool = False        # no heartbeat within the timeout (RUNNING) / queue message presumed lost (QUEUED)


class WebPageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID
    scope_key: str = Field(serialization_alias="scope")
    url: str
    canonical_url: Optional[str] = None
    domain: str
    depth: int
    discovered_via: str
    status: str
    http_status: Optional[int] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    fetch_attempts: int
    title: Optional[str] = None
    meta_description: Optional[str] = None
    author: Optional[str] = None
    published_at: Optional[datetime] = None
    modified_at: Optional[datetime] = None
    content_hash: Optional[str] = None
    first_discovered_at: datetime
    last_fetched_at: Optional[datetime] = None
    last_successful_ingestion_at: Optional[datetime] = None
    last_changed_at: Optional[datetime] = None
    current_document_id: Optional[uuid.UUID] = None


class RevisionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    revision_number: int
    document_id: uuid.UUID
    content_hash: str
    title: Optional[str] = None
    published_at: Optional[datetime] = None
    modified_at: Optional[datetime] = None
    fetched_at: datetime
    is_current: bool
    is_restoration: bool
    activated_at: Optional[datetime] = None
    raw_size_bytes: Optional[int] = None
    claims: List[Dict[str, Any]] = Field(default_factory=list)


class WebPageDetail(WebPageRead):
    page_metadata: Dict[str, Any] = Field(default_factory=dict, serialization_alias="metadata")
    revisions: List[RevisionRead] = Field(default_factory=list)
    source_trust_class: Optional[TrustClass] = None
    source_origin: Optional[str] = None


class ReingestResponse(BaseModel):
    page_id: uuid.UUID
    task_id: Optional[str] = None
    queued: bool
    force: bool


class ConflictRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scope_key: str = Field(serialization_alias="scope")
    subject_type: str = "COMPANY"      # a conflict is always between claims about the SAME subject
    subject_key: str = "company"
    subject_label: Optional[str] = None
    metric: str
    status: str
    occurrences: List[Dict[str, Any]]
    detected_at: datetime
    cleared_at: Optional[datetime] = None


# ----------------------------------------------------------------------------- knowledge governance (migration 0008)
def slugify(value: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower().replace("'", "").replace("\u2019", "")).strip("-")[:100]


class EntityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: str = Field(description="'corporate' or 'product:<slug>'")
    entity_type: EntityType
    name: str = Field(min_length=1, max_length=200)
    aliases: List[str] = Field(default_factory=list, max_length=30)

    @field_validator("scope")
    @classmethod
    def _scope(cls, v: str) -> str:
        return BrandScope.parse(v).key

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not slugify(v):
            raise ValueError("name must contain letters or digits")
        return v.strip()

    @field_validator("aliases")
    @classmethod
    def _aliases(cls, v: List[str]) -> List[str]:
        return list(dict.fromkeys(a.strip() for a in v if a and a.strip() and len(a.strip()) <= 200))


class EntityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    aliases: Optional[List[str]] = Field(default=None, max_length=30)


class EntityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scope_key: str = Field(serialization_alias="scope")
    entity_type: EntityType
    name: str
    slug: str
    aliases: List[str]
    created_by: str
    created_at: datetime
    updated_at: datetime


class DocumentMetadataUpdate(BaseModel):
    """Only the fields provided are changed; an explicit null clears an optional field."""

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=300)
    document_category: Optional[DocumentCategory] = None
    client_entity_id: Optional[uuid.UUID] = None
    industry: Optional[str] = Field(default=None, max_length=100)
    document_date: Optional[date_type] = None
    version_label: Optional[str] = Field(default=None, max_length=100)
    source_url: Optional[str] = Field(default=None, max_length=2048)

    @field_validator("source_url")
    @classmethod
    def _url(cls, v: Optional[str]) -> Optional[str]:
        return validate_http_url(v) if v else None

    @field_validator("industry")
    @classmethod
    def _industry(cls, v: Optional[str]) -> Optional[str]:
        return (slugify(v) or None) if v else None


class UsagePermissionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    usage_permission: UsagePermission
    note: Optional[str] = Field(default=None, max_length=2000)


class SourceAccessUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_classification: AccessClassification
    note: Optional[str] = Field(default=None, max_length=2000)


class SupersedeRequest(BaseModel):
    """Make THIS (newer, approved) document replace one or more older documents."""

    model_config = ConfigDict(extra="forbid")

    document_ids: List[uuid.UUID] = Field(min_length=1, max_length=50)
    reason: Optional[str] = Field(default=None, max_length=2000)


class UnsupersedeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(default=None, max_length=2000)


class ClaimReviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    scope_key: str = Field(serialization_alias="scope")
    metric: str
    value: int
    at_least: bool
    snippet: Optional[str] = None
    chunk_index: Optional[int] = None
    page: Optional[int] = None
    subject_type: str
    subject_key: Optional[str] = None
    attribution: str
    ambiguity_reason: Optional[str] = None
    review_status: ClaimReviewStatus
    resolved_subject_type: Optional[str] = None
    resolved_subject_key: Optional[str] = None
    resolved_subject_label: Optional[str] = None
    resolved_by: Optional[str] = None
    resolved_at: Optional[datetime] = None
    review_note: Optional[str] = None


class ClaimResolve(BaseModel):
    """Assign an ambiguous claim to a subject (never inferred) or dismiss it."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["ASSIGN", "DISMISS"]
    subject_type: Optional[Literal["COMPANY", "CLIENT", "PRODUCT", "INDUSTRY"]] = None
    entity_id: Optional[uuid.UUID] = None      # required for CLIENT / PRODUCT
    industry: Optional[str] = None             # required for INDUSTRY
    note: Optional[str] = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _consistent(self) -> "ClaimResolve":
        if self.action == "ASSIGN":
            if self.subject_type is None:
                raise ValueError("subject_type is required to assign a claim")
            if self.subject_type in ("CLIENT", "PRODUCT") and self.entity_id is None:
                raise ValueError(f"entity_id is required for {self.subject_type}")
            if self.subject_type == "INDUSTRY" and not slugify(self.industry or ""):
                raise ValueError("industry is required for INDUSTRY")
        return self


class CrawlConfigUpdate(BaseModel):
    """Reviewer-only, audited change of the JS-rendering settings. Other crawl settings are never touched."""

    model_config = ConfigDict(extra="forbid")

    render_js: Optional[bool] = None
    render_allowed_hosts: Optional[List[str]] = Field(default=None, max_length=10)
    comment: str = Field(min_length=1, max_length=2000, description="Mandatory review comment (audited)")

    @field_validator("render_allowed_hosts")
    @classmethod
    def _hosts(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        return None if v is None else validate_render_hosts(v)

    @field_validator("comment")
    @classmethod
    def _comment(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("a review comment is required")
        return v

    @model_validator(mode="after")
    def _something_to_change(self) -> "CrawlConfigUpdate":
        if self.render_js is None and self.render_allowed_hosts is None:
            raise ValueError("provide render_js and/or render_allowed_hosts")
        return self


class SourceEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    seq: int
    source_id: uuid.UUID
    event_type: str
    actor_id: str
    previous_config: Optional[Dict[str, Any]] = None
    new_config: Optional[Dict[str, Any]] = None
    comment: Optional[str] = None
    created_at: datetime
