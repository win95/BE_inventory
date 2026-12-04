"""Repository — leads.

Câu SQL gốc (raw qua lớp kết nối cũ, xem phase0 §3.5):
- get_by_id: `SELECT * FROM leads WHERE id = ?` (D7, 5 call sites:
  routers/leads.py:104, routers/accounts.py:129, data_api/tiers.py:142,
  data_api/exports.py:126, accounts_service.py:329).
- get_by_converted_sub: `SELECT * FROM leads WHERE converted_keycloak_sub
  = ?` (routers/me.py:103) / `SELECT id ...` (routers/accounts.py:83).
- get_recent_unverified_by_email: `SELECT id FROM leads WHERE email = ?
  AND verified = 0 AND created_at > datetime('now', '-10 minutes')
  ORDER BY id DESC LIMIT 1` (routers/leads.py:137-146).
- create: INSERT 16 cột (routers/leads.py:171-172).
- update_duplicate: UPDATE 15 cột (routers/leads.py:146-170).
- patch: `UPDATE leads SET {assignments} WHERE id = ?` (D13, f-string —
  repo thay bằng Core update với whitelist cột, D-10).
- mark_verified: `UPDATE leads SET verified = 1, verified_at =
  datetime('now') WHERE id = ?` (routers/leads.py:265-266).
- mark_converted: `UPDATE leads SET converted_keycloak_sub = ?,
  converted_at = datetime('now') WHERE id = ?` (accounts_service.py:211).
- set_consent_marketing: `UPDATE leads SET consent_marketing = ?
  WHERE id = ?` (routers/me.py:322).
- anonymize_for_delete: UPDATE ẩn danh (routers/me.py:828-834).
"""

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
    {"phone", "company", "industry", "brand", "regions", "notes", "consent_marketing"}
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
    """PATCH động: chỉ cột trong PATCHABLE_COLUMNS được cập nhật.

    Key lạ (không trong whitelist) bị bỏ qua lặng — tương đương code cũ
    chỉ ghép assignments từ các field đã kiểm tra ở router.
    """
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
    """Ẩn danh TẤT CẢ lead row theo email + row đã convert theo sub.

    message = '' (không NULL): comment gốc ở me.py — DB tạo từ schema
    cũ có leads.message NOT NULL; giữ nguyên giá trị cũ.
    """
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
