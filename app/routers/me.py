"""Tài khoản của tôi — /v1/me/* (BE 41-42, ACC-02, NĐ 13/2023; BE 40c).

BE 40c: Keycloak làm hết identity, BE không lưu user nữa.

Tất cả endpoint ở đây yêu cầu tầng TÀI KHOẢN (JWT type="user"): không
token → 401, token lead → 403, token giả → 401. Tier suy từ token ở
server (tiers.resolve_identity), kiểm tra trước khi truy vấn — FE chỉ
ẩn/hiện. Tài khoản đã xoá (bảng deleted_accounts) thì token hết hiệu lực
ngay — kiểm tra ở `_require_account` (không còn bảng users để tra status).

Hồ sơ: Keycloak user attributes là nguồn thật (phone/company/industry/
brand/regions, regions = đa trị); trường nào Keycloak chưa có thì
fallback từ lead đã link (mirror). Mọi bảng BE (grants/views/history/
docs/registrations/applications/newsletter) key bằng EMAIL — không còn
cột user_id nào (sub UUID không nhét được vào INTEGER).
"""

import csv
import datetime
import hashlib
import io
import json
import logging
import sqlite3
import time

import jwt
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from .. import access_log, config, db, kc_cache, keycloak_admin, rate_limit
from ..data_api.tiers import Identity, InvalidTokenError, resolve_identity
from ..keycloak_admin import KeycloakUnavailable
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


def _require_account(
    request: Request,
    conn: sqlite3.Connection,
    allow_tombstone: bool = False,
):
    """Trả (identity, None) khi là tài khoản hợp lệ; (None, response lỗi)
    khi không. Lead token → 403 (không vào được /account — phải đăng ký
    xong mới có user token, kiến trúc §7). Tài khoản đã xoá (tombstone
    deleted_accounts) → 401.

    `allow_tombstone=True` chỉ dùng cho chính handler DELETE /v1/me
    (BE 40c fix M3): token của user đã có tombstone vẫn được vào để
    dọn dẹp idempotent khi lần xoá trước dở dang (BE đã ẩn danh nhưng
    xoá Keycloak chưa xong). Các endpoint /v1/me/* khác vẫn 401."""
    try:
        identity = resolve_identity(request, conn, check_tombstone=not allow_tombstone)
    except InvalidTokenError as exc:
        return None, _error(401, "INVALID_TOKEN", str(exc))
    if identity.tier != "account" or not identity.keycloak_sub or not identity.email:
        if identity.tier == "lead":
            return None, _error(
                403,
                "FORBIDDEN",
                "Cần tài khoản người dùng — token lead không vào được /account.",
            )
        return None, _error(401, "INVALID_TOKEN", "Cần đăng nhập bằng tài khoản.")
    if not allow_tombstone:
        deleted = conn.execute(
            "SELECT 1 FROM deleted_accounts WHERE keycloak_sub = ?",
            (identity.keycloak_sub,),
        ).fetchone()
        if deleted is not None:
            return None, _error(401, "INVALID_TOKEN", "Tài khoản đã xoá.")
    if request.method == "GET" and rate_limit.limited(
        f"me-get:user:{identity.keycloak_sub}",
        config.ME_GET_RATE_LIMIT_PER_MINUTE,
    ):
        # Giới hạn đọc hồ sơ 5/phút/user (như PATCH /v1/me) — chỉ GET
        # /v1/me* đi qua đây; POST/PATCH/DELETE không bị giới hạn này.
        return None, _error(429, "RATE_LIMITED", "Đọc hồ sơ quá nhanh, thử lại sau 1 phút.")
    return identity, None


def _lead_for_identity(conn: sqlite3.Connection, identity: Identity):
    """Lead đã link với tài khoản này (theo converted_keycloak_sub).

    BE 40c fix (Minor 8): KHÔNG còn fallback "lead mới nhất cùng email"
    — fallback đó có thể gắn nhầm lead row không liên quan (PATCH mirror
    + CRM update sang lead của người khác; create_view ghi lead_id lạ).
    Tài khoản chỉ-OIDC (không có lead) → None, caller phải chịu được.
    """
    return conn.execute(
        "SELECT * FROM leads WHERE converted_keycloak_sub = ?",
        (identity.keycloak_sub,),
    ).fetchone()


