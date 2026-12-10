"""Portal security helpers (2026-12-10, audit P1):
- TOTP (RFC 6238) for portal MFA, secrets encrypted at rest (Fernet key derived from SECRET_KEY)
- login lockout bookkeeping
- JSON security event log for Wazuh (/var/log/sysnet/portal-security.json, one event per line)
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from datetime import datetime, timezone
from typing import Optional

from cryptography.fernet import Fernet
from sqlalchemy import Integer, String, DateTime, Boolean
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from config import settings
from database import Base

LOCK_AFTER = 5            # failed logins
LOCK_MINUTES = 15
SEC_LOG = os.environ.get("PORTAL_SECURITY_LOG", "/var/log/sysnet/portal-security.json")


class UserMFA(Base):
    __tablename__ = "user_mfa"
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    secret_enc: Mapped[str] = mapped_column(String(300))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    last_step: Mapped[int] = mapped_column(Integer, default=0)   # replay protection
    updated_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class LoginFailure(Base):
    __tablename__ = "login_failures"
    email: Mapped[str] = mapped_column(String(200), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # epoch seconds


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("mfa:" + settings.SECRET_KEY).encode()).digest()))


def encrypt(s: str) -> str:
    return _fernet().encrypt(s.encode()).decode()


def decrypt(s: str) -> str:
    return _fernet().decrypt(s.encode()).decode()


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _code(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    h = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 15
    return "%06d" % ((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000)


def verify_totp(secret: str, code: str, last_step: int = 0) -> Optional[int]:
    """Return the matched time step (allow +-1 window) or None. Rejects reuse of a step <= last_step."""
    code = (code or "").strip().replace(" ", "")
    if not (len(code) == 6 and code.isdigit()):
        return None
    now = int(time.time() // 30)
    for st in (now - 1, now, now + 1):
        if st > last_step and hmac.compare_digest(_code(secret, st), code):
            return st
    return None


def otpauth_uri(secret: str, email: str) -> str:
    from urllib.parse import quote
    return f"otpauth://totp/{quote('Sysnet Portal:' + email)}?secret={secret}&issuer={quote('Sysnet Portal')}&digits=6&period=30"


def sec_event(event: str, **fields):
    """Append one JSON line for Wazuh. Never raises; never include secrets."""
    rec = {"timestamp": datetime.now(timezone.utc).isoformat(), "app": "sysnet-portal", "event": event}
    rec.update({k: v for k, v in fields.items() if v is not None})
    try:
        os.makedirs(os.path.dirname(SEC_LOG), exist_ok=True)
        with open(SEC_LOG, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        pass
