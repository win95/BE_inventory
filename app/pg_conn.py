"""PostgreSQL — async engine + session (SQLAlchemy 2.0 async, asyncpg).

Phase 2B: lớp kết nối cũ đã xóa — mọi caller dùng ``AsyncSession``
thuần (``connect()`` trả session trực tiếp; dependency FastAPI là
``db.get_app_session`` / ``db.get_acm_session``).

Driver scheme cho cả 2 URL là ``postgresql+asyncpg://`` (xem
``app/core/config.py`` + ``.env.example`` + ``k8s/secret.yaml``). URL cũ
còn scheme ``+psycopg`` được đổi lặng sang ``+asyncpg`` kèm 1 dòng log
cảnh báo — Secret thật trên deploy vẫn chạy cho tới khi tran đổi scheme.

2 database (tran chốt 2026-12-03 23:25):
- App engine (DATABASE_URL): dữ liệu nghiệp vụ + mọi WRITE.
- ACM engine (ACMBASE_URL): Postgres EXTERNAL ngoài cụm — CHỈ phục vụ
  API v1 (facts/aggregates) và CHỈ ĐỌC. ACMBASE_URL là biến tùy chọn:
  chưa set thì ACM engine fallback dùng chung app engine (giữ hành vi
  hiện tại cho deploy cũ/dev).
QUY TẮC BẮT BUỘC: không bao giờ write vào ACM. Phân biệt theo SESSION
ROLE (read vs write), không theo engine object — vì fallback có thể
khiến read session trùng app engine: write session luôn lấy từ app
engine (connect/get_app_session), read session analytics lấy từ ACM
engine (connect_acm/get_acm_session). Khi mất kết nối ACM thì đường
đọc /v1 dùng dữ liệu cũ trong cache (stale-serving, không 503 nếu cache
còn dữ liệu) — hành vi đó thuộc tầng router/service khi bind /v1 sang
ACM (Phase 1.5), không thuộc file này.
Phase 1 giữ nguyên hành vi: mọi repo vẫn nhận session từ DATABASE_URL;
chưa repo nào bind sang ACM.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .core import config

logger = logging.getLogger("awing.backend.db")

_engine: AsyncEngine | None = None
_SessionLocal: async_sessionmaker[AsyncSession] | None = None
_acm_engine: AsyncEngine | None = None
_AcmSessionLocal: async_sessionmaker[AsyncSession] | None = None
_acm_is_fallback: bool | None = None


def _normalize_url(url: str) -> str:
    """Scheme sync cũ (+psycopg) hoặc không ghi driver (postgresql://,
    mặc định psycopg sync) -> +asyncpg, kèm cảnh báo 1 lần/URL."""
    if "+psycopg" in url:
        logger.warning(
            "DATABASE_URL còn scheme postgresql+psycopg (sync) — Phase 2 "
            "chạy asyncpg nên đổi sang postgresql+asyncpg; đổi Secret thật "
            "khi deploy (xem .env.example)."
        )
        return url.replace("+psycopg", "+asyncpg")
    if url.startswith("postgresql://"):
        logger.warning(
            "DATABASE_URL không ghi driver (postgresql://, mặc định "
            "sync) — Phase 2 chạy asyncpg nên đổi sang postgresql+asyncpg."
        )
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


def _create_async_engine(url: str) -> AsyncEngine:
    url = _normalize_url(url)
    connect_args: dict[str, Any] = {}
    if url.startswith("postgresql"):
        # asyncpg không nhận options "-c ..." kiểu libpq: search_path +
        # timezone đi qua server_settings (timezone=UTC: TIMESTAMPTZ trả
        # về luôn là UTC, khớp hành vi psycopg cũ).
        connect_args["server_settings"] = {
            "search_path": f"{config.DB_SCHEMA},public",
            "timezone": "UTC",
        }
    return create_async_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        connect_args=connect_args,
    )


def _ensure_engine() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        return
    url = config.DATABASE_URL
    if not url:
        raise RuntimeError("DATABASE_URL chưa cấu hình — xem .env.example")
    _engine = _create_async_engine(url)
    _SessionLocal = async_sessionmaker(
        bind=_engine, autoflush=False, expire_on_commit=False
    )


def _resolve_acm_url() -> str:
    """ACMBASE_URL từ config (wave 1A gom về core/config) hoặc env trực tiếp."""
    return getattr(config, "ACMBASE_URL", "") or os.environ.get("ACMBASE_URL", "")


def acm_url_configured() -> bool:
    """ACMBASE_URL đã set (khác rỗng) hay chưa."""
    return bool(_resolve_acm_url())


def _ensure_acm_engine() -> None:
    """Khởi tạo ACM engine (lazy): ACMBASE_URL set thì engine riêng,
    chưa set thì fallback dùng chung app engine (không fail-closed)."""
    global _acm_engine, _AcmSessionLocal, _acm_is_fallback
    if _acm_engine is not None:
        return
    _ensure_engine()
    url = _resolve_acm_url()
    if not url or url == config.DATABASE_URL:
        _acm_engine = _engine
        _AcmSessionLocal = _SessionLocal
        _acm_is_fallback = True
        return
    _acm_engine = _create_async_engine(url)
    _AcmSessionLocal = async_sessionmaker(
        bind=_acm_engine, autoflush=False, expire_on_commit=False
    )
    _acm_is_fallback = False


def acm_is_fallback() -> bool:
    """Read session ACM có đang trùng app engine (fallback) không."""
    _ensure_acm_engine()
    assert _acm_is_fallback is not None
    return _acm_is_fallback


def connect() -> AsyncSession:
    """Session nghiệp vụ mới (write + đọc app) — luôn từ app engine.

    Caller tự đóng: ``await session.close()`` (thường trong finally).
    """
    _ensure_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


def connect_app() -> AsyncSession:
    """Session nghiệp vụ (write + đọc app) — luôn từ app engine."""
    return connect()


def connect_acm() -> AsyncSession:
    """Session analytics CHỈ ĐỌC — từ ACM engine, hoặc fallback app engine
    khi ACMBASE_URL chưa set. KHÔNG write qua session này (ACM read-only)."""
    _ensure_acm_engine()
    assert _AcmSessionLocal is not None
    return _AcmSessionLocal()


async def get_conn() -> AsyncIterator[AsyncSession]:
    """Dependency FastAPI: session nghiệp vụ (write + đọc app)."""
    session = connect()
    try:
        yield session
    finally:
        await session.close()


async def get_app_conn() -> AsyncIterator[AsyncSession]:
    """Dependency FastAPI: session nghiệp vụ (write + đọc app)."""
    session = connect_app()
    try:
        yield session
    finally:
        await session.close()


async def get_acm_conn() -> AsyncIterator[AsyncSession]:
    """Dependency FastAPI: session analytics CHỈ ĐỌC (ACM/fallback).

    Không commit/write qua session này (ACM read-only).
    """
    session = connect_acm()
    try:
        yield session
    finally:
        await session.close()
