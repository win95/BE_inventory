"""Đăng nhập Keycloak OIDC (BE 39, D-R2-04: Keycloak tự host; BE 40c).

BE 40c: Keycloak làm hết identity, BE không lưu user nữa — callback chỉ
đổi code lấy token, lấy userinfo, suy account_type từ roles rồi phát JWT
24h của BE {type:"user", sub:<keycloak-sub>, email, account_type} và
redirect về Frontend kèm ?auth_token=. BE không giữ token của IdP; FE
cũng không. Không còn upsert users/user_identities, không còn tạo tài
khoản ở BE: tài khoản đã nằm ở Keycloak (pipeline tạo, hoặc admin tạo).

Tài khoản đã xoá (DELETE /v1/me) thì không tự hồi sinh bằng OIDC — xoá
là cuối cùng (NĐ 13): callback kiểm tra bảng deleted_accounts theo email
và từ chối 403 ACCOUNT_DELETED.

Keycloak chạy trong Compose ở repo FE (docker-compose.yml: keycloak +
keycloak-db, realm `awing`, client `awing-web`); BE chạy trên host nên
KEYCLOAK_URL là địa chỉ Keycloak publish ra host (mặc định 8080).
Redirect URI đăng ký trong realm: {FRONTEND_ORIGIN}/api/backend/api/auth/keycloak/callback.

Chưa cấu hình (thiếu 1 trong 4 biến KEYCLOAK_*) thì endpoint trả 503
AUTH_NOT_CONFIGURED, không crash.

Keycloak KHÔNG chạy được trên VM này (không có Docker) nên luồng thật chưa
verify live ở đây — code test bằng OIDC mock (httpx MockTransport, xem
tests/test_r2_3_auth.py) và ghi rõ bước live-verify trong docs/r2-3-auth.md.
"""

import logging
import secrets
import urllib.parse

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from .. import kc_cache, keycloak_admin, rate_limit
from ..accounts_service import is_email_deleted
from ..core import config
from ..core.errors import error_response as _error
from ..dependencies.auth import get_session
from ..dependencies.rate_limit import check_rate_limit
from ..schemas import ErrorResponse  # noqa: F401  (giữ response_model như auth.py cũ)
from ..tokens import issue_user_token

logger = logging.getLogger("awing.backend.auth_keycloak")

router = APIRouter()

# Tên cookie lưu `state` chống login CSRF. Trước BE 40c, Google dùng chung
# tên này (app/routers/auth.py đã xoá); giờ chỉ còn Keycloak dùng.
_STATE_COOKIE = "oauth_state"

# Discovery document cache trên Redis (kc_cache, TTL
# KC_DISCOVERY_CACHE_TTL_SECONDS = 3600s mặc định) + fallback bộ nhớ —
# không còn dict riêng ở đây (chia sẻ giữa các worker).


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
    # {frontend}/api/backend/api/auth/keycloak/callback. BFF proxy chỉ
    # bỏ tiền tố /api/backend rồi forward phần còn lại sang BE, nên URL
    # phía browser phải mang đủ đường dẫn BE (/api/auth/...) sau tiền tố
    # thì mới tới endpoint này (URL cũ thiếu /api đã 404 — bug phát hiện
    # khi nối FE Login 2026-12-01). Redirect URI này phải đăng ký trong
    # realm (client awing-web) thì Keycloak mới chấp nhận.
    frontend = config.FRONTEND_ORIGINS[0] if config.FRONTEND_ORIGINS else "http://localhost:3000"
    return f"{frontend}/api/backend/api/auth/keycloak/callback"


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


def _get_http_client() -> httpx.AsyncClient:
    """Factory để test monkeypatch được (httpx MockTransport).

    trust_env=False: bỏ qua biến proxy của host. Biến no_proxy mặc định
    trên một số máy chứa IPv6 dạng [::1] làm httpx lỗi
    `InvalidURL: Invalid port: ':1]'` khi gọi Keycloak local — BE gọi
    thẳng Keycloak, không cần proxy.
    """
    return httpx.AsyncClient(timeout=15.0, trust_env=False)


