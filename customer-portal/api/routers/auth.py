import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

from database import get_db
from models import User, AuditLog
from schemas import LoginRequest, TokenResponse, UserOut
from auth import verify_password, create_access_token, get_current_user, get_admin_user
from security import (UserMFA, LoginFailure, LOCK_AFTER, LOCK_MINUTES, encrypt, decrypt, new_secret,
                      verify_totp, otpauth_uri, sec_event)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _ip(request: Request) -> Optional[str]:
    return request.headers.get("x-real-ip") or (request.client.host if request.client else None)


async def _fail(db: AsyncSession, email: str, ip, reason: str):
    f = await db.get(LoginFailure, email)
    if not f:
        f = LoginFailure(email=email, count=0)
        db.add(f)
    f.count = (f.count or 0) + 1
    locked = False
    if f.count >= LOCK_AFTER:
        f.locked_until = int(time.time()) + LOCK_MINUTES * 60
        f.count = 0
        locked = True
    await db.commit()
    sec_event("login_failed", user=email, src_ip=ip, reason=reason)
    if locked:
        sec_event("account_locked", user=email, src_ip=ip, minutes=LOCK_MINUTES)


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    from sqlalchemy.orm import selectinload
    ip = _ip(request)
    email = body.email.lower()
    f = await db.get(LoginFailure, email)
    if f and f.locked_until and f.locked_until > time.time():
        sec_event("login_blocked_locked", user=email, src_ip=ip)
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Try again in {LOCK_MINUTES} minutes.")

    result = await db.execute(
        select(User).where(User.email == body.email).options(selectinload(User.tenant))
    )
    user = result.scalar_one_or_none()

    if not user or not verify_password(body.password, user.hashed_password) or not user.is_active:
        await _fail(db, email, ip, "bad_password")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    mfa_ok = False
    m = await db.get(UserMFA, user.id)
    if m and m.enabled:
        if not body.otp:
            # password was right: ask for the code (403 so the UI's 401 auto-logout does not fire)
            raise HTTPException(status_code=403, detail="MFA_REQUIRED")
        st = verify_totp(decrypt(m.secret_enc), body.otp, m.last_step or 0)
        if st is None:
            await _fail(db, email, ip, "bad_mfa_code")
            raise HTTPException(status_code=403, detail="MFA_INVALID")
        m.last_step = st
        mfa_ok = True

    if f:
        await db.delete(f)
    await db.execute(update(User).where(User.id == user.id).values(last_login=datetime.now(timezone.utc)))
    db.add(AuditLog(user_id=user.id, action="login", detail=f"Login from {ip} mfa={mfa_ok}", ip_address=ip))
    await db.commit()
    sec_event("login_success", user=user.email, src_ip=ip, mfa=mfa_ok, admin=user.is_admin)

    token = create_access_token({"sub": str(user.id), "mfa": mfa_ok})
    return {"access_token": token, "token_type": "bearer", "user": user}


@router.get("/me", response_model=UserOut)
async def me(current_user: User = Depends(get_current_user)):
    return current_user


# ---------------------------------------------------------------- MFA self-service (admins)
class CodeIn(BaseModel):
    code: str


@router.get("/mfa/status")
async def mfa_status(request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    m = await db.get(UserMFA, user.id)
    return {"enrolled": bool(m and m.enabled), "session_mfa": bool(getattr(request.state, "mfa", False))}


@router.post("/mfa/setup")
async def mfa_setup(request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_admin_user)):
    m = await db.get(UserMFA, user.id)
    if m and m.enabled:
        raise HTTPException(400, "MFA is already enabled. Disable it first (needs a current code).")
    secret = new_secret()
    if not m:
        m = UserMFA(user_id=user.id, secret_enc=encrypt(secret), enabled=False, last_step=0)
        db.add(m)
    else:
        m.secret_enc, m.last_step = encrypt(secret), 0
    await db.commit()
    sec_event("mfa_setup_started", user=user.email, src_ip=_ip(request))
    # shown once to the user for their authenticator app; never logged
    return {"secret": secret, "otpauth_uri": otpauth_uri(secret, user.email)}


@router.post("/mfa/enable")
async def mfa_enable(body: CodeIn, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_admin_user)):
    m = await db.get(UserMFA, user.id)
    if not m:
        raise HTTPException(400, "Run setup first")
    st = verify_totp(decrypt(m.secret_enc), body.code, m.last_step or 0)
    if st is None:
        raise HTTPException(400, "Wrong code. Check the phone time and try again.")
    m.enabled, m.last_step = True, st
    db.add(AuditLog(user_id=user.id, action="mfa.enable", detail="TOTP enabled", ip_address=_ip(request)))
    await db.commit()
    sec_event("mfa_enabled", user=user.email, src_ip=_ip(request))
    return {"enabled": True, "message": "MFA enabled. Log out and log in again with your code."}


@router.post("/mfa/disable")
async def mfa_disable(body: CodeIn, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_admin_user)):
    m = await db.get(UserMFA, user.id)
    if not m or not m.enabled:
        raise HTTPException(400, "MFA is not enabled")
    st = verify_totp(decrypt(m.secret_enc), body.code, m.last_step or 0)
    if st is None:
        raise HTTPException(400, "Wrong code")
    await db.delete(m)
    db.add(AuditLog(user_id=user.id, action="mfa.disable", detail="TOTP disabled", ip_address=_ip(request)))
    await db.commit()
    sec_event("mfa_disabled", user=user.email, src_ip=_ip(request))
    return {"enabled": False}


# ---------------------------------------------------------------- admin MFA management (lost / changed phone)
@router.get("/mfa/users")
async def mfa_users(db: AsyncSession = Depends(get_db), user: User = Depends(get_admin_user)):
    """Admins and whether MFA is on. No secrets."""
    admins = (await db.execute(select(User).where(User.is_admin == True, User.is_active == True).order_by(User.email))).scalars().all()
    on = {m.user_id for m in (await db.execute(select(UserMFA).where(UserMFA.enabled == True))).scalars().all()}
    return [{"id": u.id, "email": u.email, "full_name": u.full_name, "mfa": u.id in on} for u in admins]


@router.post("/mfa/users/{uid}/reset")
async def mfa_reset_user(uid: int, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_admin_user)):
    """Another admin removes a user's MFA (lost phone). Needs the caller's own MFA session; never self."""
    if not getattr(request.state, "mfa", False):
        sec_event("mfa_reset_blocked", user=user.email, src_ip=_ip(request), target_id=uid, reason="caller_without_mfa")
        raise HTTPException(403, "MFA_REQUIRED_FOR_RESET")
    if uid == user.id:
        raise HTTPException(400, "You cannot reset your own MFA here. Use Reset my MFA with a code, or ask another admin.")
    target = await db.get(User, uid)
    if not target:
        raise HTTPException(404, "User not found")
    m = await db.get(UserMFA, uid)
    if not m:
        raise HTTPException(400, "This user has no MFA set up")
    await db.delete(m)
    db.add(AuditLog(user_id=user.id, action="mfa.reset_user", detail=f"MFA removed for {target.email}", ip_address=_ip(request)))
    await db.commit()
    sec_event("mfa_reset_by_admin", user=user.email, src_ip=_ip(request), target=target.email)
    return {"reset": True}
