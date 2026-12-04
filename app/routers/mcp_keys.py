"""Admin API cho khóa MCP (POST/GET/DELETE /v1/admin/mcp-keys).

Auth TẠM (plan §6 BLOCK-1 — chờ tran chốt cơ chế admin lâu dài):
service-key env riêng ``MCP_ADMIN_KEY``, header ``X-MCP-Admin-Key``,
so sánh ``hmac.compare_digest``. KHÔNG bịa role Keycloak mới.
Để trống ``MCP_ADMIN_KEY`` thì mọi endpoint trả 503 (fail-closed).
Key JWT chỉ trả 1 lần duy nhất lúc generate (POST 201); GET list chỉ
trả metadata, không bao giờ trả key.
"""

from __future__ import annotations

import hmac
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..core import config
from ..core.errors import error_response
from ..dependencies.auth import get_session
from ..dependencies.rate_limit import check_rate_limit
from ..services import mcp_keys as mcp_keys_svc

router = APIRouter()


class CreateMcpKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    role: str = Field(pattern="^(user|root)$")


def _check_admin_key(request: Request) -> JSONResponse | None:
    """Service-key admin: thiếu env -> 503; sai key -> 401."""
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


@router.post("/v1/admin/mcp-keys", status_code=201)
async def create_mcp_key(
    request: Request,
    body: CreateMcpKeyRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    if (err := _check_admin_key(request)) is not None:
        return err
    if (
        err := await check_rate_limit(
            "mcp-admin-create",
            config.MCP_ADMIN_RATE_LIMIT_PER_MINUTE,
            message="Tạo khóa MCP quá nhanh, thử lại sau 1 phút.",
        )
    ) is not None:
        return err
    row, token = await mcp_keys_svc.mint_key(session, body.name, body.role)
    await session.commit()
    out = mcp_keys_svc.public_meta(row)
    out["key"] = token
    return JSONResponse(status_code=201, content=out)


@router.get("/v1/admin/mcp-keys")
async def list_mcp_keys(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    if (err := _check_admin_key(request)) is not None:
        return err
    rows = await mcp_keys_svc.list_keys(session)
    return {"keys": [mcp_keys_svc.public_meta(r) for r in rows]}


@router.delete("/v1/admin/mcp-keys/{key_id}", status_code=204)
async def delete_mcp_key(
    request: Request,
    key_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    if (err := _check_admin_key(request)) is not None:
        return err
    try:
        parsed = uuid.UUID(key_id)
    except ValueError:
        return error_response(400, "INVALID_PARAM", "id khóa phải là UUID.")
    if not await mcp_keys_svc.revoke_key(session, parsed):
        return error_response(404, "NOT_FOUND", "Khóa MCP không tồn tại.")
    await session.commit()
    return Response(status_code=204)
