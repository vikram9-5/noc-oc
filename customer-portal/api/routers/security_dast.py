"""Latest scheduled DAST result (written by scripts/dast_scan.sh). Admin only:
scan findings describe weaknesses of the platform and are never shown to customers."""
import json, os
from fastapi import APIRouter, Depends
from auth import get_admin_user
from models import User

router = APIRouter(prefix="/api/security", tags=["security"])
DIR = os.environ.get("DAST_RESULT_DIR", "/var/log/sysnet")


def _load(name, default):
    try:
        with open(os.path.join(DIR, name)) as f:
            return json.load(f)
    except Exception:
        return default


@router.get("/dast")
async def dast_latest(user: User = Depends(get_admin_user)):
    return {"latest": _load("dast-latest.json", None), "history": _load("dast-history.json", [])[-14:]}


@router.get("/trivy")
async def trivy_latest(user: User = Depends(get_admin_user)):
    """Latest daily Trivy scan (scripts/trivy_scan.sh): running images + stack config."""
    return {"latest": _load("trivy-latest.json", None), "history": _load("trivy-history.json", [])[-14:]}
