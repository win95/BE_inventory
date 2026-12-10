"""Repository — document_views."""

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