def _kc_user(identity: Identity) -> dict | None:
    """User Keycloak (best-effort): Keycloak lỗi thì trả None để hồ sơ
    fallback sang lead mirror — đọc hồ sơ không được fail vì KC lag."""
    try:
        return keycloak_admin.get_user(identity.keycloak_sub)
    except KeycloakUnavailable:
        logger.warning(
            "GET /v1/me: không đọc được Keycloak user %s, dùng lead mirror",
            identity.keycloak_sub,
        )
        return None


def _attr(attrs: dict | None, key: str):
    """Giá trị đầu tiên của 1 Keycloak attribute (list[str])."""
    if not attrs:
        return None
    values = attrs.get(key)
    if isinstance(values, list):
        return values[0] if values else None
    return values


def _profile(
    conn: sqlite3.Connection,
    identity: Identity,
    account_type: str = "prospect",
) -> dict:
    """Hồ sơ: Keycloak attributes là nguồn thật; trường liên hệ chưa có
    trên Keycloak thì fallback từ lead đã link. account_type lấy từ claim
    trong BE JWT (caller truyền vào)."""
    email_norm = (identity.email or "").strip().lower()
    kc = _kc_user(identity)
    attrs = (kc or {}).get("attributes") or {}
    lead = _lead_for_identity(conn, identity)
    grants = conn.execute(
        "SELECT dimension, value, source, granted_at FROM unlock_grants "
        "WHERE email = ? ORDER BY dimension, value",
        (email_norm,),
    ).fetchall()
    try:
        if attrs.get("regions"):
            raw_regions = attrs["regions"]
            regions = list(raw_regions) if isinstance(raw_regions, list) else [raw_regions]
        else:
            regions = json.loads((lead["regions"] if lead else None) or "[]")
    except (ValueError, TypeError):
        regions = []
    if isinstance(regions, str):
        regions = [regions]
    created_at = None
    if kc is not None and kc.get("createdTimestamp"):
        created_at = datetime.datetime.fromtimestamp(
            kc["createdTimestamp"] / 1000, datetime.timezone.utc
        ).isoformat()
    elif lead is not None:
        created_at = lead["created_at"]
    # Minor 5: Keycloak không đọc được (kc is None) thì emailVerified
    # là None (không rõ) — KHÔNG lấy từ lead["verified"]: OTP-verified
    # (lead đã xác thực email qua OTP) không đồng nghĩa đã click link
    # kích hoạt tài khoản. Trả True sai sẽ làm FE tưởng tài khoản đã
    # kích hoạt trong khi chưa.
    email_verified = bool(kc.get("emailVerified")) if kc is not None else None
    status = "active"
    if kc is not None and not kc.get("enabled", True):
        status = "deleted"
    return {
        "id": identity.keycloak_sub,
        "email": email_norm,
        "name": (kc or {}).get("firstName")
        or (kc or {}).get("username")
        or (lead["name"] if lead else None),
        "picture": _attr(attrs, "picture"),
        "phone": _attr(attrs, "phone") or (lead["phone"] if lead else None),
        "company": _attr(attrs, "company") or (lead["company"] if lead else None),
        "industry": _attr(attrs, "industry")
        or (lead["industry"] if lead else None),
        "brand": _attr(attrs, "brand") or (lead["brand"] if lead else None),
        "regions": regions,
        "notes": _attr(attrs, "notes") or (lead["notes"] if lead else None),
        "authProvider": "keycloak",
        "accountType": account_type,
        "emailVerified": email_verified,
        "status": status,
        "leadId": lead["id"] if lead else None,
        "createdAt": created_at,
        "lastLoginAt": None,  # BE 40c: BE không còn theo dõi last login (Keycloak giữ)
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
        "identities": (
            [
                {
                    "provider": "keycloak",
                    "createdAt": created_at,
                }
            ]
            if kc is not None
            else []
        ),
    }


