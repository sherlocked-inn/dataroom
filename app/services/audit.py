import csv
import io
from typing import Any
from uuid import UUID

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, AuditStatus


async def record_audit(
    db: AsyncSession,
    *,
    room_id: UUID,
    action: str,
    resource_type: str,
    status: AuditStatus,
    resource_id: str | UUID | None = None,
    actor_user_id: UUID | None = None,
    actor_email: str | None = None,
    reason: str | None = None,
    request: Request | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    ip_address: str | None = None
    user_agent: str | None = None
    request_id: str | None = None

    if request is not None:
        if request.client is not None:
            ip_address = request.client.host
        user_agent = (request.headers.get("User-Agent") or "")[:255] or None
        request_id = request.headers.get("X-Request-ID")

    entry = AuditLog(
        room_id=room_id,
        actor_user_id=actor_user_id,
        actor_email=actor_email,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        status=status,
        reason=reason,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
        details=details,
    )
    db.add(entry)
    return entry


def export_audit_logs_csv(logs: list[AuditLog]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "id",
            "created_at",
            "room_id",
            "action",
            "status",
            "actor_email",
            "actor_user_id",
            "resource_type",
            "resource_id",
            "reason",
            "ip_address",
            "request_id",
        ]
    )
    for log in logs:
        writer.writerow(
            [
                str(log.id),
                log.created_at.isoformat(),
                str(log.room_id),
                log.action,
                log.status.value,
                log.actor_email or "",
                str(log.actor_user_id) if log.actor_user_id else "",
                log.resource_type,
                log.resource_id or "",
                log.reason or "",
                log.ip_address or "",
                log.request_id or "",
            ]
        )
    return buffer.getvalue()
