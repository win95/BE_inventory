"""PostgreSQL — kho nghiệp vụ BE (schema awing). DDL: db/awing_schema.sql.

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
khi bind /v1 sang ACM (sau wave 1B).
Phase 1 giữ nguyên hành vi: mọi repo vẫn nhận session từ DATABASE_URL;
chưa repo nào bind sang ACM.
"""

import logging
from collections.abc import Iterator

from sqlalchemy.orm import Session

from .pg_conn import (
    PgConnection,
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


def init_db() -> None:
    """Không DDL lúc boot — chỉ seed lookup idempotent (nếu có file CSV)."""
    from .services import seed as _seed

    conn = connect()
    try:
        _seed.ensure_seed(conn.session)
        conn.commit()
    finally:
        conn.close()


def get_app_session() -> Iterator[Session]:
    """Dependency: Session nghiệp vụ (write + đọc app) — luôn app engine."""
    conn = connect_app()
    try:
        yield conn.session
    finally:
        conn.close()


def get_acm_session() -> Iterator[Session]:
    """Dependency: Session analytics CHỈ ĐỌC (ACM engine / fallback app engine).

    Không commit/write qua session này (ACM read-only).
    """
    conn = connect_acm()
    try:
        yield conn.session
    finally:
        conn.close()


__all__ = [
    "PgConnection",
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
