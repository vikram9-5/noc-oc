from fastapi import APIRouter, Depends, HTTPException, status, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from database import get_db
from models import User, Tenant, AuditLog
from auth import get_admin_user, get_password_hash
from security import sec_event
from schemas import TenantCreate, TenantOut, UserCreate, UserOut

router = APIRouter(prefix="/api/admin", tags=["admin"])


# ── Tenants ───────────────────────────────────────────────────────────────────
@router.get("/tenants", response_model=list[TenantOut])
async def list_tenants(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_admin_user),
):
    result = await db.execute(select(Tenant).order_by(Tenant.name))
    return result.scalars().all()


@router.post("/tenants", response_model=TenantOut)
async def create_tenant(
    body: TenantCreate,
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_admin_user),
):
    existing = await db.execute(select(Tenant).where(Tenant.slug == body.slug))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Tenant slug already exists")
    tenant = Tenant(**body.model_dump())
    db.add(tenant)
    await db.commit()
    await db.refresh(tenant)
    return tenant


@router.put("/tenants/{tenant_id}", response_model=TenantOut)
async def update_tenant(
    tenant_id: int,
    body: TenantCreate,
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_admin_user),
):
    result = await db.execute(select(Tenant).where(Tenant.id == tenant_id))
    tenant = result.scalar_one_or_none()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    for k, v in body.model_dump().items():
        setattr(tenant, k, v)
    await db.commit()
    await db.refresh(tenant)
    return tenant


@router.delete("/tenants/{tenant_id}")
async def delete_tenant(
    tenant_id: int,
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_admin_user),
):
    result = await db.execute(select(Tenant).where(Tenant.id == tenant_id))
    tenant = result.scalar_one_or_none()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    await db.delete(tenant)
    await db.commit()
    return {"ok": True}


# ── Users ─────────────────────────────────────────────────────────────────────
@router.get("/users", response_model=list[UserOut])
async def list_users(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_admin_user),
):
    from sqlalchemy.orm import selectinload
    result = await db.execute(
        select(User).options(selectinload(User.tenant)).order_by(User.email)
    )
    return result.scalars().all()


@router.post("/users", response_model=UserOut)
async def create_user(
    body: UserCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_admin_user),
):
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else None)
    if body.is_admin and not getattr(request.state, "mfa", False):
        # audit 2026-12-11 (D-H1): new admin accounts only from an MFA-verified session
        sec_event("admin_user_create_blocked", user=_admin.email, src_ip=ip, target=body.email, reason="caller_without_mfa")
        raise HTTPException(status_code=403, detail="Creating an admin needs your session to be signed in with MFA")
    existing = await db.execute(select(User).where(User.email == body.email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Email already registered")
    user = User(
        email=body.email,
        full_name=body.full_name,
        hashed_password=get_password_hash(body.password),
        tenant_id=body.tenant_id,
        is_admin=body.is_admin,
        is_active=True,
    )
    db.add(user)
    db.add(AuditLog(user_id=_admin.id, action="admin.user.create", detail=f"{body.email} admin={body.is_admin}", ip_address=ip))
    await db.commit()
    sec_event("admin_user_created", user=_admin.email, src_ip=ip, target=body.email, is_admin=bool(body.is_admin))
    from sqlalchemy.orm import selectinload
    result = await db.execute(
        select(User).where(User.email == body.email).options(selectinload(User.tenant))
    )
    return result.scalar_one()


@router.delete("/users/{user_id}")
async def delete_user(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(get_admin_user),
):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot delete yourself")
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    await db.delete(user)
    await db.commit()
    return {"ok": True}


# ── Audit Logs ────────────────────────────────────────────────────────────────
@router.get("/audit-logs")
async def get_audit_logs(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_admin_user),
):
    result = await db.execute(
        select(AuditLog).order_by(AuditLog.created_at.desc()).limit(200)
    )
    logs = result.scalars().all()
    return [{"id": l.id, "user_id": l.user_id, "action": l.action,
             "detail": l.detail, "ip": l.ip_address, "at": str(l.created_at)} for l in logs]
