"""Khóa JWT cho MCP server /mcp (2026-12-04).

- Ký HS256 bằng ``config.JWT_SECRET`` (cùng secret với JWT user/lead).
- Claims: ``{type: "mcp", jti: <key_id uuid>, role: "user"|"root",
  iat: <epoch>, exp: <epoch>}`` — ``exp`` theo hạn sống lúc tạo
  (BLOCK-3, tran chốt 2026-12-04): mặc định 365 ngày; admin có thể chỉ
  định ``expires_at`` (ISO) hoặc ``ttl_days``. Khóa tạo TRƯỚC khi có
  expiry có ``expires_at`` NULL + JWT không ``exp`` (không hạn) — vẫn
  dùng được, không bắt backfill (xem plan §6 BLOCK-3).
- Chỉ lưu ``key_id`` (jti) trong DB, KHÔNG lưu plaintext key. Key trả về
  1 lần duy nhất lúc generate.
- Verify (mỗi request): check chữ ký → ``exp`` (PyJWT tự từ chối token
  hết hạn) → row ``mcp_api_keys`` tồn tại theo ``key_id`` → ``revoked_at
  IS NULL`` → ``expires_at`` của row chưa qua (phòng vệ kép: token và
  row mang cùng 1 hạn, check cả 2). Không cache trạng thái revoke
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

# Hạn sống mặc định lúc tạo khóa (BLOCK-3): 365 ngày.
DEFAULT_KEY_TTL_DAYS = 365


class McpKeyError(ValueError):
    """Khóa MCP không hợp lệ / đã thu hồi / đã hết hạn — caller map thành 401."""


def _now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _resolve_expires_at(
    expires_at: datetime.datetime | None, ttl_days: int | None
) -> datetime.datetime:
    """Hạn sống lúc tạo: 1 trong 2 cách, không cả 2, không bỏ trống.

    - ``expires_at`` (ISO, naive hiểu là UTC) phải ở tương lai.
    - ``ttl_days`` (số nguyên > 0) → now + ttl_days.
    - Không chỉ định → mặc định ``DEFAULT_KEY_TTL_DAYS`` (365 ngày).
    """
    if expires_at is not None and ttl_days is not None:
        raise ValueError("Chỉ nhận 1 trong expires_at / ttl_days.")
    now = _now_utc()
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=datetime.UTC)
        if expires_at <= now:
            raise ValueError("expires_at phải ở tương lai.")
        return expires_at
    if ttl_days is not None:
        if not isinstance(ttl_days, int) or isinstance(ttl_days, bool):
            raise ValueError("ttl_days phải là số nguyên.")
        if ttl_days <= 0:
            raise ValueError("ttl_days phải > 0.")
        return now + datetime.timedelta(days=ttl_days)
    return now + datetime.timedelta(days=DEFAULT_KEY_TTL_DAYS)


async def mint_key(
    session: AsyncSession,
    name: str,
    role: str,
    expires_at: datetime.datetime | None = None,
    ttl_days: int | None = None,
) -> tuple[McpApiKey, str]:
    """Tạo khóa mới: ghi row (chỉ key_id + expires_at) + trả (row, JWT).

    JWT chỉ trả 1 lần này — caller (admin API) trả cho admin rồi quên;
    DB không giữ bản plaintext nào để đối soát lại. JWT mang ``exp``
    bằng ``expires_at`` của row (cùng 1 hạn, verify check cả 2).
    """
    if role not in MCP_ROLES:
        raise ValueError(f"role chỉ nhận {MCP_ROLES}.")
    resolved = _resolve_expires_at(expires_at, ttl_days)
    key_id = str(uuid.uuid4())
    token = jwt.encode(
        {
            "type": "mcp",
            "jti": key_id,
            "role": role,
            "iat": int(time.time()),
            "exp": int(resolved.timestamp()),
        },
        config.JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    row = McpApiKey(name=name, role=role, key_id=key_id, expires_at=resolved)
    session.add(row)
    await session.flush()
    return row, token


async def verify_key(session: AsyncSession, token: str) -> McpApiKey:
    """Bearer JWT -> row khóa còn hiệu lực; sai thì raise McpKeyError."""
    try:
        # PyJWT tự verify `exp` khi claim có mặt (hết hạn ->
        # ExpiredSignatureError) — khóa mới luôn có exp; khóa cũ (trước
        # BLOCK-3) không có exp thì qua bước này, check row bên dưới.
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
    # Phòng vệ kép: hạn của row (khóa cũ NULL = không hạn, vẫn qua).
    if row.expires_at is not None and row.expires_at <= _now_utc():
        raise McpKeyError("Khóa MCP đã hết hạn.")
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
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
