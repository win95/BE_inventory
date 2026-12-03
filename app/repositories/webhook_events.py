"""Repository — webhook_events.

Câu SQL gốc (routers/webhooks.py:52-53, 1 site):
- insert: `INSERT INTO webhook_events (event, content_type, payload)
  VALUES (?, ?, ?)` — ghi toàn bộ raw body Strapi, không đọc lại
  (không có SELECT nào trên bảng này).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import WebhookEvent


def insert(
    session: Session,
    event: str,
    content_type: str | None,
    payload: str | None,
) -> int:
    obj = WebhookEvent(event=event, content_type=content_type, payload=payload)
    session.add(obj)
    session.flush()
    return obj.id
