"""Tài khoản của tôi — /v1/me/* (BE 41-42, ACC-02, NĐ 13/2023).

Tất cả endpoint ở đây yêu cầu tầng TÀI KHOẢN (JWT type="user" hoặc JWT
Google cũ): không token → 401, token lead → 403, token giả → 401.
Tier suy từ token ở server (tiers.resolve_identity), kiểm tra trước khi
truy vấn — FE chỉ ẩn/hiện.

Đọc theo email HOẶC user_id: dòng ghi trước chuyển đổi chỉ có email, dòng
sau chuyển đổi có user_id — đọc cả hai cách đều ra một tập (kiến trúc §2).
"""

import csv
import datetime
import hashlib
import io
import json
import logging
import sqlite3

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from .. import access_log, config, db, rate_limit
from ..data_api.tiers import InvalidTokenError, resolve_identity
from ..schemas import MePatchPayload, SavedViewCreatePayload

logger = logging.getLogger("awing.backend.me")

router = APIRouter()

_PAGE_LIMIT_MAX = 100
_EXPORT_LIST_CAP = 1000


def _error(status: int, code: str, message: str, details: dict | None = None):
    body: dict = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def _require_account(request: Request, conn: sqlite3.Connection):
    """Trả (user_row, None) khi là tài khoản hợp lệ; (None, response lỗi)
    khi không. Lead token → 403 (không vào được /account — phải đăng ký
    xong mới có user token, kiến trúc §7)."""
    try:
        identity = resolve_identity(request, conn)
    except InvalidTokenError as exc:
        return None, _error(401, "INVALID_TOKEN", str(exc))
    if identity.tier != "account" or identity.user_id is None:
        if identity.tier == "lead":
            return None, _error(
                403,
                "FORBIDDEN",
                "Cần tài khoản người dùng — token lead không vào được /account.",
            )
        return None, _error(401, "INVALID_TOKEN", "Cần đăng nhập bằng tài khoản.")
    user = conn.execute("SELECT * FROM users WHERE id = ?", (identity.user_id,)).fetchone()
    if user is None:
        return None, _error(401, "INVALID_TOKEN", "Token không gắn với người dùng nào.")
    return user, None


def _profile(conn: sqlite3.Connection, user) -> dict:
    """Hồ sơ: users là nguồn thật (P4); trường liên hệ chưa có trên users
    thì fallback từ lead đã link (user Google cũ)."""
    lead = None
    if user["lead_id"]:
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (user["lead_id"],)).fetchone()
    grants = conn.execute(
        "SELECT dimension, value, source, granted_at FROM unlock_grants "
        "WHERE email = ? ORDER BY dimension, value",
        (user["email"],),
    ).fetchall()
    identities = conn.execute(
        "SELECT provider, created_at FROM user_identities WHERE user_id = ?",
        (user["id"],),
    ).fetchall()
    try:
        regions = json.loads(user["regions"] or (lead["regions"] if lead else None) or "[]")
    except (ValueError, TypeError):
        regions = []
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "picture": user["picture"],
        "phone": user["phone"] or (lead["phone"] if lead else None),
        "company": user["company"] or (lead["company"] if lead else None),
        "industry": user["industry"] or (lead["industry"] if lead else None),
        "brand": user["brand"] or (lead["brand"] if lead else None),
        "regions": regions,
        "notes": user["notes"] or (lead["notes"] if lead else None),
        "authProvider": user["auth_provider"],
        "accountType": user["account_type"],
        "emailVerified": bool(user["email_verified"]),
        "status": user["status"],
        "leadId": user["lead_id"],
        "createdAt": user["created_at"],
        "lastLoginAt": user["last_login_at"],
        "lead": (
            {
                "id": lead["id"],
                "verified": bool(lead["verified"]),
                "convertedAt": lead["converted_at"],
            }
            if lead
            else None
        ),
        "grants": [
            {
                "dimension": g["dimension"],
                "value": g["value"],
                "source": g["source"],
                "grantedAt": g["granted_at"],
            }
            for g in grants
        ],
        "identities": [
            {"provider": i["provider"], "createdAt": i["created_at"]} for i in identities
        ],
    }


