from datetime import datetime, timedelta, timezone
from typing import Optional
import jwt
from jwt import PyJWTError as JWTError
from passlib.context import CryptContext
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

from config import settings
from database import get_db
from models import User

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


# The only API paths an nvr_only tenant's users may call.
NVR_ONLY_PATHS = ("/api/auth/", "/api/dashboard/nvr", "/api/assistant/")


async def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        user_id: int = payload.get("sub")
        if user_id is None:
            raise credentials_exception
        request.state.mfa = bool(payload.get("mfa"))
    except JWTError:
        raise credentials_exception

    result = await db.execute(
        select(User).where(User.id == int(user_id))
    )
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise credentials_exception

    # Eager load tenant
    from sqlalchemy.orm import selectinload
    result = await db.execute(
        select(User).where(User.id == int(user_id)).options(selectinload(User.tenant))
    )
    user = result.scalar_one_or_none()
    # Fail closed: an empty zabbix_hostgroup / glpi_entity_id 0 means "everything"
    # downstream, which is only acceptable for admins. A customer account whose
    # tenant is missing, inactive or not scoped gets nothing instead of everything.
    if user and not user.is_admin:
        t = user.tenant
        reason = None
        if t is None:
            reason = "no_tenant"
        elif not t.is_active:
            reason = "tenant_inactive"
        elif not (t.zabbix_hostgroup or "").strip():
            reason = "no_hostgroup"
        elif not t.nvr_only and not (t.glpi_entity_id or 0) > 0:
            reason = "no_glpi_entity"
        if reason:
            from security import sec_event
            sec_event("tenant_scope_blocked", user=user.email, tenant_id=user.tenant_id,
                      reason=reason, path=request.url.path)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="Your account is not linked to a customer scope yet. Please contact Sysnet support.")
    if (user and not user.is_admin and user.tenant and user.tenant.nvr_only
            and not request.url.path.startswith(NVR_ONLY_PATHS)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not available for this account")
    return user


async def get_admin_user(current_user: User = Depends(get_current_user)) -> User:
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return current_user
