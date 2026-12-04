"""MCP server `/mcp` — dispatcher 2 server theo role (plan §1).

- Transport: Streamable HTTP, chế độ **stateless** (không cần session
  affinity, chạy sau mọi LB/ingress) + ``json_response=True`` (trả JSON
  thay vì SSE — tool của BE không push message server → client).
- 2 ``MCPServer`` (user/root), mỗi server có registry tool riêng — chỉ
  dùng API công khai của SDK, không override nội bộ ``list_tools``.
  Auth theo từng request nên session user/root tách bạch tự nhiên.
- Mount: ``app.mount("/mcp", mcp_app)`` trong ``app/main.py``. Mount
  strip prefix nên app con thấy path ``"/"`` — vì vậy
  ``streamable_http_path="/"`` ở cả 2 server.
- Lifecycle QUAN TRỌNG (mcp SDK v2.3.0): ``StreamableHTTPSessionManager``
  chỉ chạy khi ``session_manager.run()`` được enter — lifespan của app
  con KHÔNG tự chạy khi mount dưới FastAPI (Starlette Router.lifespan
  chỉ chạy lifespan của app ngoài). ``app/main.py`` enter cả 2 manager
  trong lifespan của FastAPI; không có bước này mọi request /mcp đều
  lỗi "Task group is not initialized".
- ``host="0.0.0.0"``: tắt DNS-rebinding protection tự bật cho localhost
  (SDK chỉ bật khi host là 127.0.0.1/localhost/::1) — /mcp chạy sau
  ingress với Host công khai, check đó sẽ chặn mọi Host khác localhost.
"""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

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
        app = root_app if key.role == "root" else user_app
        await app(scope, receive, send)


mcp_app = McpDispatcher()

__all__ = ["mcp_app", "root_server", "user_server"]
