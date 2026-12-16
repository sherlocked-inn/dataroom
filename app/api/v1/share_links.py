from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_user, verify_room_access
from app.core.database import get_db
from app.core.security import (
    ensure_utc,
    generate_share_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models import AuditStatus, Document, RoomRole, ShareLink, User
from app.schemas.schemas import (
    PublicShareDownloadRequest,
    PublicShareInfoResponse,
    ShareLinkCreatedResponse,
    ShareLinkCreateRequest,
    ShareLinkResponse,
)
from app.services.audit import record_audit
from app.services.watermark import apply_pdf_watermark
from app.storage import Storage, get_storage

room_share_router = APIRouter(prefix="/rooms/{room_id}/share-links", tags=["share-links"])
public_share_router = APIRouter(prefix="/share", tags=["public-share"])


def _to_share_response(link: ShareLink) -> ShareLinkResponse:
    return ShareLinkResponse(
        id=link.id,
        room_id=link.room_id,
        document_id=link.document_id,
        label=link.label,
        token_prefix=link.token_prefix,
        has_password=link.password_hash is not None,
        allowed_emails=link.allowed_emails,
        expires_at=link.expires_at,
        max_views=link.max_views,
        view_count=link.view_count,
        watermark_enabled=link.watermark_enabled,
        is_revoked=link.is_revoked,
        revoked_at=link.revoked_at,
        created_at=link.created_at,
    )


@room_share_router.post(
    "",
    response_model=ShareLinkCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_share_link(
    room_id: UUID,
    payload: ShareLinkCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ShareLinkCreatedResponse:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR},
        request=request,
        action="share_link.create",
    )

    doc = (
        await db.execute(
            select(Document).where(
                Document.id == payload.document_id,
                Document.room_id == room_id,
                Document.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found in this room",
        )

    raw_token, token_hash, token_prefix = generate_share_token()
    expires_at = (
        datetime.now(UTC) + timedelta(hours=payload.expires_in_hours)
        if payload.expires_in_hours is not None
        else None
    )
    allowed_emails = (
        [email.lower() for email in payload.allowed_emails] if payload.allowed_emails else None
    )

    link = ShareLink(
        room_id=room_id,
        document_id=doc.id,
        created_by=current_user.id,
        label=payload.label.strip(),
        token_hash=token_hash,
        token_prefix=token_prefix,
        password_hash=hash_password(payload.password) if payload.password else None,
        allowed_emails=allowed_emails,
        expires_at=expires_at,
        max_views=payload.max_views,
        watermark_enabled=payload.watermark_enabled,
    )
    db.add(link)
    await db.flush()

    await record_audit(
        db,
        room_id=room_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="share_link.created",
        resource_type="share_link",
        resource_id=link.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={
            "document_id": str(doc.id),
            "label": link.label,
            "has_password": link.password_hash is not None,
            "watermark_enabled": link.watermark_enabled,
            "max_views": link.max_views,
        },
    )
    await db.commit()
    await db.refresh(link)

    base = _to_share_response(link).model_dump()
    return ShareLinkCreatedResponse(
        **base,
        share_token=raw_token,
        share_url=f"/api/v1/share/{raw_token}",
    )


@room_share_router.get("", response_model=list[ShareLinkResponse])
async def list_share_links(
    room_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ShareLinkResponse]:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR, RoomRole.VIEWER},
        request=request,
        action="share_link.list",
    )

    stmt = (
        select(ShareLink).where(ShareLink.room_id == room_id).order_by(ShareLink.created_at.desc())
    )
    links = (await db.execute(stmt)).scalars().all()
    return [_to_share_response(link) for link in links]


@room_share_router.post("/{link_id}/revoke", response_model=ShareLinkResponse)
async def revoke_share_link(
    room_id: UUID,
    link_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ShareLinkResponse:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR},
        request=request,
        action="share_link.revoke",
    )

    stmt = select(ShareLink).where(ShareLink.id == link_id, ShareLink.room_id == room_id)
    link = (await db.execute(stmt)).scalar_one_or_none()
    if link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Share link not found")

    if not link.is_revoked:
        link.is_revoked = True
        link.revoked_at = datetime.now(UTC)

    await record_audit(
        db,
        room_id=room_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="share_link.revoked",
        resource_type="share_link",
        resource_id=link.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={"label": link.label},
    )
    await db.commit()
    await db.refresh(link)
    return _to_share_response(link)


