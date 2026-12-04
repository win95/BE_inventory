"""Repository — webhook_events.

Câu SQL gốc (routers/webhooks.py:52-53, 1 site):
- insert: `INSERT INTO webhook_events (event, content_type, payload)
  VALUES (?, ?, ?)` — ghi toàn bộ raw body Strapi, không đọc lại
  (không có SELECT nào trên bảng này).
"""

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
