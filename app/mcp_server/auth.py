"""MCP server /mcp — auth middleware (ASGI dispatcher)."""

from __future__ import annotations

from .. import db
from ..services import mcp_keys as mcp_keys_svc
from ..services.mcp_keys import McpApiKey, McpKeyError


async def authenticate_bearer(authorization: str) -> McpApiKey:
    """``Authorization: Bearer <key>`` -> row khóa còn hiệu lực."""
    if not authorization.startswith("Bearer "):
        raise McpKeyError("Thiếu Authorization: Bearer <khóa MCP>.")
    token = authorization[7:].strip()
    if not token:
        raise McpKeyError("Thiếu Authorization: Bearer <khóa MCP>.")
    session = db.connect()
    try:
        return await mcp_keys_svc.verify_key(session, token)
    finally:
        await session.close()


def header_value(scope: dict, name: bytes) -> str:
    """Đọc 1 header từ ASGI scope (không phân biệt hoa/thường)."""
    for raw_name, raw_value in scope.get("headers", []):
        if raw_name.lower() == name:
            return raw_value.decode("latin-1")
    return ""
