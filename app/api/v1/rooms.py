from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_user, verify_room_access
from app.core.database import get_db
from app.models import AuditStatus, Folder, Room, RoomMember, RoomRole, User
from app.schemas.schemas import (
    FolderCreateRequest,
    FolderResponse,
    MemberAddRequest,
    MemberResponse,
    MemberRoleUpdateRequest,
    RoomCreateRequest,
    RoomResponse,
    RoomWithRoleResponse,
)
from app.services.audit import record_audit

router = APIRouter(prefix="/rooms", tags=["rooms"])


@router.post("", response_model=RoomResponse, status_code=status.HTTP_201_CREATED)
async def create_room(
    payload: RoomCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Room:
    room = Room(
        name=payload.name.strip(),
        description=payload.description,
        owner_id=current_user.id,
    )
    db.add(room)
    await db.flush()

    membership = RoomMember(
        room_id=room.id,
        user_id=current_user.id,
        role=RoomRole.OWNER,
    )
    db.add(membership)

    await record_audit(
        db,
        room_id=room.id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="room.created",
        resource_type="room",
        resource_id=room.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={"name": room.name},
    )
    await db.commit()
    await db.refresh(room)
    return room


@router.get("", response_model=list[RoomWithRoleResponse])
async def list_rooms(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[RoomWithRoleResponse]:
    stmt = (
        select(RoomMember)
        .options(selectinload(RoomMember.room))
        .where(RoomMember.user_id == current_user.id)
        .order_by(RoomMember.created_at.desc())
    )
    memberships = (await db.execute(stmt)).scalars().all()
    return [
        RoomWithRoleResponse(
            id=m.room.id,
            name=m.room.name,
            description=m.room.description,
            owner_id=m.room.owner_id,
            created_at=m.room.created_at,
            role=m.role,
        )
        for m in memberships
    ]


@router.post(
    "/{room_id}/members",
    response_model=MemberResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_member(
    room_id: UUID,
    payload: MemberAddRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MemberResponse:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER},
        request=request,
        action="member.add",
    )

    target_user = (
        await db.execute(select(User).where(User.email == payload.email.lower()))
    ).scalar_one_or_none()
    if target_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User with this email is not registered",
        )

    existing = (
        await db.execute(
            select(RoomMember).where(
                RoomMember.room_id == room_id,
                RoomMember.user_id == target_user.id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User is already a member of this room",
        )

    member = RoomMember(room_id=room_id, user_id=target_user.id, role=payload.role)
    db.add(member)
    await db.flush()

    await record_audit(
        db,
        room_id=room_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="member.added",
        resource_type="room_member",
        resource_id=member.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={"member_email": target_user.email, "role": payload.role.value},
    )
    await db.commit()
    await db.refresh(member)
    return MemberResponse(
        id=member.id,
        user_id=target_user.id,
        email=target_user.email,
        full_name=target_user.full_name,
        role=member.role,
        created_at=member.created_at,
    )


@router.get("/{room_id}/members", response_model=list[MemberResponse])
async def list_members(
    room_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MemberResponse]:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR, RoomRole.VIEWER},
        request=request,
        action="member.list",
    )

    stmt = (
        select(RoomMember)
        .options(selectinload(RoomMember.user))
        .where(RoomMember.room_id == room_id)
        .order_by(RoomMember.created_at.asc())
    )
    members = (await db.execute(stmt)).scalars().all()
    return [
        MemberResponse(
            id=m.id,
            user_id=m.user.id,
            email=m.user.email,
            full_name=m.user.full_name,
            role=m.role,
            created_at=m.created_at,
        )
        for m in members
    ]


@router.patch("/{room_id}/members/{member_id}", response_model=MemberResponse)
async def update_member_role(
    room_id: UUID,
    member_id: UUID,
    payload: MemberRoleUpdateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MemberResponse:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER},
        request=request,
        action="member.role_update",
    )

    stmt = (
        select(RoomMember)
        .options(selectinload(RoomMember.user))
        .where(RoomMember.id == member_id, RoomMember.room_id == room_id)
    )
    member = (await db.execute(stmt)).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")

    old_role = member.role.value
    member.role = payload.role
    await record_audit(
        db,
        room_id=room_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="member.role_updated",
        resource_type="room_member",
        resource_id=member.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={"old_role": old_role, "new_role": payload.role.value},
    )
    await db.commit()
    return MemberResponse(
        id=member.id,
        user_id=member.user.id,
        email=member.user.email,
        full_name=member.user.full_name,
        role=member.role,
        created_at=member.created_at,
    )


@router.post(
    "/{room_id}/folders",
    response_model=FolderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_folder(
    room_id: UUID,
    payload: FolderCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Folder:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR},
        request=request,
        action="folder.create",
    )

    if payload.parent_id is not None:
        parent = (
            await db.execute(
                select(Folder).where(Folder.id == payload.parent_id, Folder.room_id == room_id)
            )
        ).scalar_one_or_none()
        if parent is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent folder not found in this room",
            )

    folder = Folder(
        room_id=room_id,
        parent_id=payload.parent_id,
        name=payload.name.strip(),
        created_by=current_user.id,
    )
    db.add(folder)
    await db.flush()

    await record_audit(
        db,
        room_id=room_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        action="folder.created",
        resource_type="folder",
        resource_id=folder.id,
        status=AuditStatus.ALLOWED,
        request=request,
        details={"name": folder.name},
    )
    await db.commit()
    await db.refresh(folder)
    return folder


@router.get("/{room_id}/folders", response_model=list[FolderResponse])
async def list_folders(
    room_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[Folder]:
    await verify_room_access(
        db,
        room_id=room_id,
        user=current_user,
        allowed_roles={RoomRole.OWNER, RoomRole.EDITOR, RoomRole.VIEWER},
        request=request,
        action="folder.list",
    )

    stmt = select(Folder).where(Folder.room_id == room_id).order_by(Folder.name.asc())
    return list((await db.execute(stmt)).scalars().all())