def _page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(_PAGE_LIMIT_MAX, limit)), max(0, offset)


def _account_type_from_request(request: Request) -> str:
    """account_type từ claim trong BE JWT (đã xác thực ở _require_account
    nên ở đây chỉ giải mã lại để lấy claim, không xác thực lại)."""
    try:
        auth = request.headers.get("Authorization", "")
        payload = jwt.decode(auth[7:], config.JWT_SECRET, algorithms=["HS256"])
        return payload.get("account_type") or "prospect"
    except Exception:  # noqa: BLE001
        return "prospect"


@router.get("/v1/me")
def get_me(request: Request, conn: sqlite3.Connection = Depends(db.get_conn)):
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    profile = _profile(conn, identity, _account_type_from_request(request))
    if profile["status"] == "deleted":
        # User bị disable trên Keycloak (không qua DELETE /v1/me) — token
        # hết hiệu lực ngay khi KC đọc được.
        return _error(401, "INVALID_TOKEN", "Tài khoản đã xoá.")
    return profile


@router.patch("/v1/me")
def patch_me(
    payload: MePatchPayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    if rate_limit.limited(
        f"me-patch:user:{identity.keycloak_sub}",
        config.ME_PATCH_RATE_LIMIT_PER_MINUTE,
    ):
        return _error(429, "RATE_LIMITED", "Sửa hồ sơ quá nhanh, thử lại sau 1 phút.")
    email_norm = (identity.email or "").strip().lower()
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
    lead = _lead_for_identity(conn, identity)
    lead_id = lead["id"] if lead else None
    # 1. Keycloak attributes là nguồn thật — cập nhật TRƯỚC (lỗi thì 503,
    #    không ghi DB nửa vời).
    if updates:
        kc_attrs: dict = {}
        for key in ("phone", "company", "industry", "brand", "notes"):
            if key in updates:
                kc_attrs[key] = [updates[key]]
        if "regions" in updates:
            kc_attrs["regions"] = list(payload.regions or [])
        try:
            keycloak_admin.update_user_attributes(
                identity.keycloak_sub,
                kc_attrs,
                name=payload.name,
            )
        except KeycloakUnavailable:
            return _error(
                503,
                "KEYCLOAK_UNAVAILABLE",
                "Dịch vụ hồ sơ chưa sẵn sàng, thử lại sau.",
            )
    # 2. Mirror sang lead đã link + consents + grants + CRM (1 transaction).
    try:
        if lead_id:
            # Mirror sang lead đã link: cùng các cột hồ sơ (trừ name —
            # leads.name là tên lead, PATCH /v1/me đổi tên tài khoản
            # không ghi đè tên lead gốc; các cột còn lại mirror như cũ).
            mirror = {k: v for k, v in updates.items() if k != "name"}
            if mirror:
                assignments = ", ".join(f"{col} = ?" for col in mirror)
                conn.execute(
                    f"UPDATE leads SET {assignments} WHERE id = ?",
                    (*mirror.values(), lead_id),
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
                "(email, dimension, value, source, lead_id) "
                "VALUES (?, 'industry', ?, 'profile_patch', ?)",
                (email_norm, payload.industry, lead_id),
            )
        if payload.regions is not None:
            for region in payload.regions:
                conn.execute(
                    "INSERT OR IGNORE INTO unlock_grants "
                    "(email, dimension, value, source, lead_id) "
                    "VALUES (?, 'region', ?, 'profile_patch', ?)",
                    (email_norm, str(region), lead_id),
                )
        if lead_id:
            # Queue CRM TRONG CÙNG transaction (INSERT trực tiếp — xem
            # accounts.py: crm.queue_outbox commit ngay, phá tính nguyên tử).
            conn.execute(
                "INSERT INTO crm_outbox (kind, ref_id, payload) VALUES (?, ?, ?)",
                (
                    "lead_profile_updated",
                    lead_id,
                    json.dumps(
                        {
                            "account_id": identity.keycloak_sub,
                            "keycloak_sub": identity.keycloak_sub,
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
        logger.exception("PATCH /v1/me %s thất bại", identity.keycloak_sub)
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    return _profile(conn, identity, _account_type_from_request(request))


@router.get("/v1/me/views")
def list_views(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (identity.email or "").strip().lower()
    rows = conn.execute(
        "SELECT * FROM saved_views WHERE email = ? "
        "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        (email_norm, limit, offset),
    ).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM saved_views WHERE email = ?",
        (email_norm,),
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
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    if not isinstance(payload.filters, dict):
        return _error(400, "INVALID_FILTERS", "filters phải là một object JSON.")
    email_norm = (identity.email or "").strip().lower()
    lead = _lead_for_identity(conn, identity)
    cur = conn.execute(
        "INSERT INTO saved_views (email, lead_id, name, filters_json) "
        "VALUES (?, ?, ?, ?)",
        (
            email_norm,
            lead["id"] if lead else None,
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
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    email_norm = (identity.email or "").strip().lower()
    cur = conn.execute(
        "DELETE FROM saved_views WHERE id = ? AND email = ?",
        (view_id, email_norm),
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
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (identity.email or "").strip().lower()
    rows = conn.execute(
        "SELECT endpoint, filters_json, viewed_at FROM data_access_log "
        "WHERE email = ? ORDER BY viewed_at DESC, id DESC LIMIT ? OFFSET ?",
        (email_norm, limit, offset),
    ).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM data_access_log WHERE email = ?",
        (email_norm,),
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
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (identity.email or "").strip().lower()
    rows = conn.execute(
        "SELECT resource_type, resource_slug, viewed_at FROM document_views "
        "WHERE email = ? ORDER BY viewed_at DESC, id DESC LIMIT ? OFFSET ?",
        (email_norm, limit, offset),
    ).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM document_views WHERE email = ?",
        (email_norm,),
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
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (identity.email or "").strip().lower()
    rows = conn.execute(
        "SELECT id, event_slug, event_title, name, phone, created_at "
        "FROM event_registrations WHERE email = ? "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (email_norm, limit, offset),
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
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    limit, offset = _page(limit, offset)
    email_norm = (identity.email or "").strip().lower()
    rows = conn.execute(
        "SELECT id, job_slug, name, file_name, file_size, created_at "
        "FROM job_applications WHERE email = ? "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (email_norm, limit, offset),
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
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    email_norm = (identity.email or "").strip().lower()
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


def _export_aggregate(
    conn: sqlite3.Connection, identity: Identity, account_type: str = "prospect"
) -> dict:
    """Tổng hợp toàn bộ dữ liệu cá nhân (NĐ 13): hồ sơ, đồng ý, view,
    lịch sử, tài liệu, đăng ký, hồ sơ ứng tuyển, newsletter."""
    email_norm = (identity.email or "").strip().lower()
    profile = _profile(conn, identity, account_type)
    consents = conn.execute(
        "SELECT purpose, granted, source, created_at FROM consents "
        "WHERE email = ? ORDER BY created_at DESC, id DESC LIMIT ?",
        (email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    views = conn.execute(
        "SELECT name, filters_json, created_at FROM saved_views "
        "WHERE email = ? LIMIT ?",
        (email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    history = conn.execute(
        "SELECT endpoint, filters_json, viewed_at FROM data_access_log "
        "WHERE email = ? ORDER BY viewed_at DESC LIMIT ?",
        (email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    documents = conn.execute(
        "SELECT resource_type, resource_slug, viewed_at FROM document_views "
        "WHERE email = ? ORDER BY viewed_at DESC LIMIT ?",
        (email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    registrations = conn.execute(
        "SELECT event_slug, event_title, created_at FROM event_registrations "
        "WHERE email = ? LIMIT ?",
        (email_norm, _EXPORT_LIST_CAP),
    ).fetchall()
    applications = conn.execute(
        "SELECT job_slug, file_name, file_size, created_at FROM job_applications "
        "WHERE email = ? LIMIT ?",
        (email_norm, _EXPORT_LIST_CAP),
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
    identity, err = _require_account(request, conn)
    if err is not None:
        return err
    if format not in ("json", "csv"):
        return _error(400, "INVALID_FORMAT", "format chỉ nhận json|csv.")
    data = _export_aggregate(conn, identity, _account_type_from_request(request))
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
    """Xoá tài khoản (NĐ 13): ẩn danh hoá dữ liệu BE + xoá user Keycloak.

    THỨ TỰ ĐÃ CHỌN (BE 40c fix M3 — BE trước, Keycloak sau):
    1. Ghi tombstone + ẩn danh hoá BE trong 1 transaction TRƯỚC. Nếu
       xoá Keycloak sau đó fail → 503, nhưng dữ liệu BE đã ẩn danh và
       tombstone đã có; user đăng nhập lại được (user Keycloak còn) và
       retry DELETE được — không còn trạng thái dở dang "Keycloak mất,
       PII còn nguyên, không tombstone, không retry được" như thứ tự cũ.
    2. Xoá user Keycloak qua Admin API. Đã xoá rồi (404) thì coi như xong.
    - Tombstone INSERT OR IGNORE + mọi UPDATE/DELETE theo email/sub đều
      idempotent nên DELETE retry bao nhiêu lần cũng an toàn; CRM chỉ
      nhận 1 lần DELETE (kiểm tra tombstone đã có trước transaction).
    - BE: ghi tombstone vào `deleted_accounts` (token cũ hết hiệu lực
      ngay + chặn tạo lại tài khoản bằng email này); TẤT CẢ lead row
      theo email đều ẩn danh hoá (không chỉ row đã convert — giữ
      converted_keycloak_sub); activation token rows XOÁ hẳn theo
      email/sub; grants/views/history/docs: XOÁ hẳn; consents GIỮ LẠI
      dạng ẩn danh (nghĩa vụ lưu nhật ký đồng ý); newsletter/event/job/
      contact: ẩn danh email/tên/SĐT; export_jobs của người này: xoá
      row + file (sau commit, best-effort).
    - CRM nhận DELETE qua crm_outbox.
    """
    identity, err = _require_account(request, conn, allow_tombstone=True)
    if err is not None:
        return err
    keycloak_sub = identity.keycloak_sub
    email_norm = (identity.email or "").strip().lower()
    lead = _lead_for_identity(conn, identity)
    lead_id = lead["id"] if lead else None
    already_deleted = (
        conn.execute(
            "SELECT 1 FROM deleted_accounts WHERE keycloak_sub = ?",
            (keycloak_sub,),
        ).fetchone()
        is not None
    )
    anon = (
        "deleted-"
        + hashlib.sha256(f"{keycloak_sub}:{email_norm}:{config.JWT_SECRET}".encode()).hexdigest()[:16]
        + "@anonymized.local"
    )
    # Thu thập file cá nhân để xoá sau commit (CV + file export).
    cv_files = [
        r["file_path"]
        for r in conn.execute(
            "SELECT file_path FROM job_applications WHERE email = ?",
            (email_norm,),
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
            "INSERT OR IGNORE INTO deleted_accounts (keycloak_sub, email) VALUES (?, ?)",
            (keycloak_sub, email_norm),
        )
        # Lead: name/phone/company là NOT NULL (schema R1) nên ẩn danh
        # bằng placeholder, không NULL được. Ẩn danh TẤT CẢ row theo
        # email (kể cả lead chưa convert) + row đã convert theo sub
        # (phòng khi email row lệch case so với token).
        # message = '' (không NULL): DB tạo từ schema cũ có leads.message
        # NOT NULL (xem db.py migrate) — NULL làm DELETE 500 IntegrityError.
        conn.execute(
            "UPDATE leads SET email = ?, name = '[Đã xoá]', phone = '', company = '', "
            "brand = NULL, regions = NULL, notes = NULL, message = '', utm = NULL "
            "WHERE email = ? OR converted_keycloak_sub = ?",
            (anon, email_norm, keycloak_sub),
        )
        # Token kích hoạt còn lại (chưa dùng/hết hạn) phải xoá — không để
        # link kích hoạt cũ sống sau khi tài khoản đã xoá.
        conn.execute(
            "DELETE FROM account_activation_tokens WHERE email = ? OR keycloak_sub = ?",
            (email_norm, keycloak_sub),
        )
        conn.execute("DELETE FROM unlock_grants WHERE email = ?", (email_norm,))
        conn.execute("DELETE FROM saved_views WHERE email = ?", (email_norm,))
        conn.execute("DELETE FROM data_access_log WHERE email = ?", (email_norm,))
        conn.execute("DELETE FROM document_views WHERE email = ?", (email_norm,))
        conn.execute("UPDATE consents SET email = ? WHERE email = ?", (anon, email_norm))
        conn.execute(
            "UPDATE newsletter_subscribers SET email = ? WHERE email = ?",
            (anon, email_norm),
        )
        # Mỗi bảng có NOT NULL khác nhau nên viết riêng, không dùng vòng lặp:
        # event/job: name NOT NULL, phone nullable; contact: name/phone/
        # message đều NOT NULL (message là nội dung cá nhân → xoá trắng).
        conn.execute(
            "UPDATE event_registrations SET email = ?, name = '[Đã xoá]', "
            "phone = NULL WHERE email = ?",
            (anon, email_norm),
        )
        conn.execute(
            "UPDATE job_applications SET email = ?, name = '[Đã xoá]', "
            "phone = NULL WHERE email = ?",
            (anon, email_norm),
        )
        conn.execute(
            "UPDATE contact_messages SET email = ?, name = '[Đã xoá]', "
            "phone = '', message = '' WHERE email = ?",
            (anon, email_norm),
        )
        conn.execute("DELETE FROM export_jobs WHERE owner_key = ?", (email_norm,))
        # CRM chỉ nhận 1 lần DELETE: retry (tombstone đã có từ lần trước)
        # thì bỏ qua, tránh gửi trùng.
        if not already_deleted:
            conn.execute(
                "INSERT INTO crm_outbox (kind, ref_id, payload) VALUES (?, ?, ?)",
                (
                    "account_deleted",
                    lead_id or 0,
                    json.dumps(
                        {
                            "account_id": keycloak_sub,
                            "keycloak_sub": keycloak_sub,
                            "email_hash": anon,
                            "type": "DELETE",
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("DELETE /v1/me %s thất bại", keycloak_sub)
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    access_log.log_identity_audit(
        email_norm, "account_deleted", {"keycloak_sub": keycloak_sub}
    )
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
    # Keycloak xoá SAU transaction BE (M3): fail → 503 nhưng BE đã ẩn
    # danh + tombstone đã có, user đăng nhập lại (user Keycloak còn)
    # rồi retry DELETE — lần 2 vào được nhờ allow_tombstone=True.
    try:
        keycloak_admin.delete_user(keycloak_sub)
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dữ liệu trên BE đã ẩn danh, nhưng chưa xoá được user Keycloak — "
            "đăng nhập lại rồi thử xoá lần nữa.",
        )
    # Thu hồi token đang gọi (Redis `redis-be`): token hết hiệu lực ngay
    # cả khi tombstone chưa kịp chặn ở đâu đó (denylist check trong
    # tiers.resolve_identity). Token cũ không có jti thì bỏ qua.
    if identity.jti and identity.exp:
        kc_cache.revoke_jti(identity.jti, max(0, int(identity.exp - time.time())))
    return {"deleted": True}
