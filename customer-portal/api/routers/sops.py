"""
SOP library: troubleshooting SOPs as PDF files.

  GET    /api/sops                 list (search q, category) -- any logged-in user
  GET    /api/sops/{id}/download   the PDF                   -- any logged-in user
  POST   /api/sops                 upload (multipart)        -- admin only
  DELETE /api/sops/{id}            delete row + file         -- admin only

Visibility: an SOP with no tenant is shared with every customer; one with a
tenant is visible only to that tenant's users. Admins see everything.
Files are stored on the portal_data volume (SOP_DIR, default /data/sops),
which backup.sh already archives nightly.
"""
import os
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth import get_admin_user, get_current_user
from database import get_db
from models import SOP, AuditLog, Tenant, User

router = APIRouter(prefix="/api/sops", tags=["sops"])

SOP_DIR = os.environ.get("SOP_DIR", "/data/sops")
MAX_BYTES = int(os.environ.get("SOP_MAX_MB", "20")) * 1024 * 1024
CATEGORIES = ["Network / Switch", "Firewall", "Server (Windows)", "Server (Linux)",
              "CCTV / NVR", "Internet / ISP", "Wi-Fi / AP", "Virtualization", "Database",
              # IT desktop team: Windows installation and PC troubleshooting
              "TSG", "DLP", "Office 365", "Zabbix", "Storage", "Cloud", "VMware", "Other"]


def _visible(user: User):
    if user.is_admin:
        return true()
    return or_(SOP.tenant_id.is_(None), SOP.tenant_id == user.tenant_id)


def _out(s: SOP) -> dict:
    return {
        "id": s.id, "title": s.title, "category": s.category, "description": s.description or "",
        "filename": s.filename, "size_bytes": s.size_bytes,
        "tenant_id": s.tenant_id, "tenant_name": s.tenant.name if s.tenant else "All customers",
        "uploaded_by": s.uploaded_by, "created_at": str(s.created_at),
    }


async def _audit(db: AsyncSession, user: User, request: Request, action: str, detail: str):
    db.add(AuditLog(user_id=user.id, action=action, detail=detail[:500], ip_address=request.client.host))


@router.get("/categories")
async def categories(_user: User = Depends(get_current_user)):
    return CATEGORIES


@router.get("")
async def list_sops(
    q: str = "",
    category: str = "",
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stmt = select(SOP).options(selectinload(SOP.tenant)).where(_visible(user))
    if category:
        stmt = stmt.where(SOP.category == category)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(SOP.title.ilike(like), SOP.description.ilike(like), SOP.filename.ilike(like)))
    result = await db.execute(stmt.order_by(SOP.category, SOP.title))
    return [_out(s) for s in result.scalars().all()]


@router.get("/{sop_id}/download")
async def download_sop(
    sop_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(select(SOP).where(SOP.id == sop_id, _visible(user)))
    sop = result.scalar_one_or_none()
    path = os.path.join(SOP_DIR, sop.stored_name) if sop else None
    if not sop or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="SOP not found")
    return FileResponse(path, media_type="application/pdf", filename=sop.filename)


@router.post("")
async def upload_sop(
    request: Request,
    title: str = Form(...),
    category: str = Form("Other"),
    description: str = Form(""),
    tenant_id: int = Form(0),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(get_admin_user),
):
    title = title.strip()
    if not title or len(title) > 200:
        raise HTTPException(status_code=400, detail="Title is required (max 200 characters)")
    if category not in CATEGORIES:
        raise HTTPException(status_code=400, detail="Unknown category")
    if tenant_id:
        if not (await db.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Unknown customer")
    original = os.path.basename(file.filename or "").strip() or "sop.pdf"
    if not original.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files can be uploaded")

    os.makedirs(SOP_DIR, exist_ok=True)
    stored = f"{uuid.uuid4().hex}.pdf"
    path = os.path.join(SOP_DIR, stored)
    size = 0
    try:
        # Stream to disk in chunks: never hold a 20 MB upload in memory.
        with open(path, "wb") as out:
            first = True
            while chunk := await file.read(1024 * 1024):
                if first:
                    # Content check, not just the extension: a real PDF starts with %PDF-.
                    if not chunk.startswith(b"%PDF-"):
                        raise HTTPException(status_code=400, detail="This file is not a valid PDF")
                    first = False
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(status_code=413, detail=f"PDF is larger than {MAX_BYTES // (1024 * 1024)} MB")
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="The file is empty")
    except BaseException:
        if os.path.exists(path):
            os.remove(path)
        raise

    sop = SOP(title=title, category=category, description=description.strip()[:2000] or None,
              filename=original[:255], stored_name=stored, size_bytes=size,
              tenant_id=tenant_id or None, uploaded_by=admin.full_name or admin.email)
    db.add(sop)
    await _audit(db, admin, request, "sop_upload", f"Uploaded SOP '{title}' ({original}, {size} bytes)")
    await db.commit()
    result = await db.execute(select(SOP).options(selectinload(SOP.tenant)).where(SOP.id == sop.id))
    return _out(result.scalar_one())


@router.delete("/{sop_id}")
async def delete_sop(
    sop_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(get_admin_user),
):
    sop = (await db.execute(select(SOP).where(SOP.id == sop_id))).scalar_one_or_none()
    if not sop:
        raise HTTPException(status_code=404, detail="SOP not found")
    path = os.path.join(SOP_DIR, sop.stored_name)
    await db.delete(sop)
    await _audit(db, admin, request, "sop_delete", f"Deleted SOP '{sop.title}' ({sop.filename})")
    await db.commit()
    if os.path.exists(path):
        os.remove(path)
    return {"status": "deleted"}
