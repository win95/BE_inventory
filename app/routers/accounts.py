"""Đăng ký tài khoản từ lead (BE 40, ACC-01) + đăng nhập mật khẩu (BE 39; BE 40c).

BE 40c: Keycloak làm hết identity, BE không lưu user nữa.

POST /v1/accounts — chuyển đổi lead → tài khoản Keycloak trong MỘT
transaction DB (link lead bằng converted_keycloak_sub + seed grants +
queue CRM account_created UPDATE + audit). Logic chuyển đổi nằm ở
app/accounts_service.py::convert_lead — endpoint này và pipeline sau OTP
verify (BE 40b) cùng gọi, không copy logic.

POST /v1/auth/login — BE kiểm tra mật khẩu bằng cách gọi Keycloak token
endpoint với grant `password` (direct grant, client awing-web) rồi gọi
userinfo để lấy email + roles → phát BE JWT 24h. BE không hash mật khẩu
nữa. Direct grant đã deprecated ở OAuth 2.1 — chọn mẫu này để giữ nguyên
form đăng nhập của FE (xem docs/r2-3-auth.md §BE 40c); phương án thay thế
là redirect sang trang đăng nhập Keycloak (luồng OIDC đã có).

Sai mật khẩu / user không có credential mật khẩu / không có tài khoản
đều → 401 INVALID_CREDENTIALS (không lộ user tồn tại hay không).
Keycloak chưa cấu hình hoặc gọi lỗi → 503 KEYCLOAK_UNAVAILABLE.

Luật gộp (kiến trúc Lead↔User §5):
- Lead đã xác thực + chưa có user Keycloak + có password → tạo user mới
  qua Admin API với mật khẩu đó.
- Lead đã xác thực + chưa có user + không password → tạo tài khoản
  Keycloak không đặt mật khẩu (đăng nhập mật khẩu trả 401
  INVALID_CREDENTIALS cho tới khi đặt mật khẩu qua link kích hoạt;
  đăng nhập OIDC vẫn được).
- Lead đã xác thực + đã có user → LINK (200), không tạo mới.
- Lead chưa xác thực → 403 LEAD_NOT_VERIFIED (không tự chuyển đổi;
  OTP đã chứng minh sở hữu email mới được link).
- Gọi lại sau khi lead đã chuyển đổi (pipeline BE 40b đã chuyển lúc
  verify) → LŨY ĐẲNG: trả tài khoản đã có (linked:true), không 409.
  Kèm password thì đặt lại mật khẩu Keycloak.
  Tài khoản đã xoá → 403 ACCOUNT_DELETED (xoá là cuối cùng, NĐ 13).
"""

import logging
import sqlite3
import time

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import access_log, config, db, kc_cache, keycloak_admin, rate_limit
from ..accounts_service import ConversionError, convert_lead, is_email_deleted
from ..data_api.tiers import InvalidTokenError, resolve_identity
from ..keycloak_admin import KeycloakUnavailable, KeycloakValidationError
from ..schemas import AccountCreatePayload, LoginPayload
from ..tokens import issue_user_token

logger = logging.getLogger("awing.backend.accounts")

router = APIRouter()


def _error(status: int, code: str, message: str, details: dict | None = None):
    body: dict = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def _kc_unavailable():
    return _error(
        503,
        "KEYCLOAK_UNAVAILABLE",
        "Dịch vụ đăng nhập chưa sẵn sàng, thử lại sau.",
    )


def _get_http_client() -> httpx.Client:
    """Factory để test monkeypatch được (httpx MockTransport).

    trust_env=False: bỏ qua biến proxy của host (xem keycloak_admin).
    """
    return httpx.Client(timeout=15.0, trust_env=False)


def _lead_id_for_sub(conn: sqlite3.Connection, keycloak_sub: str) -> int | None:
    """Lead đã link với Keycloak sub này (để trả leadId cho FE)."""
    row = conn.execute(
        "SELECT id FROM leads WHERE converted_keycloak_sub = ?",
        (keycloak_sub,),
    ).fetchone()
    return row["id"] if row is not None else None


