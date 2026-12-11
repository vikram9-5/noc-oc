"""
Web SSH terminal (PuTTY in the browser).

  WS /api/ssh/ws?token=<JWT>

Flow: the browser opens the WebSocket, then sends one JSON message
  {"host","port","username","password","cols","rows"}
and after that:
  {"type":"data","data":"..."}         keystrokes
  {"type":"resize","cols":N,"rows":N}  terminal resize
The server sends terminal output as plain text frames, and closes the
socket when the SSH session ends.

Security:
  * Only portal admins may use it (set SSH_ALLOW_NONADMIN=true in .env to
    also allow normal, non-NVR-only users).
  * The password is used once for the SSH login and is never stored or logged.
  * Every connect is written to audit_logs (user, target, result).
  * Idle sessions are closed after SSH_IDLE_MINUTES (default 30).
"""
import asyncio
import json
import os
import tempfile
import time

import asyncssh
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import jwt
from jwt import PyJWTError as JWTError
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from config import settings
from database import AsyncSessionLocal
from models import AuditLog, User

router = APIRouter(prefix="/api/ssh", tags=["ssh"])

IDLE_SECONDS = int(os.environ.get("SSH_IDLE_MINUTES", "30")) * 60
ALLOW_NONADMIN = os.environ.get("SSH_ALLOW_NONADMIN", "").lower() == "true"


async def _user_from_token(token: str):
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        uid = int(payload.get("sub"))
    except (JWTError, TypeError, ValueError):
        return None
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(User).where(User.id == uid).options(selectinload(User.tenant)))
        user = res.scalar_one_or_none()
    if not user or not user.is_active:
        return None
    return user


async def _audit(user_id: int, detail: str, ip: str):
    try:
        async with AsyncSessionLocal() as db:
            db.add(AuditLog(user_id=user_id, action="ssh_connect", detail=detail[:1000], ip_address=ip))
            await db.commit()
    except Exception:
        pass