async def _load_link_by_token(db: AsyncSession, raw_token: str) -> ShareLink | None:
    digest = hash_token(raw_token)
    stmt = (
        select(ShareLink)
        .options(selectinload(ShareLink.document))
        .where(ShareLink.token_hash == digest)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def _check_link_availability(link: ShareLink) -> tuple[int, str] | None:
    if link.is_revoked:
        return status.HTTP_410_GONE, "Share link has been revoked"
    if link.document is None or link.document.is_deleted:
        return status.HTTP_404_NOT_FOUND, "Shared document is no longer available"
    expires_at = ensure_utc(link.expires_at)
    if expires_at is not None and datetime.now(UTC) >= expires_at:
        return status.HTTP_410_GONE, "Share link has expired"
    if link.max_views is not None and link.view_count >= link.max_views:
        return status.HTTP_410_GONE, "Share link view limit has been reached"
    return None


@public_share_router.get("/{token}", response_model=PublicShareInfoResponse)
async def get_public_share_info(
    token: str,
    db: AsyncSession = Depends(get_db),
) -> PublicShareInfoResponse:
    link = await _load_link_by_token(db, token)
    if link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid share link")

    failure = _check_link_availability(link)
    if failure is not None:
        code, reason = failure
        raise HTTPException(status_code=code, detail=reason)

    remaining = max(0, link.max_views - link.view_count) if link.max_views is not None else None
    return PublicShareInfoResponse(
        label=link.label,
        filename=link.document.filename,
        content_type=link.document.content_type,
        size_bytes=link.document.size_bytes,
        requires_password=link.password_hash is not None,
        requires_email=bool(link.allowed_emails),
        watermark_enabled=link.watermark_enabled,
        expires_at=link.expires_at,
        remaining_views=remaining,
    )


@public_share_router.post("/{token}/download")
async def download_via_share_link(
    token: str,
    payload: PublicShareDownloadRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    storage: Storage = Depends(get_storage),
) -> Response:
    link = await _load_link_by_token(db, token)
    if link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid share link")

    recipient_email = payload.recipient_email.lower() if payload.recipient_email else None

    async def _deny(code: int, reason: str) -> None:
        await record_audit(
            db,
            room_id=link.room_id,
            actor_email=recipient_email,
            action="share_link.access",
            resource_type="share_link",
            resource_id=link.id,
            status=AuditStatus.DENIED,
            reason=reason,
            request=request,
            details={"document_id": str(link.document_id)},
        )
        await db.commit()
        raise HTTPException(status_code=code, detail=reason)

    failure = _check_link_availability(link)
    if failure is not None:
        await _deny(*failure)

    if link.password_hash is not None and (
        not payload.password or not verify_password(payload.password, link.password_hash)
    ):
        await _deny(status.HTTP_403_FORBIDDEN, "Invalid or missing share link password")

    if link.allowed_emails and (not recipient_email or recipient_email not in link.allowed_emails):
        await _deny(
            status.HTTP_403_FORBIDDEN,
            "Recipient email is not authorized for this share link",
        )

    # Atomically increment view_count to prevent concurrent requests from exceeding max_views
    update_stmt = (
        update(ShareLink)
        .where(
            ShareLink.id == link.id,
            ShareLink.is_revoked.is_(False),
            or_(ShareLink.max_views.is_(None), ShareLink.view_count < ShareLink.max_views),
        )
        .values(view_count=ShareLink.view_count + 1)
    )
    result = await db.execute(update_stmt)
    if result.rowcount == 0:
        await _deny(status.HTTP_410_GONE, "Share link is no longer available")

    document = link.document
    content = await storage.get_bytes(document.storage_key)

    watermarked = False
    if link.watermark_enabled and document.content_type == "application/pdf":
        watermark_label = recipient_email or f"link:{link.token_prefix}"
        content = await apply_pdf_watermark(content, watermark_label)
        watermarked = True

    await record_audit(
        db,
        room_id=link.room_id,
        actor_email=recipient_email,
        action="share_link.downloaded",
        resource_type="document",
        resource_id=document.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={
            "share_link_id": str(link.id),
            "filename": document.filename,
            "watermarked": watermarked,
        },
    )
    await db.commit()

    return Response(
        content=content,
        media_type=document.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{document.filename}"',
            "X-Watermarked": str(watermarked).lower(),
        },
    )
