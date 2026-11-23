import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class BlogDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=3, max_length=300)
    audience: str = Field(min_length=3, max_length=300)
    brief: str = Field(min_length=10, max_length=4000)
    scope: str = Field(default="corporate", description="'corporate' or 'product:<slug>'")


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


class BlogDraftSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scope_key: str
    topic: str
    title: str
    status: str
    created_by: str
    created_at: datetime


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
