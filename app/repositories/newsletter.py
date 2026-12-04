"""Repository — newsletter_subscribers.

Câu SQL gốc (routers/leads.py:426-443, registrations.py:238-268,
routers/me.py:618-619, 670, 848):
- get_by_email: `SELECT * FROM newsletter_subscribers WHERE email = ?`
  (leads.py:427). Cũng phủ `SELECT status, locale, confirmed_at ...
  WHERE email = ?` ở me.py:618-619 (tab newsletter) và me.py:670
  (export) — cùng WHERE, chỉ khác cột SELECT.
- get_by_token_hash: `SELECT * FROM newsletter_subscribers WHERE
  confirm_token_hash = ?` (registrations.py:238).
- create_pending: `INSERT INTO newsletter_subscribers (email, locale,
  status, confirm_token_hash, confirm_token_created_at) VALUES (?, ?,
  'pending', ?, datetime('now'))` (leads.py:435).
  Lưu ý compat: plain INSERT vào bảng này được sql_adapt gắn
  `ON CONFLICT (email) DO NOTHING` nên tạo trùng lặng lẽ không chèn;
  repo giữ bằng on_conflict_do_nothing() và trả None khi bị bỏ qua.
- refresh_token: `UPDATE newsletter_subscribers SET locale = ?,
  confirm_token_hash = ?, confirm_token_created_at = datetime('now')
  WHERE id = ?` (leads.py:442).
- confirm: `UPDATE newsletter_subscribers SET status = 'confirmed',
  confirmed_at = datetime('now'), confirm_token_hash = NULL WHERE id =
  ?` (registrations.py:263-265).
- anonymize_email: `UPDATE newsletter_subscribers SET email = ?
  WHERE email = ?` (me.py:848, DELETE).
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import NewsletterSubscriber
from ._common import get_dict, utcnow


async def get_by_email(session: AsyncSession, email: str) -> dict | None:
    return await get_dict(
        session,
        select(NewsletterSubscriber).where(NewsletterSubscriber.email == email),
    )


async def get_by_token_hash(session: AsyncSession, token_hash: str) -> dict | None:
    return await get_dict(
        session,
        select(NewsletterSubscriber).where(
            NewsletterSubscriber.confirm_token_hash == token_hash
        ),
    )


async def create_pending(
    session: AsyncSession, email: str, locale: str, token_hash: str
) -> int | None:
    """Tạo subscriber pending; trả None nếu email đã tồn tại (DO NOTHING)."""
    return (await session.execute(
        pg_insert(NewsletterSubscriber)
        .values(
            email=email,
            locale=locale,
            status="pending",
            confirm_token_hash=token_hash,
            confirm_token_created_at=utcnow(),
        )
        .on_conflict_do_nothing(index_elements=["email"])
        .returning(NewsletterSubscriber.id)
    )).scalar_one_or_none()


async def refresh_token(
    session: AsyncSession, subscriber_id: int, locale: str, token_hash: str
) -> int:
    result = await session.execute(
        update(NewsletterSubscriber)
        .where(NewsletterSubscriber.id == subscriber_id)
        .values(
            locale=locale,
            confirm_token_hash=token_hash,
            confirm_token_created_at=utcnow(),
        )
    )
    return result.rowcount


async def confirm(session: AsyncSession, subscriber_id: int) -> int:
    result = await session.execute(
        update(NewsletterSubscriber)
        .where(NewsletterSubscriber.id == subscriber_id)
        .values(status="confirmed", confirmed_at=utcnow(), confirm_token_hash=None)
    )
    return result.rowcount


async def anonymize_email(session: AsyncSession, anon_email: str, email: str) -> int:
    result = await session.execute(
        update(NewsletterSubscriber)
        .where(NewsletterSubscriber.email == email)
        .values(email=anon_email)
    )
    return result.rowcount
