"""Admin API cho đồng bộ dữ liệu (GET status/runs, POST trigger).

Thiết kế lại sync không script (2026-12-10): mọi lần sync đi qua worker
trong pod BE hoặc API này; không còn CLI ``python -m app.sync_*``.
Auth dùng lại pattern MCP admin: header ``X-MCP-Admin-Key`` so với
``MCP_ADMIN_KEY`` (thiếu env -> 503, sai key -> 401); trigger rate limit
theo ``MCP_ADMIN_RATE_LIMIT_PER_MINUTE`` (mặc định 10/phút).

Trigger trả 202 ngay, chạy nền (1 lần sync dài: ACM 3 ngày vài phút,
backfill 730 ngày, culture 5–10 phút, transport ~1 phút) — client poll
GET /v1/admin/sync/status để biết kết quả. 409 khi worker đang chạy 1
lần sync cùng loại (cờ in-memory, đáng tin vì BE chỉ 1 replica;
advisory lock vẫn là rào chắn cuối — lần chạy nền bị chặn lock sẽ trả
``skipped``, client poll status sẽ thấy không có dòng chạy mới).
"""

from __future__ import annotations

import datetime
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core import config
from ..core.errors import error_response
from ..dependencies.admin_key import check_admin_key
from ..dependencies.auth import get_session
from ..dependencies.rate_limit import check_rate_limit
from ..models import AcmSyncRun, CultureSyncRun, TransportSyncRun
from ..services import acm_sync as acm_sync_mod
from ..services import culture_sync as culture_sync_mod
from ..services import transport_sync as transport_sync_mod

router = APIRouter()


class AcmRunRequest(BaseModel):
    """Body trigger ACM sync: mặc định theo env; days=730 cho backfill."""

    days: int | None = Field(default=None, gt=0)
    windows: list[Annotated[int, Field(gt=0)]] | None = None


class CultureRunRequest(BaseModel):
    """Body rỗng (culture run_sync_once không nhận tham số)."""


class TransportRunRequest(BaseModel):
    """Body rỗng (transport run_sync_once không nhận tham số)."""


def _iso(value: datetime.datetime | None) -> str | None:
    """Datetime -> ISO 8601 (None khi chưa có)."""
    if value is None:
        return None
    return value.isoformat()


def _next_run_at(
    worker_next: datetime.datetime | None,
    last_finished: datetime.datetime | None,
    interval_seconds: int,
) -> str | None:
    """Lần chạy theo lịch kế tiếp (ước tính): worker đã tính thì dùng nó, else finished_at + interval."""
    if worker_next is not None:
        return _iso(worker_next)
    if last_finished is None:
        return None
    finished = (
        last_finished
        if last_finished.tzinfo is not None
        else last_finished.replace(tzinfo=datetime.UTC)
    )
    return _iso(finished + datetime.timedelta(seconds=interval_seconds))


def _acm_run_out(row: AcmSyncRun) -> dict:
    """1 dòng acm_sync_runs -> JSON (cột nào cũng có từ schema)."""
    return {
        "id": row.id,
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
        "status": row.status,
        "functions_called": row.functions_called,
        "rows_written": row.rows_written,
        "error": row.error,
    }


def _grouped_run_out(row) -> dict:
    """1 dòng culture/transport_sync_runs -> JSON (detail JSON -> dict, hỏng thì để nguyên chuỗi)."""
    detail = None
    if row.detail:
        try:
            detail = json.loads(row.detail)
        except (TypeError, ValueError):
            detail = row.detail
    return {
        "id": row.id,
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
        "status": row.status,
        "groups_fetched": row.groups_fetched,
        "rows_written": row.rows_written,
        "unmapped_province": row.unmapped_province,
        "detail": detail,
        "error": row.error,
    }


async def _latest_run(session: AsyncSession, model):
    """Dòng *_sync_runs mới nhất (None khi chưa chạy lần nào)."""
    row = (
        await session.execute(select(model).order_by(desc(model.id)).limit(1))
    ).scalar_one_or_none()
    return row


