"""Keycloak Admin API client (BE 40c) — BE không lưu user nữa.

Keycloak làm hết phần identity; khi BE cần đọc/tạo/sửa/xoá tài khoản thì
gọi sang Admin API bằng client dịch vụ `awing-be` (client-credentials,
service account). Mật khẩu nằm ở Keycloak, BE không hash gì cả.

- Admin token lấy bằng client-credentials, cache trên Redis (key
  `kc-admin-token`, tới gần hết hạn trừ 30s biên) + fallback trong bộ
  nhớ khi Redis tắt/chết (xem app/kc_cache.py) — chia sẻ giữa các worker,
  không còn cache riêng từng process.
- Profile user (`get_user`, `get_roles`) cache-aside trên Redis (key
  `kcuser:<sub>`, TTL KC_USER_CACHE_TTL_SECONDS = 120s mặc định) — đọc
  lại từ Keycloak khi miss; mọi hàm ghi (tạo/đặt mật khẩu/xác thực email/
  cập nhật hồ sơ/xoá) invalidate profile SAU khi Keycloak thành công.
  Redis chết/tắt → gọi thẳng Keycloak (fail-open), không 503.
- Keycloak chưa cấu hình (thiếu URL/realm/client/secret) hoặc gọi lỗi
  (mạng, 5xx, 4xx khác) → `KeycloakUnavailable`; router đổi thành 503
  `KEYCLOAK_UNAVAILABLE`, không 500 mù, không lộ chi tiết lỗi.
  Riêng 400 (dữ liệu gửi lên sai, vd mật khẩu vi phạm passwordPolicy)
  → `KeycloakValidationError`, router trả 400 (Minor 7).
- `httpx.AsyncClient(trust_env=False)`: bỏ qua biến proxy của host. Biến
  no_proxy mặc định trên một số máy chứa IPv6 dạng [::1] làm httpx lỗi
  `InvalidURL: Invalid port: ':1]'` khi gọi Keycloak local — BE gọi
  thẳng Keycloak, không cần proxy (xem ~/TOOLS.md).

Hồ sơ (phone/company/industry/brand/regions) lưu ở Keycloak user
attributes: `attributes` là dict key → list[str]; regions là attribute
đa trị (một phần tử / khu vực). Tên đầy đủ lưu ở `firstName`.
`account_type` KHÔNG lưu ở Keycloak attributes — nó suy từ role lúc
login/callback: có role realm `customer` → customer, không thì prospect
(xem `account_type_from_userinfo`).
"""

import asyncio
import logging

import httpx

from . import kc_cache
from .core import config
from .core.constants import HTTP_TIMEOUT_SECONDS, KC_TOKEN_EXPIRY_MARGIN_SECONDS
from .core.exceptions import (
    KeycloakConflict,
    KeycloakUnavailable,
    KeycloakValidationError,
)

logger = logging.getLogger("awing.backend.keycloak_admin")

# Re-export để router/test cũ (`from ..keycloak_admin import ...`) vẫn chạy;
# định nghĩa gốc đã dời sang core.exceptions (wave 1A).
# KeycloakConflict code KEYCLOAK_CONFLICT chỉ dùng nội bộ, không map ra HTTP.
__all__ = [
    "KeycloakConflict",
    "KeycloakUnavailable",
    "KeycloakValidationError",
    "account_type_from_roles",
    "account_type_from_userinfo",
    "admin_base_url",
    "create_user",
    "delete_user",
    "get_admin_token",
    "get_roles",
    "get_user",
    "get_user_by_email",
    "reset_token_cache",
    "set_email_verified",
    "set_password",
    "update_user_attributes",
]


# Cache admin token: Redis (kc_cache) + fallback bộ nhớ — không còn dict
# riêng ở đây (đa worker dùng chung token, không xin riêng từng process).

# Lock theo user cho update_user_attributes (Minor 12): dict sub → Lock,
# bảo vệ bằng 1 lock chung khi tạo lock mới. In-process — deployment
# hiện tại 1 worker; nếu chạy nhiều worker thì lock này không đủ (cần
# lock phân tán), ghi rõ để không tưởng là đã an toàn đa worker.
_user_locks: dict[str, asyncio.Lock] = {}
_user_locks_guard = asyncio.Lock()


