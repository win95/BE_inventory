"""Nhận webhook publish từ Strapi (Plan §7.3).

Strapi bắn sự kiện khi editor publish/unpublish/update nội dung. Backend
ghi nhận sự kiện rồi đẩy ngay một sự kiện `content-updated` qua SSE để
Frontend fetch lại nội dung từ Strapi. Webhook chỉ mang tín hiệu — Strapi
vẫn là nguồn sự thật cho nội dung, backend không lưu copy nội dung.
"""

import hmac
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..core import config
from ..dependencies.auth import get_session
from ..repositories import webhook_events as webhook_events_repo
from ..revalidate import revalidate_frontend, tag_for_model
from ..schemas import StrapiWebhookPayload

router = APIRouter()


@router.post("/api/webhooks/strapi")
async def strapi_webhook(request: Request, session: AsyncSession = Depends(get_session)):
    raw = await request.body()
    # Strapi chỉ gửi được header tĩnh (không ký HMAC theo body), nên xác thực
    # bằng `Authorization: Bearer <STRAPI_WEBHOOK_SECRET>` — cms/src/index.ts
    # gắn header này khi đăng ký webhook 'awing-backend'.
    # Production (APP_ENV=production) thiếu secret thì FAIL-CLOSED: không
    # mở webhook cho ai cũng gọi được (local vẫn chấp nhận như cũ).
    if not config.STRAPI_WEBHOOK_SECRET and config.APP_ENV.lower() == "production":
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "WEBHOOK_NOT_CONFIGURED", "message": "Webhook chưa cấu hình secret."}},
        )
    if config.STRAPI_WEBHOOK_SECRET:
        expected = f"Bearer {config.STRAPI_WEBHOOK_SECRET}"
        provided = request.headers.get("authorization", "")
        if not hmac.compare_digest(provided.encode(), expected.encode()):
            return JSONResponse(
                status_code=401,
                content={"error": {"code": "WEBHOOK_UNAUTHORIZED", "message": "Xác thực webhook không hợp lệ."}},
            )
    try:
        payload = StrapiWebhookPayload(**json.loads(raw or b"{}"))
    except Exception:  # noqa: BLE001 - payload sai định dạng thì báo rõ
        return JSONResponse(
            status_code=400,
            content={"error": {"code": "WEBHOOK_BAD_PAYLOAD", "message": "Payload webhook không đúng định dạng."}},
        )
    await webhook_events_repo.insert(
        session,
        payload.event,
        payload.model,
        raw.decode("utf-8", "replace"),
    )
    # Commit ở đây là có chủ đích (ngoại lệ D-3): không service nào
    # commit sau đó (repo không commit; revalidate chỉ gọi FE) — ghi
    # webhook_events phải persist trước khi revalidate.
    await session.commit()
    # BE 8: xóa tag cache của Frontend để nội dung mới hiện ngay (không đợi ISR).
    tag = tag_for_model(payload.model)
    if tag:
        await revalidate_frontend(tag)
    return {"ok": True}
