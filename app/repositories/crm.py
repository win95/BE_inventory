"""Repository — hàng đợi CRM (crm_jobs, crm_outbox)."""

from __future__ import annotations

import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import CrmJob, CrmOutbox
from ._common import list_dicts, utcnow

DUE_LIMIT = 20

# Whitelist bảng cho mark_failed (D-10): chỉ 2 bảng worker CRM dùng.
_FAILED_TABLES = {"crm_jobs": CrmJob, "crm_outbox": CrmOutbox}


async def queue_lead_sync(session: AsyncSession, lead_id: int, payload_json: str) -> int:
    obj = CrmJob(lead_id=lead_id, payload=payload_json)
    session.add(obj)
    await session.flush()
    return obj.id


async def queue_outbox(
    session: AsyncSession, kind: str, ref_id: int, payload_json: str
) -> int:
    obj = CrmOutbox(kind=kind, ref_id=ref_id, payload=payload_json)
    session.add(obj)
    await session.flush()
    return obj.id


async def list_due_jobs(session: AsyncSession, limit: int = DUE_LIMIT) -> list[dict]:
    return await list_dicts(
        session,
        select(CrmJob)
        .where(CrmJob.status == "pending", CrmJob.next_retry_at <= utcnow())
        .order_by(CrmJob.id)
        .limit(limit),
    )


async def list_due_outbox(session: AsyncSession, limit: int = DUE_LIMIT) -> list[dict]:
    return await list_dicts(
        session,
        select(CrmOutbox)
        .where(CrmOutbox.status == "pending", CrmOutbox.next_retry_at <= utcnow())
        .order_by(CrmOutbox.id)
        .limit(limit),
    )


async def mark_job_sent(session: AsyncSession, job_id: int) -> int:
    result = await session.execute(
        update(CrmJob)
        .where(CrmJob.id == job_id)
        .values(status="sent", updated_at=utcnow())
    )
    return result.rowcount


async def mark_outbox_sent(session: AsyncSession, outbox_id: int) -> int:
    result = await session.execute(
        update(CrmOutbox)
        .where(CrmOutbox.id == outbox_id)
        .values(status="sent", updated_at=utcnow())
    )
    return result.rowcount


async def mark_failed(
    session: AsyncSession,
    *,
    table: str,
    row_id: int,
    attempts: int,
    status: str,
    next_retry_at: datetime.datetime,
    last_error: str,
) -> int:
    """Đánh job lỗi: attempts/status/next_retry_at/last_error + updated_at."""
    model = _FAILED_TABLES.get(table)
    if model is None:
        raise ValueError(f"Bảng CRM không hỗ trợ: {table!r}")
    result = await session.execute(
        update(model)
        .where(model.id == row_id)
        .values(
            status=status,
            attempts=attempts,
            next_retry_at=next_retry_at,
            last_error=last_error,
            updated_at=utcnow(),
        )
    )
    return result.rowcount
