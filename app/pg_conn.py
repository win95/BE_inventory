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
        connect_args["options"] = f"-c search_path={config.DB_SCHEMA},public"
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

    def execute(self, sql: str, params: tuple | list = ()) -> PgCursorResult:
        q, bind = self._bind_sql(sql, params if isinstance(params, (tuple, list)) else (params,))
        result = self._session.execute(text(q), bind)
        lastrowid: int | None = None
        if result.returns_rows:
            keys = list(result.keys())
            rows = [PgRow(keys, tuple(row)) for row in result.fetchall()]
        else:
            rows = []
            if q.strip().lower().startswith("insert"):
                try:
                    lastrowid = self._session.execute(text("SELECT lastval()")).scalar_one()
                except Exception:  # noqa: BLE001
                    lastrowid = None
        return PgCursorResult(rows, lastrowid=lastrowid)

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