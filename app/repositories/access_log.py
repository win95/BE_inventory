"""Repository — data_access_log + identity_audit."""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import DataAccessLog, IdentityAudit
from ._common import list_column_dicts


async def insert(
    session: AsyncSession,
    email: str,
    lead_id: int | None,
    endpoint: str,
    filters_json: str | None,
) -> int:
    obj = DataAccessLog(
        email=email.strip().lower(),
        lead_id=lead_id,
        endpoint=endpoint,
        filters_json=filters_json,
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def insert_audit(
    session: AsyncSession,
    actor_email: str,
    action: str,
    detail_json: str | None,
) -> int:
    """Ghi 1 dòng audit (chuyển đổi/link/xoá tài khoản). Chỉ ghi, không đọc."""
    obj = IdentityAudit(
        actor_email=actor_email.strip().lower(),
        action=action,
        detail_json=detail_json,
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def list_by_email(
    session: AsyncSession, email: str, limit: int, offset: int
) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            DataAccessLog.endpoint,
            DataAccessLog.filters_json,
            DataAccessLog.viewed_at,
        )
        .where(DataAccessLog.email == email)
        .order_by(DataAccessLog.viewed_at.desc(), DataAccessLog.id.desc())
        .limit(limit)
        .offset(offset),
    )


async def count_by_email(session: AsyncSession, email: str) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(DataAccessLog)
            .where(DataAccessLog.email == email)
        )
        or 0
    )


async def list_for_export(session: AsyncSession, email: str, limit: int) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            DataAccessLog.endpoint,
            DataAccessLog.filters_json,
            DataAccessLog.viewed_at,
        )
        .where(DataAccessLog.email == email)
        .order_by(DataAccessLog.viewed_at.desc())
        .limit(limit),
    )


async def delete_by_email(session: AsyncSession, email: str) -> int:
    result = await session.execute(
        delete(DataAccessLog).where(DataAccessLog.email == email)
    )
    return result.rowcount
