"""Đăng nhập Keycloak OIDC (BE 39, D-R2-04: Keycloak tự host).

Theo đúng mẫu Google hiện tại (app/routers/auth.py): IdP xác minh identity
→ BE đổi code lấy token → lấy userinfo bằng access token → upsert
users/user_identities theo email (link, không tạo trùng) → phát JWT 24h
của BE {type:"user", sub:user_id} → redirect về Frontend kèm ?auth_token=.
BE không giữ token của IdP; FE cũng không.

Keycloak chạy trong Compose ở repo FE (docker-compose.yml: keycloak +
keycloak-db, realm `awing`, client `awing-web`); BE chạy trên host nên
KEYCLOAK_URL là địa chỉ Keycloak publish ra host (mặc định 8080).
Redirect URI đăng ký trong realm: {FRONTEND_ORIGIN}/api/backend/auth/keycloak/callback.

Chưa cấu hình (thiếu 1 trong 4 biến KEYCLOAK_*) thì endpoint trả 503
AUTH_NOT_CONFIGURED (như Google), không crash.

Keycloak KHÔNG chạy được trên VM này (không có Docker) nên luồng thật chưa
verify live ở đây — code test bằng OIDC mock (httpx MockTransport, xem
tests/test_r2_3_auth.py) và ghi rõ bước live-verify trong docs/r2-3-auth.md.
"""

import logging
import secrets
import sqlite3
import time
import urllib.parse

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .. import access_log, config, db, rate_limit
from ..schemas import ErrorResponse  # noqa: F401  (giữ response_model như auth.py)
from ..tokens import issue_user_token

logger = logging.getLogger("awing.backend.auth_keycloak")

router = APIRouter()

# Tên cookie lưu `state` chống login CSRF — DÙNG CHUNG tên với Google
# (app/routers/auth.py::_STATE_COOKIE) theo thiết kế: một phiên đăng nhập
# tại một thời điểm, cookie được xoá ở callback.
_STATE_COOKIE = "oauth_state"

# Cache discovery document trong bộ nhớ (issuer không đổi khi chạy).
_discovery_cache: dict = {"at": 0.0, "doc": None}
_DISCOVERY_TTL_SECONDS = 3600


def _keycloak_configured() -> bool:
    return bool(
        config.KEYCLOAK_URL
        and config.KEYCLOAK_REALM
        and config.KEYCLOAK_CLIENT_ID
        and config.KEYCLOAK_CLIENT_SECRET
    )


def _issuer() -> str:
    return f"{config.KEYCLOAK_URL}/realms/{config.KEYCLOAK_REALM}"


def _callback_url() -> str:
    # OAuth đi qua Next.js (BFF): Keycloak redirect về
    # {frontend}/api/backend/auth/keycloak/callback, Next.js proxy sang
    # endpoint này. Redirect URI này phải đăng ký trong realm (client
    # awing-web) thì Keycloak mới chấp nhận.
    frontend = config.FRONTEND_ORIGINS[0] if config.FRONTEND_ORIGINS else "http://localhost:3000"
    return f"{frontend}/api/backend/auth/keycloak/callback"


def _not_configured():
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "AUTH_NOT_CONFIGURED",
                "message": "Đăng nhập Keycloak chưa được cấu hình: thiếu KEYCLOAK_URL, KEYCLOAK_REALM, KEYCLOAK_CLIENT_ID hoặc KEYCLOAK_CLIENT_SECRET.",
            }
        },
    )


def _error(status: int, code: str, message: str):
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _get_http_client() -> httpx.Client:
    """Factory để test monkeypatch được (httpx MockTransport).

    trust_env=False: bỏ qua biến proxy của host. Biến no_proxy mặc định
    trên một số máy chứa IPv6 dạng [::1] làm httpx lỗi
    `InvalidURL: Invalid port: ':1]'` khi gọi Keycloak local — BE gọi
    thẳng Keycloak, không cần proxy.
    """
    return httpx.Client(timeout=15.0, trust_env=False)


def get_discovery(client: httpx.Client) -> dict:
    """Discovery document của realm (có cache 1h trong bộ nhớ)."""
    now = time.monotonic()
    cached = _discovery_cache.get("doc")
    if cached is not None and now - _discovery_cache.get("at", 0.0) < _DISCOVERY_TTL_SECONDS:
        return cached
    url = f"{_issuer()}/.well-known/openid-configuration"
    resp = client.get(url)
    resp.raise_for_status()
    doc = resp.json()
    for key in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint"):
        if not doc.get(key):
            raise ValueError(f"Discovery thiếu {key}.")
    _discovery_cache["at"] = now
    _discovery_cache["doc"] = doc
    return doc


