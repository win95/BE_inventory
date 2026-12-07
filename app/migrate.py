"""Tự áp schema lúc boot — ``python -m app.migrate`` chạy tay cùng logic.

Vấn đề cũ: ``db/awing_schema.sql`` chỉ được nạp bởi initdb của Postgres
(lần đầu, khi volume trống) nên cột/bảng thêm SAU đó (vd
``mcp_api_keys.expires_at``) không bao giờ tới DB đã tồn tại → 500 khi
query. Giờ BE tự áp file này mỗi lần khởi động (``db.init_db``), trước
seed và trước mọi worker.

Cách làm:
- File toàn câu lệnh idempotent (``CREATE ... IF NOT EXISTS``,
  ``ADD COLUMN IF NOT EXISTS``) nên chạy lại mỗi boot là no-op an toàn.
- Gửi nguyên file bằng simple-query của asyncpg: nhiều câu lệnh trong 1
  implicit transaction — lỗi giữa chừng thì rollback hết, không để schema
  dở dang.
- Advisory lock (session) giữ suốt lúc áp, nên nhiều replica khởi động
  cùng lúc sẽ xếp hàng thay vì đua nhau; replica sau thấy no-op.
- Connection riêng (NullPool, dispose xong): ``SET search_path`` trong
  file không rò sang connection pool của app.
- Lỗi -> raise ``MigrationError``: BE không lên (CrashLoop, log rõ) thay
  vì chạy tiếp rồi trả 500 ở từng request.

``DB_AUTO_MIGRATE=false`` tắt bước này (khi DDL do nền tảng áp tay và role
của BE không phải owner bảng). Cần quyền: owner các bảng (``ALTER TABLE``
đòi owner kể cả khi cột đã có) + CREATE trên DB cho lần đầu tạo schema.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from .core import config
from .pg_conn import _normalize_url

logger = logging.getLogger("awing.migrate")

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "db" / "awing_schema.sql"
# Khác ACM_SYNC advisory key (20261204) — hai khóa độc lập.
MIGRATE_LOCK_KEY = 20261207
LOCK_WAIT_SECONDS = 120

_SNAPSHOT_SQL = """
SELECT 'table' AS kind, table_schema || '.' || table_name AS name
  FROM information_schema.tables
 WHERE table_schema = ANY(:schemas)
UNION ALL
SELECT 'column', table_schema || '.' || table_name || '.' || column_name
  FROM information_schema.columns
 WHERE table_schema = ANY(:schemas)
UNION ALL
SELECT 'index', schemaname || '.' || indexname
  FROM pg_indexes
 WHERE schemaname = ANY(:schemas)
"""


class MigrationError(RuntimeError):
    """Áp schema thất bại — BE không nên khởi động tiếp."""


def _schemas() -> list[str]:
    # Schema nghiệp vụ + schema mà file SQL luôn tạo.
    return sorted({config.DB_SCHEMA, "awing"})


async def _snapshot(conn) -> set[tuple[str, str]]:
    rows = await conn.execute(text(_SNAPSHOT_SQL), {"schemas": _schemas()})
    return {(r[0], r[1]) for r in rows}


async def apply_schema(*, schema_file: Path | None = None) -> dict:
    """Áp ``db/awing_schema.sql``. Trả ``{status, added, seconds}``.

    status: ``skipped`` (DB_AUTO_MIGRATE=false), ``unchanged``, ``applied``.
    """
    if not config.DB_AUTO_MIGRATE:
        logger.info("Schema migrate: DB_AUTO_MIGRATE=false — bỏ qua.")
        return {"status": "skipped", "added": [], "seconds": 0.0}
    path = schema_file or SCHEMA_FILE
    if not path.is_file():
        raise MigrationError(
            f"Không thấy file schema {path} — image thiếu `COPY db/`? "
            "Đặt DB_AUTO_MIGRATE=false nếu cố ý không tự áp schema."
        )
    if not config.DATABASE_URL:
        raise MigrationError("DATABASE_URL chưa cấu hình — không áp được schema.")
    if config.DB_SCHEMA != "awing":
        logger.warning(
            "DB_SCHEMA=%s khác 'awing' nhưng awing_schema.sql tạo schema 'awing'.",
            config.DB_SCHEMA,
        )
    sql = path.read_text(encoding="utf-8")
    started = time.monotonic()
    engine = create_async_engine(
        _normalize_url(config.DATABASE_URL),
        poolclass=NullPool,
        connect_args={"server_settings": {"timezone": "UTC"}},
    )
    try:
        async with engine.connect() as conn:
            raw = (await conn.get_raw_connection()).driver_connection  # asyncpg
            await _acquire_lock(conn)
            try:
                before = await _snapshot(conn)
                await conn.rollback()  # đóng transaction ngầm của SELECT
                # CREATE SCHEMA IF NOT EXISTS vẫn đòi quyền CREATE trên DB kể cả
                # khi schema đã có -> bỏ câu đó nếu schema đã tồn tại.
                run_sql = sql
                if any(k == "table" and n.startswith("awing.") for k, n in before):
                    run_sql = sql.replace(
                        "CREATE SCHEMA IF NOT EXISTS awing;", "-- (schema đã có)", 1
                    )
                await raw.execute(run_sql)  # simple query = 1 transaction, all-or-nothing
                after = await _snapshot(conn)
                await conn.rollback()
            finally:
                await _release_lock(conn)
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            f"Áp schema thất bại ({type(exc).__name__}: {exc}). "
            "Kiểm tra quyền của role trong DATABASE_URL (cần là owner bảng) hoặc "
            "đặt DB_AUTO_MIGRATE=false và áp db/awing_schema.sql bằng tay."
        ) from exc
    finally:
        await engine.dispose()
    elapsed = round(time.monotonic() - started, 3)
    added = sorted(f"{k}:{n}" for k, n in after - before)
    if added:
        logger.warning("Schema migrate: ÁP %d thay đổi trong %.2fs: %s",
                       len(added), elapsed, ", ".join(added))
        return {"status": "applied", "added": added, "seconds": elapsed}
    logger.info("Schema migrate: schema đã mới nhất (no-op, %.2fs).", elapsed)
    return {"status": "unchanged", "added": [], "seconds": elapsed}


async def _acquire_lock(conn) -> None:
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        got = (await conn.execute(
            text("SELECT pg_try_advisory_lock(:k)"), {"k": MIGRATE_LOCK_KEY}
        )).scalar()
        await conn.rollback()
        if got:
            return
        if time.monotonic() > deadline:
            raise MigrationError(
                f"Quá {LOCK_WAIT_SECONDS}s chờ advisory lock {MIGRATE_LOCK_KEY} "
                "(replica khác đang áp schema?)."
            )
        logger.info("Schema migrate: replica khác đang áp schema, chờ...")
        await asyncio.sleep(1)


async def _release_lock(conn) -> None:
    try:
        await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MIGRATE_LOCK_KEY})
        await conn.rollback()
    except Exception:  # connection hỏng thì lock tự nhả khi session đóng
        logger.debug("Schema migrate: nhả advisory lock lỗi", exc_info=True)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO)
    try:
        result = asyncio.run(apply_schema())
    except MigrationError as exc:
        logger.error("%s", exc)
        return 1
    logger.info("Schema migrate: %s", result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
