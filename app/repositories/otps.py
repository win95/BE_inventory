"""Repository — lead_otps."""

from __future__ import annotations

import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import LeadOtp
from ._common import get_dict


async def invalidate_unused(session: AsyncSession, lead_id: int) -> int:
    result = await session.execute(
        update(LeadOtp)
        .where(LeadOtp.lead_id == lead_id, LeadOtp.used == 0)
        .values(used=1)
    )
    return result.rowcount


async def create(
    session: AsyncSession, lead_id: int, code_hash: str, expires_at: datetime.datetime
) -> int:
    obj = LeadOtp(lead_id=lead_id, code_hash=code_hash, expires_at=expires_at)
    session.add(obj)
    await session.flush()
    return obj.id


async def latest_unused(session: AsyncSession, lead_id: int) -> dict | None:
    return await get_dict(
        session,
        select(LeadOtp)
        .where(LeadOtp.lead_id == lead_id, LeadOtp.used == 0)
        .order_by(LeadOtp.id.desc())
        .limit(1),
    )


async def bump_attempts(session: AsyncSession, otp_id: int, attempts: int) -> int:
    result = await session.execute(
        update(LeadOtp).where(LeadOtp.id == otp_id).values(attempts=attempts)
    )
    return result.rowcount


async def mark_used(session: AsyncSession, otp_id: int) -> int:
    result = await session.execute(
        update(LeadOtp).where(LeadOtp.id == otp_id).values(used=1)
    )
    return result.rowcount


async def last_created_at(session: AsyncSession, lead_id: int) -> datetime.datetime | None:
    return await session.scalar(
        select(LeadOtp.created_at)
        .where(LeadOtp.lead_id == lead_id)
        .order_by(LeadOtp.id.desc())
        .limit(1)
    )


async def count_today(session: AsyncSession, lead_id: int) -> int:
    """Số mã tạo trong ngày hiện tại (UTC, khớp date('now') sau adapt)."""
    return int(
        await session.scalar(
            select(func.count())
            .select_from(LeadOtp)
            .where(
                LeadOtp.lead_id == lead_id,
                func.date(LeadOtp.created_at) == func.current_date(),
            )
        )
        or 0
    )
