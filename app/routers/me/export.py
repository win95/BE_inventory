"""Xuất dữ liệu cá nhân — GET /v1/me/export (tách từ routers/me.py).

Tổng hợp toàn bộ dữ liệu cá nhân (NĐ 13): hồ sơ, đồng ý, view, lịch sử,
tài liệu, đăng ký, hồ sơ ứng tuyển, newsletter. Cap 1000 dòng/nhóm.
"""

import csv
import datetime
import io
import json

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from ... import db
from ...core.errors import error_response as _error
from ...dependencies.auth import Identity, require_account
from ...repositories import access_log as access_log_repo
from ...repositories import consents as consents_repo
from ...repositories import documents as documents_repo
from ...repositories import events as events_repo
from ...repositories import jobs as jobs_repo
from ...repositories import newsletter as newsletter_repo
from ...repositories import views as views_repo
from ._common import (
    _EXPORT_LIST_CAP,
    _account_type_from_request,
    _profile,
)

router = APIRouter()


async def _export_aggregate(
    session: AsyncSession, identity: Identity, account_type: str = "prospect"
) -> dict:
    """Tổng hợp toàn bộ dữ liệu cá nhân (NĐ 13): hồ sơ, đồng ý, view,
    lịch sử, tài liệu, đăng ký, hồ sơ ứng tuyển, newsletter."""
    email_norm = (identity.email or "").strip().lower()
    profile = await _profile(session, identity, account_type)
    consents = await consents_repo.list_by_email(session, email_norm, _EXPORT_LIST_CAP)
    views = await views_repo.list_for_export(session, email_norm, _EXPORT_LIST_CAP)
    history = await access_log_repo.list_for_export(session, email_norm, _EXPORT_LIST_CAP)
    documents = await documents_repo.list_for_export(session, email_norm, _EXPORT_LIST_CAP)
    registrations = await events_repo.list_for_export(session, email_norm, _EXPORT_LIST_CAP)
    applications = await jobs_repo.list_for_export(session, email_norm, _EXPORT_LIST_CAP)
    newsletter = await newsletter_repo.get_by_email(session, email_norm)
    return {
        "exportedAt": datetime.datetime.now(datetime.UTC).isoformat(),
        "account": profile,
        "consents": [
            {
                "purpose": c["purpose"],
                "granted": bool(c["granted"]),
                "source": c["source"],
                "createdAt": c["created_at"],
            }
            for c in consents
        ],
        "savedViews": [
            {"name": v["name"], "filters": json.loads(v["filters_json"] or "{}"), "createdAt": v["created_at"]}
            for v in views
        ],
        "history": [
            {"endpoint": h["endpoint"], "filters": json.loads(h["filters_json"] or "{}"), "viewedAt": h["viewed_at"]}
            for h in history
        ],
        "documents": [
            {"resourceType": d["resource_type"], "resourceSlug": d["resource_slug"], "viewedAt": d["viewed_at"]}
            for d in documents
        ],
        "registrations": [
            {"eventSlug": r["event_slug"], "eventTitle": r["event_title"], "createdAt": r["created_at"]}
            for r in registrations
        ],
        "applications": [
            {"jobSlug": a["job_slug"], "fileName": a["file_name"], "fileSize": a["file_size"], "createdAt": a["created_at"]}
            for a in applications
        ],
        "newsletter": (
            {
                "status": newsletter["status"],
                "locale": newsletter["locale"],
                "confirmedAt": newsletter["confirmed_at"],
            }
            if newsletter
            else None
        ),
    }


@router.get("/v1/me/export")
async def export_me(
    request: Request,
    format: str = Query("json"),
    session: AsyncSession = Depends(db.get_app_session),
):
    identity, err = await require_account(request, session)
    if err is not None:
        return err
    if format not in ("json", "csv"):
        return _error(400, "INVALID_FORMAT", "format chỉ nhận json|csv.")
    data = await _export_aggregate(session, identity, _account_type_from_request(request))
    if format == "json":
        return data
    # CSV phẳng: section, field, value (tối đa _EXPORT_LIST_CAP dòng/nhóm).
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["section", "field", "value"])
    account = data["account"]
    for key in ("id", "email", "name", "phone", "company", "industry", "brand", "accountType", "authProvider"):
        writer.writerow(["account", key, account.get(key)])
    writer.writerow(["account", "regions", ", ".join(account.get("regions") or [])])
    for c in data["consents"]:
        writer.writerow(["consent", c["purpose"], "granted" if c["granted"] else "revoked"])
    for v in data["savedViews"]:
        writer.writerow(["saved_view", v["name"] or "", json.dumps(v["filters"], ensure_ascii=False)])
    for h in data["history"]:
        writer.writerow(["history", h["endpoint"], h["viewedAt"]])
    for d in data["documents"]:
        writer.writerow(["document", d["resourceType"] or "", d["resourceSlug"] or ""])
    for r in data["registrations"]:
        writer.writerow(["registration", r["eventSlug"], r["createdAt"]])
    for a in data["applications"]:
        writer.writerow(["application", a["jobSlug"], a["createdAt"]])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="awing-my-data.csv"'},
    )