def _account_type_for_sub(keycloak_sub: str) -> str:
    """account_type từ role realm của user (có `customer` → customer).

    BE 40c fix (Minor 2): roles đọc lỗi thì FAIL-CLOSED — để
    KeycloakUnavailable lan ra cho caller trả 503, KHÔNG đoán mò
    "prospect" rồi phát JWT với account_type sai (quyền dữ liệu theo
    account_type sẽ sai theo)."""
    roles = keycloak_admin.get_roles(keycloak_sub)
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
def post_account(
    payload: AccountCreatePayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    if rate_limit.limited(
        "register:" + rate_limit.ip_key(request),
        config.REGISTER_RATE_LIMIT_PER_MINUTE,
    ):
        return _error(429, "RATE_LIMITED", "Đăng ký quá nhanh, thử lại sau 1 phút.")
    try:
        identity = resolve_identity(request, conn)
    except InvalidTokenError as exc:
        return _error(401, "INVALID_TOKEN", str(exc))
    if identity.tier != "lead" or identity.lead_id is None:
        return _error(401, "LEAD_TOKEN_INVALID", "Cần token lead hợp lệ (sau OTP).")
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (identity.lead_id,)).fetchone()
    if lead is None:
        return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy lead này.")
    if not lead["verified"]:
        # Lead chưa xác thực thì cho tồn tại (sales có thể cần inquiry
        # mới) nhưng KHÔNG tự chuyển đổi — OTP mới chứng minh sở hữu email.
        return _error(403, "LEAD_NOT_VERIFIED", "Lead chưa xác thực OTP, không thể tạo tài khoản.")
    lead_email = (lead["email"] or "").strip().lower()
    if is_email_deleted(conn, lead_email):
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
                other = keycloak_admin.get_user_by_email(want_email)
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
            kc_user = keycloak_admin.get_user(lead["converted_keycloak_sub"])
        except KeycloakUnavailable:
            return _kc_unavailable()
        if kc_user is None:
            return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy tài khoản đã chuyển đổi.")
        if not kc_user.get("enabled", True):
            return _error(403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ.")
        if payload.password:
            try:
                keycloak_admin.set_password(kc_user["id"], payload.password)
            except KeycloakValidationError as exc:
                # Minor 7: mật khẩu vi phạm passwordPolicy → 400.
                return _error(400, "KEYCLOAK_VALIDATION", str(exc))
            except KeycloakUnavailable:
                return _kc_unavailable()
        try:
            account_type = _account_type_for_sub(kc_user["id"])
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
        kc_user, created = convert_lead(
            conn, lead, password=payload.password, email_verified=True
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
    access_log.log_identity_audit(
        lead_email,
        "account_created" if created else "account_linked",
        {"lead_id": lead["id"], "keycloak_sub": kc_user["id"]},
    )
    try:
        account_type = _account_type_for_sub(kc_user["id"])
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
def post_login(
    payload: LoginPayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    """Đăng nhập bằng mật khẩu (BE 39; BE 40c: direct grant Keycloak).

    BE POST grant `password` tới Keycloak token endpoint (client
    awing-web) → Keycloak kiểm tra mật khẩu → BE gọi userinfo lấy email
    + roles → phát BE JWT 24h. Không kiểm tra `email_verified`: tài
    khoản pipeline tạo ra đăng nhập được bằng mật khẩu ngẫu nhiên ngay cả
    khi chưa click link kích hoạt (quyết định tran 30/11/2026).

    Không lộ user tồn tại hay không: Keycloak trả 400/401 (sai mật khẩu,
    user không có credential mật khẩu, user không tồn tại, user bị
    disable) đều → 401 INVALID_CREDENTIALS. Keycloak 5xx / lỗi mạng /
    chưa cấu hình → 503 KEYCLOAK_UNAVAILABLE.
    """
    # BE 40c fix (M5): key đăng nhập = email + IP — các POST công khai
    # khác (lead/contact/newsletter/đăng ký sự kiện) cũng giới hạn theo
    # email nhưng CHUNG key "email:<addr>" (mẫu cũ R1); login đếm riêng
    # để lần tạo lead không ăn mất lượt đăng nhập của user vừa verify
    # xong (pipeline BE 40b: tạo lead → đăng nhập ngay bằng mật khẩu
    # ngẫu nhiên). Email-only cũ cho phép attacker biết 1 email thử 5
    # mật khẩu/phút mãi mãi và spray nhiều tài khoản song song không
    # chạm trần IP — key email+IP chặn cả hai.
    if rate_limit.limited(
        rate_limit.login_key(payload.email, request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
    ):
        return _error(429, "RATE_LIMITED", "Đăng nhập quá nhanh, thử lại sau 1 phút.")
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
        with _get_http_client() as client:
            token_resp = client.post(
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
            info_resp = client.get(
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
    except Exception:  # noqa: BLE001 - lỗi mạng
        logger.warning("Keycloak login thất bại", exc_info=True)
        return _kc_unavailable()
    sub = str(userinfo.get("sub") or "")
    email = str(userinfo.get("email") or email_norm).strip().lower()
    if not sub or not email:
        return _kc_unavailable()
    # Nạp profile vào cache (best-effort): GET /v1/me ngay sau login ăn
    # cache, không gọi Keycloak nữa. Lỗi Admin API thì chỉ log.
    try:
        keycloak_admin.get_user(sub)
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
            "leadId": _lead_id_for_sub(conn, sub),
        },
        "token": token_jwt,
    }


@router.post("/v1/auth/logout")
def post_logout(
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    """Đăng xuất: thu hồi BE JWT hiện tại (Redis `redis-be`, 01/12/2026).

    Ghi `jti` của token vào denylist với TTL = thời gian còn lại của JWT
    — token cũ 401 ngay ở cả `/v1/me/*` lẫn `/v1/*` (check trong
    `tiers.resolve_identity`). Không token / token sai / token hết hạn →
    401 (không có gì để thu hồi). Token hợp lệ nhưng không có `jti`
    (token cũ phát trước khi có jti) → vẫn 200, không có gì để thu hồi.
    Logout lũy đẳng: gọi lại với token đã thu hồi vẫn 200 (bỏ qua check
    denylist khi xác thực ở đây — token hết hạn thật thì decode fail
    → 401 như thường).
    Redis tắt/chết → ghi vào fallback bộ nhớ (chỉ có tác dụng trên
    worker này; đa worker bắt buộc Redis — xem docs/r2-3-auth.md §Redis).
    """
    try:
        identity = resolve_identity(
            request, conn, check_tombstone=False, check_revoked=False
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
        kc_cache.revoke_jti(identity.jti, ttl)
    return {"loggedOut": True}
