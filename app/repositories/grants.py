"""Repository — unlock_grants.

Câu SQL gốc (accounts_service.py:120-132, routers/me.py:143-144,
336, 344, 839):
- list_by_email: `SELECT dimension, value, source, granted_at FROM
  unlock_grants WHERE email = ? ORDER BY dimension, value` (me.py:143).
- seed_grant (D11 — gom 2 chiều industry/region ở seed_grants và
  PATCH /v1/me): `INSERT OR IGNORE INTO unlock_grants (email,
  dimension, value, source, lead_id) VALUES (?, 'industry'|'region',
  ?, 'registration'|'profile_patch', ?)` — hiệu lực sau compat là
  ON CONFLICT (email, dimension, value) DO NOTHING; repo dùng
  on_conflict_do_nothing() và trả None khi đã có.
- delete_by_email: `DELETE FROM unlock_grants WHERE email = ?`
  (me.py:839, DELETE).
"""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import UnlockGrant
from ._common import list_column_dicts


async def list_by_email(session: AsyncSession, email: str) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            UnlockGrant.dimension,
            UnlockGrant.value,
            UnlockGrant.source,
            UnlockGrant.granted_at,
        )
        .where(UnlockGrant.email == email)
        .order_by(UnlockGrant.dimension, UnlockGrant.value),
    )


async def seed_grant(
    session: AsyncSession,
    email: str,
    dimension: str,
    value: str,
    source: str,
    lead_id: int | None,
) -> int | None:
    """Seed 1 grant (chỉ thêm, không thu hồi); trả None nếu đã có."""
    return (await session.execute(
        pg_insert(UnlockGrant)
        .values(
            email=email.strip().lower(),
            dimension=dimension,
            value=value,
            source=source,
            lead_id=lead_id,
        )
        .on_conflict_do_nothing(
            index_elements=["email", "dimension", "value"]
        )
        .returning(UnlockGrant.id)
    )).scalar_one_or_none()


async def delete_by_email(session: AsyncSession, email: str) -> int:
    result = await session.execute(
        delete(UnlockGrant).where(UnlockGrant.email == email)
    )
    return result.rowcount
