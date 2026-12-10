from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase
from config import settings

engine = create_async_engine(settings.DATABASE_URL, echo=False)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


async def init_db():
    """Create all tables and seed the admin user if not present."""
    from models import User, Tenant
    from auth import get_password_hash

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # create_all never adds columns to an existing table
        cols = {r[1] for r in (await conn.exec_driver_sql("PRAGMA table_info(tenants)")).fetchall()}
        if "nvr_only" not in cols:
            await conn.exec_driver_sql("ALTER TABLE tenants ADD COLUMN nvr_only BOOLEAN NOT NULL DEFAULT 0")

    async with AsyncSessionLocal() as session:
        from sqlalchemy import select

        # Create default admin tenant if not exists
        result = await session.execute(select(Tenant).where(Tenant.slug == "admin"))
        admin_tenant = result.scalar_one_or_none()
        if not admin_tenant:
            admin_tenant = Tenant(
                name="Admin",
                slug="admin",
                zabbix_hostgroup="",
                glpi_entity_id=0,
                is_active=True,
            )
            session.add(admin_tenant)
            await session.flush()

        # Create admin user if not exists
        result = await session.execute(
            select(User).where(User.email == settings.PORTAL_ADMIN_EMAIL)
        )
        if not result.scalar_one_or_none():
            admin = User(
                email=settings.PORTAL_ADMIN_EMAIL,
                full_name="Administrator",
                hashed_password=get_password_hash(settings.PORTAL_ADMIN_PASSWORD),
                is_admin=True,
                is_active=True,
                tenant_id=admin_tenant.id,
            )
            session.add(admin)

        await session.commit()
