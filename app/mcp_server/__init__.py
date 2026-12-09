"""MCP server `/mcp` — dispatcher 2 server theo role (plan §1)."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from ..core import config
from ..rate_limit import limited
from ..services.mcp_keys import McpKeyError
from .auth import authenticate_bearer, header_value
from .tools_root import register_root_tools
from .tools_user import register_user_tools

user_server = MCPServer(name="awing-user")
root_server = MCPServer(name="awing-root")

register_user_tools(user_server)
register_root_tools(root_server)

_MCP_APP_KWARGS = {
    "streamable_http_path": "/",
    "json_response": True,
    "stateless_http": True,
    "host": "0.0.0.0",
}

user_app = user_server.streamable_http_app(**_MCP_APP_KWARGS)
root_app = root_server.streamable_http_app(**_MCP_APP_KWARGS)


async def _send_json(send, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class McpDispatcher:
    """ASGI app cho /mcp: auth Bearer trước, rồi chọn server theo role."""

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        try:
            key = await authenticate_bearer(
                header_value(scope, b"authorization")
            )
        except McpKeyError as exc:
            await _send_json(
                send,
                401,
                {"error": {"code": "INVALID_MCP_KEY", "message": str(exc)}},
            )
            return
        # BLOCK-5: 60 request/phút/key (xem docstring module). Đếm sau
        # auth — request 401 không đốt quota; key nào hết quota không
        # ảnh hưởng key khác (mỗi key 1 bucket riêng theo key_id).
        if await limited(f"mcp:{key.key_id}", config.MCP_RATE_LIMIT_PER_MINUTE, 60):
            await _send_json(
                send,
                429,
                {
                    "error": {
                        "code": "RATE_LIMITED",
                        "message": "Gọi /mcp quá nhanh, thử lại sau 1 phút.",
                    }
                },
            )
            return
        app = root_app if key.role == "root" else user_app
        await app(scope, receive, send)


mcp_app = McpDispatcher()

__all__ = ["mcp_app", "root_server", "user_server"]
