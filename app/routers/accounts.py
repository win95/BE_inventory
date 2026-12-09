"""Đăng ký tài khoản từ lead (BE 40, ACC-01) + đăng nhập mật khẩu (BE 39; BE 40c)."""

import logging
import time

import httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access_log, kc_cache, keycloak_admin, rate_limit
from ..accounts_service import ConversionError, convert_lead, is_email_deleted
from ..core import config
from ..core.errors import error_response as _error
from ..core.exceptions import InvalidTokenError
from ..dependencies.auth import get_session, resolve_identity
from ..dependencies.rate_limit import check_rate_limit
from ..keycloak_admin import KeycloakUnavailable, KeycloakValidationError
from ..repositories import leads as leads_repo
from ..schemas import AccountCreatePayload, LoginPayload
from ..tokens import issue_user_token

logger = logging.getLogger("awing.backend.accounts")

router = APIRouter()


def _kc_unavailable():
    return _error(
        503,
        "KEYCLOAK_UNAVAILABLE",
        "Dịch vụ đăng nhập chưa sẵn sàng, thử lại sau.",
    )


def _get_http_client() -> httpx.AsyncClient:
    """Factory để test monkeypatch được (httpx MockTransport)."""
    return httpx.AsyncClient(timeout=15.0, trust_env=False)


async def _lead_id_for_sub(session: AsyncSession, keycloak_sub: str) -> int | None:
    """Lead đã link với Keycloak sub này (để trả leadId cho FE)."""
    row = await leads_repo.get_by_converted_sub(session, keycloak_sub)
    return row["id"] if row is not None else None


async def _account_type_for_sub(keycloak_sub: str) -> str:
    """account_type từ role realm của user (có `customer` → customer)."""
    roles = await keycloak_admin.get_roles(keycloak_sub)
    return keycloak_admin.account_type_from_roles(roles)


def _user_body(kc_user: dict, account_type: str, lead_id: int | None) -> dict:
    return {
        "id": kc_user["id"],
        "email": kc_user.get("email"),
        "name": kc_user.get("firstName") or kc_user.get("username"),
        "accountType": account_type,
        "authProvider": "keycloak",
        "leadId": lead_id,
    }