@router.get("/v1/admin/sync/status")
async def sync_status(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    if (err := check_admin_key(request)) is not None:
        return err
    acm_row = await _latest_run(session, AcmSyncRun)
    culture_row = await _latest_run(session, CultureSyncRun)
    transport_row = await _latest_run(session, TransportSyncRun)
    acm_worker = acm_sync_mod.acm_sync_worker
    culture_worker = culture_sync_mod.culture_sync_worker
    transport_worker = transport_sync_mod.transport_sync_worker
    return {
        "acm": {
            "last_run": _acm_run_out(acm_row) if acm_row is not None else None,
            "worker_running": acm_worker.is_running,
            "next_run_at": _next_run_at(
                acm_worker.next_run_at,
                acm_row.finished_at if acm_row is not None else None,
                config.ACM_SYNC_INTERVAL_SECONDS,
            ),
        },
        "culture": {
            "last_run": _grouped_run_out(culture_row)
            if culture_row is not None
            else None,
            "worker_running": culture_worker.is_running,
            "next_run_at": _next_run_at(
                culture_worker.next_run_at,
                culture_row.finished_at if culture_row is not None else None,
                config.CULTURE_SYNC_INTERVAL_SECONDS,
            ),
        },
        "transport": {
            "last_run": _grouped_run_out(transport_row)
            if transport_row is not None
            else None,
            "worker_running": transport_worker.is_running,
            "next_run_at": _next_run_at(
                transport_worker.next_run_at,
                transport_row.finished_at if transport_row is not None else None,
                config.TRANSPORT_SYNC_INTERVAL_SECONDS,
            ),
        },
    }


@router.get("/v1/admin/sync/runs")
async def list_sync_runs(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    sync: str = Query("acm", pattern="^(acm|culture|transport)$"),
    limit: int = Query(20, ge=1, le=100),
):
    if (err := check_admin_key(request)) is not None:
        return err
    if sync == "acm":
        rows = (
            await session.execute(
                select(AcmSyncRun).order_by(desc(AcmSyncRun.id)).limit(limit)
            )
        ).scalars().all()
        return {"sync": "acm", "runs": [_acm_run_out(r) for r in rows]}
    model = CultureSyncRun if sync == "culture" else TransportSyncRun
    rows = (
        await session.execute(
            select(model).order_by(desc(model.id)).limit(limit)
        )
    ).scalars().all()
    return {"sync": sync, "runs": [_grouped_run_out(r) for r in rows]}


@router.post("/v1/admin/sync/acm/run", status_code=202)
async def trigger_acm_sync(
    request: Request,
    body: AcmRunRequest | None = None,
):
    if (err := check_admin_key(request)) is not None:
        return err
    if (
        err := await check_rate_limit(
            "admin-sync-acm",
            config.MCP_ADMIN_RATE_LIMIT_PER_MINUTE,
            message="Kích hoạt sync ACM quá nhanh, thử lại sau 1 phút.",
        )
    ) is not None:
        return err
    days = body.days if body is not None else None
    windows = tuple(body.windows) if body is not None and body.windows else None
    if not acm_sync_mod.acm_sync_worker.run_now(days=days, windows=windows):
        return error_response(
            409, "SYNC_ALREADY_RUNNING", "ACM sync đang chạy — thử lại sau."
        )
    return JSONResponse(
        status_code=202,
        content={
            "status": "accepted",
            "sync": "acm",
            "days": days,
            "windows": list(windows) if windows is not None else None,
        },
    )


@router.post("/v1/admin/sync/culture/run", status_code=202)
async def trigger_culture_sync(
    request: Request,
    body: CultureRunRequest | None = None,
):
    if (err := check_admin_key(request)) is not None:
        return err
    if (
        err := await check_rate_limit(
            "admin-sync-culture",
            config.MCP_ADMIN_RATE_LIMIT_PER_MINUTE,
            message="Kích hoạt sync culture quá nhanh, thử lại sau 1 phút.",
        )
    ) is not None:
        return err
    if not culture_sync_mod.culture_sync_worker.run_now():
        return error_response(
            409, "SYNC_ALREADY_RUNNING", "Culture sync đang chạy — thử lại sau."
        )
    return JSONResponse(
        status_code=202, content={"status": "accepted", "sync": "culture"}
    )


@router.post("/v1/admin/sync/transport/run", status_code=202)
async def trigger_transport_sync(
    request: Request,
    body: TransportRunRequest | None = None,
):
    if (err := check_admin_key(request)) is not None:
        return err
    if (
        err := await check_rate_limit(
            "admin-sync-transport",
            config.MCP_ADMIN_RATE_LIMIT_PER_MINUTE,
            message="Kích hoạt sync transport quá nhanh, thử lại sau 1 phút.",
        )
    ) is not None:
        return err
    if not transport_sync_mod.transport_sync_worker.run_now():
        return error_response(
            409, "SYNC_ALREADY_RUNNING", "Transport sync đang chạy — thử lại sau."
        )
    return JSONResponse(
        status_code=202, content={"status": "accepted", "sync": "transport"}
    )