async def get_discovery(client: httpx.AsyncClient) -> dict:
    """Discovery document của realm (cache Redis 1h + fallback bộ nhớ)."""
    cached = await kc_cache.get_discovery()
    if cached is not None:
        return cached
    url = f"{_issuer()}/.well-known/openid-configuration"
    resp = await client.get(url)
    resp.raise_for_status()
    doc = resp.json()
    for key in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint"):
        if not doc.get(key):
            raise ValueError(f"Discovery thiếu {key}.")
    await kc_cache.set_discovery(doc)
    return doc


@router.get("/api/auth/keycloak")
async def auth_keycloak(request: Request):
    if not _keycloak_configured():
        return _not_configured()
    # Chưa có email ở bước này (chưa qua IdP) nên giới hạn theo IP.
    if resp := await check_rate_limit(
        "keycloak-login:" + rate_limit.ip_key(request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
        message="Đăng nhập quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    try:
        async with _get_http_client() as client:
            discovery = await get_discovery(client)
    except Exception:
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
    # Minor 9: Secure chỉ khi request tới bằng https (production qua
    # proxy TLS); http ở localhost dev thì False (cookie Secure trên
    # http sẽ bị trình duyệt bỏ, login OIDC local hỏng). Lưu ý: sau
    # proxy, request.url.scheme chỉ đúng khi uvicorn chạy với
    # --proxy-headers (X-Forwarded-Proto) — không thì BE luôn thấy http.
    response.set_cookie(
        _STATE_COOKIE,
        state,
        httponly=True,
        samesite="lax",
        max_age=600,
        path="/",
        secure=request.url.scheme == "https",
    )
    return response


@router.get("/api/auth/keycloak/callback")
async def auth_keycloak_callback(
    request: Request,
    code: str = "",
    error: str = "",
    state: str = "",
    session: AsyncSession = Depends(get_session),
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
    if resp := await check_rate_limit(
        "keycloak-login:" + rate_limit.ip_key(request),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
        message="Đăng nhập quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    try:
        async with _get_http_client() as client:
            discovery = await get_discovery(client)
            token_resp = await client.post(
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
            info_resp = await client.get(
                discovery["userinfo_endpoint"],
                headers={"Authorization": f"Bearer {access_token}"},
            )
            info_resp.raise_for_status()
            userinfo = info_resp.json()
    except httpx.HTTPStatusError as exc:
        logger.warning("Keycloak token/userinfo lỗi HTTP %s", exc.response.status_code)
        return _error(502, "OAUTH_TOKEN_FAILED", "Không đổi được mã xác thực với Keycloak.")
    except Exception:
        logger.exception("Keycloak callback thất bại")
        return _error(502, "OAUTH_TOKEN_FAILED", "Không kết nối được Keycloak.")
    sub = str(userinfo.get("sub", ""))
    email = str(userinfo.get("email", ""))
    if not sub or not email:
        return _error(502, "OAUTH_USERINFO_FAILED", "Keycloak không trả đủ thông tin người dùng.")
    # Minor 3: KHÔNG chặn email_verified is False ở callback nữa — thống
    # nhất với direct-grant login (không kiểm tra): user pipeline tạo ra
    # đăng nhập được bằng mật khẩu ngẫu nhiên ngay cả khi chưa click link
    # kích hoạt (quyết định tran 30/11/2026). Email đã OTP-xác thực lúc
    # tạo lead; chặn ở đây chỉ làm OIDC login của chính user đó fail.
    # BE 40c: tài khoản đã xoá thì không tự hồi sinh bằng OIDC.
    if await is_email_deleted(session, email):
        return _error(403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ.")
    # Nạp profile vào cache (best-effort): user vừa đăng nhập xong thì
    # GET /v1/me ngay sau đó ăn cache, không gọi Keycloak nữa. Đọc Admin
    # API lỗi thì chỉ log — không được làm hỏng đăng nhập.
    try:
        await keycloak_admin.get_user(sub)
    except Exception:  # noqa: BLE001 - cache warm-up best-effort
        logger.warning("Callback OIDC: không nạp được profile %s vào cache", sub)
    account_type = keycloak_admin.account_type_from_userinfo(userinfo)
    token_jwt = issue_user_token(sub, email.strip().lower(), account_type)
    frontend = config.FRONTEND_ORIGINS[0] if config.FRONTEND_ORIGINS else "http://localhost:3000"
    response = RedirectResponse(f"{frontend}/?auth_token={token_jwt}")
    response.delete_cookie(_STATE_COOKIE, path="/")
    return response
