import uuid
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, verify_room_access
from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import sha256_bytes
from app.models import AuditStatus, Document, Folder, RoomRole, User
from app.schemas.schemas import DocumentResponse
from app.services.audit import record_audit
from app.storage import Storage, get_storage

router = APIRouter(prefix="/rooms/{room_id}/documents", tags=["documents"])

ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "text/plain",
    "text/csv",
    "text/markdown",
    "application/json",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "image/png",
    "image/jpeg",
}


@router.post("", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    room_id: UUID,
    request: Request,
    file: UploadFile = File(...),
    folder_id: UUID | None = Form(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: Storage = Depends(get_storage),
) -> Document:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR},
        request=request,
        action="document.upload",
    )

    if folder_id is not None:
        folder = (
            await db.execute(
                select(Folder).where(Folder.id == folder_id, Folder.room_id == room_id)
            )
        ).scalar_one_or_none()
        if folder is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Target folder not found in this room",
            )

    content_type = file.content_type or "application/octet-stream"
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported media type: {content_type}",
        )

    settings = get_settings()
    data = await file.read()
    if len(data) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty",
        )
    if len(data) > settings.max_upload_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds maximum size of {settings.max_upload_size_mb} MB",
        )

    filename = (file.filename or "untitled").strip()
    digest = sha256_bytes(data)

    # Auto-increment version when uploading a file with the same name in the same room/folder
    latest_version_stmt = select(func.max(Document.version)).where(
        Document.room_id == room_id,
        Document.folder_id == folder_id,
        Document.filename == filename,
        Document.is_deleted.is_(False),
    )
    latest_version = (await db.execute(latest_version_stmt)).scalar_one_or_none() or 0
    next_version = latest_version + 1

    doc_id = uuid.uuid4()
    storage_key = f"rooms/{room_id}/{doc_id}/v{next_version}_{filename}"
    await storage.put_bytes(storage_key, data, content_type)

    document = Document(
        id=doc_id,
        room_id=room_id,
        folder_id=folder_id,
        filename=filename,
        content_type=content_type,
        size_bytes=len(data),
        sha256_hash=digest,
        storage_key=storage_key,
        version=next_version,
        uploaded_by=current_user.id,
    )
    db.add(document)
    await db.flush()

    await record_audit(
        db,
        room_id=room_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="document.uploaded",
        resource_type="document",
        resource_id=document.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={
            "filename": filename,
            "version": next_version,
            "size_bytes": len(data),
            "sha256": digest,
        },
    )
    await db.commit()
    await db.refresh(document)
    return document


@router.get("", response_model=list[DocumentResponse])
async def list_documents(
    room_id: UUID,
    request: Request,
    folder_id: UUID | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[Document]:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR, RoomRole.VIEWER},
        request=request,
        action="document.list",
    )

    stmt = select(Document).where(
        Document.room_id == room_id,
        Document.is_deleted.is_(False),
    )
    if folder_id is not None:
        stmt = stmt.where(Document.folder_id == folder_id)
    stmt = stmt.order_by(Document.created_at.desc())
    return list((await db.execute(stmt)).scalars().all())


@router.get("/{document_id}/download")
async def download_document(
    room_id: UUID,
    document_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: Storage = Depends(get_storage),
) -> Response:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR, RoomRole.VIEWER},
        request=request,
        action="document.download",
    )

    stmt = select(Document).where(
        Document.id == document_id,
        Document.room_id == room_id,
        Document.is_deleted.is_(False),
    )
    document = (await db.execute(stmt)).scalar_one_or_none()
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    data = await storage.get_bytes(document.storage_key)

    await record_audit(
        db,
        room_id=room_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="document.downloaded",
        resource_type="document",
        resource_id=document.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={"filename": document.filename, "version": document.version},
    )
    await db.commit()

    return Response(
        content=data,
        media_type=document.content_type,
        headers={"Content-Disposition": f'attachment; filename="{document.filename}"'},
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    room_id: UUID,
    document_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR},
        request=request,
        action="document.delete",
    )

    stmt = select(Document).where(
        Document.id == document_id,
        Document.room_id == room_id,
        Document.is_deleted.is_(False),
    )
    document = (await db.execute(stmt)).scalar_one_or_none()
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    document.is_deleted = True
    await record_audit(
        db,
        room_id=room_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="document.deleted",
        resource_type="document",
        resource_id=document.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={"filename": document.filename},
    )
    await db.commit()