def upsert_oidc_user(conn: sqlite3.Connection, sub: str, email: str, name, picture):
    """Link-by-email (kiến trúc Lead↔User §5): identity đã có → user đó;
    email đã có user → link thêm identity; chưa có → tạo user mới.
    Trả (user_row, created: bool). Tài khoản đã xoá (status='deleted')
    thì từ chối — xoá là cuối cùng (NĐ 13), không tự hồi sinh.
    """
    email_norm = email.strip().lower()
    row = conn.execute(
        "SELECT u.* FROM user_identities i JOIN users u ON u.id = i.user_id "
        "WHERE i.provider = 'oidc' AND i.provider_sub = ?",
        (sub,),
    ).fetchone()
    if row is not None:
        if row["status"] == "deleted":
            return None, False
        conn.execute(
            "UPDATE users SET name = COALESCE(?, name), picture = COALESCE(?, picture), "
            "last_login_at = datetime('now') WHERE id = ?",
            (name, picture, row["id"]),
        )
        conn.commit()
        return conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone(), False
    user = conn.execute("SELECT * FROM users WHERE email = ?", (email_norm,)).fetchone()
    if user is not None:
        if user["status"] == "deleted":
            return None, False
        conn.execute(
            "INSERT OR IGNORE INTO user_identities (user_id, provider, provider_sub) "
            "VALUES (?, 'oidc', ?)",
            (user["id"], sub),
        )
        conn.execute(
            "UPDATE users SET name = COALESCE(?, name), picture = COALESCE(?, picture), "
            "last_login_at = datetime('now') WHERE id = ?",
            (name, picture, user["id"]),
        )
        conn.commit()
        access_log.log_identity_audit(
            email_norm, "account_linked", {"provider": "oidc", "user_id": user["id"]}
        )
        return conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone(), False
    cur = conn.execute(
        "INSERT INTO users (email, name, picture, auth_provider, account_type, "
        "email_verified, status, last_login_at) "
        "VALUES (?, ?, ?, 'oidc', 'prospect', 1, 'active', datetime('now'))",
        (email_norm, name, picture),
    )
    user_id = cur.lastrowid
    conn.execute(
        "INSERT INTO user_identities (user_id, provider, provider_sub) VALUES (?, 'oidc', ?)",
        (user_id, sub),
    )
    conn.commit()
    access_log.log_identity_audit(
        email_norm, "account_created", {"provider": "oidc", "user_id": user_id}
    )
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone(), True


@router.get("/api/auth/keycloak")
def auth_keycloak(request: Request):
    if not _keycloak_configured():
        return _not_configured()
    # Chưa có email ở bước này (chưa qua IdP) nên giới hạn theo IP.
    if rate_limit.limited(
        "keycloak-login:" + rate_limit.ip_key(request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
    ):
        return _error(429, "RATE_LIMITED", "Đăng nhập quá nhanh, thử lại sau 1 phút.")
    try:
        with _get_http_client() as client:
            discovery = get_discovery(client)
    except Exception:  # noqa: BLE001 - Keycloak chưa chạy / sai URL
        logger.exception("Keycloak discovery thất bại")
        return _error(502, "OAUTH_DISCOVERY_FAILED", "Không kết nối được Keycloak.")
    state = secrets.token_urlsafe(16)
    params = {
        "client_id": config.KEYCLOAK_CLIENT_ID,
        "redirect_uri": _callback_url(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
    }
    url = f"{discovery['authorization_endpoint']}?{urllib.parse.urlencode(params)}"
    response = RedirectResponse(url)
    response.set_cookie(
        _STATE_COOKIE, state, httponly=True, samesite="lax", max_age=600, path="/"
    )
    return response


@router.get("/api/auth/keycloak/callback")
def auth_keycloak_callback(
    request: Request,
    code: str = "",
    error: str = "",
    state: str = "",
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    if error:
        return _error(400, "OAUTH_DENIED", "Keycloak từ chối đăng nhập.")
    expected_state = request.cookies.get(_STATE_COOKIE)
    if not state or not expected_state or state != expected_state:
        return _error(400, "OAUTH_STATE_MISMATCH", "Phiên đăng nhập không hợp lệ, thử lại.")
    if not code:
        return _error(400, "OAUTH_NO_CODE", "Thiếu mã xác thực từ Keycloak.")
    if not _keycloak_configured():
        return _not_configured()
    if rate_limit.limited(
        "keycloak-login:" + rate_limit.ip_key(request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
    ):
        return _error(429, "RATE_LIMITED", "Đăng nhập quá nhanh, thử lại sau 1 phút.")
    try:
        with _get_http_client() as client:
            discovery = get_discovery(client)
            token_resp = client.post(
                discovery["token_endpoint"],
                auth=(config.KEYCLOAK_CLIENT_ID, config.KEYCLOAK_CLIENT_SECRET),
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": _callback_url(),
                },
            )
            token_resp.raise_for_status()
            token = token_resp.json()
            access_token = token.get("access_token")
            if not access_token:
                return _error(502, "OAUTH_TOKEN_FAILED", "Keycloak không trả access token.")
            info_resp = client.get(
                discovery["userinfo_endpoint"],
                headers={"Authorization": f"Bearer {access_token}"},
            )
            info_resp.raise_for_status()
            userinfo = info_resp.json()
    except httpx.HTTPStatusError as exc:
        logger.warning("Keycloak token/userinfo lỗi HTTP %s", exc.response.status_code)
        return _error(502, "OAUTH_TOKEN_FAILED", "Không đổi được mã xác thực với Keycloak.")
    except Exception:  # noqa: BLE001 - lỗi mạng/discovery
        logger.exception("Keycloak callback thất bại")
        return _error(502, "OAUTH_TOKEN_FAILED", "Không kết nối được Keycloak.")
    sub = str(userinfo.get("sub", ""))
    email = str(userinfo.get("email", ""))
    if not sub or not email:
        return _error(502, "OAUTH_USERINFO_FAILED", "Keycloak không trả đủ thông tin người dùng.")
    if userinfo.get("email_verified") is False:
        return _error(400, "OAUTH_EMAIL_UNVERIFIED", "Email Keycloak chưa được xác minh.")
    user, _created = upsert_oidc_user(
        conn, sub, email, userinfo.get("name"), userinfo.get("picture")
    )
    if user is None:
        return _error(403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ.")
    token_jwt = issue_user_token(user["id"], user["email"], user["account_type"] or "prospect")
    frontend = config.FRONTEND_ORIGINS[0] if config.FRONTEND_ORIGINS else "http://localhost:3000"
    response = RedirectResponse(f"{frontend}/?auth_token={token_jwt}")
    response.delete_cookie(_STATE_COOKIE, path="/")
    return response
