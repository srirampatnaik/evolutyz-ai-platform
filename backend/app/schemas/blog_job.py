import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.blog import default_scope  # noqa: E402

VisualModeLit = Literal["TEXT_ONLY", "HERO_ONLY", "FULL"]


class BlogJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=3, max_length=300)
    audience: str = Field(min_length=3, max_length=300)
    brief: str = Field(min_length=10, max_length=4000)
    scope: str = Field(default_factory=lambda: default_scope(), description="'corporate' or 'product:<slug>'")
    visual_mode: VisualModeLit = "FULL"


class JobImageStatus(BaseModel):
    index: int
    id: str
    role: str
    state: str
    error_code: Optional[str] = None
    uncertain: bool = False


class BlogJobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_by: str
    scope_key: str
    visual_mode: str
    status: str
    steps: List[Dict[str, Any]]
    draft_id: Optional[uuid.UUID] = None
    usage: Dict[str, Any]
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    cancel_requested: bool
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    max_images: int = 0
    images: List[JobImageStatus] = []
    reused: bool = False
