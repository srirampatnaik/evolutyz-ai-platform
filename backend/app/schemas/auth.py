from datetime import datetime
from typing import List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)


class AcceptInviteRequest(BaseModel):
    """Deliberately has NO ``roles`` field (extra fields are rejected): an invitee can never choose their own roles."""
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(max_length=256)
    display_name: Optional[str] = Field(default=None, max_length=120)


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(max_length=256)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class LinkPreview(BaseModel):
    email: str
    display_name: Optional[str] = None
    purpose: str
    expires_at: datetime


class MeResponse(BaseModel):
    user_id: str
    email: str
    display_name: str
    roles: List[str]
    csrf_token: str
    early_access: bool
    evaluation_only: bool
    visitor: bool = False                # anonymous public-demo visitor


class RedeemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=200)


class FeedbackCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=3, max_length=2000)
    context: Optional[str] = Field(default=None, max_length=120)
    page: Optional[str] = Field(default=None, max_length=200)


class FeedbackRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    user_id: str
    context: Optional[str]
    page: Optional[str]
    message: str
    created_at: datetime


class InviteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = Field(default="link", pattern="^(link|password)$")      # link = private passwordless access link (default)
    email: str = Field(max_length=254)
    display_name: Optional[str] = Field(default=None, max_length=120)
    roles: List[str] = Field(min_length=1, max_length=8)


class InviteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    purpose: str
    email: str
    display_name: Optional[str]
    roles: Optional[List[str]]
    created_by: str
    created_at: datetime
    expires_at: datetime


class LinkIssued(BaseModel):
    """The one-time link is returned ONCE, here; only its digest is stored, so it cannot be shown again."""
    invite: InviteRead
    link: str
    expires_at: datetime


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: str
    display_name: str
    roles: List[str]
    is_active: bool
    last_login_at: Optional[datetime]
    created_at: datetime


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roles: Optional[List[str]] = Field(default=None, max_length=8)
    is_active: Optional[bool] = None
    display_name: Optional[str] = Field(default=None, max_length=120)


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=200)
    purpose: Optional[str] = Field(default=None, pattern="^(INVITE|RESET|LINK_INVITE|ACCESS)$")
