"""Repository — saved_views.

Câu SQL gốc (routers/me.py:390-396, 430, 441, 460-461, 645, 840):
- list_by_email: `SELECT * FROM saved_views WHERE email = ? ORDER BY
  updated_at DESC, id DESC LIMIT ? OFFSET ?` (D12, cặp SELECT/COUNT).
- count_by_email: `SELECT COUNT(*) AS n FROM saved_views WHERE
  email = ?`.
- create: `INSERT INTO saved_views (email, lead_id, name, filters_json)
  VALUES (?, ?, ?, ?)` (me.py:430).
- get_by_id: `SELECT * FROM saved_views WHERE id = ?` (me.py:441,
  đọc lại row vừa tạo).
- delete_by_id_and_email: `DELETE FROM saved_views WHERE id = ? AND
  email = ?` (me.py:460-461).
- list_for_export: `SELECT name, filters_json, created_at FROM
  saved_views WHERE email = ? LIMIT ?` (me.py:645).
- delete_by_email: `DELETE FROM saved_views WHERE email = ?`
  (me.py:840, DELETE).
"""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import SavedView
from ._common import get_dict, list_column_dicts, list_dicts


async def list_by_email(
    session: AsyncSession, email: str, limit: int, offset: int
) -> list[dict]:
    return await list_dicts(
        session,
        select(SavedView)
        .where(SavedView.email == email)
        .order_by(SavedView.updated_at.desc(), SavedView.id.desc())
        .limit(limit)
        .offset(offset),
    )


async def count_by_email(session: AsyncSession, email: str) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(SavedView)
            .where(SavedView.email == email)
        )
        or 0
    )


async def create(
    session: AsyncSession,
    email: str,
    lead_id: int | None,
    name: str | None,
    filters_json: str,
) -> int:
    obj = SavedView(
        email=email, lead_id=lead_id, name=name, filters_json=filters_json
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def get_by_id(session: AsyncSession, view_id: int) -> dict | None:
    return await get_dict(session, select(SavedView).where(SavedView.id == view_id))


async def delete_by_id_and_email(session: AsyncSession, view_id: int, email: str) -> int:
    result = await session.execute(
        delete(SavedView).where(
            SavedView.id == view_id, SavedView.email == email
        )
    )
    return result.rowcount


async def list_for_export(session: AsyncSession, email: str, limit: int) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            SavedView.name,
            SavedView.filters_json,
            SavedView.created_at,
        )
        .where(SavedView.email == email)
        .limit(limit),
    )


async def delete_by_email(session: AsyncSession, email: str) -> int:
    result = await session.execute(delete(SavedView).where(SavedView.email == email))
    return result.rowcount
