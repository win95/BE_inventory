"""PostgreSQL — kho nghiệp vụ BE (schema awing). DDL: db/awing_schema.sql."""

import logging
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from .pg_conn import (
    acm_functions_available,
    acm_is_fallback,
    acm_url_configured,
    connect,
    connect_acm,
    connect_app,
    get_acm_conn,
    get_app_conn,
    get_conn,
)

logger = logging.getLogger("awing.backend.db")


async def init_db() -> None:
    """Áp schema (app/migrate.py) rồi seed lookup idempotent."""
    from . import migrate as _migrate

    await _migrate.apply_schema()
    from .services import seed as _seed

    session = connect()
    try:
        await _seed.ensure_seed(session)
        await session.commit()
    finally:
        await session.close()


async def get_app_session() -> AsyncIterator[AsyncSession]:
    """Dependency: Session nghiệp vụ (write + đọc app) — luôn app engine."""
    async for session in get_app_conn():
        yield session


async def get_acm_session() -> AsyncIterator[AsyncSession]:
    """Dependency: Session analytics CHỈ ĐỌC (ACM engine / fallback app engine)."""
    async for session in get_acm_conn():
        yield session


__all__ = [
    "acm_functions_available",
    "acm_is_fallback",
    "acm_url_configured",
    "connect",
    "connect_acm",
    "connect_app",
    "get_acm_conn",
    "get_acm_session",
    "get_app_conn",
    "get_app_session",
    "get_conn",
    "init_db",
]
