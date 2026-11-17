"""Pydantic schemas for the Brand Constitution.

All rule content is supplied by Evolutyz later; every section is optional/empty by default so
drafts can be built incrementally. Completeness is enforced when a draft is submitted for review
(see ``app.brain.constitution.service.validate_for_submission``).
"""
import re
import uuid
from datetime import datetime
from enum import Enum
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.brand_constitution import ConstitutionStatus

PRODUCT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


# --------------------------------------------------------------------------- scope
class BrandScopeType(str, Enum):
    CORPORATE = "corporate"
    PRODUCT = "product"


class BrandScope(BaseModel):
    """Identifies whose brand a constitution governs: Evolutyz corporate, or one product."""

    model_config = ConfigDict(frozen=True)

    scope_type: BrandScopeType
    product_key: Optional[str] = None

    @field_validator("product_key")
    @classmethod
    def _valid_product_key(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not PRODUCT_KEY_RE.match(v):
            raise ValueError("product_key must be a lowercase slug (a-z, 0-9, '-'), max 63 chars")
        return v

    @property
    def key(self) -> str:
        return "corporate" if self.scope_type == BrandScopeType.CORPORATE else f"product:{self.product_key}"

    @classmethod
    def parse(cls, value: str) -> "BrandScope":
        """Parse ``"corporate"`` or ``"product:<slug>"``."""
        value = (value or "").strip()
        if value == "corporate":
            return cls(scope_type=BrandScopeType.CORPORATE)
        if value.startswith("product:"):
            key = value.split(":", 1)[1]
            if PRODUCT_KEY_RE.match(key):
                return cls(scope_type=BrandScopeType.PRODUCT, product_key=key)
        raise ValueError(f"Invalid brand scope '{value}'. Use 'corporate' or 'product:<slug>'.")


# --------------------------------------------------------------------------- rules sections
class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceReference(_Section):
    """Evidence for a rule: where it came from. ``ref_id`` is how rules cite it."""

    ref_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=300)
    uri: Optional[str] = None
    document_type: Optional[str] = None
    section: Optional[str] = None
    evidence_excerpt: Optional[str] = None
    notes: Optional[str] = None


class CompanyIdentity(_Section):
    brand_name: Optional[str] = None
    legal_name: Optional[str] = None
    tagline: Optional[str] = None
    website: Optional[str] = None
    boilerplate: Optional[str] = None


class CompanyDescription(_Section):
    short: Optional[str] = None
    long: Optional[str] = None


class VisionMission(_Section):
    vision: Optional[str] = None
    mission: Optional[str] = None
    values: List[str] = Field(default_factory=list)


class CompanyPositioning(_Section):
    statement: Optional[str] = None
    differentiators: List[str] = Field(default_factory=list)
    competitive_context: Optional[str] = None


class ServiceCapability(_Section):
    name: str
    description: Optional[str] = None
    capabilities: List[str] = Field(default_factory=list)
    evidence_refs: List[str] = Field(default_factory=list)


class ProductPositioning(_Section):
    """Only valid in a product-scope constitution (kept out of corporate content)."""

    product_key: Optional[str] = None  # defaults to the scope's product
    product_name: str
    positioning_statement: Optional[str] = None
    value_propositions: List[str] = Field(default_factory=list)
    differentiators: List[str] = Field(default_factory=list)
    evidence_refs: List[str] = Field(default_factory=list)


class TargetAudience(_Section):
    name: str
    description: Optional[str] = None
    pain_points: List[str] = Field(default_factory=list)
    goals: List[str] = Field(default_factory=list)
    preferred_channels: List[str] = Field(default_factory=list)


class CustomerPersona(_Section):
    name: str
    role: Optional[str] = None
    industry: Optional[str] = None
    seniority: Optional[str] = None
    goals: List[str] = Field(default_factory=list)
    pain_points: List[str] = Field(default_factory=list)
    objections: List[str] = Field(default_factory=list)
    content_preferences: List[str] = Field(default_factory=list)


class VoiceAttribute(_Section):
    name: str
    description: Optional[str] = None
    do: List[str] = Field(default_factory=list)
    dont: List[str] = Field(default_factory=list)


class BrandVoiceTone(_Section):
    voice_attributes: List[VoiceAttribute] = Field(default_factory=list)
    tone_by_context: Dict[str, str] = Field(default_factory=dict)  # e.g. {"blog": "..."}


class WritingStyle(_Section):
    point_of_view: Optional[str] = None
    reading_level: Optional[str] = None
    spelling_variant: Optional[str] = None
    sentence_guidelines: List[str] = Field(default_factory=list)
    formatting_rules: List[str] = Field(default_factory=list)
    grammar_rules: List[str] = Field(default_factory=list)


class PreferredTerm(_Section):
    term: str
    use_instead_of: List[str] = Field(default_factory=list)
    definition: Optional[str] = None
    notes: Optional[str] = None


class BannedPhrase(_Section):
    phrase: str
    reason: Optional[str] = None
    severity: Literal["block", "warn"] = "block"
    suggested_alternative: Optional[str] = None


class ApprovedClaim(_Section):
    claim: str
    context: Optional[str] = None
    evidence_refs: List[str] = Field(default_factory=list)  # must be non-empty at submission


class RestrictedClaim(_Section):
    claim: str
    restriction: Literal["prohibited", "requires_evidence", "requires_legal_review"] = "prohibited"
    reason: Optional[str] = None


class ApprovedCTA(_Section):
    text: str
    context: Optional[str] = None


class CTAGuidelines(_Section):
    principles: List[str] = Field(default_factory=list)
    approved_ctas: List[ApprovedCTA] = Field(default_factory=list)
    banned_ctas: List[str] = Field(default_factory=list)
    placement_rules: List[str] = Field(default_factory=list)


class ContentGuidelines(_Section):
    general_rules: List[str] = Field(default_factory=list)
    by_content_type: Dict[str, List[str]] = Field(default_factory=dict)  # e.g. {"blog": [...]}
    seo_rules: List[str] = Field(default_factory=list)
    compliance_rules: List[str] = Field(default_factory=list)
    inclusive_language_rules: List[str] = Field(default_factory=list)


class ColorSpec(_Section):
    name: str
    hex: str
    usage: Optional[str] = None

    @field_validator("hex")
    @classmethod
    def _hex(cls, v: str) -> str:
        if not HEX_COLOR_RE.match(v):
            raise ValueError("hex must look like #RGB or #RRGGBB")
        return v


class TypographySpec(_Section):
    role: str
    font_family: str
    usage: Optional[str] = None


class VisualIdentity(_Section):
    logo_rules: List[str] = Field(default_factory=list)
    colors: List[ColorSpec] = Field(default_factory=list)
    typography: List[TypographySpec] = Field(default_factory=list)
    imagery_guidelines: List[str] = Field(default_factory=list)
    accessibility_rules: List[str] = Field(default_factory=list)


class BrandRules(_Section):
    """The structured body of a Brand Constitution."""

    company_identity: CompanyIdentity = Field(default_factory=CompanyIdentity)
    company_description: CompanyDescription = Field(default_factory=CompanyDescription)
    vision_mission: VisionMission = Field(default_factory=VisionMission)
    positioning: CompanyPositioning = Field(default_factory=CompanyPositioning)
    services: List[ServiceCapability] = Field(default_factory=list)
    product_positioning: List[ProductPositioning] = Field(default_factory=list)
    target_audiences: List[TargetAudience] = Field(default_factory=list)
    customer_personas: List[CustomerPersona] = Field(default_factory=list)
    voice_and_tone: BrandVoiceTone = Field(default_factory=BrandVoiceTone)
    writing_style: WritingStyle = Field(default_factory=WritingStyle)
    preferred_terminology: List[PreferredTerm] = Field(default_factory=list)
    banned_phrases: List[BannedPhrase] = Field(default_factory=list)
    approved_claims: List[ApprovedClaim] = Field(default_factory=list)
    restricted_claims: List[RestrictedClaim] = Field(default_factory=list)
    cta_guidelines: CTAGuidelines = Field(default_factory=CTAGuidelines)
    content_guidelines: ContentGuidelines = Field(default_factory=ContentGuidelines)
    visual_identity: VisualIdentity = Field(default_factory=VisualIdentity)


# --------------------------------------------------------------------------- API models
class ConstitutionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: str = Field(description="'corporate' or 'product:<slug>'")
    title: Optional[str] = Field(default=None, max_length=200)
    change_summary: Optional[str] = None
    rules: Optional[BrandRules] = None
    source_references: Optional[List[SourceReference]] = None
    base_constitution_id: Optional[uuid.UUID] = Field(
        default=None,
        description="Copy rules/sources from this existing version (same scope) as the starting point.",
    )


class ConstitutionUpdate(BaseModel):
    """Only the fields provided are replaced (draft versions only)."""

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, max_length=200)
    change_summary: Optional[str] = None
    rules: Optional[BrandRules] = None
    source_references: Optional[List[SourceReference]] = None


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comment: Optional[str] = None


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    change_summary: Optional[str] = None


class ConstitutionEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    seq: int
    action: str
    actor_id: str
    from_status: Optional[str] = None
    to_status: Optional[str] = None
    comment: Optional[str] = None
    created_at: datetime


class _ConstitutionMeta(BaseModel):
    id: uuid.UUID
    scope: str
    scope_type: BrandScopeType
    product_key: Optional[str] = None
    version_number: int
    status: ConstitutionStatus
    is_active: bool
    title: Optional[str] = None
    change_summary: Optional[str] = None
    author_id: str
    reviewer_id: Optional[str] = None
    review_comment: Optional[str] = None
    submitted_at: Optional[datetime] = None
    reviewed_at: Optional[datetime] = None
    approved_at: Optional[datetime] = None
    effective_at: Optional[datetime] = None
    based_on_id: Optional[uuid.UUID] = None
    restored_from_id: Optional[uuid.UUID] = None
    created_at: datetime
    updated_at: datetime


class ConstitutionSummary(_ConstitutionMeta):
    """List/history view (no rule body)."""


class ConstitutionRead(_ConstitutionMeta):
    rules: BrandRules
    source_references: List[SourceReference]
    events: List[ConstitutionEventRead] = Field(default_factory=list)


class NormalizedConstitution(BaseModel):
    """What ``brand.get_rules(scope)`` returns to the AI Harness / agents."""

    scope: str
    scope_type: BrandScopeType
    product_key: Optional[str] = None
    constitution_id: uuid.UUID
    version: int
    approval_status: ConstitutionStatus
    rules: BrandRules
    source_references: List[SourceReference]
    effective_date: datetime
