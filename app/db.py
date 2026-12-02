"""PostgreSQL — kho nghiệp vụ BE (schema awing). DDL: db/awing_schema.sql."""

import logging

from .pg_conn import PgConnection, connect, get_conn, get_session

logger = logging.getLogger("awing.backend.db")


def init_db() -> None:
    """Không DDL lúc boot — chỉ seed lookup idempotent (nếu có file CSV)."""
    from .data_api import labels as _labels

    conn = connect()
    try:
        _labels.ensure_seed(conn)
        conn.commit()
    finally:
        conn.close()


__all__ = ["PgConnection", "connect", "get_conn", "get_session", "init_db"]