async def _user_lock(user_id: str) -> asyncio.Lock:
    """Lock riêng theo Keycloak sub (Minor 12)."""
    async with _user_locks_guard:
        lock = _user_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            _user_locks[user_id] = lock
        return lock


def admin_base_url() -> str:
    """Gốc Admin API: KEYCLOAK_ADMIN_URL (mặc định = KEYCLOAK_URL)."""
    base = (config.KEYCLOAK_ADMIN_URL or config.KEYCLOAK_URL or "").rstrip("/")
    return f"{base}/admin/realms/{config.KEYCLOAK_REALM}"


def _admin_configured() -> bool:
    return bool(
        (config.KEYCLOAK_ADMIN_URL or config.KEYCLOAK_URL)
        and config.KEYCLOAK_REALM
        and config.KEYCLOAK_SERVICE_CLIENT_ID
        and config.KEYCLOAK_SERVICE_CLIENT_SECRET
    )


def _login_configured() -> bool:
    """Đủ cấu hình cho direct grant (POST /v1/auth/login, client awing-web)."""
    return bool(
        config.KEYCLOAK_URL
        and config.KEYCLOAK_REALM
        and config.KEYCLOAK_CLIENT_ID
        and config.KEYCLOAK_CLIENT_SECRET
    )


def _get_http_client() -> httpx.AsyncClient:
    """Factory để test monkeypatch được (httpx MockTransport)."""
    return httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, trust_env=False)


async def reset_token_cache() -> None:
    """Xoá cache admin token (test dùng để giả lập token hết hạn/lỗi)."""
    await kc_cache.invalidate_admin_token()


