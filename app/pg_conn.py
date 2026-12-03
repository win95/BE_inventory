"""PostgreSQL — SQLAlchemy session + compat execute() kiểu sqlite3.

2 database (tran chốt 2026-12-03 23:25):
- App engine (DATABASE_URL): Postgres trong cụm docker (be-db) — dữ
  liệu nghiệp vụ + mọi WRITE.
- ACM engine (ACMBASE_URL): Postgres EXTERNAL ngoài cụm — CHỈ phục vụ
  API v1 (facts/aggregates) và CHỈ ĐỌC. ACMBASE_URL là biến tùy chọn:
  chưa set thì ACM engine fallback dùng chung app engine (giữ hành vi
  hiện tại cho deploy cũ/dev).
QUY TẮC BẮT BUỘC: không bao giờ write vào ACM. Phân biệt theo SESSION
ROLE (read vs write), không theo engine object — vì fallback có thể
khiến read session trùng app engine: write session luôn lấy từ app
engine (connect/get_conn/get_app_session), read session analytics lấy
từ ACM engine (connect_acm/get_acm_session). Khi mất kết nối ACM thì
đường đọc /v1 dùng dữ liệu cũ trong cache (stale-serving, không 503
nếu cache còn dữ liệu) — hành vi đó thuộc tầng router/service khi
bind /v1 sang ACM (sau wave 1B), không thuộc file này.
Phase 1 giữ nguyên hành vi: mọi repo vẫn nhận session từ DATABASE_URL;
chưa repo nào bind sang ACM.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from .core import config
from .pg_row import PgCursorResult, PgRow
from .sql_adapt import adapt_sql, on_conflict_suffix

logger = logging.getLogger("awing.backend.db")

_engine = None
_SERIAL_TABLES: set[str] | None = None
_INSERT_TABLE_RE = re.compile(r"\s*insert\s+into\s+([A-Za-z0-9_.\"]+)", re.IGNORECASE)
_SessionLocal: sessionmaker[Session] | None = None
_acm_engine = None
_AcmSessionLocal: sessionmaker[Session] | None = None
_acm_is_fallback: bool | None = None


def _create_engine(url: str):
    connect_args: dict[str, Any] = {}
    if url.startswith("postgresql"):
        # timezone=UTC: TIMESTAMPTZ trả về luôn là UTC (SQLite cũ lưu UTC).
        connect_args["options"] = f"-c search_path={config.DB_SCHEMA},public -c timezone=UTC"
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        connect_args=connect_args,
    )


def _ensure_engine():
    global _engine, _SessionLocal
    if _engine is not None:
        return
    url = config.DATABASE_URL
    if not url:
        raise RuntimeError("DATABASE_URL chưa cấu hình — xem .env.example")
    _engine = _create_engine(url)
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)


def _resolve_acm_url() -> str:
    """ACMBASE_URL từ config (wave 1A gom về core/config) hoặc env trực tiếp."""
    return getattr(config, "ACMBASE_URL", "") or os.environ.get("ACMBASE_URL", "")


def acm_url_configured() -> bool:
    """ACMBASE_URL đã set (khác rỗng) hay chưa."""
    return bool(_resolve_acm_url())


def _ensure_acm_engine():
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
    _acm_engine = _create_engine(url)
    _AcmSessionLocal = sessionmaker(
        bind=_acm_engine, autoflush=False, expire_on_commit=False
    )
    _acm_is_fallback = False


def acm_is_fallback() -> bool:
    """Read session ACM có đang trùng app engine (fallback) không."""
    _ensure_acm_engine()
    assert _acm_is_fallback is not None
    return _acm_is_fallback


def connect() -> PgConnection:
    _ensure_engine()
    assert _SessionLocal is not None
    session = _SessionLocal()
    return PgConnection(session)


def connect_app() -> PgConnection:
    """Session nghiệp vụ (write + đọc app) — luôn từ app engine."""
    return connect()


def connect_acm() -> PgConnection:
    """Session analytics CHỈ ĐỌC — từ ACM engine, hoặc fallback app engine
    khi ACMBASE_URL chưa set. KHÔNG write qua session này (ACM read-only)."""
    _ensure_acm_engine()
    assert _AcmSessionLocal is not None
    session = _AcmSessionLocal()
    return PgConnection(session)


class PgConnection:
    """Wrapper quanh Session — giữ chữ ký execute() cũ trong lúc migrate."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @property
    def session(self) -> Session:
        return self._session

    def _bind_sql(self, sql: str, params: tuple | list) -> tuple[str, dict[str, Any]]:
        sql = on_conflict_suffix(adapt_sql(sql))
        if "?" not in sql:
            if isinstance(params, dict):
                return sql, params
            return sql, {}
        bind: dict[str, Any] = {}
        parts = sql.split("?")
        out = []
        for i, part in enumerate(parts[:-1]):
            key = f"p{i}"
            out.append(part)
            out.append(f":{key}")
            bind[key] = params[i] if i < len(params) else None
        out.append(parts[-1])
        return "".join(out), bind

    def _has_serial(self, table: str) -> bool:
        """Bảng có cột SERIAL/IDENTITY (cache theo tên bảng, đọc catalog 1 lần)."""
        global _SERIAL_TABLES
        if _SERIAL_TABLES is None:
            rows = self._session.execute(
                text(
                    "SELECT table_name FROM information_schema.columns "
                    "WHERE table_schema = :schema "
                    "AND (column_default LIKE 'nextval(%' OR is_identity = 'YES')"
                ),
                {"schema": config.DB_SCHEMA},
            ).all()
            _SERIAL_TABLES = {r[0] for r in rows}
        return table in _SERIAL_TABLES

    def execute(self, sql: str, params: tuple | list = ()) -> PgCursorResult:
        q, bind = self._bind_sql(sql, params if isinstance(params, (tuple, list)) else (params,))
        result = self._session.execute(text(q), bind)
        lastrowid: int | None = None
        if result.returns_rows:
            keys = list(result.keys())
            rows = [PgRow(keys, tuple(row)) for row in result.fetchall()]
            return PgCursorResult(rows, rowcount=-1)
        rowcount = result.rowcount if result.rowcount is not None else -1
        m = _INSERT_TABLE_RE.match(q)
        # lastval() chỉ có nghĩa khi (a) dòng thực sự được chèn và (b) bảng có
        # sequence. Gọi bừa trên bảng khoá ghép (data_labels, unlock_grants...)
        # làm Postgres huỷ cả transaction ("lastval is not yet defined") —
        # nên lọc theo bảng và bọc savepoint để lỗi không lan ra.
        if m and rowcount > 0 and self._has_serial(m.group(1).split(".")[-1].lower()):
            try:
                with self._session.begin_nested():
                    lastrowid = self._session.execute(text("SELECT lastval()")).scalar_one()
            except Exception:  # noqa: BLE001
                lastrowid = None
        return PgCursorResult([], lastrowid=lastrowid, rowcount=rowcount)

    def executemany(self, sql: str, seq_of_params) -> None:
        for params in seq_of_params:
            self.execute(sql, params)

    def commit(self) -> None:
        self._session.commit()

    def rollback(self) -> None:
        self._session.rollback()

    def close(self) -> None:
        self._session.close()


def get_conn() -> Iterator[PgConnection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def get_app_conn() -> Iterator[PgConnection]:
    """Dependency FastAPI: PgConnection nghiệp vụ (write + đọc app)."""
    conn = connect_app()
    try:
        yield conn
    finally:
        conn.close()


def get_acm_conn() -> Iterator[PgConnection]:
    """Dependency FastAPI: PgConnection analytics CHỈ ĐỌC (ACM/fallback).

    Không commit/write qua connection này (ACM read-only).
    """
    conn = connect_acm()
    try:
        yield conn
    finally:
        conn.close()

