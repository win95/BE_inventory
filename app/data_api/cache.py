"""Cache cho /v1/* (BE 31-35, Docs §8.3; Redis `redis-be` 01/12/2026).

- Backend chính: Redis (service `redis-be` riêng, noeviction). Ghi thì
  dual-write (Redis + dict trong bộ nhớ); đọc Redis trước, miss/lỗi thì
  đọc dict. Redis chết/tắt → dict trong bộ nhớ như trước đây (chỉ có tác
  dụng trên worker này).
- TTL theo tầng: Khách 24h, Lead/Tài khoản 1h (khung §7).
- Key LUÔN gồm tier + endpoint + tham số đã chuẩn hóa — Khách không bao
  giờ nhận được response đã cache của Lead (rò rỉ tầng).
- Invalidate: TTL (chính), `DATA_CACHE_VERSION`, hoặc `clear()` khi pipeline đổi batch.
- Giới hạn đã biết: `clear()` lúc Redis chết chỉ xoá được dict; entry cũ
  trên Redis có thể sống tới hết TTL (tối đa 24h tầng Khách) rồi mới hết.
  Dữ liệu là số liệu tổng hợp công khai nên chấp nhận được.

Giữ nguyên interface get/set/clear/size/make_key — router không đổi.
"""

import json
import threading
import time

from .. import redis_client
from ..core import config

_store: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()

_DATA_PREFIX = "data:"


def _ttl_seconds(tier: str) -> int:
    if tier == "guest":
        return config.DATA_API_GUEST_CACHE_TTL_SECONDS
    return config.DATA_API_LEAD_CACHE_TTL_SECONDS


def make_key(tier: str, endpoint: str, params: dict) -> str:
    parts = [f"{k}={v}" for k, v in sorted(params.items()) if v is not None]
    ver = getattr(config, "DATA_CACHE_VERSION", "1")
    return f"v{ver}:{tier}:{endpoint}?" + "&".join(parts)


def _dict_get(key: str):
    now = time.monotonic()
    with _lock:
        item = _store.get(key)
        if item is None:
            return None
        expires_at, value = item
        if now >= expires_at:
            _store.pop(key, None)
            return None
        return value


def _dict_set(key: str, value: object, tier: str) -> None:
    with _lock:
        _store[key] = (time.monotonic() + _ttl_seconds(tier), value)


def _dict_clear() -> int:
    with _lock:
        n = len(_store)
        _store.clear()
        return n


async def get(key: str):
    """Đọc cache: Redis trước, miss/lỗi thì dict trong bộ nhớ.

    Chưa stale-serving (Phase 1.5, sau khi bind ACM): khi ACM mất kết
    nối, /v1 sẽ trả entry cache kể cả hết TTL thay vì 503 — gắn ở đây
    (đọc lại entry đã hết hạn thay vì trả None) khi đó.
    """
    try:
        ok, raw = await redis_client.rget_status(_DATA_PREFIX + key)
    except Exception:  # noqa: BLE001 - fail-open, đọc dict
        ok, raw = False, None
    if not ok:
        return _dict_get(key)
    # Redis trả lời được: miss là miss — KHÔNG đọc dict (dict worker này có
    # thể còn bản trước ETL vì clear() chạy ở worker khác).
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


async def set(key: str, value: object, tier: str) -> None:
    """Ghi cache: dual-write Redis + dict (dict là fallback khi Redis chết)."""
    try:
        raw = json.dumps(value, ensure_ascii=False, default=str)
    except (ValueError, TypeError):
        raw = None
    if raw is not None:
        await redis_client.rset(_DATA_PREFIX + key, raw, ttl=_ttl_seconds(tier))
    _dict_set(key, value, tier)


async def clear() -> int:
    """Xóa toàn bộ cache Data API (ops / pipeline). Trả số mục đã xóa."""
    n = await redis_client.delete_by_prefix(_DATA_PREFIX)
    n += _dict_clear()
    return n


async def size() -> int:
    """Số mục cache (dict + Redis, best-effort)."""
    with _lock:
        n = len(_store)
    return n + await redis_client.count_by_prefix(_DATA_PREFIX)
