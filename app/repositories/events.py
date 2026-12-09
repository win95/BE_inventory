"""Repository — event_registrations."""

from __future__ import annotations

import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import EventRegistration
from ._common import get_dict, list_column_dicts, utcnow


async def find_recent(
    session: AsyncSession, event_slug: str, email: str, within_days: int = 1
) -> dict | None:
    since = utcnow() - datetime.timedelta(days=within_days)
    return await get_dict(
        session,
        select(EventRegistration)
        .where(
            EventRegistration.event_slug == event_slug,
            EventRegistration.email == email,
            EventRegistration.created_at > since,
        )
        .order_by(EventRegistration.id.desc())
        .limit(1),
    )


async def create(
    session: AsyncSession,
    *,
    event_slug: str,
    event_title: str | None,
    name: str,
    email: str,
    phone: str | None,
    consent: bool,
    locale: str = "vi",
    start_date: str | None = None,
    end_date: str | None = None,
) -> int:
    obj = EventRegistration(
        event_slug=event_slug,
        event_title=event_title,
        name=name,
        email=email,
        phone=phone,
        consent=1 if consent else 0,
        locale=locale,
        start_date=start_date,
        end_date=end_date,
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
            EventRegistration.id,
            EventRegistration.event_slug,
            EventRegistration.event_title,
            EventRegistration.name,
            EventRegistration.phone,
            EventRegistration.created_at,
        )
        .where(EventRegistration.email == email)
        .order_by(EventRegistration.created_at.desc(), EventRegistration.id.desc())
        .limit(limit)
        .offset(offset),
    )


async def list_for_export(session: AsyncSession, email: str, limit: int) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            EventRegistration.event_slug,
            EventRegistration.event_title,
            EventRegistration.created_at,
        )
        .where(EventRegistration.email == email)
        .limit(limit),
    )


async def anonymize_email(session: AsyncSession, anon_email: str, email: str) -> int:
    result = await session.execute(
        update(EventRegistration)
        .where(EventRegistration.email == email)
        .values(email=anon_email, name="[Đã xoá]", phone=None)
    )
    return result.rowcount
