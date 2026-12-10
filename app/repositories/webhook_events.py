"""Repository — webhook_events."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from ..models import WebhookEvent


async def insert(
    session: AsyncSession,
    event: str,
    content_type: str | None,
    payload: str | None,
) -> int:
    obj = WebhookEvent(event=event, content_type=content_type, payload=payload)
    session.add(obj)
    await session.flush()
    return obj.id
