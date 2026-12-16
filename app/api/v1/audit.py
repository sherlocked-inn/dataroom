from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, verify_room_access
from app.core.database import get_db
from app.models import AuditLog, AuditStatus, RoomRole, User
from app.schemas.schemas import AuditLogResponse
from app.services.audit import export_audit_logs_csv

router = APIRouter(prefix="/rooms/{room_id}/audit-logs", tags=["audit"])


@router.get("", response_model=list[AuditLogResponse])
async def list_audit_logs(
    room_id: UUID,
    request: Request,
    action: str | None = None,
    status_filter: AuditStatus | None = Query(default=None, alias="status"),
    actor_email: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AuditLog]:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR},
        request=request,
        action="audit.read",
    )

    stmt = select(AuditLog).where(AuditLog.room_id == room_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if status_filter:
        stmt = stmt.where(AuditLog.status == status_filter)
    if actor_email:
        stmt = stmt.where(AuditLog.actor_email == actor_email.lower())

    stmt = stmt.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset)
    return list((await db.execute(stmt)).scalars().all())


@router.get("/export")
async def export_audit_logs(
    room_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER},
        request=request,
        action="audit.export",
    )

    stmt = (
        select(AuditLog)
        .where(AuditLog.room_id == room_id)
        .order_by(AuditLog.created_at.desc())
        .limit(5000)
    )
    logs = list((await db.execute(stmt)).scalars().all())
    csv_body = export_audit_logs_csv(logs)
    return Response(
        content=csv_body,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="audit_{room_id}.csv"'},
    )
