"""MCP server /mcp — auth middleware (ASGI dispatcher).

Middleware ASGI quanh app ``/mcp``: check ``Authorization: Bearer <key>``
TRƯỚC khi MCP app nhận request; sai → 401 JSON, không vào session.
Chỉ chấp nhận ``type=mcp`` (JWT user/lead → 401 — token user rò rỉ
không mở được /mcp). Role đã xác thực chọn server (user/root) ở
dispatcher (``app/mcp_server/__init__.py``).
"""

from __future__ import annotations

from .. import db
from ..services import mcp_keys as mcp_keys_svc
from ..services.mcp_keys import McpApiKey, McpKeyError


async def authenticate_bearer(authorization: str) -> McpApiKey:
    """``Authorization: Bearer <key>`` -> row khóa còn hiệu lực.

    Sai định dạng / sai chữ ký / sai type / không có row / đã revoke
    đều raise ``McpKeyError`` (dispatcher map thành 401).
    """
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
