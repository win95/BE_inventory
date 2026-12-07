"""PostgreSQL — kho nghiệp vụ BE (schema awing). DDL: db/awing_schema.sql.

Phase 2B: session provider async (AsyncSession, driver asyncpg);
``init_db`` async (seed async).
Session provider — 2 database, phân biệt theo ROLE (tran chốt 2026-12-03 23:25):
- App DB (DATABASE_URL, be-db trong cụm): dữ liệu nghiệp vụ + MỌI WRITE.
  `connect()` / `get_conn()` / `get_app_session()` — write + đọc nghiệp vụ.
- ACM DB (ACMBASE_URL, Postgres EXTERNAL ngoài cụm): CHỈ phục vụ API v1
  (facts/aggregates), CHỈ ĐỌC. `connect_acm()` / `get_acm_session()` —
  chỉ đọc analytics. ACMBASE_URL tùy chọn: chưa set thì ACM engine
  fallback dùng chung app engine (giữ hành vi hiện tại cho deploy
  cũ/dev); xem `pg_conn.acm_is_fallback()`.
QUY TẮC BẮT BUỘC: không bao giờ write vào ACM — mọi write
(data_access_log, export_jobs, ...) đi qua app-DB session. Khi mất kết
nối ACM thì đường đọc /v1 dùng dữ liệu cũ trong cache (stale-serving,
không 503 nếu cache còn dữ liệu) — hành vi đó thuộc tầng router/service
khi bind /v1 sang ACM (Phase 1.5).
Phase 1 giữ nguyên hành vi: mọi repo vẫn nhận session từ DATABASE_URL;
chưa repo nào bind sang ACM.
"""

import logging
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from .pg_conn import (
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
    """Áp schema (app/migrate.py) rồi seed lookup idempotent.

    Schema: ``db/awing_schema.sql`` được áp mỗi lần boot (idempotent, advisory
    lock, 1 transaction) — DB cũ tự nhận cột/bảng mới; lỗi thì raise để BE
    không khởi động. Tắt bằng ``DB_AUTO_MIGRATE=false``.
    Seed: `services/seed.ensure_seed` async; service KHÔNG commit (như cũ),
    init_db commit sau khi seed.
    """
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
    """Dependency: Session analytics CHỈ ĐỌC (ACM engine / fallback app engine).

    Không commit/write qua session này (ACM read-only).
    """
    async for session in get_acm_conn():
        yield session


__all__ = [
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
