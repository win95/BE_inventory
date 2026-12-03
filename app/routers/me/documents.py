"""Tài liệu đã xem — GET /v1/me/documents (tách từ routers/me.py).

Luôn rỗng trong thực tế vì `document_views` không bao giờ được ghi
(writer `log_document_view` 0 caller) — giữ nguyên hành vi.
"""

from fastapi import APIRouter, Depends, Query, Request

from ... import db
from ...dependencies.auth import require_account
from ...repositories import documents as documents_repo
from ._common import _page

router = APIRouter()


@router.get("/v1/me/documents")
def list_documents(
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
    rows = documents_repo.list_by_email(session, email_norm, limit, offset)
    total = documents_repo.count_by_email(session, email_norm)
    return {
        "documents": [
            {
                "resourceType": r["resource_type"],
                "resourceSlug": r["resource_slug"],
                "viewedAt": r["viewed_at"],
            }
            for r in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }
