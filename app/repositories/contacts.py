"""Repository — contact_messages.

Câu SQL gốc:
- create: `INSERT INTO contact_messages (type, name, email, phone,
  message) VALUES (?, ?, ?, ?, ?)` (routers/leads.py:402-403).
- anonymize_email: `UPDATE contact_messages SET email = ?, name =
  '[Đã xoá]', phone = '', message = '' WHERE email = ?`
  (routers/me.py:862, DELETE). Bảng không có endpoint đọc.
"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..models import ContactMessage


def create(
    session: Session,
    *,
    type: str,
    name: str,
    email: str,
    phone: str,
    message: str,
) -> int:
    obj = ContactMessage(
        type=type, name=name, email=email, phone=phone, message=message
    )
    session.add(obj)
    session.flush()
    return obj.id


def anonymize_email(session: Session, anon_email: str, email: str) -> int:
    result = session.execute(
        update(ContactMessage)
        .where(ContactMessage.email == email)
        .values(email=anon_email, name="[Đã xoá]", phone="", message="")
    )
    return result.rowcount
