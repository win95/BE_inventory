"""Saved views — GET / POST / DELETE /v1/me/views (tách từ routers/me.py)."""

import json

from fastapi import APIRouter, Depends, Query, Request

from ... import db
from ...core.errors import error_response as _error
from ...dependencies.auth import require_account
from ...repositories import views as views_repo
from ...schemas import SavedViewCreatePayload
from ._common import _lead_for_identity, _page

router = APIRouter()


@router.get("/v1/me/views")
def list_views(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    conn: db.PgConnection = Depends(db.get_conn),
):
    identity, err = require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (identity.email or "").strip().lower()
    session = conn.session
    rows = views_repo.list_by_email(session, email_norm, limit, offset)
    total = views_repo.count_by_email(session, email_norm)
    return {
        "views": [
            {
                "id": r["id"],
                "name": r["name"],
                "filters": json.loads(r["filters_json"] or "{}"),
                "createdAt": r["created_at"],
                "updatedAt": r["updated_at"],
            }
            for r in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/v1/me/views", status_code=201)
def create_view(
    payload: SavedViewCreatePayload,
    request: Request,
    conn: db.PgConnection = Depends(db.get_conn),
):
    identity, err = require_account(request, conn)
    if err is not None:
        return err
    if not isinstance(payload.filters, dict):
        return _error(400, "INVALID_FILTERS", "filters phải là một object JSON.")
    email_norm = (identity.email or "").strip().lower()
    lead = _lead_for_identity(conn, identity)
    session = conn.session
    view_id = views_repo.create(
        session,
        email_norm,
        lead["id"] if lead else None,
        payload.name,
        json.dumps(payload.filters, ensure_ascii=False),
    )
    # Commit ở đây là có chủ đích (ngoại lệ D-3): view phải persist
    # trước khi đọc lại row để trả response; không service nào sở hữu
    # handler này.
    session.commit()
    row = views_repo.get_by_id(session, view_id)
    return {
        "id": row["id"],
        "name": row["name"],
        "filters": json.loads(row["filters_json"] or "{}"),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


@router.delete("/v1/me/views/{view_id}")
def delete_view(
    view_id: int,
    request: Request,
    conn: db.PgConnection = Depends(db.get_conn),
):
    identity, err = require_account(request, conn)
    if err is not None:
        return err
    email_norm = (identity.email or "").strip().lower()
    session = conn.session
    rowcount = views_repo.delete_by_id_and_email(session, view_id, email_norm)
    # Commit ở đây là có chủ đích (ngoại lệ D-3): xóa phải persist ngay;
    # không service nào sở hữu handler này.
    session.commit()
    if rowcount == 0:
        return _error(404, "VIEW_NOT_FOUND", "Không tìm thấy view đã lưu này.")
    return {"deleted": True}
