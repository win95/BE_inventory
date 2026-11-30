"""Kích hoạt tài khoản + đặt mật khẩu mới (BE 40b, pipeline lead → tài khoản).

GET /v1/auth/activate?token=... — kiểm tra link kích hoạt trong email:
token hợp lệ/chưa dùng/chưa hết hạn → 200 {email} (FE mở trang
/account/activate điền sẵn email); token lạ → 404, đã dùng → 410 USED,
hết hạn → 410 EXPIRED.
POST /v1/auth/activate {token, new_password} — kích hoạt: email_verified
thành True + đặt mật khẩu mới (argon2id) + đánh dấu token đã dùng.

Rate limit 5/phút/IP cho cả hai (token là bí mật duy nhất trong request
nên giới hạn theo IP — chống đoán token; khác login giới hạn theo email).
"""

import logging
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import config, db, passwords, rate_limit
from ..accounts_service import (
    ActivationTokenError,
    consume_activation_token,
    lookup_activation_token,
)
from ..schemas import ActivatePayload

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
        _row, user = lookup_activation_token(conn, token)
    except ActivationTokenError as exc:
        return _error(exc.status, exc.code, exc.message)
    return {"email": user["email"]}


@router.post("/v1/auth/activate")
def activate_account(
    payload: ActivatePayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    if _limited(request):
        return _error(429, "RATE_LIMITED", "Thử quá nhanh, thử lại sau 1 phút.")
    try:
        token_row, user = lookup_activation_token(conn, payload.token)
    except ActivationTokenError as exc:
        return _error(exc.status, exc.code, exc.message)
    new_hash = passwords.hash_password(payload.new_password)
    consume_activation_token(conn, token_row, new_hash)
    logger.info("Tài khoản %s kích hoạt qua link email", user["email"])
    return {"activated": True, "email": user["email"]}
