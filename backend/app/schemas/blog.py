import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, computed_field


def default_scope() -> str:
    """Early Access environments default every request to the evaluation scope; local development keeps 'corporate'."""
    from app.core.config import settings
    return settings.EVALUATION_SCOPE if settings.EVALUATION_ONLY else "corporate"


class BlogDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=3, max_length=300)
    audience: str = Field(min_length=3, max_length=300)
    brief: str = Field(min_length=10, max_length=4000)
    scope: str = Field(default_factory=lambda: default_scope(), description="'corporate' or 'product:<slug>'")


class BlogDraftReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["APPROVE", "REJECT"]
    comment: str = Field(min_length=3, max_length=2000)


class BlogDraftRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scope_key: str
    topic: str
    audience: str
    brief: str
    status: str
    title: str
    outline: List[Any]
    body_markdown: str
    claims: List[Any]
    citations: List[Any]
    image_suggestions: List[Any]
    warnings: List[Any]
    constitution_id: uuid.UUID
    constitution_version: int
    generation_meta: Dict[str, Any]
    created_by: str
    reviewer_id: Optional[str] = None
    review_comment: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    created_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_evaluation(self) -> bool:
        """Evaluation drafts (written from unapproved sample knowledge and a proposed constitution) can never be APPROVED."""
        from app.brain.evaluation import is_evaluation_scope
        return is_evaluation_scope(self.scope_key)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def evaluation_notice(self) -> Optional[str]:
        from app.brain.evaluation import DRAFT_NOTICE
        return DRAFT_NOTICE if self.is_evaluation else None


class BlogDraftSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scope_key: str
    topic: str
    title: str
    status: str
    created_by: str
    created_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_evaluation(self) -> bool:
        from app.brain.evaluation import is_evaluation_scope
        return is_evaluation_scope(self.scope_key)


class BlogDraftEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=3, max_length=300)
    body_markdown: Optional[str] = Field(default=None, min_length=20, max_length=60000)


class BlogDraftRegenerate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feedback: str = Field(min_length=5, max_length=3000)


class ImageGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: Optional[str] = Field(default=None, min_length=5, max_length=1500, description="Overrides the suggested prompt")


class ImageSlotPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Optional[Literal["hero", "section"]] = None
    after_heading: Optional[str] = Field(default=None, max_length=300)
    prompt: Optional[str] = Field(default=None, min_length=5, max_length=1500)
    alt_text: Optional[str] = Field(default=None, max_length=300)
    caption: Optional[str] = Field(default=None, max_length=300)


class ImageSlotCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["hero", "section"] = "section"
    after_heading: str = Field(default="", max_length=300)
    prompt: str = Field(min_length=5, max_length=1500)
    alt_text: str = Field(default="", max_length=300)
