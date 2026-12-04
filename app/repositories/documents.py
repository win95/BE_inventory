"""Repository — document_views.

Câu SQL gốc (app/access_log.py:62-76 qua _insert f-string, D-10;
routers/me.py:518-524, 655, 842):
- insert: `INSERT INTO document_views (email, lead_id, resource_type,
  resource_slug) VALUES (?, ?, ?, ?)` (log_document_view — hiện 0
  caller trong app/, writer là dead code nhưng repo vẫn cung cấp để
  wave 2 nối lại khi có endpoint ghi).
- list_by_email: `SELECT resource_type, resource_slug, viewed_at FROM
  document_views WHERE email = ? ORDER BY viewed_at DESC, id DESC
  LIMIT ? OFFSET ?` (D12) — tab /v1/me/documents luôn rỗng trong
  thực tế vì bảng không bao giờ được ghi.
- count_by_email: `SELECT COUNT(*) AS n FROM document_views WHERE
  email = ?`.
- list_for_export: `SELECT resource_type, resource_slug, viewed_at
  FROM document_views WHERE email = ? ORDER BY viewed_at DESC LIMIT ?`.
- delete_by_email: `DELETE FROM document_views WHERE email = ?`
  (me.py:842, DELETE).
"""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import DocumentView
from ._common import list_column_dicts


async def insert(
    session: AsyncSession,
    email: str,
    lead_id: int | None,
    resource_type: str | None,
    resource_slug: str | None,
) -> int:
    obj = DocumentView(
        email=email.strip().lower(),
        lead_id=lead_id,
        resource_type=resource_type,
        resource_slug=resource_slug,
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
            DocumentView.resource_type,
            DocumentView.resource_slug,
            DocumentView.viewed_at,
        )
        .where(DocumentView.email == email)
        .order_by(DocumentView.viewed_at.desc(), DocumentView.id.desc())
        .limit(limit)
        .offset(offset),
    )


async def count_by_email(session: AsyncSession, email: str) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(DocumentView)
            .where(DocumentView.email == email)
        )
        or 0
    )


async def list_for_export(session: AsyncSession, email: str, limit: int) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            DocumentView.resource_type,
            DocumentView.resource_slug,
            DocumentView.viewed_at,
        )
        .where(DocumentView.email == email)
        .order_by(DocumentView.viewed_at.desc())
        .limit(limit),
    )


async def delete_by_email(session: AsyncSession, email: str) -> int:
    result = await session.execute(
        delete(DocumentView).where(DocumentView.email == email)
    )
    return result.rowcount