def _ppk_to_openssh(ppk: str, passphrase):
    """Convert a PuTTY .ppk (v2 or v3, encrypted or not) to an OpenSSH private key
    with puttygen. Temp files live in a private 0700 dir and are removed at once.
    The result is unencrypted text that only ever stays in memory."""
    import subprocess
    with tempfile.TemporaryDirectory(prefix="ppk-") as d:
        src, out, pw = os.path.join(d, "k.ppk"), os.path.join(d, "k.out"), os.path.join(d, "pw")
        with open(src, "w") as f:
            f.write(ppk)
        with open(pw, "w") as f:
            f.write(passphrase or "")
        r = subprocess.run(["puttygen", src, "-O", "private-openssh-new", "-o", out,
                            "--old-passphrase", pw, "--new-passphrase", "/dev/null"],
                           capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        if r.returncode != 0 or not os.path.exists(out):
            err = (r.stderr or r.stdout or "puttygen failed").strip()
            if "passphrase" in err.lower() or "wrong" in err.lower():
                raise asyncssh.KeyEncryptionError("bad passphrase")
            raise ValueError(err)
        return open(out).read()


@router.websocket("/ws")
async def ssh_ws(ws: WebSocket, token: str = ""):
    await ws.accept()
    user = await _user_from_token(token)
    allowed = user and (user.is_admin or (ALLOW_NONADMIN and not (user.tenant and user.tenant.nvr_only)))
    if not allowed:
        await ws.send_text("\r\n*** Access denied: SSH terminal is for admins only ***\r\n")
        await ws.close(code=4403)
        return

    client_ip = ws.headers.get("x-real-ip") or (ws.client.host if ws.client else "")
    target = "?"

    async def fail(msg):
        # every early failure: shown in the terminal, audit-logged, and in `docker logs`
        print(f"[ssh] user={user.id} target={target} FAILED: {msg}", flush=True)
        await _audit(user.id, f"{target} FAILED: {msg}", client_ip)
        try:
            await ws.send_text(f"\r\n*** {msg} ***\r\n")
            await ws.close(code=4400)
        except Exception:
            pass

    try:
        first = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=30))
        host = str(first.get("host", "")).strip()
        port = int(first.get("port") or 22)
        username = str(first.get("username", "")).strip()
        password = str(first.get("password", ""))
        auth = first.get("auth") or "password"
        key_text = str(first.get("private_key", "") or "")
        passphrase = str(first.get("passphrase", "") or "") or None
        cols = int(first.get("cols") or 120)
        rows = int(first.get("rows") or 32)
    except Exception as e:
        await fail(f"Bad connect request ({type(e).__name__})")
        return
    target = f"{username}@{host}:{port}"
    if not host or not username:
        await fail("Host and username are required")
        return

    client_keys = None
    if auth == "key":
        target += " (key)"
        # files saved on Windows: BOM, CRLF, stray spaces around lines
        key_text = key_text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
        key_text = "\n".join(l.strip() for l in key_text.strip().split("\n")) + "\n"
        try:
            if not key_text.strip():
                await fail("No private key given: choose the key file or paste the key")
                return
            if "PuTTY-User-Key-File" in key_text:
                try:
                    key_text = await asyncio.to_thread(_ppk_to_openssh, key_text, passphrase)
                    passphrase = None   # puttygen output is already decrypted
                    target += " (ppk)"
                except asyncssh.KeyEncryptionError:
                    await fail("Wrong or missing passphrase for this .ppk key")
                    return
                except Exception as e:
                    await fail(f"Could not read .ppk key: {e}")
                    return
            if "PRIVATE KEY" not in key_text:
                await fail("That is not a private key. A public key (.pub / ssh-rsa ...) goes on the "
                           "server in ~/.ssh/authorized_keys; here you need the PRIVATE key")
                return
            try:
                client_keys = [asyncssh.import_private_key(key_text, passphrase)]
            except asyncssh.KeyEncryptionError:
                await fail("Wrong or missing passphrase for this private key")
                return
            except Exception as e:
                await fail(f"Could not read private key: {e}")
                return
        finally:
            key_text = passphrase = None
        password = None
    await ws.send_text(f"Connecting to {target} ...\r\n")
    try:
        conn = await asyncio.wait_for(asyncssh.connect(
            host, port=port, username=username, password=password,
            known_hosts=None,            # no host-key pinning (like clicking "Accept" in PuTTY)
            client_keys=client_keys,     # only the key the user gave; never the portal's own keys
            agent_path=None,
            keepalive_interval=30,
        ), timeout=20)
    except Exception as e:
        msg = ("Authentication failed: key not accepted for this user (is the public key in ~/.ssh/authorized_keys?)"
               if client_keys else "Authentication failed (wrong username/password)") if isinstance(e, asyncssh.PermissionDenied) \
            else (f"Connection timed out" if isinstance(e, asyncio.TimeoutError) else f"{type(e).__name__}: {e}")
        print(f"[ssh] user={user.id} target={target} FAILED: {msg}", flush=True)
        await _audit(user.id, f"{target} FAILED: {msg}", client_ip)
        await ws.send_text(f"\r\n*** {msg} ***\r\n")
        await ws.close(code=4500)
        return
    finally:
        password = None
        client_keys = None

    await _audit(user.id, f"{target} OK", client_ip)
    last_activity = time.monotonic()

    async with conn:
        proc = await conn.create_process(term_type="xterm-256color", term_size=(cols, rows),
                                         encoding="utf-8", errors="replace")

        async def ssh_to_ws():
            while True:
                data = await proc.stdout.read(4096)
                if not data:
                    break
                await ws.send_text(data)

        async def ws_to_ssh():
            nonlocal last_activity
            while True:
                msg = json.loads(await ws.receive_text())
                last_activity = time.monotonic()
                if msg.get("type") == "data":
                    proc.stdin.write(msg.get("data", ""))
                elif msg.get("type") == "resize":
                    proc.change_terminal_size(int(msg.get("cols", 80)), int(msg.get("rows", 24)))

        async def idle_guard():
            while True:
                await asyncio.sleep(30)
                if time.monotonic() - last_activity > IDLE_SECONDS:
                    await ws.send_text(f"\r\n*** Closed after {IDLE_SECONDS // 60} min idle ***\r\n")
                    return

        tasks = [asyncio.create_task(t()) for t in (ssh_to_ws, ws_to_ssh, idle_guard)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            for t in tasks:
                t.cancel()
            proc.close()
    try:
        await ws.send_text("\r\n*** Session closed ***\r\n")
        await ws.close()
    except Exception:
        pass
