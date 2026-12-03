"""PostgreSQL — SQLAlchemy session + compat execute() kiểu sqlite3."""

from __future__ import annotations

import logging
import re
from typing import Any, Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from . import config
from .pg_row import PgCursorResult, PgRow
from .sql_adapt import adapt_sql, on_conflict_suffix

logger = logging.getLogger("awing.backend.db")

_engine = None
_SERIAL_TABLES: set[str] | None = None
_INSERT_TABLE_RE = re.compile(r"\s*insert\s+into\s+([A-Za-z0-9_.\"]+)", re.I)
_SessionLocal: sessionmaker[Session] | None = None


def _ensure_engine():
    global _engine, _SessionLocal
    if _engine is not None:
        return
    url = config.DATABASE_URL
    if not url:
        raise RuntimeError("DATABASE_URL chưa cấu hình — xem .env.example")
    connect_args: dict[str, Any] = {}
    if url.startswith("postgresql"):
        # timezone=UTC: TIMESTAMPTZ trả về luôn là UTC (SQLite cũ lưu UTC).
        connect_args["options"] = f"-c search_path={config.DB_SCHEMA},public -c timezone=UTC"
    _engine = create_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        connect_args=connect_args,
    )
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)


def connect() -> "PgConnection":
    _ensure_engine()
    assert _SessionLocal is not None
    session = _SessionLocal()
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

    def executescript(self, script: str) -> None:
        for stmt in re.split(r";\s*\n", script):
            s = stmt.strip()
            if not s or s.startswith("--"):
                continue
            self.execute(s)
        self.commit()


def get_conn() -> Iterator[PgConnection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def get_session() -> Iterator[Session]:
    _ensure_engine()
    assert _SessionLocal is not None
    session = _SessionLocal()
    try:
        yield session
    finally:
        session.close()