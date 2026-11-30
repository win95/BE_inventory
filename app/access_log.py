"""Ghi log truy cập + audit (R2-3, BE 41-42) — best-effort, không bao giờ
làm hỏng request chính.

- data_access_log: Data API ghi 1 dòng mỗi lần gọi thành công (cả lead và
  user), key bằng email để lịch sử nối liền qua chuyển đổi.
- document_views: ghi khi tải/xem tài liệu có gate.
- identity_audit: chuyển đổi/link/xoá tài khoản (tách khỏi log truy cập).

Mỗi hàm mở connection riêng, commit ngay, lỗi thì chỉ ghi log warning.
"""

import json
import logging
import sqlite3

from . import db

logger = logging.getLogger("awing.access_log")


def _insert(table: str, columns: tuple[str, ...], values: tuple) -> None:
    try:
        conn = db.connect()
        try:
            placeholders = ", ".join("?" for _ in columns)
            conn.execute(
                f"INSERT INTO {table} ({', '.join(columns)}) "
                f"VALUES ({placeholders})",
                values,
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - log là phụ, không được vỡ request
        logger.warning("Không ghi được %s", table, exc_info=True)


def log_data_access(
    email: str | None,
    lead_id: int | None,
    endpoint: str,
    filters: dict | None = None,
) -> None:
    """Ghi 1 dòng lịch sử truy cập Data API. Guest (không email) thì bỏ qua.

    BE 40c: không còn user_id (BE không lưu user) — lịch sử key bằng
    email + lead_id.
    """
    if not email:
        return
    _insert(
        "data_access_log",
        ("email", "lead_id", "endpoint", "filters_json"),
        (
            email.strip().lower(),
            lead_id,
            endpoint,
            json.dumps(filters or {}, ensure_ascii=False),
        ),
    )


def log_document_view(
    email: str | None,
    lead_id: int | None,
    resource_type: str | None,
    resource_slug: str | None,
) -> None:
    if not email:
        return
    _insert(
        "document_views",
        ("email", "lead_id", "resource_type", "resource_slug"),
        (email.strip().lower(), lead_id, resource_type, resource_slug),
    )


def log_identity_audit(actor_email: str, action: str, detail: dict | None = None) -> None:
    _insert(
        "identity_audit",
        ("actor_email", "action", "detail_json"),
        (
            actor_email.strip().lower(),
            action,
            json.dumps(detail or {}, ensure_ascii=False),
        ),
    )
