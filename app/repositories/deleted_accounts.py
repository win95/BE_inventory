"""Repository — deleted_accounts (tombstone xoá tài khoản, NĐ 13).

Gom D2 + D3 (một hàm mỗi chiều tra, thay 2 cặp hàm trùng nhau):
- is_email_deleted: `SELECT 1 FROM deleted_accounts WHERE email = ?`
  (accounts_service.py:67-75, data_api/tiers.py:89-98).
- is_sub_deleted: `SELECT 1 FROM deleted_accounts WHERE keycloak_sub
  = ?` (accounts_service.py:77-87, data_api/tiers.py:100-108,
  routers/me.py:78-79, 790-791).
- insert_tombstone: `INSERT OR IGNORE INTO deleted_accounts
  (keycloak_sub, email) VALUES (?, ?)` (me.py:818) — hiệu lực sau
  compat là ON CONFLICT (keycloak_sub) DO NOTHING; repo dùng
  on_conflict_do_nothing() và trả None khi tombstone đã có.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import DeletedAccount


async def is_email_deleted(session: AsyncSession, email: str) -> bool:
    return (
        (await session.execute(
            select(DeletedAccount.keycloak_sub).where(
                DeletedAccount.email == (email or "").strip().lower()
            )
        )).first()
        is not None
    )


async def is_sub_deleted(session: AsyncSession, keycloak_sub: str) -> bool:
    if not keycloak_sub:
        return False
    return (
        (await session.execute(
            select(DeletedAccount.keycloak_sub).where(
                DeletedAccount.keycloak_sub == keycloak_sub
            )
        )).first()
        is not None
    )


async def insert_tombstone(
    session: AsyncSession, keycloak_sub: str, email: str
) -> str | None:
    """Ghi tombstone; trả keycloak_sub khi chèn mới, None khi đã có."""
    return (await session.execute(
        pg_insert(DeletedAccount)
        .values(keycloak_sub=keycloak_sub, email=email.strip().lower())
        .on_conflict_do_nothing(index_elements=["keycloak_sub"])
        .returning(DeletedAccount.keycloak_sub)
    )).scalar_one_or_none()
