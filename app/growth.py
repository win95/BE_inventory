"""Tăng dần số liệu theo thời gian thực (yêu cầu của tran, 18/11/2026).

Mỗi chu kỳ realtime (30 giây), backend cộng dồn vào network_stats.connections
(rồi ETL /v1 đọc qua fact_*). Module giữ cho bật lại sau; không gắn lifespan
khi chưa cần.

Cơ chế:
- Chỉ cộng connections (GROWTH_CONNECTIONS_PER_CYCLE). Cộng dồn vào DB;
  restart tiếp tục từ mức đã đạt.
- NULL / DB rỗng thì không làm gì. Tắt bằng GROWTH_ENABLED=false.
"""

import logging
import sqlite3

from . import config

logger = logging.getLogger("awing.growth")


def apply_growth(conn: sqlite3.Connection) -> dict:
    """Cộng dồn một chu kỳ vào network_stats; trả {} khi không áp dụng."""
    if not config.GROWTH_ENABLED:
        return {}
    row = conn.execute(
        "SELECT connections FROM network_stats WHERE id = 1"
    ).fetchone()
    if row is None or row["connections"] is None or row["connections"] <= 0:
        return {}
    conn_inc = config.GROWTH_CONNECTIONS_PER_CYCLE
    if conn_inc <= 0:
        return {}
    try:
        conn.execute(
            "UPDATE network_stats SET connections = connections + ?, "
            "updated_at = datetime('now') WHERE id = 1",
            (conn_inc,),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"connections": conn_inc}