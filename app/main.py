"""AWING backend — FastAPI + SQLite (Plan §6).

Chạy trên host, ngoài Docker Compose, bằng Uvicorn:
    uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

Định dạng lỗi thống nhất cho mọi endpoint (Plan §6):
    {"error": {"code": "...", "message": "..."}}
OpenAPI tự sinh tại /docs (schema Pydantic là nguồn sự thật cho kiểu dữ liệu).
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config, crm, db
from .data_api import exports as data_exports
from .data_api import router as data_api_router
from .data_api.etl import etl_scheduler
from .realtime import broadcaster
from .routers import accounts, activation, auth, auth_keycloak, leads, me, registrations, search, stats, suggest, webhooks

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("awing.backend")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    if not config.STRAPI_WEBHOOK_SECRET:
        logger.warning(
            "STRAPI_WEBHOOK_SECRET trống — webhook Strapi chấp nhận mọi POST "
            "không có Authorization Bearer (chỉ dùng khi thử local)."
        )
    broadcaster.start()
    crm.crm_worker.start()
    etl_scheduler.start()
    data_exports.export_worker.start()
    logger.info("AWING backend ready — SQLite: %s", config.DATABASE_PATH)
    yield
    await broadcaster.stop()
    await crm.crm_worker.stop()
    await etl_scheduler.stop()
    await data_exports.export_worker.stop()


app = FastAPI(title="AWING Backend", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.FRONTEND_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["*"],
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
def health():
    return {"status": "ok", "service": "awing-backend"}


app.include_router(stats.router)
app.include_router(suggest.router)
app.include_router(leads.router)
app.include_router(registrations.router)
app.include_router(search.router)
app.include_router(auth.router)
app.include_router(auth_keycloak.router)
app.include_router(accounts.router)
app.include_router(activation.router)
app.include_router(me.router)
app.include_router(webhooks.router)
app.include_router(data_api_router.router)
