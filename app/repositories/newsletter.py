"""Repository — newsletter_subscribers."""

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
    session: AsyncSession, email: str, locale: str, token_hash: str | None = None
) -> int | None:
    """Tạo subscriber pending; trả None nếu email đã tồn tại (DO NOTHING)."""
    return (await session.execute(
        pg_insert(NewsletterSubscriber)
        .values(
            email=email,
            locale=locale,
            status="pending",
            confirm_token_hash=token_hash,
            confirm_token_created_at=utcnow() if token_hash else None,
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


async def update_locale(session: AsyncSession, subscriber_id: int, locale: str) -> int:
    result = await session.execute(
        update(NewsletterSubscriber)
        .where(NewsletterSubscriber.id == subscriber_id)
        .values(locale=locale)
    )
    return result.rowcount
