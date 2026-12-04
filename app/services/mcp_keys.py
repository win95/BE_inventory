"""Khóa JWT cho MCP server /mcp (2026-12-04).

- Ký HS256 bằng ``config.JWT_SECRET`` (cùng secret với JWT user/lead).
- Claims: ``{type: "mcp", jti: <key_id uuid>, role: "user"|"root",
  iat: <epoch>}`` — KHÔNG có ``exp``: khóa sống dài theo semantics API
  key; thu hồi bằng ``revoked_at`` là công tắc duy nhất (chờ tran chốt
  hạn khóa, plan §6 BLOCK-3).
- Chỉ lưu ``key_id`` (jti) trong DB, KHÔNG lưu plaintext key. Key trả về
  1 lần duy nhất lúc generate.
- Verify (mỗi request): check chữ ký → row ``mcp_api_keys`` tồn tại theo
  ``key_id`` → ``revoked_at IS NULL``. Không cache trạng thái revoke
  (request MCP thưa, check DB trực tiếp là rẻ nhất và luôn đúng).
- JWT user/lead (``type=user|lead``) KHÔNG phải khóa MCP — verify ở đây
  từ chối ngay (middleware /mcp chỉ chấp nhận ``type=mcp``).
"""

from __future__ import annotations

import datetime
import time
import uuid

import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core import config
from ..core.constants import JWT_ALGORITHM
from ..models.mcp import McpApiKey

MCP_ROLES = ("user", "root")


class McpKeyError(ValueError):
    """Khóa MCP không hợp lệ / đã thu hồi — caller map thành 401."""


def _now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


async def mint_key(
    session: AsyncSession, name: str, role: str
) -> tuple[McpApiKey, str]:
    """Tạo khóa mới: ghi row (chỉ key_id) + trả (row, JWT plaintext).

    JWT chỉ trả 1 lần này — caller (admin API) trả cho admin rồi quên;
    DB không giữ bản plaintext nào để đối soát lại.
    """
    if role not in MCP_ROLES:
        raise ValueError(f"role chỉ nhận {MCP_ROLES}.")
    key_id = str(uuid.uuid4())
    token = jwt.encode(
        {
            "type": "mcp",
            "jti": key_id,
            "role": role,
            "iat": int(time.time()),
        },
        config.JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    row = McpApiKey(name=name, role=role, key_id=key_id)
    session.add(row)
    await session.flush()
    return row, token


async def verify_key(session: AsyncSession, token: str) -> McpApiKey:
    """Bearer JWT -> row khóa còn hiệu lực; sai thì raise McpKeyError."""
    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except Exception as exc:
        raise McpKeyError(f"Khóa MCP không hợp lệ: {exc}") from exc
    if payload.get("type") != "mcp":
        raise McpKeyError("Token này không phải khóa MCP (type != mcp).")
    key_id = payload.get("jti")
    if not key_id:
        raise McpKeyError("Khóa MCP thiếu jti.")
    row = await session.scalar(
        select(McpApiKey).where(McpApiKey.key_id == key_id)
    )
    if row is None:
        raise McpKeyError("Khóa MCP không tồn tại.")
    if row.revoked_at is not None:
        raise McpKeyError("Khóa MCP đã thu hồi.")
    return row


async def revoke_key(session: AsyncSession, key_uuid: uuid.UUID) -> bool:
    """Set ``revoked_at = now()`` (soft revoke). Trả False khi id không có.

    Idempotent: khóa đã revoke rồi thì vẫn True (không lỗi).
    """
    row = await session.scalar(
        select(McpApiKey).where(McpApiKey.id == key_uuid)
    )
    if row is None:
        return False
    if row.revoked_at is None:
        row.revoked_at = _now_utc()
        await session.flush()
    return True


async def list_keys(session: AsyncSession) -> list[McpApiKey]:
    """Mọi khóa (metadata) — mới nhất trước; KHÔNG bao giờ trả key."""
    rows = await session.scalars(
        select(McpApiKey).order_by(McpApiKey.created_at.desc())
    )
    return list(rows.all())


def public_meta(row: McpApiKey) -> dict:
    """Metadata trả cho admin — KHÔNG chứa key (key chỉ hiện lúc mint)."""
    return {
        "id": str(row.id),
        "name": row.name,
        "role": row.role,
        "key_id": row.key_id,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
