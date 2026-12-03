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

from . import db
from .repositories import access_log as access_log_repo
from .repositories import documents as documents_repo

logger = logging.getLogger("awing.access_log")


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
    try:
        conn = db.connect()
        try:
            access_log_repo.insert(
                conn.session,
                email.strip().lower(),
                lead_id,
                endpoint,
                json.dumps(filters or {}, ensure_ascii=False),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.warning("Không ghi được data_access_log", exc_info=True)


def log_document_view(
    email: str | None,
    lead_id: int | None,
    resource_type: str | None,
    resource_slug: str | None,
) -> None:
    if not email:
        return
    try:
        conn = db.connect()
        try:
            documents_repo.insert(
                conn.session,
                email.strip().lower(),
                lead_id,
                resource_type,
                resource_slug,
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.warning("Không ghi được document_views", exc_info=True)


def log_identity_audit(actor_email: str, action: str, detail: dict | None = None) -> None:
    try:
        conn = db.connect()
        try:
            access_log_repo.insert_audit(
                conn.session,
                actor_email.strip().lower(),
                action,
                json.dumps(detail or {}, ensure_ascii=False),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.warning("Không ghi được identity_audit", exc_info=True)
