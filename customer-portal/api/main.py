from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager

from database import init_db
from routers import auth, dashboard, incidents, tickets, metrics, sla, reports, admin, hosts, snapshot, assistant, sops, wazuh, wazuh_policies, wazuh_security, rdp, patch, trend, security_dast
from config import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    patch.start_autoscan()   # daily read-only patch scan (PATCH_AUTOSCAN*)
    trend.start_trend_recorder()   # host-status snapshot every 5 min for real 24 h trends
    yield


import os

app = FastAPI(
    title="Customer Reporting Portal API",
    version="1.0.0",
    lifespan=lifespan,
    # Production audit: interactive API docs at a public URL disclose every
    # endpoint/schema to anyone. Off by default; set ENABLE_API_DOCS=true
    # in .env for a staging/debug environment if you want them back.
    docs_url="/api/docs" if os.environ.get("ENABLE_API_DOCS", "").lower() == "true" else None,
    redoc_url="/api/redoc" if os.environ.get("ENABLE_API_DOCS", "").lower() == "true" else None,
)

app.add_middleware(
    CORSMiddleware,
    # Production audit fix: this used to be allow_origins=["*"] combined
    # with allow_credentials=True, which means ANY website on the internet
    # could make authenticated (cookie/token-bearing) requests to this API
    # on behalf of a logged-in portal user. Restrict to the actual server.
    allow_origins=[
        f"https://{settings.SERVER_IP}",
        "http://localhost",       # local dev
        "http://localhost:5173",  # vite dev server
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(incidents.router)
app.include_router(tickets.router)
app.include_router(metrics.router)
app.include_router(sla.router)
app.include_router(reports.router)
app.include_router(admin.router)
app.include_router(hosts.router)
app.include_router(snapshot.router)
app.include_router(assistant.router)
app.include_router(sops.router)
app.include_router(wazuh.router)
app.include_router(wazuh_policies.router)
app.include_router(wazuh_security.router)
app.include_router(rdp.router)
app.include_router(patch.router)
app.include_router(trend.router)
app.include_router(security_dast.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