@router.post("/v1/accounts", status_code=201)
async def post_account(
    payload: AccountCreatePayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    if resp := await check_rate_limit(
        "register:" + rate_limit.ip_key(request),
        config.REGISTER_RATE_LIMIT_PER_MINUTE,
        message="Đăng ký quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    try:
        identity = await resolve_identity(request, session)
    except InvalidTokenError as exc:
        return _error(401, "INVALID_TOKEN", str(exc))
    if identity.tier != "lead" or identity.lead_id is None:
        return _error(401, "LEAD_TOKEN_INVALID", "Cần token lead hợp lệ (sau OTP).")
    lead = await leads_repo.get_by_id(session, identity.lead_id)
    if lead is None:
        return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy lead này.")
    if not lead["verified"]:
        # Lead chưa xác thực thì cho tồn tại (sales có thể cần inquiry
        # mới) nhưng KHÔNG tự chuyển đổi — OTP mới chứng minh sở hữu email.
        return _error(403, "LEAD_NOT_VERIFIED", "Lead chưa xác thực OTP, không thể tạo tài khoản.")
    lead_email = (lead["email"] or "").strip().lower()
    if await is_email_deleted(session, lead_email):
        return _error(403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ.")
    # Email muốn đăng ký (FE điền sẵn từ lead). Khác email của lead:
    # - email đó đã có tài khoản Keycloak → 409 ACCOUNT_EXISTS (token
    #   lead không chứng minh sở hữu email khác);
    # - email đó chưa có tài khoản → 400 (không đăng ký hộ email chưa OTP).
    # Minor 4: 2 mã khác nhau tạo oracle hẹp về sự tồn tại của tài khoản
    # — chấp nhận được vì cần lead token hợp lệ (đã OTP) mới gọi được
    # tới đây, và FE cần phân biệt 2 trường hợp để dẫn user đúng chỗ.
    if payload.email:
        want_email = payload.email.strip().lower()
        if want_email != lead_email:
            try:
                other = await keycloak_admin.get_user_by_email(want_email)
            except KeycloakUnavailable:
                return _kc_unavailable()
            if other is not None:
                return _error(409, "ACCOUNT_EXISTS", "Email này đã có tài khoản, đăng nhập thay vì đăng ký.")
            return _error(400, "EMAIL_MISMATCH", "Email đăng ký phải là email của lead đã xác thực.")
    if lead["converted_keycloak_sub"] is not None:
        # BE 40b: pipeline đã chuyển đổi lead lúc verify — endpoint này
        # lũy đẳng: gọi lại trả tài khoản đã có thay vì 409 (tránh tạo
        # trùng; /signup sau verify cần đường này để đặt mật khẩu). Kèm
        # password thì đặt lại mật khẩu Keycloak.
        try:
            kc_user = await keycloak_admin.get_user(lead["converted_keycloak_sub"])
        except KeycloakUnavailable:
            return _kc_unavailable()
        if kc_user is None:
            return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy tài khoản đã chuyển đổi.")
        if not kc_user.get("enabled", True):
            return _error(403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ.")
        if payload.password:
            try:
                await keycloak_admin.set_password(kc_user["id"], payload.password)
            except KeycloakValidationError as exc:
                # Minor 7: mật khẩu vi phạm passwordPolicy → 400.
                return _error(400, "KEYCLOAK_VALIDATION", str(exc))
            except KeycloakUnavailable:
                return _kc_unavailable()
        try:
            account_type = await _account_type_for_sub(kc_user["id"])
        except KeycloakUnavailable:
            # Minor 2: roles đọc lỗi → fail-closed 503 (không đoán prospect).
            return _kc_unavailable()
        token = issue_user_token(kc_user["id"], lead_email, account_type)
        return {
            "user": _user_body(kc_user, account_type, lead["id"]),
            "token": token,
            "linked": True,
        }
    try:
        # Chuyển đổi thủ công: email_verified=True (lead token đã chứng
        # minh sở hữu email qua OTP); khác pipeline BE 40b (tạo xong vẫn
        # chờ click link kích hoạt mới thành True).
        kc_user, created = await convert_lead(
            session, lead, password=payload.password, email_verified=True
        )
    except ConversionError as exc:
        return _error(exc.status, exc.code, exc.message)
    except KeycloakValidationError as exc:
        # Minor 7: mật khẩu vi phạm passwordPolicy → 400.
        return _error(400, "KEYCLOAK_VALIDATION", str(exc))
    except KeycloakUnavailable:
        return _kc_unavailable()
    except Exception:
        logger.exception("POST /v1/accounts lead #%s thất bại", lead["id"])
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    await access_log.log_identity_audit(
        lead_email,
        "account_created" if created else "account_linked",
        {"lead_id": lead["id"], "keycloak_sub": kc_user["id"]},
    )
    try:
        account_type = await _account_type_for_sub(kc_user["id"])
    except KeycloakUnavailable:
        # Minor 2: roles đọc lỗi → fail-closed 503 (không đoán prospect).
        return _kc_unavailable()
    token = issue_user_token(kc_user["id"], lead_email, account_type)
    return {
        "user": _user_body(kc_user, account_type, lead["id"]),
        "token": token,
        "linked": not created,
    }


@router.post("/v1/auth/login")
async def post_login(
    payload: LoginPayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Đăng nhập bằng mật khẩu (BE 39; BE 40c: direct grant Keycloak)."""
    # BE 40c fix (M5): key đăng nhập = email + IP — các POST công khai
    # khác (lead/contact/newsletter/đăng ký sự kiện) cũng giới hạn theo
    # email nhưng CHUNG key "email:<addr>" (mẫu cũ R1); login đếm riêng
    # để lần tạo lead không ăn mất lượt đăng nhập của user vừa verify
    # xong (pipeline BE 40b: tạo lead → đăng nhập ngay bằng mật khẩu
    # ngẫu nhiên). Email-only cũ cho phép attacker biết 1 email thử 5
    # mật khẩu/phút mãi mãi và spray nhiều tài khoản song song không
    # chạm trần IP — key email+IP chặn cả hai.
    if resp := await check_rate_limit(
        rate_limit.login_key(payload.email, request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
        message="Đăng nhập quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    if not keycloak_admin._login_configured():
        return _kc_unavailable()
    email_norm = payload.email.strip().lower()
    token_url = (
        f"{config.KEYCLOAK_URL}/realms/{config.KEYCLOAK_REALM}"
        "/protocol/openid-connect/token"
    )
    userinfo_url = (
        f"{config.KEYCLOAK_URL}/realms/{config.KEYCLOAK_REALM}"
        "/protocol/openid-connect/userinfo"
    )
    try:
        async with _get_http_client() as client:
            token_resp = await client.post(
                token_url,
                data={
                    "grant_type": "password",
                    "client_id": config.KEYCLOAK_CLIENT_ID,
                    "client_secret": config.KEYCLOAK_CLIENT_SECRET,
                    "username": email_norm,
                    "password": payload.password,
                    "scope": "openid email profile",
                },
            )
            if token_resp.status_code in (400, 401):
                # Sai mật khẩu / không có credential / không tồn tại /
                # bị disable — đều là 401, không phân biệt.
                return _error(401, "INVALID_CREDENTIALS", "Email hoặc mật khẩu chưa đúng.")
            token_resp.raise_for_status()
            token = token_resp.json()
            access_token = token.get("access_token")
            if not access_token:
                return _kc_unavailable()
            info_resp = await client.get(
                userinfo_url,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            info_resp.raise_for_status()
            userinfo = info_resp.json()
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code in (400, 401):
            return _error(401, "INVALID_CREDENTIALS", "Email hoặc mật khẩu chưa đúng.")
        logger.warning("Keycloak login lỗi HTTP %s", exc.response.status_code if exc.response is not None else "?")
        return _kc_unavailable()
    except Exception:
        logger.warning("Keycloak login thất bại", exc_info=True)
        return _kc_unavailable()
    sub = str(userinfo.get("sub") or "")
    email = str(userinfo.get("email") or email_norm).strip().lower()
    if not sub or not email:
        return _kc_unavailable()
    # Nạp profile vào cache (best-effort): GET /v1/me ngay sau login ăn
    # cache, không gọi Keycloak nữa. Lỗi Admin API thì chỉ log.
    try:
        await keycloak_admin.get_user(sub)
    except Exception:  # noqa: BLE001 - cache warm-up best-effort
        logger.warning("Login: không nạp được profile %s vào cache", sub)
    account_type = keycloak_admin.account_type_from_userinfo(userinfo)
    token_jwt = issue_user_token(sub, email, account_type)
    return {
        "user": {
            "id": sub,
            "email": email,
            "name": userinfo.get("name"),
            "accountType": account_type,
            "authProvider": "keycloak",
            "leadId": await _lead_id_for_sub(session, sub),
        },
        "token": token_jwt,
    }


@router.post("/v1/auth/logout")
async def post_logout(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Đăng xuất: thu hồi BE JWT hiện tại (Redis `redis-be`, 01/12/2026)."""
    try:
        identity = await resolve_identity(
            request, session, check_tombstone=False, check_revoked=False
        )
    except InvalidTokenError as exc:
        return _error(401, "INVALID_TOKEN", str(exc))
    if identity.tier == "guest" or not identity.jti:
        if identity.tier == "guest":
            return _error(401, "INVALID_TOKEN", "Cần đăng nhập bằng tài khoản.")
        return {"loggedOut": True}
    ttl = 0
    if identity.exp:
        ttl = max(0, int(identity.exp - time.time()))
    if ttl > 0:
        await kc_cache.revoke_jti(identity.jti, ttl)
    return {"loggedOut": True}
