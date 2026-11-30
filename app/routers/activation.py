"""Kích hoạt tài khoản + đặt mật khẩu mới (BE 40b, pipeline lead → tài khoản;
BE 40c: mật khẩu nằm ở Keycloak).

GET /v1/auth/activate?token=... — kiểm tra link kích hoạt trong email:
token hợp lệ/chưa dùng/chưa hết hạn → 200 {email} (FE mở trang
/account/activate điền sẵn email); token lạ → 404, đã dùng → 410 USED,
hết hạn → 410 EXPIRED.
POST /v1/auth/activate {token, new_password} — kích hoạt: đặt mật khẩu
mới qua Keycloak Admin API (reset-password) + lật emailVerified=true +
đánh dấu token đã dùng. Keycloak lỗi → 503 KEYCLOAK_UNAVAILABLE (token
vẫn chưa dùng, user thử lại được); mật khẩu vi phạm passwordPolicy của
realm → 400 (Minor 7).
POST /v1/auth/resend-activation {email} (M4) — gửi lại email kích hoạt:
chỉ khi user Keycloak tồn tại VÀ emailVerified=false thì tạo mật khẩu
ngẫu nhiên mới + token kích hoạt mới + gửi email. Không tồn tại hoặc đã
kích hoạt rồi → vẫn 200 generic {ok: true}, không gửi gì (không lộ user
có tồn tại không).
POST /v1/auth/forgot-password {email} (M4) — quên mật khẩu: chỉ khi user
Keycloak tồn tại thì tạo mật khẩu ngẫu nhiên mới + gửi email chứa mật
khẩu mới (đăng nhập ngay được; đổi lại sau qua link kích hoạt). Không
tồn tại → vẫn 200 generic {ok: true}.

Rate limit 5/phút/IP cho activate (token là bí mật duy nhất trong request
nên giới hạn theo IP — chống đoán token; khác login giới hạn theo email);
5/phút/email cho resend-activation + forgot-password.
"""

import logging
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import config, db, keycloak_admin, rate_limit
from ..accounts_service import (
    ActivationTokenError,
    consume_activation_token,
    lookup_activation_token,
    resend_activation,
    reset_password,
)
from ..keycloak_admin import KeycloakUnavailable, KeycloakValidationError
from ..schemas import ActivatePayload, EmailOnlyPayload

logger = logging.getLogger("awing.backend.activation")

router = APIRouter()


def _error(status: int, code: str, message: str, details: dict | None = None):
    body: dict = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def _limited(request: Request):
    return rate_limit.limited(
        "activate:" + rate_limit.ip_key(request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
    )


@router.get("/v1/auth/activate")
def check_activation_token(
    request: Request,
    token: str = "",
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    if _limited(request):
        return _error(429, "RATE_LIMITED", "Thử quá nhanh, thử lại sau 1 phút.")
    try:
        _row, email, _sub = lookup_activation_token(conn, token)
    except ActivationTokenError as exc:
        return _error(exc.status, exc.code, exc.message)
    return {"email": email}


@router.post("/v1/auth/activate")
def activate_account(
    payload: ActivatePayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    if _limited(request):
        return _error(429, "RATE_LIMITED", "Thử quá nhanh, thử lại sau 1 phút.")
    try:
        token_row, email, keycloak_sub = lookup_activation_token(conn, payload.token)
    except ActivationTokenError as exc:
        return _error(exc.status, exc.code, exc.message)
    if not keycloak_sub:
        return _error(
            404, "ACTIVATION_TOKEN_NOT_FOUND", "Liên kết kích hoạt không đúng."
        )
    try:
        # Đặt mật khẩu Keycloak TRƯỚC rồi mới đánh dấu token đã dùng:
        # Keycloak lỗi thì token vẫn còn, user thử lại được.
        keycloak_admin.set_password(keycloak_sub, payload.new_password)
        keycloak_admin.set_email_verified(keycloak_sub, True)
    except KeycloakValidationError as exc:
        # Minor 7: mật khẩu vi phạm passwordPolicy của realm (vd ngắn
        # hơn policy) → 400 rõ ràng, không phải 503.
        return _error(400, "KEYCLOAK_VALIDATION", str(exc))
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dịch vụ kích hoạt chưa sẵn sàng, thử lại sau.",
        )
    consume_activation_token(conn, token_row)
    logger.info("Tài khoản %s kích hoạt qua link email", email)
    return {"activated": True, "email": email}


def _email_limited(request: Request, kind: str, email: str) -> bool:
    """Rate limit 5/phút/email cho resend-activation / forgot-password."""
    return rate_limit.limited(
        f"{kind}:" + rate_limit.email_key(email),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
    )


@router.post("/v1/auth/resend-activation")
def resend_activation_email(
    payload: EmailOnlyPayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    """Gửi lại email kích hoạt (M4).

    Chỉ khi user Keycloak tồn tại VÀ emailVerified=false thì tạo mật khẩu
    ngẫu nhiên mới + token kích hoạt mới + gửi email (mật khẩu + link).
    Không tồn tại hoặc đã kích hoạt rồi → vẫn 200 generic {ok: true},
    không gửi gì (không lộ user có tồn tại không).
    """
    email_norm = payload.email.strip().lower()
    if _email_limited(request, "resend-activation", email_norm):
        return _error(429, "RATE_LIMITED", "Thử quá nhanh, thử lại sau 1 phút.")
    try:
        kc_user = keycloak_admin.get_user_by_email(email_norm)
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dịch vụ chưa sẵn sàng, thử lại sau.",
        )
    if kc_user is None or kc_user.get("emailVerified"):
        return {"ok": True}
    try:
        resend_activation(conn, email_norm, kc_user["id"])
    except KeycloakValidationError as exc:
        return _error(400, "KEYCLOAK_VALIDATION", str(exc))
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dịch vụ chưa sẵn sàng, thử lại sau.",
        )
    return {"ok": True}


@router.post("/v1/auth/forgot-password")
def forgot_password(
    payload: EmailOnlyPayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    """Quên mật khẩu (M4).

    Chỉ khi user Keycloak tồn tại thì tạo mật khẩu ngẫu nhiên mới + gửi
    email chứa mật khẩu mới (đăng nhập ngay được; đổi lại sau qua link
    kích hoạt — chưa có endpoint đổi mật khẩu riêng trong đợt này).
    Không tồn tại → vẫn 200 generic {ok: true}, không gửi gì.
    """
    email_norm = payload.email.strip().lower()
    if _email_limited(request, "forgot-password", email_norm):
        return _error(429, "RATE_LIMITED", "Thử quá nhanh, thử lại sau 1 phút.")
    try:
        kc_user = keycloak_admin.get_user_by_email(email_norm)
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dịch vụ chưa sẵn sàng, thử lại sau.",
        )
    if kc_user is None:
        return {"ok": True}
    try:
        reset_password(conn, email_norm, kc_user["id"])
    except KeycloakValidationError as exc:
        return _error(400, "KEYCLOAK_VALIDATION", str(exc))
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dịch vụ chưa sẵn sàng, thử lại sau.",
        )
    return {"ok": True}
