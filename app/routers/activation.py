"""Kích hoạt tài khoản + đặt mật khẩu mới (BE 40b, pipeline lead → tài khoản;"""

import logging

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .. import keycloak_admin, rate_limit
from ..accounts_service import (
    ActivationTokenError,
    consume_activation_token,
    lookup_activation_token,
    resend_activation,
    reset_password,
)
from ..core import config
from ..core.errors import error_response as _error
from ..dependencies.auth import get_session
from ..dependencies.rate_limit import check_rate_limit
from ..keycloak_admin import KeycloakUnavailable, KeycloakValidationError
from ..schemas import ActivatePayload, EmailOnlyPayload

logger = logging.getLogger("awing.backend.activation")

router = APIRouter()


@router.get("/v1/auth/activate")
async def check_activation_token(
    request: Request,
    token: str = "",
    session: AsyncSession = Depends(get_session),
):
    if resp := await check_rate_limit(
        "activate:" + rate_limit.ip_key(request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
        message="Thử quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    try:
        _row, email, _sub = await lookup_activation_token(session, token)
    except ActivationTokenError as exc:
        return _error(exc.status, exc.code, exc.message)
    return {"email": email}


@router.post("/v1/auth/activate")
async def activate_account(
    payload: ActivatePayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    if resp := await check_rate_limit(
        "activate:" + rate_limit.ip_key(request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
        message="Thử quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    try:
        token_row, email, keycloak_sub = await lookup_activation_token(session, payload.token)
    except ActivationTokenError as exc:
        return _error(exc.status, exc.code, exc.message)
    if not keycloak_sub:
        return _error(
            404, "ACTIVATION_TOKEN_NOT_FOUND", "Liên kết kích hoạt không đúng."
        )
    try:
        # Đặt mật khẩu Keycloak TRƯỚC rồi mới đánh dấu token đã dùng:
        # Keycloak lỗi thì token vẫn còn, user thử lại được.
        await keycloak_admin.set_password(keycloak_sub, payload.new_password)
        await keycloak_admin.set_email_verified(keycloak_sub, True)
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
    await consume_activation_token(session, token_row)
    logger.info("Tài khoản %s kích hoạt qua link email", email)
    return {"activated": True, "email": email}


@router.post("/v1/auth/resend-activation")
async def resend_activation_email(
    payload: EmailOnlyPayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Gửi lại email kích hoạt (M4)."""
    email_norm = payload.email.strip().lower()
    if resp := await check_rate_limit(
        "resend-activation:" + rate_limit.email_key(email_norm),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
        message="Thử quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    try:
        kc_user = await keycloak_admin.get_user_by_email(email_norm)
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dịch vụ chưa sẵn sàng, thử lại sau.",
        )
    if kc_user is None or kc_user.get("emailVerified"):
        return {"ok": True}
    try:
        await resend_activation(session, email_norm, kc_user["id"])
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
async def forgot_password(
    payload: EmailOnlyPayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Quên mật khẩu (M4)."""
    email_norm = payload.email.strip().lower()
    if resp := await check_rate_limit(
        "forgot-password:" + rate_limit.email_key(email_norm),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
        message="Thử quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    try:
        kc_user = await keycloak_admin.get_user_by_email(email_norm)
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dịch vụ chưa sẵn sàng, thử lại sau.",
        )
    if kc_user is None:
        return {"ok": True}
    try:
        await reset_password(session, email_norm, kc_user["id"])
    except KeycloakValidationError as exc:
        return _error(400, "KEYCLOAK_VALIDATION", str(exc))
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dịch vụ chưa sẵn sàng, thử lại sau.",
        )
    return {"ok": True}
