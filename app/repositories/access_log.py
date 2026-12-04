"""Repository — data_access_log + identity_audit.

Câu SQL gốc (app/access_log.py:37-86 qua _insert f-string, D-10;
routers/me.py:482-488, 650, 841):
- insert: `INSERT INTO data_access_log (email, lead_id, endpoint,
  filters_json) VALUES (?, ?, ?, ?)` — repo thay f-string `_insert`
  bằng Core insert theo bảng cố định (bảng/cột không còn do caller
  truyền).
- insert_audit: `INSERT INTO identity_audit (actor_email, action,
  detail_json) VALUES (?, ?, ?)` (access_log.py:77-86) — bảng chỉ
  ghi, không đọc (caller: accounts.py:205, accounts_service.py:356,
  367, me.py:891). Cùng nằm ở module này vì cùng nguồn _insert cũ.
- list_by_email: `SELECT endpoint, filters_json, viewed_at FROM
  data_access_log WHERE email = ? ORDER BY viewed_at DESC, id DESC
  LIMIT ? OFFSET ?` (D12).
- count_by_email: `SELECT COUNT(*) AS n FROM data_access_log WHERE
  email = ?`.
- list_for_export: `SELECT endpoint, filters_json, viewed_at FROM
  data_access_log WHERE email = ? ORDER BY viewed_at DESC LIMIT ?`.
- delete_by_email: `DELETE FROM data_access_log WHERE email = ?`
  (me.py:841, DELETE).
"""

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
