"""Dependency kiểm tra service-key admin (dùng chung cho các API admin).

Tách từ routers/mcp_keys.py::_check_admin_key (2026-12-10, thiết kế lại
sync không script): cùng 1 key ``X-MCP-Admin-Key`` cho mọi endpoint
admin. Thiếu env -> 503 (fail-closed); sai key -> 401.
"""

from __future__ import annotations

import hmac

from fastapi import Request
from fastapi.responses import JSONResponse

from ..core import config
from ..core.errors import error_response


def check_admin_key(request: Request) -> JSONResponse | None:
    """Service-key admin: thiếu env -> 503; sai key -> 401; đúng -> None."""
    if not config.MCP_ADMIN_KEY:
        return error_response(
            503,
            "MCP_ADMIN_NOT_CONFIGURED",
            "MCP_ADMIN_KEY chưa cấu hình — admin khóa MCP chưa bật.",
        )
    provided = request.headers.get("X-MCP-Admin-Key", "")
    if not hmac.compare_digest(provided, config.MCP_ADMIN_KEY):
        return error_response(
            401, "INVALID_ADMIN_KEY", "X-MCP-Admin-Key không đúng."
        )
    return None