async def get_admin_token(client: httpx.AsyncClient | None = None) -> str:
    """Admin token (client-credentials, client dịch vụ awing-be).

    Cache tới gần hết hạn rồi lấy lại. Client tự truyền vào thì dùng
    client đó (test); không thì mở client mới.
    """
    if not _admin_configured():
        raise KeycloakUnavailable(
            "Keycloak Admin API chưa cấu hình: thiếu KEYCLOAK_URL, "
            "KEYCLOAK_REALM, KEYCLOAK_SERVICE_CLIENT_ID hoặc "
            "KEYCLOAK_SERVICE_CLIENT_SECRET."
        )
    cached = await kc_cache.get_admin_token()
    if cached:
        return cached
    own_client = client is None
    client = client or _get_http_client()
    try:
        resp = await client.post(
            f"{(config.KEYCLOAK_ADMIN_URL or config.KEYCLOAK_URL).rstrip('/')}"
            f"/realms/{config.KEYCLOAK_REALM}/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": config.KEYCLOAK_SERVICE_CLIENT_ID,
                "client_secret": config.KEYCLOAK_SERVICE_CLIENT_SECRET,
            },
        )
        resp.raise_for_status()
        data = resp.json()
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "Keycloak admin token lỗi HTTP %s", exc.response.status_code
        )
        raise KeycloakUnavailable(
            "Không lấy được admin token từ Keycloak."
        ) from exc
    except Exception as exc:
        logger.warning("Keycloak admin token thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()
    token = data.get("access_token")
    if not token:
        raise KeycloakUnavailable("Keycloak không trả admin token.")
    expires_in = int(data.get("expires_in") or 300)
    await kc_cache.set_admin_token(
        token, max(0, expires_in - KC_TOKEN_EXPIRY_MARGIN_SECONDS)
    )
    return token


async def _auth_headers(client: httpx.AsyncClient | None = None) -> dict:
    return {"Authorization": f"Bearer {await get_admin_token(client)}"}


def _users_url(user_id: str | None = None) -> str:
    url = f"{admin_base_url()}/users"
    return f"{url}/{user_id}" if user_id else url


def _handle_error(resp: httpx.Response, what: str) -> None:
    """4xx/5xx từ Admin API → KeycloakUnavailable (không lộ chi tiết),
    trừ 400 → KeycloakValidationError (lỗi dữ liệu gửi lên, vd mật khẩu
    vi phạm passwordPolicy — router trả 400, BE 40c fix Minor 7)."""
    if resp.status_code == 404:
        return  # caller tự coi là "không có"
    if resp.status_code == 409:
        raise KeycloakConflict(f"{what}: đã tồn tại.")
    if resp.status_code == 400:
        detail = ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                detail = str(body.get("errorMessage") or body.get("error") or "")
        except Exception:  # noqa: BLE001 - body không phải JSON thì thôi
            detail = ""
        logger.warning("Keycloak Admin API %s lỗi validation 400: %s", what, detail)
        raise KeycloakValidationError(
            f"Dữ liệu không hợp lệ khi {what}"
            + (f": {detail}" if detail else " (kiểm tra lại mật khẩu theo chính sách).")
        )
    logger.warning("Keycloak Admin API %s lỗi HTTP %s", what, resp.status_code)
    raise KeycloakUnavailable(f"Keycloak lỗi khi {what}.")


async def get_user_by_email(email: str, client: httpx.AsyncClient | None = None) -> dict | None:
    """Tìm user Keycloak theo email (username = email). Không có → None.

    Tìm thấy thì nạp profile vào cache theo sub (write-through) để lần
    đọc sau theo sub không phải gọi Keycloak nữa."""
    email_norm = (email or "").strip().lower()
    own_client = client is None
    client = client or _get_http_client()
    try:
        resp = await client.get(
            _users_url(),
            params={"email": email_norm, "exact": "true"},
            headers=await _auth_headers(client),
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        users = resp.json() or []
        # Minor 1: Keycloak tìm theo email không đảm bảo khớp chính xác
        # (tìm mờ/tìm theo username) — chỉ nhận user nào có email khớp
        # đúng (không phân biệt hoa/thường), còn lại coi như không tìm
        # thấy, tránh link nhầm tài khoản của người khác.
        for user in users:
            if str(user.get("email") or "").strip().lower() == email_norm:
                await kc_cache.set_profile(user["id"], user)
                return user
        return None
    except KeycloakUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        _handle_error(exc.response, "tìm user theo email")
        return None
    except Exception as exc:
        logger.warning("Keycloak get_user_by_email thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()


async def get_user(
    user_id: str, client: httpx.AsyncClient | None = None, *, use_cache: bool = True
) -> dict | None:
    """Đọc 1 user theo Keycloak sub (UUID). Không có → None.

    Cache-aside trên Redis (TTL KC_USER_CACHE_TTL_SECONDS, mặc định
    120s): hit thì không gọi Keycloak — GET /v1/me nhờ đó không gọi KC
    mỗi lần. `use_cache=False` dùng cho lần đọc lại ngay sau ghi (đọc
    mới, không ăn bản cũ)."""
    if use_cache:
        cached = await kc_cache.get_profile(user_id)
        if cached is not None:
            return cached
    own_client = client is None
    client = client or _get_http_client()
    try:
        resp = await client.get(_users_url(user_id), headers=await _auth_headers(client))
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        result = resp.json()
        if use_cache and isinstance(result, dict):
            await kc_cache.set_profile(user_id, result)
        return result
    except KeycloakUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        _handle_error(exc.response, "đọc user")
        return None
    except Exception as exc:
        logger.warning("Keycloak get_user thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()


async def create_user(
    *,
    email: str,
    name: str | None = None,
    password: str | None = None,
    email_verified: bool = False,
    attributes: dict | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict:
    """Tạo user Keycloak: username = email, enabled, emailVerified theo
    tham số, mật khẩu (nếu có) với `temporary: false` và KHÔNG gắn
    required action nào — mật khẩu ngẫu nhiên pipeline gửi qua email vẫn
    dùng được ngay cả khi user không click link kích hoạt.

    Trùng email (409) → trả user đã có (caller coi là link, không tạo).
    Trả representation đầy đủ của user vừa tạo (đọc lại sau 201).
    """
    email_norm = (email or "").strip().lower()
    rep: dict = {
        "username": email_norm,
        "email": email_norm,
        "enabled": True,
        "emailVerified": bool(email_verified),
    }
    if name:
        rep["firstName"] = name
    if attributes:
        rep["attributes"] = {
            k: (v if isinstance(v, list) else [v])
            for k, v in attributes.items()
            if v is not None and v != "" and v != []
        }
    if password:
        rep["credentials"] = [
            {"type": "password", "value": password, "temporary": False}
        ]
    own_client = client is None
    client = client or _get_http_client()
    try:
        resp = await client.post(
            _users_url(), json=rep, headers=await _auth_headers(client)
        )
        if resp.status_code == 409:
            logger.info("Keycloak user %s đã tồn tại — link thay vì tạo", email_norm)
            existing = await get_user_by_email(email_norm, client)
            if existing is None:
                raise KeycloakUnavailable("Keycloak báo trùng nhưng không tìm thấy user.")
            return existing
        resp.raise_for_status()
        location = resp.headers.get("location") or resp.headers.get("Location") or ""
        user_id = location.rstrip("/").rsplit("/", 1)[-1] if location else ""
        if not user_id:
            # Keycloak có thể không trả Location (mock/server lạ) — tìm lại theo email.
            created = await get_user_by_email(email_norm, client)
            if created is None:
                raise KeycloakUnavailable("Keycloak tạo user nhưng không tìm thấy lại.")
            return created
        created = await get_user(user_id, client, use_cache=False)
        if created is None:
            raise KeycloakUnavailable("Keycloak tạo user nhưng không đọc lại được.")
        await kc_cache.set_profile(user_id, created)
        return created
    except (KeycloakUnavailable, KeycloakConflict):
        raise
    except httpx.HTTPStatusError as exc:
        _handle_error(exc.response, "tạo user")
        raise KeycloakUnavailable("Keycloak lỗi khi tạo user.") from exc
    except Exception as exc:
        logger.warning("Keycloak create_user thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()


async def set_password(
    user_id: str, new_password: str, client: httpx.AsyncClient | None = None
) -> None:
    """Đặt mật khẩu mới (reset-password, temporary=false).

    Thành công thì invalidate profile đã cache (mật khẩu không nằm trong
    profile, nhưng xoá cache để lần đọc sau không ăn bản cũ)."""
    own_client = client is None
    client = client or _get_http_client()
    try:
        resp = await client.put(
            f"{_users_url(user_id)}/reset-password",
            json={"type": "password", "value": new_password, "temporary": False},
            headers=await _auth_headers(client),
        )
        if resp.status_code == 404:
            raise KeycloakUnavailable("Không tìm thấy user trên Keycloak.")
        resp.raise_for_status()
        await kc_cache.invalidate_profile(user_id)
    except KeycloakUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        _handle_error(exc.response, "đặt mật khẩu")
        raise KeycloakUnavailable("Keycloak lỗi khi đặt mật khẩu.") from exc
    except Exception as exc:
        logger.warning("Keycloak set_password thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()


async def set_email_verified(
    user_id: str, verified: bool = True, client: httpx.AsyncClient | None = None
) -> None:
    """Lật cờ emailVerified (PUT partial — Keycloak merge các trường đã gửi).

    Thành công thì invalidate profile đã cache — resend-activation đọc
    `emailVerified` từ profile, ăn bản cũ sẽ gửi lại email cho user đã
    kích hoạt rồi."""
    own_client = client is None
    client = client or _get_http_client()
    try:
        resp = await client.put(
            _users_url(user_id),
            json={"emailVerified": bool(verified)},
            headers=await _auth_headers(client),
        )
        if resp.status_code == 404:
            raise KeycloakUnavailable("Không tìm thấy user trên Keycloak.")
        resp.raise_for_status()
        await kc_cache.invalidate_profile(user_id)
    except KeycloakUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        _handle_error(exc.response, "cập nhật emailVerified")
        raise KeycloakUnavailable("Keycloak lỗi khi cập nhật emailVerified.") from exc
    except Exception as exc:
        logger.warning("Keycloak set_email_verified thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()


async def update_user_attributes(
    user_id: str,
    attributes: dict,
    name: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict:
    """Cập nhật hồ sơ: đọc user hiện tại, merge attributes (key mới ghi
    đè, key cũ giữ nguyên), PUT lại. Trả representation mới.

    BE 40c fix (Minor 12): read-modify-write được khoá theo user
    (1 lock / sub, in-process — deployment hiện tại 1 worker) để 2
    PATCH đồng thời không đọc cùng 1 bản rồi ghi đè mất attributes của
    nhau.
    """
    lock = await _user_lock(user_id)
    async with lock:
        return await _update_user_attributes_locked(user_id, attributes, name, client)


async def _update_user_attributes_locked(
    user_id: str,
    attributes: dict,
    name: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict:
    own_client = client is None
    client = client or _get_http_client()
    try:
        # Đọc MỚI từ Keycloak (không ăn cache ≤120s): read-modify-write
        # trên bản cũ sẽ ghi đè attribute người khác vừa sửa (lock chỉ
        # trong 1 process).
        current = await get_user(user_id, client, use_cache=False)
        if current is None:
            raise KeycloakUnavailable("Không tìm thấy user trên Keycloak.")
        merged = dict(current.get("attributes") or {})
        for key, value in (attributes or {}).items():
            if value is None or value == "" or value == []:
                merged.pop(key, None)
            else:
                merged[key] = value if isinstance(value, list) else [value]
        rep: dict = {"attributes": merged}
        if name is not None:
            rep["firstName"] = name
        resp = await client.put(
            _users_url(user_id), json=rep, headers=await _auth_headers(client)
        )
        if resp.status_code == 404:
            raise KeycloakUnavailable("Không tìm thấy user trên Keycloak.")
        resp.raise_for_status()
        # Đọc lại MỚI (không ăn cache cũ) rồi nạp lại cache — PATCH /v1/me
        # trả về hồ sơ sau khi sửa, không phải bản trước khi sửa.
        updated = await get_user(user_id, client, use_cache=False)
        if updated is not None:
            await kc_cache.set_profile(user_id, updated)
        else:
            await kc_cache.invalidate_profile(user_id)
        return updated or current
    except KeycloakUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        _handle_error(exc.response, "cập nhật hồ sơ")
        raise KeycloakUnavailable("Keycloak lỗi khi cập nhật hồ sơ.") from exc
    except Exception as exc:
        logger.warning("Keycloak update_user_attributes thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()


async def delete_user(user_id: str, client: httpx.AsyncClient | None = None) -> None:
    """Xoá user Keycloak. Đã xoá rồi (404) thì coi như xong.

    Xoá xong thì invalidate profile đã cache (không để bản cũ sống tiếp)."""
    own_client = client is None
    client = client or _get_http_client()
    try:
        resp = await client.delete(_users_url(user_id), headers=await _auth_headers(client))
        if resp.status_code == 404:
            await kc_cache.invalidate_profile(user_id)
            return
        resp.raise_for_status()
        await kc_cache.invalidate_profile(user_id)
    except KeycloakUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        _handle_error(exc.response, "xoá user")
    except Exception as exc:
        logger.warning("Keycloak delete_user thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()


async def get_roles(user_id: str, client: httpx.AsyncClient | None = None) -> list[str]:
    """Role realm của user (để suy account_type).

    Cache-aside trên Redis (cùng TTL với profile, invalidate chung khi
    profile bị xoá).

    Không có role → []. User không tồn tại (404) → []. Lỗi khác (mạng,
    5xx, chưa cấu hình) → raise KeycloakUnavailable — caller KHÔNG được
    mặc định "prospect" (fail-closed, Minor 2)."""
    cached = await kc_cache.get_roles(user_id)
    if cached is not None:
        return cached
    own_client = client is None
    client = client or _get_http_client()
    try:
        resp = await client.get(
            f"{_users_url(user_id)}/role-mappings/realm",
            headers=await _auth_headers(client),
        )
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        roles = [r.get("name") for r in (resp.json() or []) if r.get("name")]
        await kc_cache.set_roles(user_id, roles)
        return roles
    except KeycloakUnavailable:
        raise
    except Exception as exc:
        logger.warning("Keycloak get_roles thất bại: %s", exc)
        raise KeycloakUnavailable("Không kết nối được Keycloak.") from exc
    finally:
        if own_client:
            await client.aclose()


def account_type_from_roles(roles: list[str] | None) -> str:
    """Có role realm `customer` → customer, không thì prospect."""
    return "customer" if roles and "customer" in roles else "prospect"


def account_type_from_userinfo(userinfo: dict) -> str:
    """Đọc roles từ userinfo lúc login/callback: `realm_access.roles`
    (chuẩn OIDC Keycloak) hoặc `roles` top-level (một số cấu hình)."""
    roles: list[str] = []
    realm_access = userinfo.get("realm_access") or {}
    if isinstance(realm_access, dict):
        roles += [str(r) for r in (realm_access.get("roles") or [])]
    if isinstance(userinfo.get("roles"), list):
        roles += [str(r) for r in userinfo["roles"]]
    return account_type_from_roles(roles)
