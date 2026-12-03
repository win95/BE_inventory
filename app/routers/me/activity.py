"""Hoạt động của tài khoản — GET /v1/me/registrations, /v1/me/applications,
/v1/me/newsletter (tách từ routers/me.py).

Ghi chú wave 3B: 3 endpoint này không có tên trong danh sách file của
nhiệm vụ (chỉ liệt kê profile/views/history/documents/export/delete)
nhưng thuộc me.py 12 route — gom vào module riêng thay vì bỏ sót
(bỏ sẽ làm Gate A mất 3 route). registrations/applications KHÔNG trả
`total` (khác views/history/documents) — giữ nguyên.
"""

from fastapi import APIRouter, Depends, Query, Request

from ... import db
from ...dependencies.auth import require_account
from ...repositories import events as events_repo
from ...repositories import jobs as jobs_repo
from ...repositories import newsletter as newsletter_repo
from ._common import _page

router = APIRouter()


@router.get("/v1/me/registrations")
def list_registrations(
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
    rows = events_repo.list_by_email(conn.session, email_norm, limit, offset)
    return {
        "registrations": [
            {
                "id": r["id"],
                "eventSlug": r["event_slug"],
                "eventTitle": r["event_title"],
                "name": r["name"],
                "phone": r["phone"],
                "createdAt": r["created_at"],
            }
            for r in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/v1/me/applications")
def list_applications(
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
    rows = jobs_repo.list_by_email(conn.session, email_norm, limit, offset)
    return {
        "applications": [
            {
                "id": r["id"],
                "jobSlug": r["job_slug"],
                "name": r["name"],
                "fileName": r["file_name"],
                "fileSize": r["file_size"],
                "createdAt": r["created_at"],
            }
            for r in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/v1/me/newsletter")
def get_newsletter(request: Request, conn: db.PgConnection = Depends(db.get_conn)):
    identity, err = require_account(request, conn)
    if err is not None:
        return err
    email_norm = (identity.email or "").strip().lower()
    row = newsletter_repo.get_by_email(conn.session, email_norm)
    if row is None:
        return {"subscribed": False, "status": None, "locale": None, "confirmedAt": None}
    return {
        "subscribed": row["status"] == "confirmed",
        "status": row["status"],
        "locale": row["locale"],
        "confirmedAt": row["confirmed_at"],
    }
