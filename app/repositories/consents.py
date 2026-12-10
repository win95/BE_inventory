"""Repository — consents (2 bảng: lead_consents + consents hợp nhất)."""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Consent, LeadConsent
from ._common import list_column_dicts


async def insert_lead_consent(
    session: AsyncSession, lead_id: int, purpose: str, granted: bool
) -> int:
    obj = LeadConsent(
        lead_id=lead_id, purpose=purpose, granted=1 if granted else 0
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def latest_by_lead(session: AsyncSession, lead_id: int) -> list[dict]:
    """Mọi (purpose, granted) của lead, mới nhất trước (caller dedup"""
    return await list_column_dicts(
        session,
        select(LeadConsent.purpose, LeadConsent.granted)
        .where(LeadConsent.lead_id == lead_id)
        .order_by(LeadConsent.id.desc()),
    )


async def insert(
    session: AsyncSession,
    email: str,
    purpose: str,
    granted: bool,
    source: str | None = None,
) -> int:
    obj = Consent(
        email=email.strip().lower(),
        purpose=purpose,
        granted=1 if granted else 0,
        source=source,
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def list_by_email(session: AsyncSession, email: str, limit: int) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            Consent.purpose,
            Consent.granted,
            Consent.source,
            Consent.created_at,
        )
        .where(Consent.email == email)
        .order_by(Consent.created_at.desc(), Consent.id.desc())
        .limit(limit),
    )


async def anonymize_email(session: AsyncSession, anon_email: str, email: str) -> int:
    result = await session.execute(
        update(Consent).where(Consent.email == email).values(email=anon_email)
    )
    return result.rowcount
