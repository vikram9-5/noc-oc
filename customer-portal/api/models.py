from sqlalchemy import String, Boolean, Integer, ForeignKey, DateTime, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func
from database import Base
from typing import Optional


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    zabbix_hostgroup: Mapped[str] = mapped_column(String(200), default="")
    glpi_entity_id: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    report_email: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    report_schedule: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # "weekly" | "monthly"
    # Restricted customer: only the dashboard's CCTV/NVR card and the AI
    # Assistant (enforced server-side in auth.get_current_user).
    nvr_only: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now())

    users: Mapped[list["User"]] = relationship("User", back_populates="tenant")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    hashed_password: Mapped[str] = mapped_column(String(200), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"))
    last_login: Mapped[Optional[DateTime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now())

    tenant: Mapped["Tenant"] = relationship("Tenant", back_populates="users")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(100))
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    created_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now())


class SOP(Base):
    """A troubleshooting SOP (PDF) in the portal's SOP library. The file lives
    on the portal_data volume at SOP_DIR/<stored_name>; tenant_id None means
    every customer can see it, otherwise only that tenant (and admins)."""
    __tablename__ = "sops"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(50), default="Other")
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)       # original name, for download
    stored_name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    tenant_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=True)
    uploaded_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now())

    tenant: Mapped[Optional["Tenant"]] = relationship("Tenant")


class WazuhNetDevice(Base):
    """A firewall / switch / AP that sends syslog to Wazuh (agentless). Wazuh
    has no registry for syslog sources, so the portal keeps the list."""
    __tablename__ = "wazuh_net_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    ip: Mapped[str] = mapped_column(String(45), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(30), default="Other")
    vendor: Mapped[str] = mapped_column(String(30), default="generic")
    site: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    added_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now())


class WazuhGroupPolicy(Base):
    """Policies ticked in the portal for one Wazuh agent group; the portal
    renders them into that group's shared agent.conf on save."""
    __tablename__ = "wazuh_group_policies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    selected: Mapped[str] = mapped_column(Text, default="[]")          # JSON list of policy ids
    updated_by: Mapped[str] = mapped_column(String(200), default="")
    updated_at: Mapped[DateTime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
