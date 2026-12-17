"""Repository — leads."""

from __future__ import annotations

import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Lead
from ._common import get_dict, utcnow

# Cột được phép xuất hiện trong PATCH động (D-10 whitelist). Hợp của
# LeadProfilePayload (PATCH /api/leads/{id}) và mirror PATCH /v1/me
# (trừ `name` — PATCH /v1/me đổi tên tài khoản không ghi đè tên lead).
PATCHABLE_COLUMNS = frozenset(
    {"phone", "company", "industry", "industries", "brand", "regions", "notes", "consent_marketing"}
)


async def get_by_id(session: AsyncSession, lead_id: int) -> dict | None:
    return await get_dict(session, select(Lead).where(Lead.id == lead_id))


async def get_by_converted_sub(session: AsyncSession, keycloak_sub: str) -> dict | None:
    return await get_dict(
        session, select(Lead).where(Lead.converted_keycloak_sub == keycloak_sub)
    )


async def get_recent_unverified_by_email(
    session: AsyncSession, email: str, within_minutes: int = 10
) -> dict | None:
    """Lead chưa xác thực, tạo trong `within_minutes` phút gần nhất."""
    since = utcnow() - datetime.timedelta(minutes=within_minutes)
    return await get_dict(
        session,
        select(Lead)
        .where(
            Lead.email == email,
            Lead.verified == 0,
            Lead.created_at > since,
        )
        .order_by(Lead.id.desc())
        .limit(1),
    )


async def create(
    session: AsyncSession,
    *,
    name: str,
    email: str,
    phone: str,
    message: str = "",
    company: str,
    industry: str | None = None,
    industries: str | None = None,
    brand: str | None = None,
    regions: str | None = None,
    notes: str | None = None,
    consent_contact: bool = False,
    consent_marketing: bool = False,
    language: str = "vi",
    market: str = "vn",
    source: str | None = None,
    utm: str | None = None,
    turnstile_checked: bool = False,
) -> int:
    obj = Lead(
        name=name,
        email=email,
        phone=phone,
        message=message,
        company=company,
        industry=industry,
        industries=industries,
        brand=brand,
        regions=regions,
        notes=notes,
        consent_contact=1 if consent_contact else 0,
        consent_marketing=1 if consent_marketing else 0,
        language=language,
        market=market,
        source=source,
        utm=utm,
        turnstile_checked=1 if turnstile_checked else 0,
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def update_duplicate(
    session: AsyncSession,
    lead_id: int,
    *,
    name: str,
    phone: str,
    message: str,
    company: str,
    industry: str | None,
    industries: str | None,
    brand: str | None,
    regions: str,
    notes: str | None,
    consent_contact: bool,
    consent_marketing: bool,
    language: str,
    market: str,
    source: str | None,
    utm: str,
    turnstile_checked: bool,
) -> int:
    """Ghi đè thông tin lead cũ khi chống trùng (cùng 15 cột như INSERT)."""
    result = await session.execute(
        update(Lead)
        .where(Lead.id == lead_id)
        .values(
            name=name,
            phone=phone,
            message=message,
            company=company,
            industry=industry,
            industries=industries,
            brand=brand,
            regions=regions,
            notes=notes,
            consent_contact=1 if consent_contact else 0,
            consent_marketing=1 if consent_marketing else 0,
            language=language,
            market=market,
            source=source,
            utm=utm,
            turnstile_checked=1 if turnstile_checked else 0,
        )
    )
    return result.rowcount


async def patch(session: AsyncSession, lead_id: int, updates: dict) -> int:
    """PATCH động: chỉ cột trong PATCHABLE_COLUMNS được cập nhật."""
    values = {k: v for k, v in updates.items() if k in PATCHABLE_COLUMNS}
    if not values:
        return 0
    result = await session.execute(
        update(Lead).where(Lead.id == lead_id).values(**values)
    )
    return result.rowcount


async def mark_verified(session: AsyncSession, lead_id: int) -> int:
    result = await session.execute(
        update(Lead)
        .where(Lead.id == lead_id)
        .values(verified=1, verified_at=utcnow())
    )
    return result.rowcount


async def mark_converted(session: AsyncSession, lead_id: int, keycloak_sub: str) -> int:
    result = await session.execute(
        update(Lead)
        .where(Lead.id == lead_id)
        .values(converted_keycloak_sub=keycloak_sub, converted_at=utcnow())
    )
    return result.rowcount


async def set_consent_marketing(session: AsyncSession, lead_id: int, granted: bool) -> int:
    result = await session.execute(
        update(Lead)
        .where(Lead.id == lead_id)
        .values(consent_marketing=1 if granted else 0)
    )
    return result.rowcount


async def anonymize_for_delete(
    session: AsyncSession, anon_email: str, email: str, keycloak_sub: str
) -> int:
    """Ẩn danh TẤT CẢ lead row theo email + row đã convert theo sub."""
    result = await session.execute(
        update(Lead)
        .where(
            (Lead.email == email) | (Lead.converted_keycloak_sub == keycloak_sub)
        )
        .values(
            email=anon_email,
            name="[Đã xoá]",
            phone="",
            company="",
            brand=None,
            regions=None,
            notes=None,
            message="",
            utm=None,
        )
    )
    return result.rowcount
