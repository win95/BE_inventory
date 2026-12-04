"""Lịch sử truy cập — GET /v1/me/history (tách từ routers/me.py)."""

import json

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ... import db
from ...dependencies.auth import require_account
from ...repositories import access_log as access_log_repo
from ._common import _page

router = APIRouter()


@router.get("/v1/me/history")
async def list_history(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(db.get_app_session),
):
    identity, err = await require_account(request, session)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (identity.email or "").strip().lower()
    rows = await access_log_repo.list_by_email(session, email_norm, limit, offset)
    total = await access_log_repo.count_by_email(session, email_norm)
    return {
        "history": [
            {
                "endpoint": r["endpoint"],
                "filters": json.loads(r["filters_json"] or "{}"),
                "viewedAt": r["viewed_at"],
            }
            for r in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }
