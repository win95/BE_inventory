"""Cache dữ liệu Keycloak trên Redis (fail-open, fallback bộ nhớ).

Cái gì cache, TTL bao lâu, xoá khi nào — xem docs/r2-3-auth.md §Redis.

- Đọc: Redis trước, miss/lỗi thì đọc fallback trong bộ nhớ.
- Ghi: ghi CẢ Redis lẫn fallback (dual-write) — Redis chết thì fallback
  vẫn có dữ liệu, BE chạy như cũ; multi-worker thì Redis là nguồn chia sẻ.
- Xoá (invalidate): xoá cả hai nơi.
- Fallback trong bộ nhớ có TTL như Redis (không giữ mãi); không dùng làm
  nguồn thật khi chạy nhiều worker — lúc đó bắt buộc Redis (xem doc).
- Không cache mật khẩu, secret, refresh token Keycloak (BE không dùng).
"""

import json
import logging
import threading
import time

from . import redis_client
from .core import config

logger = logging.getLogger("awing.backend.kc_cache")

# Fallback trong bộ nhớ: key ngắn → (expires_at monotonic, value).
_mem: dict[str, tuple[float, object]] = {}
_mem_lock = threading.Lock()
_MEM_MAX_ENTRIES = 5000


def _mem_get(key: str):
    now = time.monotonic()
    with _mem_lock:
        item = _mem.get(key)
        if item is None:
            return None
        expires_at, value = item
        if now >= expires_at:
            _mem.pop(key, None)
            return None
        return value


def _mem_set(key: str, value: object, ttl_seconds: int) -> None:
    if ttl_seconds <= 0:
        return
    with _mem_lock:
        if len(_mem) > _MEM_MAX_ENTRIES:
            now = time.monotonic()
            for k in [k for k, (exp, _) in _mem.items() if exp <= now]:
                _mem.pop(k, None)
        _mem[key] = (time.monotonic() + ttl_seconds, value)


def _mem_delete(key: str) -> None:
    with _mem_lock:
        _mem.pop(key, None)


def reset_memory() -> None:
    """Xoá hết fallback trong bộ nhớ (test dùng để cô lập giữa các test)."""
    with _mem_lock:
        _mem.clear()


def _profile_ttl() -> int:
    return int(config.KC_USER_CACHE_TTL_SECONDS)


def _discovery_ttl() -> int:
    return int(config.KC_DISCOVERY_CACHE_TTL_SECONDS)


async def _get_json(key: str):
    """Redis trả lời được → dùng kết quả Redis (miss là miss, KHÔNG đọc
    bộ nhớ — tránh bản cũ trên worker khác chưa bị invalidate). Redis
    tắt/lỗi → đọc fallback bộ nhớ."""
    ok, raw = await redis_client.rget_status(key)
    if not ok:
        return _mem_get(key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("Cache Keycloak key %s hỏng (không phải JSON)", key)
        return None


async def _set_json(key: str, value: object, ttl_seconds: int) -> None:
    try:
        raw = json.dumps(value, ensure_ascii=False, default=str)
    except (ValueError, TypeError):
        logger.warning("Cache Keycloak key %s: giá trị không JSON được", key)
        return
    await redis_client.rset(key, raw, ttl=ttl_seconds)
    _mem_set(key, value, ttl_seconds)


async def _delete(key: str) -> None:
    await redis_client.rdelete(key)
    _mem_delete(key)


# -- Profile user Keycloak (Admin API representation) -------------------

def profile_key(sub: str) -> str:
    return f"kcuser:{sub}"


def roles_key(sub: str) -> str:
    return f"kcroles:{sub}"


async def get_profile(sub: str) -> dict | None:
    """Profile user đã cache (Admin representation) hoặc None."""
    value = await _get_json(profile_key(sub))
    return value if isinstance(value, dict) else None


async def set_profile(sub: str, user: dict) -> None:
    """Nạp profile user vào cache (write-through sau khi đọc/ghi KC)."""
    if isinstance(user, dict) and user.get("id"):
        await _set_json(profile_key(sub), user, _profile_ttl())


async def invalidate_profile(sub: str) -> None:
    """Xoá profile + roles đã cache (gọi sau mọi ghi lên Keycloak)."""
    await _delete(profile_key(sub))
    await _delete(roles_key(sub))


async def get_roles(sub: str) -> list[str] | None:
    """Roles realm đã cache hoặc None (chưa cache)."""
    value = await _get_json(roles_key(sub))
    return value if isinstance(value, list) else None


async def set_roles(sub: str, roles: list[str]) -> None:
    await _set_json(roles_key(sub), list(roles), _profile_ttl())


async def profile_enabled(sub: str) -> bool | None:
    """User có bị disable không — theo profile đã cache.

    True/False khi có profile trong cache; None khi chưa cache (caller
    cho qua — fail-open, không gọi Keycloak chỉ để kiểm tra cờ này)."""
    profile = await get_profile(sub)
    if profile is None:
        return None
    return bool(profile.get("enabled", True))


# -- Discovery document OIDC ---------------------------------------------

async def get_discovery() -> dict | None:
    value = await _get_json("kc-discovery")
    return value if isinstance(value, dict) else None


async def set_discovery(doc: dict) -> None:
    if isinstance(doc, dict):
        await _set_json("kc-discovery", doc, _discovery_ttl())


# -- Admin token (client-credentials) -------------------------------------

async def get_admin_token() -> str | None:
    ok, raw = await redis_client.rget_status("kc-admin-token")
    if ok:
        return raw or None
    value = _mem_get("kc-admin-token")
    return value if isinstance(value, str) else None


async def set_admin_token(token: str, ttl_seconds: int) -> None:
    if not token or ttl_seconds <= 0:
        return
    await redis_client.rset("kc-admin-token", token, ttl=ttl_seconds)
    _mem_set("kc-admin-token", token, ttl_seconds)


async def invalidate_admin_token() -> None:
    await _delete("kc-admin-token")


# -- Denylist: BE JWT đã thu hồi (logout / DELETE) ------------------------

def revoked_key(jti: str) -> str:
    return f"revoked:{jti}"


async def is_revoked(jti: str) -> bool:
    """jti có trong denylist không. Redis/fallback lỗi → False (fail-open)."""
    if not jti:
        return False
    _ok, raw = await redis_client.rget_status(revoked_key(jti))
    if raw is not None:
        return True
    # Redis trả lời "không có" vẫn kiểm tra thêm bộ nhớ: revoke ghi lúc
    # Redis chết chỉ nằm ở bộ nhớ — thu hồi thì thà chặn nhầm còn hơn bỏ
    # sót (an toàn; bộ nhớ không bao giờ chứa bản "chưa thu hồi" cũ).
    return _mem_get(revoked_key(jti)) is not None


async def revoke_jti(jti: str, ttl_seconds: int) -> None:
    """Ghi jti vào denylist tới khi JWT hết hạn (ttl = thời gian còn lại)."""
    if not jti or ttl_seconds <= 0:
        return
    await redis_client.rset(revoked_key(jti), "1", ttl=int(ttl_seconds))
    _mem_set(revoked_key(jti), "1", int(ttl_seconds))