def _page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(_PAGE_LIMIT_MAX, limit)), max(0, offset)


@router.get("/v1/me")
def get_me(request: Request, conn: sqlite3.Connection = Depends(db.get_conn)):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    return _profile(conn, user)


@router.patch("/v1/me")
def patch_me(
    payload: MePatchPayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    if rate_limit.limited(
        f"me-patch:user:{user['id']}", config.ME_PATCH_RATE_LIMIT_PER_MINUTE
    ):
        return _error(429, "RATE_LIMITED", "Sửa hồ sơ quá nhanh, thử lại sau 1 phút.")
    email_norm = (user["email"] or "").strip().lower()
    updates: dict[str, object] = {}
    if payload.name is not None:
        updates["name"] = payload.name
    if payload.phone is not None:
        updates["phone"] = payload.phone
    if payload.company is not None:
        updates["company"] = payload.company
    if payload.industry is not None:
        updates["industry"] = payload.industry
    if payload.brand is not None:
        updates["brand"] = payload.brand
    if payload.regions is not None:
        updates["regions"] = json.dumps(payload.regions, ensure_ascii=False)
    if payload.notes is not None:
        updates["notes"] = payload.notes
    try:
        if updates:
            assignments = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE users SET {assignments} WHERE id = ?",
                (*updates.values(), user["id"]),
            )
        lead_id = user["lead_id"]
        if lead_id:
            # Mirror sang lead đã link (P4): cùng các cột hồ sơ.
            assignments = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE leads SET {assignments} WHERE id = ?",
                (*updates.values(), lead_id),
            )
            if payload.consentMarketing is not None:
                conn.execute(
                    "UPDATE leads SET consent_marketing = ? WHERE id = ?",
                    (1 if payload.consentMarketing else 0, lead_id),
                )
        if payload.consentMarketing is not None:
            # Consent là của NGƯỜI (key email), không tách lead/user.
            conn.execute(
                "INSERT INTO consents (email, purpose, granted, source) "
                "VALUES (?, 'marketing', ?, 'profile_patch')",
                (email_norm, 1 if payload.consentMarketing else 0),
            )
        # Quyền CHỈ TÍCH LUỸ (bản đề xuất chờ duyệt — xem accounts_service.seed_grants):
        # thêm ngành/khu vực mới thì seed grant mới, không thu hồi grant cũ.
        if payload.industry is not None:
            conn.execute(
                "INSERT OR IGNORE INTO unlock_grants "
                "(email, dimension, value, source, lead_id, user_id) "
                "VALUES (?, 'industry', ?, 'profile_patch', ?, ?)",
                (email_norm, payload.industry, lead_id, user["id"]),
            )
        if payload.regions is not None:
            for region in payload.regions:
                conn.execute(
                    "INSERT OR IGNORE INTO unlock_grants "
                    "(email, dimension, value, source, lead_id, user_id) "
                    "VALUES (?, 'region', ?, 'profile_patch', ?, ?)",
                    (email_norm, str(region), lead_id, user["id"]),
                )
        if lead_id:
            # Queue CRM TRONG CÙNG transaction (INSERT trực tiếp — xem
            # accounts.py: crm.queue_outbox commit ngay, phá tính nguyên tử).
            conn.execute(
                "INSERT INTO crm_outbox (kind, ref_id, payload) VALUES (?, ?, ?)",
                (
                    "lead_profile_updated",
                    user["id"],
                    json.dumps(
                        {
                            "account_id": user["id"],
                            "lead_id": lead_id,
                            "email": email_norm,
                            "updates": {k: (v if not isinstance(v, str) else v) for k, v in updates.items()},
                            "type": "UPDATE",
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("PATCH /v1/me user #%s thất bại", user["id"])
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    fresh = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    return _profile(conn, fresh)


@router.get("/v1/me/views")
def list_views(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (user["email"] or "").strip().lower()
    rows = conn.execute(
        "SELECT * FROM saved_views WHERE user_id = ? OR (user_id IS NULL AND email = ?) "
        "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        (user["id"], email_norm, limit, offset),
    ).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM saved_views WHERE user_id = ? OR (user_id IS NULL AND email = ?)",
        (user["id"], email_norm),
    ).fetchone()["n"]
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
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    if not isinstance(payload.filters, dict):
        return _error(400, "INVALID_FILTERS", "filters phải là một object JSON.")
    email_norm = (user["email"] or "").strip().lower()
    cur = conn.execute(
        "INSERT INTO saved_views (email, user_id, lead_id, name, filters_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            email_norm,
            user["id"],
            user["lead_id"],
            payload.name,
            json.dumps(payload.filters, ensure_ascii=False),
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM saved_views WHERE id = ?", (cur.lastrowid,)).fetchone()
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
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    email_norm = (user["email"] or "").strip().lower()
    cur = conn.execute(
        "DELETE FROM saved_views WHERE id = ? AND (user_id = ? OR (user_id IS NULL AND email = ?))",
        (view_id, user["id"], email_norm),
    )
    conn.commit()
    if cur.rowcount == 0:
        return _error(404, "VIEW_NOT_FOUND", "Không tìm thấy view đã lưu này.")
    return {"deleted": True}


@router.get("/v1/me/history")
def list_history(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (user["email"] or "").strip().lower()
    rows = conn.execute(
        "SELECT endpoint, filters_json, viewed_at FROM data_access_log "
        "WHERE email = ? OR user_id = ? ORDER BY viewed_at DESC, id DESC LIMIT ? OFFSET ?",
        (email_norm, user["id"], limit, offset),
    ).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM data_access_log WHERE email = ? OR user_id = ?",
        (email_norm, user["id"]),
    ).fetchone()["n"]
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


@router.get("/v1/me/documents")
def list_documents(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (user["email"] or "").strip().lower()
    rows = conn.execute(
        "SELECT resource_type, resource_slug, viewed_at FROM document_views "
        "WHERE email = ? OR user_id = ? ORDER BY viewed_at DESC, id DESC LIMIT ? OFFSET ?",
        (email_norm, user["id"], limit, offset),
    ).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM document_views WHERE email = ? OR user_id = ?",
        (email_norm, user["id"]),
    ).fetchone()["n"]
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


@router.get("/v1/me/registrations")
def list_registrations(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (user["email"] or "").strip().lower()
    rows = conn.execute(
        "SELECT id, event_slug, event_title, name, phone, created_at "
        "FROM event_registrations WHERE user_id = ? OR email = ? "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (user["id"], email_norm, limit, offset),
    ).fetchall()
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
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (user["email"] or "").strip().lower()
    rows = conn.execute(
        "SELECT id, job_slug, name, file_name, file_size, created_at "
        "FROM job_applications WHERE user_id = ? OR email = ? "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (user["id"], email_norm, limit, offset),
    ).fetchall()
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
def get_newsletter(request: Request, conn: sqlite3.Connection = Depends(db.get_conn)):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    email_norm = (user["email"] or "").strip().lower()
    row = conn.execute(
        "SELECT status, locale, confirmed_at FROM newsletter_subscribers WHERE email = ?",
        (email_norm,),
    ).fetchone()
    if row is None:
        return {"subscribed": False, "status": None, "locale": None, "confirmedAt": None}
    return {
        "subscribed": row["status"] == "confirmed",
        "status": row["status"],
        "locale": row["locale"],
        "confirmedAt": row["confirmed_at"],
    }


def _export_aggregate(conn: sqlite3.Connection, user) -> dict:
    """Tổng hợp toàn bộ dữ liệu cá nhân (NĐ 13): hồ sơ, đồng ý, view,
    lịch sử, tài liệu, đăng ký, hồ sơ ứng tuyển, newsletter."""
    email_norm = (user["email"] or "").strip().lower()
    profile = _profile(conn, user)
    consents = conn.execute(
        "SELECT purpose, granted, source, created_at FROM consents "
        "WHERE email = ? ORDER BY created_at DESC, id DESC LIMIT ?",
        (email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    views = conn.execute(
        "SELECT name, filters_json, created_at FROM saved_views "
        "WHERE user_id = ? OR (user_id IS NULL AND email = ?) LIMIT ?",
        (user["id"], email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    history = conn.execute(
        "SELECT endpoint, filters_json, viewed_at FROM data_access_log "
        "WHERE email = ? OR user_id = ? ORDER BY viewed_at DESC LIMIT ?",
        (email_norm, user["id"], _EXPORT_LIST_CAP),
    ).fetchall()
    documents = conn.execute(
        "SELECT resource_type, resource_slug, viewed_at FROM document_views "
        "WHERE email = ? OR user_id = ? ORDER BY viewed_at DESC LIMIT ?",
        (email_norm, user["id"], _EXPORT_LIST_CAP),
    ).fetchall()
    registrations = conn.execute(
        "SELECT event_slug, event_title, created_at FROM event_registrations "
        "WHERE user_id = ? OR email = ? LIMIT ?",
        (user["id"], email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    applications = conn.execute(
        "SELECT job_slug, file_name, file_size, created_at FROM job_applications "
        "WHERE user_id = ? OR email = ? LIMIT ?",
        (user["id"], email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    newsletter = conn.execute(
        "SELECT status, locale, confirmed_at FROM newsletter_subscribers WHERE email = ?",
        (email_norm,),
    ).fetchone()
    return {
        "exportedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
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
def export_me(
    request: Request,
    format: str = Query("json"),
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    if format not in ("json", "csv"):
        return _error(400, "INVALID_FORMAT", "format chỉ nhận json|csv.")
    data = _export_aggregate(conn, user)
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


@router.delete("/v1/me")
def delete_me(request: Request, conn: sqlite3.Connection = Depends(db.get_conn)):
    """Xoá tài khoản (NĐ 13): soft delete + ẩn danh hoá, không DELETE row
    (giữ toàn vẹn FK + nhật ký pháp lý).

    - users: status='deleted', email/name/phone → ẩn danh (hash), xoá
      google_sub/password_hash/picture + user_identities.
    - leads đã link: ẩn danh tương tự (giữ converted_account_id).
    - grants/views/history/docs: XOÁ hẳn.
    - consents: GIỮ LẠI dạng ẩn danh (nghĩa vụ lưu nhật ký đồng ý).
    - newsletter/event/job/contact: ẩn danh email/tên/SĐT, unlink user_id.
    - export_jobs của người này: xoá row + file (sau commit, best-effort).
    - CRM nhận DELETE qua crm_outbox.
    Token hiện tại hết hiệu lực ngay (tiers từ chối status='deleted').
    """
    user, err = _require_account(request, conn)
    if err is not None:
        return err
    user_id = user["id"]
    email_norm = (user["email"] or "").strip().lower()
    anon = (
        "deleted-"
        + hashlib.sha256(f"{user_id}:{email_norm}:{config.JWT_SECRET}".encode()).hexdigest()[:16]
        + "@anonymized.local"
    )
    # Thu thập file cá nhân để xoá sau commit (CV + file export).
    cv_files = [
        r["file_path"]
        for r in conn.execute(
            "SELECT file_path FROM job_applications WHERE user_id = ? OR email = ?",
            (user_id, email_norm),
        ).fetchall()
    ]
    export_files = [
        r["file_path"]
        for r in conn.execute(
            "SELECT file_path FROM export_jobs WHERE owner_key = ? AND file_path IS NOT NULL",
            (email_norm,),
        ).fetchall()
    ]
    try:
        conn.execute(
            "UPDATE users SET status = 'deleted', email = ?, name = NULL, picture = NULL, "
            "google_sub = NULL, password_hash = NULL, phone = NULL, company = NULL, "
            "industry = NULL, brand = NULL, regions = NULL, notes = NULL WHERE id = ?",
            (anon, user_id),
        )
        conn.execute("DELETE FROM user_identities WHERE user_id = ?", (user_id,))
        # Lead: name/phone/company là NOT NULL (schema R1) nên ẩn danh
        # bằng placeholder, không NULL được.
        conn.execute(
            "UPDATE leads SET email = ?, name = '[Đã xoá]', phone = '', company = '', "
            "brand = NULL, regions = NULL, notes = NULL, message = NULL, utm = NULL "
            "WHERE converted_account_id = ? OR id = ?",
            (anon, user_id, user["lead_id"] or -1),
        )
        conn.execute(
            "DELETE FROM unlock_grants WHERE email = ? OR user_id = ?", (email_norm, user_id)
        )
        conn.execute(
            "DELETE FROM saved_views WHERE email = ? OR user_id = ?", (email_norm, user_id)
        )
        conn.execute(
            "DELETE FROM data_access_log WHERE email = ? OR user_id = ?", (email_norm, user_id)
        )
        conn.execute(
            "DELETE FROM document_views WHERE email = ? OR user_id = ?", (email_norm, user_id)
        )
        conn.execute("UPDATE consents SET email = ? WHERE email = ?", (anon, email_norm))
        conn.execute(
            "UPDATE newsletter_subscribers SET email = ?, user_id = NULL WHERE email = ?",
            (anon, email_norm),
        )
        # Mỗi bảng có NOT NULL khác nhau nên viết riêng, không dùng vòng lặp:
        # event/job: name NOT NULL, phone nullable; contact: name/phone/
        # message đều NOT NULL (message là nội dung cá nhân → xoá trắng).
        conn.execute(
            "UPDATE event_registrations SET email = ?, name = '[Đã xoá]', "
            "phone = NULL, user_id = NULL WHERE email = ?",
            (anon, email_norm),
        )
        conn.execute(
            "UPDATE job_applications SET email = ?, name = '[Đã xoá]', "
            "phone = NULL, user_id = NULL WHERE email = ?",
            (anon, email_norm),
        )
        conn.execute(
            "UPDATE contact_messages SET email = ?, name = '[Đã xoá]', "
            "phone = '', message = '', user_id = NULL WHERE email = ?",
            (anon, email_norm),
        )
        conn.execute("DELETE FROM export_jobs WHERE owner_key = ?", (email_norm,))
        conn.execute(
            "INSERT INTO crm_outbox (kind, ref_id, payload) VALUES (?, ?, ?)",
            (
                "account_deleted",
                user_id,
                json.dumps(
                    {"account_id": user_id, "email_hash": anon, "type": "DELETE"},
                    ensure_ascii=False,
                ),
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("DELETE /v1/me user #%s thất bại", user_id)
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    access_log.log_identity_audit(email_norm, "account_deleted", {"user_id": user_id})
    # Xoá file cá nhân sau commit (best-effort — lỗi thì ghi log, không
    # làm hỏng response; file mồ côi không chứa email thật sau khi DB
    # đã ẩn danh, nhưng xoá vẫn đúng hơn).
    from pathlib import Path as _Path

    for rel in cv_files:
        try:
            p = (_Path(config.UPLOADS_DIR) / rel).resolve()
            base = _Path(config.UPLOADS_DIR).resolve()
            if base in p.parents and p.exists():
                p.unlink()
        except Exception:  # noqa: BLE001
            logger.warning("Không xoá được CV %s", rel, exc_info=True)
    for rel in export_files:
        try:
            p = (_Path(config.EXPORTS_DIR) / rel).resolve()
            base = _Path(config.EXPORTS_DIR).resolve()
            if base in p.parents and p.exists():
                p.unlink()
        except Exception:  # noqa: BLE001
            logger.warning("Không xoá được file export %s", rel, exc_info=True)
    return {"deleted": True}
