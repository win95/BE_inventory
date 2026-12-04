"""Repository — account_activation_tokens.

Câu SQL gốc (accounts_service.py:266-267, 282-283, 305-306;
routers/me.py:836):
- create: `INSERT INTO account_activation_tokens (email,
  keycloak_sub, token_hash, expires_at) VALUES (?, ?, ?, ?)` — chỉ
  lưu SHA-256 hash, không lưu token gốc.
- get_by_token_hash: `SELECT * FROM account_activation_tokens WHERE
  token_hash = ?`.
- mark_used: `UPDATE account_activation_tokens SET used_at = ?
  WHERE id = ?` (single-use).
- delete_by_email_or_sub: `DELETE FROM account_activation_tokens
  WHERE email = ? OR keycloak_sub = ?` (me.py:836, DELETE).
"""

from __future__ import annotations

import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AccountActivationToken
from ._common import get_dict


async def create(
    session: AsyncSession,
    email: str,
    keycloak_sub: str | None,
    token_hash: str,
    expires_at: datetime.datetime,
) -> int:
    obj = AccountActivationToken(
        email=email.strip().lower(),
        keycloak_sub=keycloak_sub,
        token_hash=token_hash,
        expires_at=expires_at,
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def get_by_token_hash(session: AsyncSession, token_hash: str) -> dict | None:
    return await get_dict(
        session,
        select(AccountActivationToken).where(
            AccountActivationToken.token_hash == token_hash
        ),
    )


async def mark_used(
    session: AsyncSession, token_id: int, used_at: datetime.datetime
) -> int:
    result = await session.execute(
        update(AccountActivationToken)
        .where(AccountActivationToken.id == token_id)
        .values(used_at=used_at)
    )
    return result.rowcount


async def delete_by_email_or_sub(
    session: AsyncSession, email: str, keycloak_sub: str
) -> int:
    result = await session.execute(
        delete(AccountActivationToken).where(
            (AccountActivationToken.email == email)
            | (AccountActivationToken.keycloak_sub == keycloak_sub)
        )
    )
    return result.rowcount
