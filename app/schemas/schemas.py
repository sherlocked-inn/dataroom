from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import AuditStatus, RoomRole


# --- Auth ---
class RegisterRequest(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=120)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: EmailStr
    full_name: str
    is_active: bool
    created_at: datetime


# --- Rooms & Members ---
class RoomCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    description: str | None = Field(default=None, max_length=1000)


class RoomResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    owner_id: UUID
    created_at: datetime


class RoomWithRoleResponse(RoomResponse):
    role: RoomRole


class MemberAddRequest(BaseModel):
    email: EmailStr
    role: RoomRole = RoomRole.VIEWER


class MemberRoleUpdateRequest(BaseModel):
    role: RoomRole


class MemberResponse(BaseModel):
    id: UUID
    user_id: UUID
    email: EmailStr
    full_name: str
    role: RoomRole
    created_at: datetime


# --- Folders & Documents ---
class FolderCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    parent_id: UUID | None = None


class FolderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    room_id: UUID
    parent_id: UUID | None
    name: str
    created_at: datetime


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    room_id: UUID
    folder_id: UUID | None
    filename: str
    content_type: str
    size_bytes: int
    sha256_hash: str
    version: int
    uploaded_by: UUID | None
    created_at: datetime


# --- Share Links ---
class ShareLinkCreateRequest(BaseModel):
    document_id: UUID
    label: str = Field(min_length=1, max_length=150)
    password: str | None = Field(default=None, min_length=4, max_length=128)
    allowed_emails: list[EmailStr] | None = None
    expires_in_hours: int | None = Field(default=None, ge=1, le=24 * 365)
    max_views: int | None = Field(default=None, ge=1, le=10000)
    watermark_enabled: bool = True


class ShareLinkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    room_id: UUID
    document_id: UUID
    label: str
    token_prefix: str
    has_password: bool = False
    allowed_emails: list[str] | None
    expires_at: datetime | None
    max_views: int | None
    view_count: int
    watermark_enabled: bool
    is_revoked: bool
    revoked_at: datetime | None
    created_at: datetime


class ShareLinkCreatedResponse(ShareLinkResponse):
    share_token: str
    share_url: str


class PublicShareInfoResponse(BaseModel):
    label: str
    filename: str
    content_type: str
    size_bytes: int
    requires_password: bool
    requires_email: bool
    watermark_enabled: bool
    expires_at: datetime | None
    remaining_views: int | None


class PublicShareDownloadRequest(BaseModel):
    password: str | None = None
    recipient_email: EmailStr | None = None


# --- Audit Logs ---
class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    room_id: UUID
    actor_user_id: UUID | None
    actor_email: str | None
    action: str
    resource_type: str
    resource_id: str | None
    status: AuditStatus
    reason: str | None
    ip_address: str | None
    user_agent: str | None
    request_id: str | None
    details: dict[str, Any] | None
    created_at: datetime
