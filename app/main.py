"""AWING backend — FastAPI + Postgres (schema awing)."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import crm, db
from .core import config
from .core.constants import CORS_ALLOW_HEADERS, CORS_ALLOW_METHODS
from .core.errors import register_exception_handlers
from .data_api import exports as data_exports
from .data_api import router as data_api_router
from .mcp_server import mcp_app, root_server, user_server
from .routers import (
    accounts,
    activation,
    admin_sync,
    auth_keycloak,
    leads,
    mcp_keys,
    me,
    registrations,
    search,
    webhooks,
)
from .services import acm_sync as acm_sync_mod
from .services import culture_sync as culture_sync_mod
from .services import transport_sync as transport_sync_mod

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("awing.backend")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # MCP /mcp: session manager của SDK chỉ chạy khi run() được enter
    # (lifespan app con không tự chạy khi mount — xem app/mcp_server).
    # Đặt ngoài cùng: manager start trước worker, stop sau worker.
    async with user_server.session_manager.run(), root_server.session_manager.run():
        await db.init_db()
        if not config.STRAPI_WEBHOOK_SECRET:
            logger.warning(
                "STRAPI_WEBHOOK_SECRET trống — webhook Strapi chấp nhận mọi POST "
                "không có Authorization Bearer (chỉ dùng khi thử local)."
            )
        crm.crm_worker.start()
        data_exports.export_worker.start()
        acm_sync_mod.acm_sync_worker.start()
        culture_sync_mod.culture_sync_worker.start()
        transport_sync_mod.transport_sync_worker.start()
        logger.info("AWING backend ready — Postgres (DATA_API read-only)")
        yield
        await crm.crm_worker.stop()
        await data_exports.export_worker.stop()
        await acm_sync_mod.acm_sync_worker.stop()
        await culture_sync_mod.culture_sync_worker.stop()
        await transport_sync_mod.transport_sync_worker.stop()


app = FastAPI(title="AWING Backend", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.FRONTEND_ORIGINS,
    allow_credentials=True,
    allow_methods=CORS_ALLOW_METHODS,
    allow_headers=CORS_ALLOW_HEADERS,
    # Chrome gửi preflight kèm Access-Control-Request-Private-Network khi
    # trang ở 127.0.0.1 gọi API ở cổng khác — Starlette trả 400 nếu không
    # bật cờ này (phát hiện 23/11/2026: OPTIONS /api/leads 400 làm form
    # lead không gửi được từ trình duyệt, dù curl vẫn 200). Chỉ ảnh hưởng
    # preflight mạng nội bộ; allow_origins vẫn giới hạn như cũ.
    allow_private_network=True,
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "INTERNAL_ERROR", "message": "Lỗi hệ thống, thử lại sau."}},
    )


@app.get("/")
async def health():
    return {"status": "ok", "service": "awing-backend"}


app.include_router(leads.router)
app.include_router(registrations.router)
app.include_router(search.router)
app.include_router(auth_keycloak.router)
app.include_router(accounts.router)
app.include_router(activation.router)
app.include_router(me.router)
app.include_router(webhooks.router)
app.include_router(data_api_router.router)
app.include_router(mcp_keys.router)
app.include_router(admin_sync.router)
# MCP server (Streamable HTTP, stateless, auth Bearer khóa JWT riêng) —
# mount, không phải router FastAPI nên /mcp không vào OpenAPI.
app.mount("/mcp", mcp_app)
# Handlers tập trung (core/errors.py): RequestValidationError → 422,
# ParamValidationError → 400. Handler Exception → 500 ở trên.
register_exception_handlers(app)
