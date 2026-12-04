"""Repository — lead_otps.

Câu SQL gốc (app/otp.py, 7 sites):
- invalidate_unused: `UPDATE lead_otps SET used = 1 WHERE lead_id = ?
  AND used = 0` (otp.py:39-44).
- create: `INSERT INTO lead_otps (lead_id, code_hash, expires_at)
  VALUES (?, ?, ?)` (otp.py:42-44).
- latest_unused: `SELECT * FROM lead_otps WHERE lead_id = ? AND used = 0
  ORDER BY id DESC LIMIT 1` (otp.py:54-55).
- bump_attempts: `UPDATE lead_otps SET attempts = ? WHERE id = ?`
  (otp.py:66-68).
- mark_used: `UPDATE lead_otps SET used = 1 WHERE id = ?` (otp.py:70).
- last_created_at: `SELECT created_at FROM lead_otps WHERE lead_id = ?
  ORDER BY id DESC LIMIT 1` (otp.py:78-79).
- count_today: `SELECT COUNT(*) AS n FROM lead_otps WHERE lead_id = ?
  AND date(created_at) = date('now')` (otp.py:93-95, D14).

Logic verify (khóa 5 lần sai, hết hạn, so hash) ở lại service otp.py
(wave 2A); repo chỉ cung cấp primitive đọc/ghi.
"""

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
