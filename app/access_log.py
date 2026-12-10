"""Ghi log truy cập + audit (R2-3, BE 41-42) — best-effort, không bao giờ"""

import json
import logging

from . import db
from .repositories import access_log as access_log_repo
from .repositories import documents as documents_repo

logger = logging.getLogger("awing.access_log")


async def log_data_access(
    email: str | None,
    lead_id: int | None,
    endpoint: str,
    filters: dict | None = None,
) -> None:
    """Ghi 1 dòng lịch sử truy cập Data API. Guest (không email) thì bỏ qua."""
    if not email:
        return
    try:
        session = db.connect()
        try:
            await access_log_repo.insert(
                session,
                email.strip().lower(),
                lead_id,
                endpoint,
                json.dumps(filters or {}, ensure_ascii=False),
            )
            await session.commit()
        finally:
            await session.close()
    except Exception:
        logger.warning("Không ghi được data_access_log", exc_info=True)


async def log_document_view(
    email: str | None,
    lead_id: int | None,
    resource_type: str | None,
    resource_slug: str | None,
) -> None:
    if not email:
        return
    try:
        session = db.connect()
        try:
            await documents_repo.insert(
                session,
                email.strip().lower(),
                lead_id,
                resource_type,
                resource_slug,
            )
            await session.commit()
        finally:
            await session.close()
    except Exception:
        logger.warning("Không ghi được document_views", exc_info=True)


async def log_identity_audit(actor_email: str, action: str, detail: dict | None = None) -> None:
    try:
        session = db.connect()
        try:
            await access_log_repo.insert_audit(
                session,
                actor_email.strip().lower(),
                action,
                json.dumps(detail or {}, ensure_ascii=False),
            )
            await session.commit()
        finally:
            await session.close()
    except Exception:
        logger.warning("Không ghi được identity_audit", exc_info=True)
